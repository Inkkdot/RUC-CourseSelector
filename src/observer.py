"""全量课程放号规律只读观测器（绝不调用 saveStuXkByRmdx / saveStuTxByRmdx）。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .capture import silent_reauth_from_profile
from .client import BrowserSessionCourseClient, CategorySnapshot, RequestLimiter, _number
from .models import Availability
from .notify import Notifier
from .paths import OBSERVER_STATUS_PATH, RELEASE_EVENTS_PATH, ensure_data_dirs
from .query_session import QuerySession, QuerySessionStore, QueryTemplate
from .schedule import SHANGHAI


@dataclass(frozen=True)
class ObserverConfig:
    interval_seconds: float = 3.0
    global_requests_per_second: float = 2.0
    max_backoff_seconds: float = 30.0
    rate_limit_backoff_seconds: float = 15.0
    discover_categories: bool = True
    category_filter: tuple[str, ...] = ()
    is_fresh: bool = False
    duration_seconds: float | None = None
    auto_renew_token: bool = True
    token_renew_margin_seconds: int = 1800
    profile_reauth: bool = False
    watch_session: bool = False
    proxy_url: str | None = None
    webhook_url: str | None = None


@dataclass(frozen=True)
class ObservedCategory:
    key: str
    kclb_code: str
    label: str
    template: QueryTemplate


def _clone_template(
    base: QueryTemplate,
    *,
    kclb_code: str,
    xxklbcode: str | None = None,
    is_fresh: bool = False,
) -> QueryTemplate:
    try:
        payload = json.loads(base.body or "{}")
    except json.JSONDecodeError:
        return base
    if not isinstance(payload, dict):
        return base
    payload["kclbCodeMapper"] = kclb_code
    if xxklbcode:
        payload["xxklbcode"] = xxklbcode
    else:
        payload.pop("xxklbcode", None)
    if is_fresh:
        payload["isFresh"] = "1"
    return QueryTemplate(
        url=base.url,
        body=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        headers=dict(base.headers),
    )


async def build_observed_categories(
    client: BrowserSessionCourseClient,
    query_session: QuerySession,
    config: ObserverConfig,
) -> list[ObservedCategory]:
    """构建待观测分类列表；优先复用已捕获模板并按需通过 findXsxkjdByOne 自动发现其余分类。"""
    categories: dict[str, ObservedCategory] = {}
    for code, template in query_session.templates.items():
        base_code, _, sub_part = code.partition(":")
        sub_code = sub_part or None
        if (
            config.category_filter
            and code not in config.category_filter
            and base_code not in config.category_filter
        ):
            continue
        tpl = (
            _clone_template(template, kclb_code=base_code, xxklbcode=sub_code, is_fresh=True)
            if config.is_fresh
            else template
        )
        categories[code] = ObservedCategory(
            key=code,
            kclb_code=base_code,
            label=f"分类{code}",
            template=tpl,
        )

    base_template = next(iter(query_session.templates.values()), None)
    if config.discover_categories and base_template is not None:
        discovered = await client.fetch_stage_categories(base_template)
        for item in discovered:
            code = str(item.get("kclbCodeMapper") or "").strip()
            if not code:
                continue
            sub_code = item.get("xxklbcode")
            key = f"{code}:{sub_code}" if sub_code else code
            if (
                config.category_filter
                and code not in config.category_filter
                and key not in config.category_filter
            ):
                continue
            label = str(item.get("label") or key)
            if key in categories:
                existing = categories[key]
                categories[key] = ObservedCategory(
                    key=existing.key,
                    kclb_code=existing.kclb_code,
                    label=label,
                    template=existing.template,
                )
                continue
            tpl = _clone_template(
                base_template,
                kclb_code=code,
                xxklbcode=sub_code,
                is_fresh=config.is_fresh,
            )
            categories[key] = ObservedCategory(
                key=key,
                kclb_code=code,
                label=label,
                template=tpl,
            )
    return list(categories.values())


def _classify_change(
    prev_xkrs: float,
    prev_xxrs: float,
    prev_xktgrs: float,
    xkrs: float,
    xxrs: float,
    xktgrs: float,
) -> str:
    delta_xkrs = xkrs - prev_xkrs
    delta_xxrs = xxrs - prev_xxrs
    delta_xktgrs = xktgrs - prev_xktgrs
    prev_surplus = max(0.0, prev_xxrs - prev_xkrs)
    surplus = max(0.0, xxrs - xkrs)

    if delta_xxrs > 0:
        return "capacity_up"
    if delta_xxrs < 0:
        return "capacity_down"
    if prev_surplus == 0 and surplus > 0 and delta_xkrs < 0:
        return "full_to_open"
    if prev_surplus > 0 and delta_xkrs < 0:
        return "open_drop"
    if prev_surplus > 0 and surplus == 0 and delta_xkrs > 0:
        return "open_to_full"
    if surplus > 0 and delta_xkrs > 0:
        return "open_fill"
    if delta_xkrs == 0 and delta_xxrs == 0 and delta_xktgrs != 0:
        return "xktgrs_only"
    return "mixed"


class CourseReleaseObserver:
    """只读轮询全量分类并把任意人数/容量变化以 JSONL 事件流落盘。"""

    def __init__(
        self,
        client: BrowserSessionCourseClient,
        categories: list[ObservedCategory],
        config: ObserverConfig = ObserverConfig(),
        logger: logging.Logger | None = None,
        *,
        session_store: QuerySessionStore | None = None,
        notifier: Notifier | None = None,
        extensions: Any | None = None,
        events_path: Path = RELEASE_EVENTS_PATH,
        status_path: Path | None = OBSERVER_STATUS_PATH,
    ) -> None:
        self.client = client
        self.categories = list(categories)
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        self.session_store = session_store
        self.notifier = notifier or Notifier(config.webhook_url, logger=self.logger)
        self.extensions = extensions
        self.events_path = events_path
        self.status_path = status_path
        self.stop_event = asyncio.Event()
        self.limiter = RequestLimiter(config.global_requests_per_second)
        self._renew_lock = asyncio.Lock()
        self._prev_state: dict[tuple[str, str], tuple[float, float, float]] = {}
        self._baseline_done: set[str] = set()
        self._started_at = datetime.now(timezone.utc).isoformat()
        self._started_monotonic = time.monotonic()
        self._polls_total = 0
        self._events_total = 0
        self._errors_total = 0
        self._state = "starting"
        self._last_session_mtime = session_store.mtime() if session_store else None
        self._session_expired_notified = False

    async def run(self, *, once: bool = False) -> None:
        if not self.categories:
            self.logger.warning("未找到任何可观测课程分类。")
            return
        self._state = "observing"
        self._write_status()

        renew_task: asyncio.Task[None] | None = None
        if self.config.auto_renew_token and not once:
            renew_task = asyncio.create_task(self._token_renew_loop())

        consecutive_errors = 0
        try:
            while not self.stop_event.is_set():
                if self.config.duration_seconds is not None:
                    if time.monotonic() - self._started_monotonic >= self.config.duration_seconds:
                        self.logger.info("已达到预设观测时长，自动结束。")
                        break

                cycle_start = time.monotonic()
                self._maybe_reload_session()
                saw_session_expired = False
                saw_rate_limited = False
                retry_after: float | None = None

                for cat in self.categories:
                    if self.stop_event.is_set():
                        break
                    await self.limiter.wait()
                    # 始终使用最新会话头（JWT 续期/热重载后自动生效）
                    active_tpl = self._active_template_for(cat)
                    snapshot = await self.client.fetch_category(active_tpl)
                    self._polls_total += 1

                    if snapshot.status is Availability.SESSION_EXPIRED:
                        saw_session_expired = True
                        break
                    if snapshot.status is Availability.RATE_LIMITED:
                        saw_rate_limited = True
                        retry_after = snapshot.retry_after_seconds
                        break
                    if snapshot.status is Availability.UNKNOWN:
                        self._errors_total += 1
                        consecutive_errors += 1
                        self.logger.warning("观测[%s] 异常：%s", cat.label, snapshot.message)
                        continue

                    consecutive_errors = 0
                    self._session_expired_notified = False
                    emitted = self._process_snapshot(cat, snapshot)
                    if self.extensions is not None and emitted:
                        for rec in emitted:
                            await self.extensions.emit("on_seat_change", rec)

                    if snapshot.rate_limit_remaining is not None and snapshot.rate_limit_remaining < 50:
                        saw_rate_limited = True
                        retry_after = snapshot.retry_after_seconds
                        break

                self._write_status()
                if once:
                    return
                if saw_session_expired:
                    recovered = await self._handle_session_expired()
                    if not recovered:
                        return
                    continue
                if saw_rate_limited:
                    self._errors_total += 1
                    pause = retry_after or self.config.rate_limit_backoff_seconds
                    self.logger.warning("观测触发限流，退避 %.1fs。", pause)
                    await self._wait_or_stop(pause)
                    continue
                if consecutive_errors > 0:
                    backoff = min(
                        self.config.max_backoff_seconds,
                        max(0.5, self.config.interval_seconds) * (2 ** min(consecutive_errors, 4)),
                    )
                    await self._wait_or_stop(backoff)
                    continue

                elapsed = time.monotonic() - cycle_start
                sleep_for = max(0.0, self.config.interval_seconds - elapsed)
                await self._wait_or_stop(sleep_for)
        finally:
            self.stop_event.set()
            if renew_task is not None:
                renew_task.cancel()
                try:
                    await renew_task
                except asyncio.CancelledError:
                    pass
            if self._state == "observing":
                self._state = "stopped"
            self._write_status()

    def _maybe_reload_session(self) -> None:
        """若外部进程（如 ruc-course-selector 续期或 sync_session）更新了会话文件，主动热重载。"""
        if not self.config.watch_session or self.session_store is None:
            return
        cur_mtime = self.session_store.mtime()
        if cur_mtime is None or cur_mtime == self._last_session_mtime:
            return
        try:
            new_qs = self.session_store.load()
        except (OSError, ValueError):
            return
        if new_qs is not None:
            self.client.update_session(new_qs)
            self._last_session_mtime = cur_mtime
            self.logger.info("检测到 query-session.json 已更新，观测器已主动热重载。")

    def _active_template_for(self, cat: ObservedCategory) -> QueryTemplate:
        tok = self.client.query_session.primary_token()
        if tok:
            return cat.template.with_token(tok)
        return cat.template

    def _process_snapshot(self, cat: ObservedCategory, snapshot: CategorySnapshot) -> list[dict[str, Any]]:
        now_local = datetime.now(SHANGHAI)
        ts_iso = now_local.isoformat()
        ts_epoch_ms = int(now_local.timestamp() * 1000)
        sec_in_hour = now_local.minute * 60 + now_local.second
        mod_300 = sec_in_hour % 300
        mod_600 = sec_in_hour % 600

        if cat.key not in self._baseline_done:
            full_count = 0
            open_count = 0
            for course in snapshot.courses:
                cid = str(course.get("id") or course.get("kkgl004id") or course.get("kth") or "")
                xkrs = _number(course.get("xkrs"))
                xxrs = _number(course.get("xxrs"))
                xktgrs = _number(course.get("xktgrs")) or 0.0
                if not cid or xkrs is None or xxrs is None:
                    continue
                self._prev_state[(cat.key, cid)] = (xkrs, xxrs, xktgrs)
                if xxrs > xkrs:
                    open_count += 1
                else:
                    full_count += 1
            self._baseline_done.add(cat.key)
            self._append_events(
                [
                    {
                        "event": "baseline_loaded",
                        "ts_local_iso": ts_iso,
                        "ts_epoch_ms": ts_epoch_ms,
                        "server_check_time": snapshot.server_check_time,
                        "http_date": snapshot.http_date,
                        "latency_ms": snapshot.latency_ms,
                        "category_key": cat.key,
                        "category_label": cat.label,
                        "course_count": full_count + open_count,
                        "full_count": full_count,
                        "open_count": open_count,
                    }
                ]
            )
            return []

        changed_records: list[dict[str, Any]] = []
        for course in snapshot.courses:
            cid = str(course.get("id") or course.get("kkgl004id") or course.get("kth") or "")
            xkrs = _number(course.get("xkrs"))
            xxrs = _number(course.get("xxrs"))
            xktgrs = _number(course.get("xktgrs")) or 0.0
            if not cid or xkrs is None or xxrs is None:
                continue
            state_key = (cat.key, cid)
            prev = self._prev_state.get(state_key)
            self._prev_state[state_key] = (xkrs, xxrs, xktgrs)
            if prev is None:
                continue
            prev_xkrs, prev_xxrs, prev_xktgrs = prev
            if (xkrs, xxrs, xktgrs) == prev:
                continue
            kind = _classify_change(prev_xkrs, prev_xxrs, prev_xktgrs, xkrs, xxrs, xktgrs)
            changed_records.append(
                {
                    "event": "seat_change",
                    "kind": kind,
                    "ts_local_iso": ts_iso,
                    "ts_epoch_ms": ts_epoch_ms,
                    "hour": now_local.hour,
                    "minute": now_local.minute,
                    "second": now_local.second,
                    "mod_300_sec": mod_300,
                    "mod_600_sec": mod_600,
                    "server_check_time": snapshot.server_check_time,
                    "http_date": snapshot.http_date,
                    "latency_ms": snapshot.latency_ms,
                    "category_key": cat.key,
                    "category_code": cat.kclb_code,
                    "category_label": cat.label,
                    "course_id": cid,
                    "kth": str(course.get("kth") or ""),
                    "kcbh": str(course.get("kcbh") or ""),
                    "kcmc_name": str(course.get("kcmc_name") or ""),
                    "ktmc_name": str(course.get("ktmc_name") or ""),
                    "prev_xkrs": prev_xkrs,
                    "xkrs": xkrs,
                    "delta_xkrs": xkrs - prev_xkrs,
                    "prev_xxrs": prev_xxrs,
                    "xxrs": xxrs,
                    "delta_xxrs": xxrs - prev_xxrs,
                    "prev_xktgrs": prev_xktgrs,
                    "xktgrs": xktgrs,
                    "delta_xktgrs": xktgrs - prev_xktgrs,
                    "prev_surplus": max(0.0, prev_xxrs - prev_xkrs),
                    "surplus": max(0.0, xxrs - xkrs),
                }
            )

        if not changed_records:
            return []
        batch_size = len(changed_records)
        for rec in changed_records:
            rec["batch_size_in_poll"] = batch_size
            if rec["kind"] in ("full_to_open", "capacity_up"):
                self.logger.info(
                    "放号[%s] %s (%s) xkrs %g->%g xxrs %g->%g batch=%d checkTime=%s",
                    rec["kind"],
                    rec["ktmc_name"] or rec["kcmc_name"],
                    rec["category_label"],
                    rec["prev_xkrs"],
                    rec["xkrs"],
                    rec["prev_xxrs"],
                    rec["xxrs"],
                    batch_size,
                    rec["server_check_time"],
                )
        self._events_total += batch_size
        self._append_events(changed_records)
        return changed_records

    def _append_events(self, records: list[dict[str, Any]]) -> None:
        try:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            if self.events_path == RELEASE_EVENTS_PATH:
                ensure_data_dirs()
            with self.events_path.open("a", encoding="utf-8") as fh:
                for rec in records:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError as error:
            self.logger.warning("写入观测事件流失败：%s", error)

    async def _handle_session_expired(self) -> bool:
        async with self._renew_lock:
            if await self._try_renew_token():
                return True
            if self.config.profile_reauth:
                new_token, new_cookie = await asyncio.to_thread(silent_reauth_from_profile)
                if new_token:
                    updated = self.client.query_session.with_updated_auth(
                        token=new_token, cookie=new_cookie
                    )
                    self.client.update_session(updated)
                    if self.session_store is not None:
                        self.session_store.save(updated)
                        self._last_session_mtime = self.session_store.mtime()
                    self._session_expired_notified = False
                    self.logger.info("观测器 Tier 2 静默 OAuth2 重进成功。")
                    return True
            if not self._session_expired_notified:
                self._session_expired_notified = True
                self.logger.error("观测器会话失效且续期失败。")
                await self.notifier.notify(
                    "observer_session_expired",
                    "观测器会话已失效",
                    "请重新执行 choose --observe-only 并同步 query-session.json。",
                )
            if not self.config.watch_session or self.session_store is None:
                self._state = "session_expired"
                self._write_status()
                return False
            self._state = "waiting_session"
            self._write_status()
            while not self.stop_event.is_set():
                await self._wait_or_stop(5.0)
                cur_mtime = self.session_store.mtime()
                if cur_mtime is not None and cur_mtime != self._last_session_mtime:
                    try:
                        new_qs = self.session_store.load()
                    except (OSError, ValueError):
                        continue
                    if new_qs is not None:
                        self.client.update_session(new_qs)
                        self._last_session_mtime = cur_mtime
                        self._session_expired_notified = False
                        self._state = "observing"
                        self._write_status()
                        self.logger.info("观测器已热重载会话文件，恢复观测。")
                        return True
            return False

    async def _try_renew_token(self) -> bool:
        if not self.config.auto_renew_token:
            return False
        new_token = await self.client.renew_token()
        if not new_token:
            return False
        if self.session_store is not None:
            self.session_store.save(self.client.query_session)
            self._last_session_mtime = self.session_store.mtime()
        return True

    async def _token_renew_loop(self) -> None:
        while not self.stop_event.is_set():
            await self._wait_or_stop(60.0)
            if self.stop_event.is_set():
                return
            rem = self.client.query_session.token_remaining_seconds()
            if rem is not None and rem <= self.config.token_renew_margin_seconds:
                async with self._renew_lock:
                    rem2 = self.client.query_session.token_remaining_seconds()
                    if rem2 is not None and rem2 <= self.config.token_renew_margin_seconds:
                        await self._try_renew_token()

    def _write_status(self) -> None:
        if self.status_path is None:
            return
        rem = self.client.query_session.token_remaining_seconds()
        payload = {
            "pid": os.getpid(),
            "state": self._state,
            "started_at": self._started_at,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "categories_count": len(self.categories),
            "tracked_courses": len(self._prev_state),
            "polls_total": self._polls_total,
            "events_total": self._events_total,
            "errors_total": self._errors_total,
            "token_remaining_seconds": round(rem, 1) if rem is not None else None,
        }
        try:
            self.status_path.parent.mkdir(parents=True, exist_ok=True)
            if self.status_path == OBSERVER_STATUS_PATH:
                ensure_data_dirs()
            tmp = self.status_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.status_path)
        except OSError:
            pass

    async def _wait_or_stop(self, seconds: float) -> None:
        if seconds <= 0:
            return
        try:
            await asyncio.wait_for(self.stop_event.wait(), timeout=seconds)
        except TimeoutError:
            return
