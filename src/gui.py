"""零依赖本地 Web 图形化管理服务（绑定 127.0.0.1 + X-GUI-Token CSRF 防护）。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .analyzer import analyze_events
from .bootstrap import bootstrap_session_and_search, make_seed_session, parse_codes
from .capture import collect_targets, silent_reauth_from_profile
from .client import BrowserSessionCourseClient
from .config import ConfigStore
from .extensions import ExtensionManager
from .gui_ui import render_dashboard_html
from .models import CourseTarget
from .observer import CourseReleaseObserver, build_observed_categories
from .paths import OBSERVER_STATUS_PATH, RELEASE_EVENTS_PATH, RUN_LOG_PATH, STATUS_PATH
from .power import KeepAwake
from .query_session import QuerySessionStore
from .runner import CourseRunner
from .targets import TargetStore

_SENSITIVE_LINE_RE = re.compile(r"(cookie|token|authorization|password|eyJ[A-Za-z0-9_-]{10,})", re.I)


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _safe_tail_lines(path: Path, limit: int = 80) -> list[str]:
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    sanitized: list[str] = []
    for line in lines[-max(1, min(limit, 500)):]:
        if _SENSITIVE_LINE_RE.search(line):
            sanitized.append("[redacted potential sensitive log line]")
        else:
            sanitized.append(line)
    return sanitized


class GuiController:
    """管理本地 GUI 的配置、目标、会话操作及后台抢课/观测线程。"""

    def __init__(
        self,
        *,
        target_store: TargetStore | None = None,
        session_store: QuerySessionStore | None = None,
        config_store: ConfigStore | None = None,
        status_path: Path = STATUS_PATH,
        observer_status_path: Path = OBSERVER_STATUS_PATH,
        events_path: Path = RELEASE_EVENTS_PATH,
        log_path: Path = RUN_LOG_PATH,
        logger: logging.Logger | None = None,
    ) -> None:
        self.target_store = target_store or TargetStore()
        self.session_store = session_store or QuerySessionStore()
        self.config_store = config_store or ConfigStore()
        self.status_path = status_path
        self.observer_status_path = observer_status_path
        self.events_path = events_path
        self.log_path = log_path
        self.logger = logger or logging.getLogger("ruccourse")
        self._lock = threading.Lock()
        self._cached_targets: dict[str, CourseTarget] = {}
        self._keep_awake = KeepAwake(enabled=True, logger=self.logger)

        self._sel_thread: threading.Thread | None = None
        self._sel_loop: asyncio.AbstractEventLoop | None = None
        self._sel_runner: CourseRunner | None = None

        self._obs_thread: threading.Thread | None = None
        self._obs_loop: asyncio.AbstractEventLoop | None = None
        self._obs_runner: CourseReleaseObserver | None = None

    def _sync_keep_awake(self) -> None:
        cfg = self.config_store.load()
        sel_running = self._sel_thread is not None and self._sel_thread.is_alive()
        obs_running = self._obs_thread is not None and self._obs_thread.is_alive()
        if cfg.features.enable_keep_awake and (sel_running or obs_running):
            self._keep_awake.acquire()
        else:
            self._keep_awake.release()

    def _teacher_names(self, payload: dict[str, Any]) -> str:
        teachers = payload.get("skls_name", {})
        if isinstance(teachers, dict):
            names = teachers.get("name", [])
            if isinstance(names, list):
                return "、".join(map(str, names)) or "未知教师"
        if isinstance(teachers, str):
            return teachers or "未知教师"
        return "未知教师"

    def overview(self) -> dict[str, Any]:
        cfg = self.config_store.load()
        ext_mgr = ExtensionManager(
            cfg.enabled_extensions, enabled=cfg.features.enable_plugins, logger=self.logger
        )
        qs_info: dict[str, Any] = {
            "present": False,
            "templates_count": 0,
            "has_submit_template": False,
            "token_remaining_seconds": None,
        }
        try:
            qs = self.session_store.load()
        except ValueError:
            qs = None
        if qs is not None:
            rem = qs.token_remaining_seconds()
            qs_info = {
                "present": True,
                "templates_count": len(qs.templates),
                "has_submit_template": qs.submit_template is not None,
                "token_remaining_seconds": round(rem, 1) if rem is not None else None,
            }

        targets = [
            {
                "key": t.key,
                "teaching_class_id": t.teaching_class_id,
                "semester_id": t.semester_id,
                "course_name": t.course_name,
                "class_name": t.class_name,
                "kcbh": str(t.payload.get("kcbh") or ""),
                "teachers": self._teacher_names(t.payload),
            }
            for t in self.target_store.list()
        ]

        sel_status = _read_json_file(self.status_path)
        obs_status = _read_json_file(self.observer_status_path)
        sel_alive = self._sel_thread is not None and self._sel_thread.is_alive()
        obs_alive = self._obs_thread is not None and self._obs_thread.is_alive()
        if not sel_alive and sel_status.get("state") in ("running", "starting", "waiting_session"):
            sel_status["state"] = "idle"
        if not obs_alive and obs_status.get("state") in ("observing", "starting", "waiting_session"):
            obs_status["state"] = "idle"

        return {
            "session": qs_info,
            "targets": targets,
            "config": cfg.to_dict(),
            "extensions": ext_mgr.list_available(),
            "selector": sel_status,
            "observer": obs_status,
            "selector_running": sel_alive,
            "observer_running": obs_alive,
            "keep_awake_supported": KeepAwake.is_supported(),
            "keep_awake_active": self._keep_awake.active,
        }

    def check_session(self) -> dict[str, Any]:
        qs = self.session_store.load()
        if qs is None:
            raise RuntimeError("未找到本地会话文件，请先点击「浏览器登录采集」。")
        cfg = self.config_store.load()
        client = BrowserSessionCourseClient(qs, proxy_url=cfg.proxy_url)
        try:
            ok, msg = asyncio.run(client.check_session())
        finally:
            client.close()
        return {"ok": ok, "message": f"会话校验：{'OK' if ok else 'FAILED'}（{msg}）"}

    def reauth_session(self) -> dict[str, Any]:
        cfg = self.config_store.load()
        token, cookie = silent_reauth_from_profile(timeout=60.0)
        if not token:
            raise RuntimeError("未能静默续登（可能 rememberMe 已过期或出现登录墙）。")
        qs = self.session_store.load()
        updated = qs.with_updated_auth(token=token, cookie=cookie) if qs else make_seed_session(token, cookie)
        self.session_store.save(updated)
        return {"ok": True, "message": "Tier 2 静默续登成功，已刷新本地会话。", "proxy": bool(cfg.proxy_url)}

    def launch_choose(self, *, observe_only: bool = False) -> dict[str, Any]:
        def _worker() -> None:
            try:
                res = collect_targets()
                if res.query_session.templates:
                    prev = self.session_store.load()
                    merged = prev.merged_with(res.query_session) if prev else res.query_session
                    self.session_store.save(merged)
                if not observe_only:
                    for t in res.targets:
                        self.target_store.add(t)
            except Exception as error:
                self.logger.warning("GUI 拉起浏览器采集异常：%s", error)

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "message": "已启动专用浏览器，请在浏览器中完成登录并点击目标课程。"}

    def search_courses(
        self, *, codes: str = "", keyword: str = "", category: str = ""
    ) -> dict[str, Any]:
        qs = self.session_store.load()
        if qs is None:
            raise RuntimeError("未找到本地会话文件，请先登录并采集会话。")
        cfg = self.config_store.load()
        code_tuple = parse_codes([codes]) if codes else ()
        if not code_tuple and not keyword.strip() and not category.strip():
            raise ValueError("请至少输入课程编号、教学班号、ID、关键词或分类名。")
        client = BrowserSessionCourseClient(qs, proxy_url=cfg.proxy_url)
        try:
            res = asyncio.run(
                bootstrap_session_and_search(
                    client,
                    jczy013id=cfg.semester,
                    xkgl017id=cfg.entry,
                    xkgl019id=cfg.stage,
                    category_keyword=category.strip() or None,
                    course_keyword=keyword.strip() or None,
                    course_codes=code_tuple,
                )
            )
        finally:
            client.close()
        merged = qs.merged_with(res["query_session"])
        self.session_store.save(merged)
        with self._lock:
            matches_out: list[dict[str, Any]] = []
            for target, info in res["matches"]:
                self._cached_targets[target.teaching_class_id] = target
                matches_out.append(info)
        return {
            "matches": matches_out,
            "unmatched_codes": res.get("unmatched_codes", []),
            "templates_count": len(merged.templates),
        }

    def add_cached_target(self, teaching_class_id: str) -> dict[str, Any]:
        tid = str(teaching_class_id or "").strip()
        with self._lock:
            target = self._cached_targets.get(tid)
        if target is None:
            raise RuntimeError("未在搜索缓存中找到该教学班，请重新查询。")
        added = self.target_store.add(target)
        return {
            "ok": True,
            "added": added,
            "message": f"{'已加入' if added else '已在'}目标列表：{target.class_name}",
        }

    def delete_target(self, index_1based: int) -> dict[str, Any]:
        removed = self.target_store.delete(index_1based - 1)
        return {"ok": True, "message": f"已删除：{removed.class_name}"}

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = self.config_store.load().merge_patch(patch)
        self.config_store.save(cfg)
        self._sync_keep_awake()
        return {"ok": True, "message": "配置已保存至 .data/config.json。", "config": cfg.to_dict()}

    def start_selector(self) -> dict[str, Any]:
        with self._lock:
            if self._sel_thread is not None and self._sel_thread.is_alive():
                return {"ok": True, "message": "抢课引擎已在运行中。"}
            qs = self.session_store.load()
            if qs is None or qs.submit_template is None:
                raise RuntimeError("缺少有效会话或提交模板，请先登录并查课/采集。")
            cfg = self.config_store.load()
            run_cfg = cfg.to_run_config()
            targets = self.target_store.list()
            if not targets and not run_cfg.watch_targets:
                raise RuntimeError("目标列表为空，请先添加课程或开启 watch_targets。")
            ext_mgr = ExtensionManager(
                cfg.enabled_extensions, enabled=cfg.features.enable_plugins, logger=self.logger
            )

            def _worker() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                client = BrowserSessionCourseClient(qs, proxy_url=run_cfg.proxy_url)
                runner = CourseRunner(
                    client,
                    self.target_store,
                    run_cfg,
                    logger=self.logger,
                    session_store=self.session_store,
                    extensions=ext_mgr,
                    status_path=self.status_path,
                )
                with self._lock:
                    self._sel_loop = loop
                    self._sel_runner = runner
                try:
                    loop.run_until_complete(runner.run(targets))
                finally:
                    client.close()
                    loop.close()
                    with self._lock:
                        self._sel_loop = None
                        self._sel_runner = None
                    self._sync_keep_awake()

            self._sel_thread = threading.Thread(target=_worker, daemon=True)
            self._sel_thread.start()
        self._sync_keep_awake()
        return {"ok": True, "message": "已启动抢课引擎。"}

    def stop_selector(self) -> dict[str, Any]:
        with self._lock:
            loop = self._sel_loop
            runner = self._sel_runner
            thread = self._sel_thread
        if runner is not None and loop is not None:
            loop.call_soon_threadsafe(runner.stop_event.set)
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        self._sync_keep_awake()
        return {"ok": True, "message": "已发送停止信号至抢课引擎。"}

    def start_observer(self) -> dict[str, Any]:
        with self._lock:
            if self._obs_thread is not None and self._obs_thread.is_alive():
                return {"ok": True, "message": "放课观测器已在运行中。"}
            qs = self.session_store.load()
            if qs is None or not qs.templates:
                raise RuntimeError("缺少查询模板，请先登录并采集至少一个分类。")
            cfg = self.config_store.load()
            obs_cfg = cfg.to_observer_config()
            ext_mgr = ExtensionManager(
                cfg.enabled_extensions, enabled=cfg.features.enable_plugins, logger=self.logger
            )

            def _worker() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                client = BrowserSessionCourseClient(qs, proxy_url=obs_cfg.proxy_url)
                try:
                    cats = loop.run_until_complete(build_observed_categories(client, qs, obs_cfg))
                    if not cats:
                        self.logger.warning("GUI 启动观测器失败：未发现任何可观测分类。")
                        return
                    obs = CourseReleaseObserver(
                        client,
                        cats,
                        obs_cfg,
                        logger=self.logger,
                        session_store=self.session_store,
                        extensions=ext_mgr,
                        events_path=self.events_path,
                        status_path=self.observer_status_path,
                    )
                    with self._lock:
                        self._obs_loop = loop
                        self._obs_runner = obs
                    loop.run_until_complete(obs.run())
                finally:
                    client.close()
                    loop.close()
                    with self._lock:
                        self._obs_loop = None
                        self._obs_runner = None
                    self._sync_keep_awake()

            self._obs_thread = threading.Thread(target=_worker, daemon=True)
            self._obs_thread.start()
        self._sync_keep_awake()
        return {"ok": True, "message": "已启动全量只读放课观测器。"}

    def stop_observer(self) -> dict[str, Any]:
        with self._lock:
            loop = self._obs_loop
            obs = self._obs_runner
            thread = self._obs_thread
        if obs is not None and loop is not None:
            loop.call_soon_threadsafe(obs.stop_event.set)
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        self._sync_keep_awake()
        return {"ok": True, "message": "已发送停止信号至观测器。"}

    def shutdown(self) -> None:
        self.stop_selector()
        self.stop_observer()
        self._keep_awake.release()


def create_gui_server(
    host: str = "127.0.0.1",
    port: int = 18080,
    controller: GuiController | None = None,
) -> tuple[ThreadingHTTPServer, GuiController, str]:
    ctrl = controller or GuiController()
    csrf_token = secrets.token_hex(24)
    html_bytes = render_dashboard_html(csrf_token).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_body_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 256 * 1024))
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}

        def _require_csrf(self) -> bool:
            provided = self.headers.get("X-GUI-Token", "")
            if not provided or not secrets.compare_digest(provided, csrf_token):
                self._send_json(403, {"error": "无效或缺失 X-GUI-Token CSRF 令牌。"})
                return False
            return True

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            if parsed.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.end_headers()
                self.wfile.write(html_bytes)
                return
            if parsed.path == "/api/overview":
                self._send_json(200, ctrl.overview())
                return
            if parsed.path == "/api/analyze":
                self._send_json(200, analyze_events(ctrl.events_path))
                return
            if parsed.path == "/api/logs":
                qs = parse_qs(parsed.query)
                try:
                    limit = int((qs.get("lines") or ["80"])[0])
                except ValueError:
                    limit = 80
                self._send_json(200, {"lines": _safe_tail_lines(ctrl.log_path, limit)})
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self._require_csrf():
                return
            parsed = urlsplit(self.path)
            try:
                body = self._read_body_json()
                if parsed.path == "/api/session/check":
                    self._send_json(200, ctrl.check_session())
                elif parsed.path == "/api/session/reauth":
                    self._send_json(200, ctrl.reauth_session())
                elif parsed.path == "/api/session/choose":
                    self._send_json(200, ctrl.launch_choose(observe_only=bool(body.get("observe_only"))))
                elif parsed.path == "/api/courses/search":
                    self._send_json(
                        200,
                        ctrl.search_courses(
                            codes=str(body.get("codes") or ""),
                            keyword=str(body.get("keyword") or ""),
                            category=str(body.get("category") or ""),
                        ),
                    )
                elif parsed.path == "/api/targets/add":
                    self._send_json(200, ctrl.add_cached_target(str(body.get("teaching_class_id") or "")))
                elif parsed.path == "/api/config":
                    self._send_json(200, ctrl.update_config(body))
                elif parsed.path == "/api/selector/start":
                    self._send_json(200, ctrl.start_selector())
                elif parsed.path == "/api/selector/stop":
                    self._send_json(200, ctrl.stop_selector())
                elif parsed.path == "/api/observer/start":
                    self._send_json(200, ctrl.start_observer())
                elif parsed.path == "/api/observer/stop":
                    self._send_json(200, ctrl.stop_observer())
                else:
                    self._send_json(404, {"error": "Not found"})
            except Exception as error:
                self._send_json(400, {"error": str(error)})

        def do_DELETE(self) -> None:
            if not self._require_csrf():
                return
            parsed = urlsplit(self.path)
            m = re.fullmatch(r"/api/targets/(\d+)", parsed.path)
            if not m:
                self._send_json(404, {"error": "Not found"})
                return
            try:
                self._send_json(200, ctrl.delete_target(int(m.group(1))))
            except Exception as error:
                self._send_json(400, {"error": str(error)})

    server = ThreadingHTTPServer((host, port), Handler)
    return server, ctrl, csrf_token


def serve_gui(host: str = "127.0.0.1", port: int = 18080, *, open_browser: bool = False) -> int:
    server, ctrl, _token = create_gui_server(host=host, port=port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    print(f"RUC Course Selector 本地 Web 控制台已启动：{url}")
    print("提示：仅绑定本机回环地址，按 Ctrl+C 停止服务。")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭本地 Web 控制台与后台任务……")
    finally:
        ctrl.shutdown()
        server.shutdown()
        server.server_close()
    return 0
