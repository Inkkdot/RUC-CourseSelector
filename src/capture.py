"""通过用户手动操作或已有 DevTools 端口采集目标课程提交体。"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .browser import SITE_URL, NetworkMonitor, attach_browser, launch_browser
from .models import CourseTarget
from .query_session import QuerySession, QueryTemplate


SAVE_ENDPOINT = "/stuCourseCenterController/saveStuXkByRmdx"
LIST_ENDPOINT = "/stuCourseCenterController/findKcInfoByflByRmdx"


@dataclass(frozen=True)
class CaptureResult:
    targets: list[CourseTarget]
    query_session: QuerySession


def collect_targets(
    prompt: Callable[[str], str] = input,
    *,
    cdp_port: int | None = None,
    headless: bool = False,
    proxy_server: str | None = None,
) -> CaptureResult:
    """采集目标课程、课程列表请求模板和当前浏览器会话头。"""
    resolved_port = cdp_port
    if resolved_port is None:
        env_port = os.environ.get("RUC_CDP_PORT", "").strip()
        if env_port.isdigit():
            resolved_port = int(env_port)

    if resolved_port is not None:
        session = attach_browser(resolved_port)
    else:
        session = launch_browser(SITE_URL, headless=headless, proxy_server=proxy_server)

    monitor = NetworkMonitor(session.debugger_port, capture_headers=True)
    monitor.start()
    if session.attached:
        print(f"已连接已有 DevTools 端口 {session.debugger_port}，请在浏览器中进入选课页面并对目标课程点击一次选课。")
    else:
        print("请在浏览器中登录（若需要）并进入选课页面，对目标课程点击一次选课。")
    print("完成后回到此处按 Enter。")
    try:
        prompt("")
        # 让最后一次点击触发的请求和附加认证头到达 DevTools 监听器。
        time.sleep(1)
    finally:
        monitor.stop()
        session.close()

    targets: list[CourseTarget] = []
    seen: set[str] = set()
    for request in monitor.requests:
        if request["method"] != "POST" or SAVE_ENDPOINT not in request["url"]:
            continue
        try:
            payload = json.loads(request["body"] or "")
            target = CourseTarget.from_payload(payload)
        except (json.JSONDecodeError, ValueError):
            continue
        if target.key not in seen:
            targets.append(target)
            seen.add(target.key)
    return CaptureResult(
        targets,
        QuerySession(_query_templates(monitor.requests), _submit_template(monitor.requests)),
    )


_LOGIN_WALL_MARKERS = (
    "my.ruc.edu.cn/commoncallback",
    "/auth/login",
    "/account/login",
    "captcha",
)
_CAS_LOGIN_MARKER = "/cas/login"
_SSO_PROGRESS_MARKERS = (
    "/cas/oauth2.0/callbackauthorize",
    "/njw2017/",
)
_AUTH_API_MARKERS = (
    "/secService/assert.json",
    "/sys/v1/sys/user/role/list",
    "/sys/v1/sys/user/menu/ALL",
    "/stuCourseCenterController/",
)


def silent_reauth_from_profile(
    site_url: str = SITE_URL,
    *,
    timeout: float = 12.0,
    profile_dir_override: Path | None = None,
    proxy_server: str | None = None,
    cas_login_grace_seconds: float = 2.5,
) -> tuple[str | None, str | None]:
    """复用已有浏览器配置中的 7 天 rememberMe 会话静默完成 OAuth2 续登（严禁绕过登录墙/验证码）。

    CAS 在已登录状态下会 302 经过 /cas/login 跳回 /callbackAuthorize；
    仅当停留在 /cas/login 超过宽限时间，或出现验证码/登录表单页时才视为登录墙并立即中止。
    """
    session = launch_browser(
        site_url,
        headless=True,
        profile_dir_override=profile_dir_override,
        proxy_server=proxy_server,
    )
    monitor = NetworkMonitor(session.debugger_port, capture_headers=True)
    monitor.start()
    try:
        deadline = time.monotonic() + max(1.0, timeout)
        seen_index = 0
        cas_login_at: float | None = None
        while time.monotonic() < deadline:
            snapshot = monitor.requests[seen_index:]
            seen_index += len(snapshot)
            for request in snapshot:
                url_str = str(request.get("url") or "")
                url_lower = url_str.lower()
                if any(marker in url_lower for marker in _LOGIN_WALL_MARKERS):
                    return None, None
                if _CAS_LOGIN_MARKER in url_lower:
                    if cas_login_at is None:
                        cas_login_at = time.monotonic()
                elif any(marker in url_lower for marker in _SSO_PROGRESS_MARKERS):
                    cas_login_at = None
                if any(marker in url_str for marker in _AUTH_API_MARKERS):
                    headers = request.get("headers")
                    if not isinstance(headers, dict):
                        continue
                    token_val = ""
                    cookie_val = ""
                    for name, value in headers.items():
                        lower = name.lower()
                        if lower == "token" and value:
                            token_val = str(value).strip()
                        elif lower == "cookie" and value:
                            cookie_val = str(value).strip()
                    if token_val:
                        return token_val, (cookie_val or None)
            if cas_login_at is not None and (time.monotonic() - cas_login_at) >= cas_login_grace_seconds:
                return None, None
            time.sleep(0.2)
        return None, None
    finally:
        monitor.stop()
        session.close()


def _query_templates(requests: list[dict[str, object]]) -> dict[str, QueryTemplate]:
    """保留各课程分类最近一次真实列表查询；请求头包含当前会话凭据。"""
    templates: dict[str, QueryTemplate] = {}
    for request in requests:
        if request.get("method") != "POST" or LIST_ENDPOINT not in str(request.get("url")):
            continue
        try:
            payload = json.loads(str(request.get("body") or ""))
        except json.JSONDecodeError:
            continue
        category = payload.get("kclbCodeMapper") if isinstance(payload, dict) else None
        headers = request.get("headers")
        if category is None or not isinstance(headers, dict):
            continue
        templates[str(category)] = QueryTemplate(
            url=str(request["url"]),
            body=str(request["body"]),
            headers={str(name): str(value) for name, value in headers.items()},
        )
    return templates


def _submit_template(requests: list[dict[str, object]]) -> QueryTemplate | None:
    """返回最后一次真实选课提交的 URL 与会话头；课程提交体另存于目标课程。"""
    for request in reversed(requests):
        if request.get("method") != "POST" or SAVE_ENDPOINT not in str(request.get("url")):
            continue
        headers = request.get("headers")
        if not isinstance(headers, dict):
            continue
        return QueryTemplate(
            url=str(request["url"]),
            body="",
            headers={str(name): str(value) for name, value in headers.items()},
        )
    return None
