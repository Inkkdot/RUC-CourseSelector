"""支持分类合并轮询、指数退避、限流保护、JWT 续期与热重载的选课运行器。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .browser_click import BrowserClickSubmitter
from .capture import silent_reauth_from_profile
from .client import AvailabilityResult, BrowserSessionCourseClient, CategorySnapshot, CourseClient, RequestLimiter, SubmissionResult
from .models import Availability, CourseTarget, RunConfig, SubmitResult
from .notify import Notifier
from .paths import STATS_PATH, STATUS_PATH, ensure_data_dirs
from .query_session import QuerySessionStore
from .schedule import is_active, seconds_until_active
from .targets import TargetStore


class CourseRunner:
    def __init__(
        self,
        client: CourseClient,
        store: TargetStore,
        config: RunConfig = RunConfig(),
        logger: logging.Logger | None = None,
        *,
        session_store: QuerySessionStore | None = None,
        notifier: Notifier | None = None,
        extensions: Any | None = None,
        status_path: Path | None = STATUS_PATH,
        stats_path: Path | None = STATS_PATH,
    ) -> None:
        self.client = client
        self.store = store
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        self.session_store = session_store
        self.notifier = notifier or Notifier(config.webhook_url, logger=self.logger)
        self.extensions = extensions
        self.status_path = status_path
        self.stats_path = stats_path
        self.stop_event = asyncio.Event()
        self.limiter = RequestLimiter(config.global_requests_per_second)
        self._renew_lock = asyncio.Lock()
        self._rate_limit_until = 0.0
        self._started_at = datetime.now(timezone.utc).isoformat()
        self._polls_total = 0
        self._submits_total = 0
        self._errors_total = 0
        self._state = "starting"
        self._active_target_keys: set[str] = set()
        self._session_expired_notified = False
        self._last_session_mtime = session_store.mtime() if session_store else None
        self._last_targets_mtime = store.mtime()
        self._submit_attempts: dict[str, int] = {}
        self._stats_history: dict[str, dict[str, Any]] = {}
        self._prev_surplus: dict[str, float] = {}
        self._load_stats()

    def _maybe_reload_session_file(self) -> None:
        if self.session_store is None or not hasattr(self.client, "update_session"):
            return
        current_mtime = self.session_store.mtime()
        if current_mtime is None or current_mtime == self._last_session_mtime:
            return
        try:
            new_session = self.session_store.load()
        except (OSError, ValueError) as error:
            self.logger.warning("热重载 query-session.json 失败：%s", error)
            return
        if new_session is not None:
            self.client.update_session(new_session)
            self._last_session_mtime = current_mtime
            self.logger.info("检测到 query-session.json 已更新，已主动热重载模板与会话。")

    async def _watch_targets_file(self, batch_stop: asyncio.Event, interval: float = 1.0) -> None:
        while not self.stop_event.is_set() and not batch_stop.is_set():
            await self._wait_or_stop(interval, batch_stop=batch_stop)
            if self.stop_event.is_set() or batch_stop.is_set():
                return
            current_mtime = self.store.mtime()
            if current_mtime != self._last_targets_mtime:
                self.logger.info("检测到 targets.json 变更，准备热重载目标课程。")
                batch_stop.set()
                return

    async def _run_batch(
        self,
        targets: list[CourseTarget],
        *,
        once: bool = False,
        batch_stop: asyncio.Event | None = None,
    ) -> None:
        active_targets = targets[: self.config.max_courses]
        if len(targets) > len(active_targets):
            self.logger.warning("目标课程超过上限，仅运行前 %s 门。", self.config.max_courses)
        self._active_target_keys = {t.key for t in active_targets}
        self._state = "running"
        self._write_status()

        grouped: dict[str, list[CourseTarget]] = {}
        for target in active_targets:
            cat_key = self._category_key(target)
            grouped.setdefault(cat_key, []).append(target)

        tasks = [
            asyncio.create_task(
                self._run_category_group(cat_key, group_targets, once=once, batch_stop=batch_stop)
            )
            for cat_key, group_targets in grouped.items()
        ]
        watcher_task: asyncio.Task[None] | None = None
        if batch_stop is not None:
            watcher_task = asyncio.create_task(self._watch_targets_file(batch_stop))
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            if batch_stop is not None:
                batch_stop.set()
            self.stop_event.set()
            raise
        finally:
            if watcher_task is not None:
                watcher_task.cancel()
                try:
                    await watcher_task
                except asyncio.CancelledError:
                    pass

    async def run(self, targets: list[CourseTarget], *, once: bool = False) -> None:
        renew_task: asyncio.Task[None] | None = None
        if self.config.auto_renew_token and not once:
            renew_task = asyncio.create_task(self._token_renew_loop())

        try:
            if not self.config.watch_targets or once:
                await self._run_batch(targets, once=once)
                return

            first_iteration = True
            while not self.stop_event.is_set():
                self._maybe_reload_session_file()
                if first_iteration and targets:
                    current_targets = list(targets)
                else:
                    try:
                        current_targets = self.store.list()
                    except (OSError, ValueError) as error:
                        self.logger.warning("读取 targets.json 失败：%s", error)
                        await self._wait_or_stop(3.0)
                        continue
                first_iteration = False
                self._last_targets_mtime = self.store.mtime()

                if not current_targets:
                    self._state = "idle"
                    self._active_target_keys = set()
                    self._write_status()
                    while not self.stop_event.is_set():
                        await self._wait_or_stop(1.0)
                        self._maybe_reload_session_file()
                        if self.store.mtime() != self._last_targets_mtime:
                            self.logger.info("检测到 targets.json 新增/变更，退出 idle 状态。")
                            break
                    continue

                batch_stop = asyncio.Event()
                await self._run_batch(current_targets, once=False, batch_stop=batch_stop)
                if self._state == "session_expired":
                    return
                if self.stop_event.is_set():
                    return
                if batch_stop.is_set():
                    continue
                # 当前批次全部完成且文件未变：回到顶部等待新目标写入
                self._last_targets_mtime = self.store.mtime()
                if not self.store.list():
                    continue
                self._state = "idle"
                self._active_target_keys = set()
                self._write_status()
                while not self.stop_event.is_set():
                    await self._wait_or_stop(1.0)
                    self._maybe_reload_session_file()
                    if self.store.mtime() != self._last_targets_mtime:
                        break
        except asyncio.CancelledError:
            self.stop_event.set()
            raise
        finally:
            self.stop_event.set()
            if renew_task is not None:
                renew_task.cancel()
                try:
                    await renew_task
                except asyncio.CancelledError:
                    pass
            if self._state in ("running", "idle"):
                self._state = "stopped"
            self._write_status()

    def _category_key(self, target: CourseTarget) -> str:
        qs = getattr(self.client, "query_session", None)
        if qs is not None:
            cat = qs.category_for(target)
            if cat is not None:
                return f"cat:{cat}"
        return f"target:{target.key}"

    async def _run_category_group(
        self,
        group_key: str,
        targets: list[CourseTarget],
        *,
        once: bool = False,
        batch_stop: asyncio.Event | None = None,
    ) -> None:
        pending = list(targets)
        consecutive_errors = 0

        def _should_stop() -> bool:
            return self.stop_event.is_set() or (batch_stop is not None and batch_stop.is_set())

        while pending and not _should_stop():
            if not is_active(mode=self.config.schedule_mode):
                if once:
                    return
                wait_sec = seconds_until_active(mode=self.config.schedule_mode)
                self._write_status()
                await self._wait_or_stop(wait_sec, batch_stop=batch_stop)
                continue

            now = time.monotonic()
            if now < self._rate_limit_until:
                await self._wait_or_stop(self._rate_limit_until - now, batch_stop=batch_stop)
                continue

            try:
                results, rl_remaining, retry_after = await self._poll_group(pending)
            except Exception as error:
                self._errors_total += 1
                consecutive_errors += 1
                backoff = _compute_backoff(
                    consecutive_errors,
                    self.config.query_interval_seconds,
                    self.config.max_backoff_seconds,
                )
                self.logger.warning("%s：轮询异常（%s），%.1fs 后重试。", group_key, error, backoff)
                self._write_status()
                if once:
                    return
                await self._wait_or_stop(backoff, batch_stop=batch_stop)
                continue

            self._polls_total += 1

            # 网关限流保护
            if rl_remaining is not None and rl_remaining < 50:
                pause = retry_after or self.config.rate_limit_backoff_seconds
                self._rate_limit_until = max(self._rate_limit_until, time.monotonic() + pause)
                self.logger.warning("网关剩余配额低（remaining=%s），暂停 %.1fs。", rl_remaining, pause)

            saw_session_expired = False
            saw_rate_limited = False
            saw_unknown = False
            next_pending: list[CourseTarget] = []

            for target, availability in results:
                if availability.status is Availability.SESSION_EXPIRED:
                    saw_session_expired = True
                    next_pending.append(target)
                    continue
                if availability.status is Availability.RATE_LIMITED:
                    saw_rate_limited = True
                    next_pending.append(target)
                    continue
                if availability.status is Availability.UNKNOWN:
                    saw_unknown = True
                    self.logger.warning("%s：%s", target.class_name, availability.message)
                    next_pending.append(target)
                    continue
                if availability.status is Availability.UNAVAILABLE:
                    self._record_surplus(target, availability)
                    next_pending.append(target)
                    continue

                # AVAILABLE
                self._record_surplus(target, availability)
                self.logger.info("%s：发现余量（%s）。", target.class_name, availability.message)
                if self.extensions is not None:
                    await self.extensions.emit(
                        "on_available",
                        {
                            "target_key": target.key,
                            "class_name": target.class_name,
                            "course_name": target.course_name,
                            "teaching_class_id": target.teaching_class_id,
                            "message": availability.message,
                            "selected": availability.selected,
                            "maximum": availability.maximum,
                            "dry_run": self.config.dry_run,
                        },
                    )
                if self.config.dry_run:
                    self.logger.info("%s：dry-run 模式，跳过提交。", target.class_name)
                    await self.notifier.notify(
                        "available_dry_run",
                        "发现余量（演练）",
                        f"{target.class_name} {availability.message}",
                    )
                    self._active_target_keys.discard(target.key)
                    continue

                attempts = self._submit_attempts.get(target.key, 0)
                if attempts >= self.config.max_submit_attempts:
                    self.logger.info("%s：达到本次运行提交上限，停止该课程。", target.class_name)
                    self._active_target_keys.discard(target.key)
                    continue

                remaining_attempts = self.config.max_submit_attempts - attempts
                burst_total = (
                    min(max(1, self.config.burst_count), remaining_attempts)
                    if self.config.strategy == "burst"
                    else 1
                )

                keep_target = False
                for burst_idx in range(burst_total):
                    if burst_idx > 0:
                        await self._wait_or_stop(self.config.burst_interval_seconds, batch_stop=batch_stop)
                        if _should_stop():
                            keep_target = True
                            break
                    await self.limiter.wait()
                    self._submit_attempts[target.key] = self._submit_attempts.get(target.key, 0) + 1
                    self._submits_total += 1
                    submit_res = await self._submit_target(target)
                    if self.extensions is not None:
                        await self.extensions.emit(
                            "on_submit_result",
                            {
                                "target_key": target.key,
                                "class_name": target.class_name,
                                "teaching_class_id": target.teaching_class_id,
                                "status": submit_res.status.value,
                                "message": submit_res.message,
                                "attempt": self._submit_attempts[target.key],
                            },
                        )

                    if submit_res.status is SubmitResult.SUCCESS:
                        self.store.remove_key(target.key)
                        self._last_targets_mtime = self.store.mtime()
                        self._active_target_keys.discard(target.key)
                        self.logger.info("%s：选课成功，已从目标列表移除。", target.class_name)
                        await self.notifier.notify(
                            "success",
                            "选课成功",
                            f"{target.class_name}（教学班 {target.teaching_class_id}）",
                        )
                        keep_target = False
                        break
                    if submit_res.status in (SubmitResult.ALREADY_SELECTED, SubmitResult.CATEGORY_LIMIT):
                        self.store.remove_key(target.key)
                        self._last_targets_mtime = self.store.mtime()
                        self._active_target_keys.discard(target.key)
                        self.logger.info("%s：%s，已从目标列表移除。", target.class_name, submit_res.message)
                        await self.notifier.notify(
                            submit_res.status.value,
                            "课程已处理",
                            f"{target.class_name}：{submit_res.message}",
                        )
                        keep_target = False
                        break
                    if submit_res.status is SubmitResult.CONFLICT:
                        self._active_target_keys.discard(target.key)
                        self.logger.error("%s：选课冲突/先修/志愿限制（%s），停止该课程。", target.class_name, submit_res.message)
                        await self.notifier.notify(
                            "conflict",
                            "选课冲突",
                            f"{target.class_name}：{submit_res.message}",
                        )
                        keep_target = False
                        break
                    if submit_res.status is SubmitResult.SESSION_EXPIRED:
                        saw_session_expired = True
                        keep_target = True
                        break
                    if submit_res.status is SubmitResult.RATE_LIMITED:
                        saw_rate_limited = True
                        keep_target = True
                        break
                    if submit_res.status is SubmitResult.NO_CAPACITY:
                        if burst_idx + 1 < burst_total:
                            self.logger.info("%s：burst %s/%s 暂满，继续重试。", target.class_name, burst_idx + 1, burst_total)
                            continue
                        self.logger.info("%s：提交时已满，继续监控。", target.class_name)
                        keep_target = True
                        break
                    if submit_res.status is SubmitResult.BUSY:
                        self.logger.warning("%s：系统繁忙（%s），退避 %.1fs。", target.class_name, submit_res.message, self.config.busy_backoff_seconds)
                        keep_target = True
                        await self._wait_or_stop(self.config.busy_backoff_seconds, batch_stop=batch_stop)
                        break

                    self._errors_total += 1
                    self.logger.warning("%s：%s", target.class_name, submit_res.message or "未知提交响应")
                    if self._submit_attempts[target.key] < self.config.max_submit_attempts:
                        keep_target = True
                    else:
                        self._active_target_keys.discard(target.key)
                        keep_target = False
                        break

                if keep_target:
                    next_pending.append(target)

            pending = next_pending
            self._write_status()

            if once:
                return
            if not pending:
                return

            if saw_session_expired:
                recovered = await self._handle_session_expired()
                if not recovered:
                    return
                consecutive_errors = 0
                continue

            if saw_rate_limited:
                self._errors_total += 1
                pause = retry_after or self.config.rate_limit_backoff_seconds
                self._rate_limit_until = max(self._rate_limit_until, time.monotonic() + pause)
                self.logger.warning("%s：触发限流，退避 %.1fs。", group_key, pause)
                await self._wait_or_stop(pause, batch_stop=batch_stop)
                continue

            if saw_unknown:
                self._errors_total += 1
                consecutive_errors += 1
                backoff = _compute_backoff(
                    consecutive_errors,
                    self.config.query_interval_seconds,
                    self.config.max_backoff_seconds,
                )
                await self._wait_or_stop(backoff, batch_stop=batch_stop)
                continue

            consecutive_errors = 0
            self._session_expired_notified = False
            await self._wait_or_stop(self.config.query_interval_seconds, batch_stop=batch_stop)

    async def _submit_target(self, target: CourseTarget) -> SubmissionResult:
        mode = str(self.config.submit_mode or "api").strip().lower()
        cdp_port = self.config.cdp_port
        if mode == "click":
            if not cdp_port:
                return SubmissionResult(SubmitResult.UNKNOWN, "submit_mode=click 需要配置 cdp_port。")
            return await BrowserClickSubmitter(cdp_port).submit(target)
        api_res = await self.client.submit(target)
        if mode == "hybrid" and api_res.status is SubmitResult.UNKNOWN and cdp_port:
            self.logger.info("%s：API 返回 unknown（%s），自动回退浏览器点击提交……", target.class_name, api_res.message)
            return await BrowserClickSubmitter(cdp_port).submit(target)
        return api_res

    async def _poll_group(
        self, targets: list[CourseTarget]
    ) -> tuple[list[tuple[CourseTarget, AvailabilityResult]], int | None, float | None]:
        """同一分类下的多门课合并为一次 findKcInfoByflByRmdx 请求。"""
        if isinstance(self.client, BrowserSessionCourseClient) and len(targets) >= 1:
            template = self.client.query_session.template_for(targets[0])
            if template is not None:
                await self.limiter.wait()
                snapshot: CategorySnapshot = await self.client.fetch_category(template)
                evaluated = [
                    (target, self.client.evaluate_target(snapshot, target))
                    for target in targets
                ]
                return evaluated, snapshot.rate_limit_remaining, snapshot.retry_after_seconds

        results: list[tuple[CourseTarget, AvailabilityResult]] = []
        rl_min: int | None = None
        retry_after: float | None = None
        for target in targets:
            await self.limiter.wait()
            res = await self.client.availability(target)
            results.append((target, res))
            if res.rate_limit_remaining is not None:
                rl_min = res.rate_limit_remaining if rl_min is None else min(rl_min, res.rate_limit_remaining)
            if res.retry_after_seconds is not None:
                retry_after = max(retry_after or 0.0, res.retry_after_seconds)
        return results, rl_min, retry_after

    async def _handle_session_expired(self) -> bool:
        """三层会话恢复：Tier1 JWT 续期 -> Tier2 rememberMe 静默重进 -> Tier3 告警+热重载。"""
        async with self._renew_lock:
            # Tier 1: 官方 /secService/kaptcha/renew 续期
            renewed = await self._try_renew_token()
            if renewed:
                return True

            # Tier 2: 复用已有浏览器 profile 的 7 天 rememberMe 静默 OAuth2 重进（严禁绕过登录墙/验证码）
            if self.config.profile_reauth and isinstance(self.client, BrowserSessionCourseClient):
                self.logger.info("Tier 1 续期失败，尝试 Tier 2 浏览器 profile 静默 OAuth2 重进……")
                try:
                    new_token, new_cookie = await asyncio.to_thread(silent_reauth_from_profile)
                except Exception as error:
                    self.logger.warning("Tier 2 静默重进异常：%s", error)
                    new_token, new_cookie = None, None
                if new_token:
                    updated_session = self.client.query_session.with_updated_auth(
                        token=new_token, cookie=new_cookie
                    )
                    self.client.update_session(updated_session)
                    if self.session_store is not None:
                        self.session_store.save(updated_session)
                        self._last_session_mtime = self.session_store.mtime()
                    self._session_expired_notified = False
                    self._state = "running"
                    self._write_status()
                    self.logger.info("Tier 2 静默 OAuth2 重进成功，已更新会话。")
                    await self.notifier.notify(
                        "session_reauthed",
                        "会话已静默续登",
                        "已通过浏览器 7 天 rememberMe 会话静默刷新令牌。",
                    )
                    return True
                self.logger.warning("Tier 2 未能静默重进（可能 rememberMe 已过期或触发登录墙）。")

            # Tier 3: Webhook 告警 + watch-session 热重载
            if not self._session_expired_notified:
                self._session_expired_notified = True
                self.logger.error("会话已失效且自动续期失败。")
                if self.extensions is not None:
                    await self.extensions.emit(
                        "on_session_expired", {"source": "selector"}
                    )
                await self.notifier.notify(
                    "session_expired",
                    "选课会话已失效",
                    "自动续期与静默重进均失败；请重新执行 choose 或更新 query-session.json。",
                )

            if not self.config.watch_session or self.session_store is None:
                self._state = "session_expired"
                self._write_status()
                return False

            self._state = "waiting_session"
            self._write_status()
            self.logger.info("进入 watch-session 模式，等待新的 query-session.json 热重载……")
            while not self.stop_event.is_set():
                await self._wait_or_stop(5.0)
                current_mtime = self.session_store.mtime()
                if current_mtime is not None and current_mtime != self._last_session_mtime:
                    try:
                        new_session = self.session_store.load()
                    except (OSError, ValueError) as error:
                        self.logger.warning("热重载 query-session.json 失败：%s", error)
                        continue
                    if new_session is not None and hasattr(self.client, "update_session"):
                        self.client.update_session(new_session)
                        self._last_session_mtime = current_mtime
                        self._session_expired_notified = False
                        self._state = "running"
                        self._write_status()
                        self.logger.info("已热重载新的会话文件，恢复监控。")
                        await self.notifier.notify(
                            "session_reloaded",
                            "会话已热重载",
                            "检测到更新后的 query-session.json，已恢复监控。",
                        )
                        return True
            return False

    async def _try_renew_token(self) -> bool:
        if not self.config.auto_renew_token:
            return False
        renew_fn = getattr(self.client, "renew_token", None)
        if not callable(renew_fn):
            return False
        new_token = await renew_fn()
        if not new_token:
            return False
        if self.session_store is not None and hasattr(self.client, "query_session"):
            self.session_store.save(self.client.query_session)
            self._last_session_mtime = self.session_store.mtime()
        rem = (
            self.client.query_session.token_remaining_seconds()
            if hasattr(self.client, "query_session")
            else None
        )
        self.logger.info("JWT 令牌续期成功（剩余约 %s 秒）。", f"{rem:.0f}" if rem is not None else "未知")
        return True

    async def _token_renew_loop(self) -> None:
        while not self.stop_event.is_set():
            await self._wait_or_stop(60.0)
            if self.stop_event.is_set():
                return
            qs = getattr(self.client, "query_session", None)
            if qs is None:
                continue
            rem = qs.token_remaining_seconds()
            if rem is not None and rem <= self.config.token_renew_margin_seconds:
                async with self._renew_lock:
                    # 再次检查防止重复续期
                    rem_after_lock = self.client.query_session.token_remaining_seconds()
                    if rem_after_lock is not None and rem_after_lock <= self.config.token_renew_margin_seconds:
                        await self._try_renew_token()

    def _load_stats(self) -> None:
        if self.stats_path is None or not self.stats_path.exists():
            return
        try:
            loaded = json.loads(self.stats_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self._stats_history = loaded
                for key, entry in loaded.items():
                    if isinstance(entry, dict):
                        hist = entry.get("history")
                        if isinstance(hist, list) and hist:
                            last = hist[-1]
                            if isinstance(last, dict) and isinstance(last.get("surplus"), (int, float)):
                                self._prev_surplus[key] = float(last["surplus"])
        except (OSError, json.JSONDecodeError):
            pass

    def _record_surplus(self, target: CourseTarget, availability: AvailabilityResult) -> None:
        if availability.selected is None or availability.maximum is None:
            return
        surplus = max(0.0, availability.maximum - availability.selected)
        prev = self._prev_surplus.get(target.key)
        if prev is not None and surplus == prev:
            return
        if prev is not None:
            if prev == 0 and surplus > 0:
                self.logger.info("余量变化（OPENED）：%s %g → %g", target.class_name, prev, surplus)
            elif prev > 0 and surplus == 0:
                self.logger.info("余量变化（FILLED）：%s %g → %g", target.class_name, prev, surplus)
        self._prev_surplus[target.key] = surplus
        if self.stats_path is None:
            return
        entry = self._stats_history.setdefault(
            target.key, {"class_name": target.class_name, "history": []}
        )
        entry["class_name"] = target.class_name
        history = entry.setdefault("history", [])
        history.append(
            {
                "ts": datetime.now(timezone.utc).isoformat(),
                "xkrs": availability.selected,
                "xxrs": availability.maximum,
                "surplus": surplus,
            }
        )
        if len(history) > 240:
            entry["history"] = history[-240:]
        try:
            self.stats_path.parent.mkdir(parents=True, exist_ok=True)
            if self.stats_path == STATS_PATH:
                ensure_data_dirs()
            tmp = self.stats_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(self._stats_history, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self.stats_path)
        except OSError:
            pass

    def _write_status(self) -> None:
        if self.status_path is None:
            return
        qs = getattr(self.client, "query_session", None)
        rem = qs.token_remaining_seconds() if qs is not None else None
        payload: dict[str, Any] = {
            "pid": os.getpid(),
            "state": self._state,
            "started_at": self._started_at,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "active_targets": sorted(self._active_target_keys),
            "polls_total": self._polls_total,
            "submits_total": self._submits_total,
            "errors_total": self._errors_total,
            "token_remaining_seconds": round(rem, 1) if rem is not None else None,
            "schedule_mode": self.config.schedule_mode,
            "dry_run": self.config.dry_run,
        }
        try:
            self.status_path.parent.mkdir(parents=True, exist_ok=True)
            if self.status_path == STATUS_PATH:
                ensure_data_dirs()
            tmp = self.status_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.status_path)
        except OSError:
            pass

    async def _wait_or_stop(
        self, seconds: float, *, batch_stop: asyncio.Event | None = None
    ) -> None:
        if seconds <= 0:
            return
        if batch_stop is None:
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=seconds)
            except TimeoutError:
                return
            return
        if self.stop_event.is_set() or batch_stop.is_set():
            return
        wait_global = asyncio.create_task(self.stop_event.wait())
        wait_batch = asyncio.create_task(batch_stop.wait())
        try:
            _done, pending = await asyncio.wait(
                {wait_global, wait_batch},
                timeout=seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in pending:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        finally:
            for task in (wait_global, wait_batch):
                if not task.done():
                    task.cancel()


def _compute_backoff(failures: int, base_interval: float, max_backoff: float) -> float:
    return min(max_backoff, max(0.1, base_interval) * (2 ** min(failures, 6)))
