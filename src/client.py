"""选课协议适配接口、Keep-Alive 连接池、令牌续期与请求频率控制。"""

from __future__ import annotations

import asyncio
import gzip
import http.client
import json
import os
import ssl
import threading
import time
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit

from .models import Availability, CourseTarget, SubmitResult
from .query_session import QuerySession, QueryTemplate


@dataclass(frozen=True)
class AvailabilityResult:
    status: Availability
    message: str = ""
    rate_limit_remaining: int | None = None
    retry_after_seconds: float | None = None
    selected: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class CategorySnapshot:
    status: Availability
    message: str = ""
    courses: list[dict[str, object]] = field(default_factory=list)
    rate_limit_remaining: int | None = None
    retry_after_seconds: float | None = None
    raw_response: dict[str, object] | None = None
    server_check_time: str | None = None
    http_date: str | None = None
    latency_ms: int | None = None


@dataclass(frozen=True)
class SubmissionResult:
    status: SubmitResult
    message: str = ""
    rate_limit_remaining: int | None = None
    retry_after_seconds: float | None = None


class CourseClient(Protocol):
    async def availability(self, target: CourseTarget) -> AvailabilityResult: ...

    async def submit(self, target: CourseTarget) -> SubmissionResult: ...


class RequestLimiter:
    """全局最小请求间隔；所有课程任务共享同一个实例。"""

    def __init__(self, requests_per_second: float) -> None:
        rate = max(0.1, float(requests_per_second))
        self._interval = 1.0 / rate
        self._next_allowed = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next_allowed - now)
            self._next_allowed = max(now, self._next_allowed) + self._interval
        if delay:
            await asyncio.sleep(delay)


class _KeepAliveTransport:
    """线程安全的 stdlib HTTP/HTTPS Keep-Alive 连接池，支持代理与断线重连。"""

    _RETRYABLE_ERRORS = (
        http.client.RemoteDisconnected,
        http.client.BadStatusLine,
        ConnectionResetError,
        BrokenPipeError,
    )

    def __init__(self, *, proxy_url: str | None = None, timeout: float = 15.0) -> None:
        self.timeout = timeout
        self.proxy_url = (
            proxy_url
            or os.environ.get("HTTPS_PROXY")
            or os.environ.get("https_proxy")
            or os.environ.get("HTTP_PROXY")
            or os.environ.get("http_proxy")
            or None
        )
        self._ssl_context = ssl.create_default_context()
        self._local = threading.local()
        self._all_lock = threading.Lock()
        self._all_conns: list[http.client.HTTPConnection] = []

    def _pool(self) -> dict[tuple[str, str, int], http.client.HTTPConnection]:
        pool = getattr(self._local, "conns", None)
        if pool is None:
            pool = {}
            self._local.conns = pool
        return pool

    def _create_connection(
        self, scheme: str, host: str, port: int
    ) -> http.client.HTTPConnection:
        proxy = urlsplit(self.proxy_url) if self.proxy_url else None
        if proxy and proxy.hostname and not _is_loopback(host):
            proxy_port = proxy.port or (443 if proxy.scheme == "https" else 80)
            if scheme == "https":
                conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                    proxy.hostname,
                    proxy_port,
                    timeout=self.timeout,
                    context=self._ssl_context,
                )
                conn.set_tunnel(host, port)
            else:
                conn = http.client.HTTPConnection(
                    proxy.hostname, proxy_port, timeout=self.timeout
                )
                conn.set_tunnel(host, port)
        elif scheme == "https":
            conn = http.client.HTTPSConnection(
                host, port, timeout=self.timeout, context=self._ssl_context
            )
        else:
            conn = http.client.HTTPConnection(host, port, timeout=self.timeout)
        with self._all_lock:
            self._all_conns.append(conn)
        return conn

    def _discard(self, key: tuple[str, str, int]) -> None:
        conn = self._pool().pop(key, None)
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
            with self._all_lock:
                if conn in self._all_conns:
                    self._all_conns.remove(conn)

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None = None,
    ) -> tuple[int, dict[str, str], str]:
        parsed = urlsplit(url)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"不支持的请求地址：{url}")
        host = parsed.hostname
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        key = (scheme, host, port)

        last_error: Exception | None = None
        for attempt in range(2):
            pool = self._pool()
            conn = pool.get(key)
            if conn is None:
                conn = self._create_connection(scheme, host, port)
                pool[key] = conn
            try:
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                raw = response.read()
                resp_headers = {
                    name.lower(): value for name, value in response.getheaders()
                }
                if resp_headers.get("content-encoding", "").lower() == "gzip" and raw:
                    raw = gzip.decompress(raw)
                if resp_headers.get("connection", "").lower() == "close":
                    self._discard(key)
                return response.status, resp_headers, raw.decode("utf-8", errors="replace")
            except self._RETRYABLE_ERRORS as error:
                self._discard(key)
                last_error = error
                if attempt == 0:
                    continue
                raise RuntimeError(f"无法连接教务系统：{error}") from error
            except (OSError, http.client.HTTPException, ssl.SSLError) as error:
                self._discard(key)
                raise RuntimeError(f"无法连接教务系统：{error}") from error
        raise RuntimeError(f"无法连接教务系统：{last_error}")

    def close(self) -> None:
        with self._all_lock:
            conns = list(self._all_conns)
            self._all_conns.clear()
        for conn in conns:
            try:
                conn.close()
            except OSError:
                pass
        self._pool().clear()


def _is_loopback(host: str) -> bool:
    return host.lower() in ("127.0.0.1", "localhost", "::1")


class BrowserSessionCourseClient:
    """使用捕获的浏览器会话读取实时余量、提交选课并自动续期 JWT。"""

    _MANAGED_HEADERS = {"accept-encoding", "connection", "content-length", "host"}

    def __init__(
        self,
        query_session: QuerySession,
        *,
        proxy_url: str | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.query_session = query_session
        self._transport = _KeepAliveTransport(proxy_url=proxy_url, timeout=timeout)

    def update_session(self, query_session: QuerySession) -> None:
        self.query_session = query_session

    def close(self) -> None:
        self._transport.close()

    async def fetch_category(self, template: QueryTemplate) -> CategorySnapshot:
        t0 = time.monotonic()
        try:
            status, headers, body = await asyncio.to_thread(
                self._post_with_headers, template, None
            )
        except (RuntimeError, ValueError) as error:
            return CategorySnapshot(Availability.UNKNOWN, str(error))
        latency_ms = int(round((time.monotonic() - t0) * 1000))
        http_date = headers.get("date")

        rl_remaining, retry_after = _parse_rate_limit_headers(headers)

        if _is_login_redirect(status, headers):
            return CategorySnapshot(
                Availability.SESSION_EXPIRED,
                f"HTTP {status} 重定向至登录页",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
                http_date=http_date,
                latency_ms=latency_ms,
            )
        if status == 429:
            return CategorySnapshot(
                Availability.RATE_LIMITED,
                "HTTP 429 请求过于频繁",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
                http_date=http_date,
                latency_ms=latency_ms,
            )
        if status in (401, 403):
            return CategorySnapshot(
                Availability.SESSION_EXPIRED,
                f"HTTP {status}",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
                http_date=http_date,
                latency_ms=latency_ms,
            )
        if status != 200:
            return CategorySnapshot(
                Availability.UNKNOWN,
                f"余量查询返回 HTTP {status}",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
                http_date=http_date,
                latency_ms=latency_ms,
            )

        try:
            response = json.loads(body)
        except json.JSONDecodeError:
            if _looks_like_login_page(body):
                return CategorySnapshot(
                    Availability.SESSION_EXPIRED,
                    "查询被重定向至登录页面。",
                    rate_limit_remaining=rl_remaining,
                    retry_after_seconds=retry_after,
                    http_date=http_date,
                    latency_ms=latency_ms,
                )
            return CategorySnapshot(
                Availability.UNKNOWN,
                "余量查询响应不是 JSON。",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
                http_date=http_date,
                latency_ms=latency_ms,
            )
        if not isinstance(response, dict):
            return CategorySnapshot(
                Availability.UNKNOWN,
                "余量查询响应格式异常。",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
                http_date=http_date,
                latency_ms=latency_ms,
            )

        error_code = str(response.get("errorCode") or "")
        message = str(response.get("errorMessage") or error_code)
        if error_code != "success":
            if _looks_like_rate_limit(error_code, message):
                return CategorySnapshot(
                    Availability.RATE_LIMITED,
                    message,
                    rate_limit_remaining=rl_remaining,
                    retry_after_seconds=retry_after,
                    raw_response=response,
                    http_date=http_date,
                    latency_ms=latency_ms,
                )
            if _looks_like_session_error(error_code, message):
                return CategorySnapshot(
                    Availability.SESSION_EXPIRED,
                    message,
                    rate_limit_remaining=rl_remaining,
                    retry_after_seconds=retry_after,
                    raw_response=response,
                    http_date=http_date,
                    latency_ms=latency_ms,
                )
            return CategorySnapshot(
                Availability.UNKNOWN,
                f"余量查询失败：{message}",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
                raw_response=response,
                http_date=http_date,
                latency_ms=latency_ms,
            )

        data = response.get("data")
        courses = data.get("showKclist") if isinstance(data, dict) else None
        server_check_time = (
            str(data.get("checkTime"))
            if isinstance(data, dict) and data.get("checkTime") is not None
            else None
        )
        if not isinstance(courses, list):
            return CategorySnapshot(
                Availability.UNKNOWN,
                "响应缺少 data.showKclist。",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
                raw_response=response,
                server_check_time=server_check_time,
                http_date=http_date,
                latency_ms=latency_ms,
            )
        return CategorySnapshot(
            Availability.AVAILABLE,
            "ok",
            courses=[c for c in courses if isinstance(c, dict)],
            rate_limit_remaining=rl_remaining,
            retry_after_seconds=retry_after,
            raw_response=response,
            server_check_time=server_check_time,
            http_date=http_date,
            latency_ms=latency_ms,
        )

    @staticmethod
    def evaluate_target(snapshot: CategorySnapshot, target: CourseTarget) -> AvailabilityResult:
        if snapshot.status in (
            Availability.SESSION_EXPIRED,
            Availability.RATE_LIMITED,
            Availability.UNKNOWN,
        ):
            return AvailabilityResult(
                snapshot.status,
                snapshot.message,
                rate_limit_remaining=snapshot.rate_limit_remaining,
                retry_after_seconds=snapshot.retry_after_seconds,
            )
        course = _matching_course_in_list(snapshot.courses, target)
        if course is None:
            return AvailabilityResult(
                Availability.UNKNOWN,
                "当前课程列表未找到目标教学班。",
                rate_limit_remaining=snapshot.rate_limit_remaining,
                retry_after_seconds=snapshot.retry_after_seconds,
            )
        selected = _number(course.get("xkrs"))
        maximum = _number(course.get("xxrs"))
        if selected is None or maximum is None:
            return AvailabilityResult(
                Availability.UNKNOWN,
                "响应未包含有效的 xkrs/xxrs。",
                rate_limit_remaining=snapshot.rate_limit_remaining,
                retry_after_seconds=snapshot.retry_after_seconds,
            )
        message = f"已选/最大：{selected:g}/{maximum:g}"
        status = Availability.AVAILABLE if maximum > selected else Availability.UNAVAILABLE
        return AvailabilityResult(
            status,
            message,
            rate_limit_remaining=snapshot.rate_limit_remaining,
            retry_after_seconds=snapshot.retry_after_seconds,
            selected=selected,
            maximum=maximum,
        )

    async def availability(self, target: CourseTarget) -> AvailabilityResult:
        template = self.query_session.template_for(target)
        if template is None:
            return AvailabilityResult(
                Availability.UNKNOWN,
                "未捕获该课程分类的余量查询模板；请重新执行 choose 并打开对应分类。",
            )
        snapshot = await self.fetch_category(template)
        return self.evaluate_target(snapshot, target)

    async def submit(self, target: CourseTarget) -> SubmissionResult:
        template = self.query_session.submit_template
        if template is None:
            return SubmissionResult(
                SubmitResult.UNKNOWN,
                "未捕获选课提交模板；请重新执行 choose 并手动点击目标课程。",
            )
        body = json.dumps(target.payload, ensure_ascii=False, separators=(",", ":"))
        try:
            status, headers, response_body = await asyncio.to_thread(
                self._post_with_headers, template, body
            )
        except (RuntimeError, ValueError) as error:
            return SubmissionResult(SubmitResult.UNKNOWN, str(error))

        rl_remaining, retry_after = _parse_rate_limit_headers(headers)

        if _is_login_redirect(status, headers):
            return SubmissionResult(
                SubmitResult.SESSION_EXPIRED,
                f"HTTP {status} 重定向至登录页",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
            )
        if status == 429:
            return SubmissionResult(
                SubmitResult.RATE_LIMITED,
                "HTTP 429 请求过于频繁",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
            )
        if status in (401, 403):
            return SubmissionResult(
                SubmitResult.SESSION_EXPIRED,
                f"HTTP {status}",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
            )
        if status != 200:
            return SubmissionResult(
                SubmitResult.UNKNOWN,
                f"选课提交返回 HTTP {status}",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
            )
        try:
            response = json.loads(response_body)
        except json.JSONDecodeError:
            if _looks_like_login_page(response_body):
                return SubmissionResult(
                    SubmitResult.SESSION_EXPIRED,
                    "提交被重定向至登录页面。",
                    rate_limit_remaining=rl_remaining,
                    retry_after_seconds=retry_after,
                )
            return SubmissionResult(
                SubmitResult.UNKNOWN,
                "选课提交响应不是 JSON。",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
            )
        if not isinstance(response, dict):
            return SubmissionResult(
                SubmitResult.UNKNOWN,
                "选课提交响应格式异常。",
                rate_limit_remaining=rl_remaining,
                retry_after_seconds=retry_after,
            )

        error_code = str(response.get("errorCode") or "")
        raw_message = str(response.get("errorMessage") or error_code)
        params = response.get("errorMessageParam")
        display_message = format_error_message(
            error_code, raw_message, params if isinstance(params, list) else None
        )
        classified = _classify_submit_error(error_code, raw_message)
        return SubmissionResult(
            classified,
            display_message
            if classified is not SubmitResult.UNKNOWN
            else f"选课提交失败：{display_message}",
            rate_limit_remaining=rl_remaining,
            retry_after_seconds=retry_after,
        )

    async def renew_token(self) -> str | None:
        """调用教务系统内置 /secService/kaptcha/renew 续期 JWT。"""
        origin = self.query_session.origin()
        sample = self.query_session.submit_template or next(
            iter(self.query_session.templates.values()), None
        )
        if not origin or sample is None:
            return None
        url = f"{origin}/secService/kaptcha/renew?resourceCode=resourceCode&t={int(time.time() * 1000)}"
        headers = _build_request_headers(sample.headers, self._MANAGED_HEADERS)
        headers["Accept-Encoding"] = "gzip"
        try:
            status, _resp_headers, body = await asyncio.to_thread(
                self._transport.request, "POST", url, headers, b""
            )
        except (RuntimeError, ValueError):
            return None
        if status != 200:
            return None
        new_token = _extract_renewed_token(body)
        if not new_token:
            return None
        self.query_session = self.query_session.with_updated_token(new_token)
        return new_token

    async def fetch_stage_categories(
        self, base_template: QueryTemplate
    ) -> list[dict[str, str | None]]:
        """只读调用 findXsxkjdByOne 自动发现当前选课阶段的全部课程分类。"""
        origin = self.query_session.origin()
        if not origin:
            return []
        try:
            base_body = json.loads(base_template.body or "{}")
        except json.JSONDecodeError:
            return []
        if not isinstance(base_body, dict):
            return []
        jczy013id = base_body.get("jczy013id")
        xkgl017id = base_body.get("xkgl017id")
        xkgl019id = base_body.get("xkgl019id")
        xklbbh = str(base_body.get("xklbbh") or "16")
        if not (jczy013id and xkgl017id and xkgl019id):
            return []
        url = (
            f"{origin}/resService/jwxtpt/v1/xsd/stuCourseCenterController/findXsxkjdByOne"
            "?resourceCode=XSMH0303"
            "&apiCode=jw.xsd.courseCenter.controller.StuCourseCenterController.findXsxkjdByOne"
        )
        req_body = json.dumps(
            {"jczy013id": jczy013id, "xkgl017id": xkgl017id, "id": xkgl019id},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        probe_tpl = QueryTemplate(url=url, body=req_body, headers=dict(base_template.headers))
        try:
            status, _headers, body = await asyncio.to_thread(
                self._post_with_headers, probe_tpl, None
            )
        except (RuntimeError, ValueError):
            return []
        if status != 200:
            return []
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return []
        if not isinstance(payload, dict) or str(payload.get("errorCode") or "") != "success":
            return []
        data = payload.get("data")
        if not isinstance(data, dict):
            return []
        xfyq = data.get("xfyqMap") or data.get("xfyqNoXnxq")
        if not isinstance(xfyq, dict):
            return []
        stage_groups = xfyq.get("xkgl011011List")
        if not isinstance(stage_groups, list):
            return []
        target_items: list[dict[str, object]] = []
        for group in stage_groups:
            if isinstance(group, dict) and str(group.get("xklbbh") or "") == xklbbh:
                items = group.get("xkgl011021List")
                if isinstance(items, list):
                    target_items = [item for item in items if isinstance(item, dict)]
                break
        kclb_map = data.get("kclbMap") if isinstance(data.get("kclbMap"), dict) else {}
        discovered: list[dict[str, str | None]] = []
        for item in target_items:
            if item.get("ms") == 0 or str(item.get("sfxkcode") or "") == "0":
                continue
            kclb_code = str(item.get("kclbcode") or "").strip()
            if not kclb_code:
                continue
            kclb_name = str(item.get("kclb_name") or kclb_code)
            children = kclb_map.get(kclb_code)
            if isinstance(children, list) and children:
                for child in children:
                    if not isinstance(child, dict):
                        continue
                    sub_code = str(child.get("xxklbcode") or "").strip()
                    if not sub_code:
                        continue
                    sub_name = str(child.get("xxklb_name") or sub_code)
                    discovered.append(
                        {
                            "kclbCodeMapper": kclb_code,
                            "xxklbcode": sub_code,
                            "label": f"{kclb_name}/{sub_name}",
                        }
                    )
            else:
                discovered.append(
                    {
                        "kclbCodeMapper": kclb_code,
                        "xxklbcode": None,
                        "label": kclb_name,
                    }
                )
        return discovered

    async def check_session(self) -> tuple[bool, str]:
        """只读调用 /secService/assert.json 验证当前会话是否有效。"""
        origin = self.query_session.origin()
        sample = self.query_session.submit_template or next(
            iter(self.query_session.templates.values()), None
        )
        if not origin or sample is None:
            return False, "缺少可用的会话模板"
        url = (
            f"{origin}/secService/assert.json?resourceCode=resourceCode"
            f"&apiCode=framework.sign.controller.SignController.asserts&t={int(time.time() * 1000)}"
        )
        headers = _build_request_headers(sample.headers, self._MANAGED_HEADERS)
        headers["Accept-Encoding"] = "gzip"
        try:
            status, resp_headers, body = await asyncio.to_thread(
                self._transport.request, "GET", url, headers, None
            )
        except (RuntimeError, ValueError) as error:
            return False, str(error)
        if _is_login_redirect(status, resp_headers):
            return False, f"HTTP {status} 重定向至登录页"
        if status in (401, 403):
            return False, f"HTTP {status}"
        if status != 200:
            return False, f"HTTP {status}"
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            if _looks_like_login_page(body):
                return False, "返回登录页"
            return False, "响应不是 JSON"
        if not isinstance(payload, dict):
            return False, "响应格式异常"
        error_code = str(payload.get("errorCode") or "")
        if error_code == "success":
            return True, "会话有效"
        return False, str(payload.get("errorMessage") or error_code)

    def _post_with_headers(
        self, template: QueryTemplate, body: str | None = None
    ) -> tuple[int, dict[str, str], str]:
        headers = _build_request_headers(template.headers, self._MANAGED_HEADERS)
        headers["Accept-Encoding"] = "gzip"
        data = (template.body if body is None else body).encode("utf-8")
        return self._transport.request("POST", template.url, headers, data)

    def _post(self, template: QueryTemplate, body: str | None = None) -> tuple[int, str]:
        status, _headers, resp_body = self._post_with_headers(template, body)
        return status, resp_body


def _build_request_headers(
    template_headers: dict[str, str], managed_headers: set[str]
) -> dict[str, str]:
    headers: dict[str, str] = {}
    for name, value in template_headers.items():
        if name.startswith(":"):
            continue
        if name.lower() in managed_headers:
            continue
        headers[name] = value
    return headers


def _parse_rate_limit_headers(
    headers: dict[str, str],
) -> tuple[int | None, float | None]:
    remaining_values: list[int] = []
    retry_after: float | None = None
    for name, value in headers.items():
        lower = name.lower()
        if lower.startswith("x-ratelimit-remaining"):
            try:
                remaining_values.append(int(float(value)))
            except ValueError:
                pass
        elif lower == "retry-after":
            try:
                retry_after = max(0.0, float(value))
            except ValueError:
                pass
        elif lower.startswith("x-ratelimit-reset") and retry_after is None:
            try:
                # 实测网关返回毫秒值（如 30000）
                reset_val = float(value)
                retry_after = reset_val / 1000.0 if reset_val > 1000 else max(0.0, reset_val)
            except ValueError:
                pass
    remaining = min(remaining_values) if remaining_values else None
    return remaining, retry_after


def _is_login_redirect(status: int, headers: dict[str, str]) -> bool:
    if status not in (301, 302, 303, 307, 308):
        return False
    location = headers.get("location", "").lower()
    return any(
        term in location
        for term in ("oauthlogin", "cas.ruc.edu.cn", "my.ruc.edu.cn", "v.ruc.edu.cn", "login")
    )


def _extract_renewed_token(body: str) -> str | None:
    stripped = body.strip().strip('"')
    if stripped.count(".") == 2 and len(stripped) > 40 and not stripped.startswith("{"):
        return stripped
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return None
    if isinstance(parsed, str) and parsed.count(".") == 2 and len(parsed) > 40:
        return parsed
    if isinstance(parsed, dict):
        if str(parsed.get("errorCode") or "") not in ("", "success"):
            return None
        for key in ("data", "token", "TOKEN"):
            val = parsed.get(key)
            if isinstance(val, str) and val.count(".") == 2 and len(val) > 40:
                return val
    return None


def _matching_course(response: dict[str, object], target: CourseTarget) -> dict[str, object] | None:
    data = response.get("data")
    if not isinstance(data, dict):
        return None
    courses = data.get("showKclist")
    if not isinstance(courses, list):
        return None
    return _matching_course_in_list(courses, target)


def _matching_course_in_list(
    courses: list[object], target: CourseTarget
) -> dict[str, object] | None:
    target_ids = {
        str(value)
        for value in (
            target.teaching_class_id,
            target.payload.get("id"),
            target.payload.get("kkgl004id"),
            target.payload.get("kth"),
        )
        if value is not None and str(value)
    }
    for course in courses:
        if not isinstance(course, dict):
            continue
        if any(
            str(course.get(field)) in target_ids
            for field in ("id", "kkgl004id", "kth")
            if course.get(field) is not None
        ):
            return course
    return None


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _looks_like_login_page(body: str) -> bool:
    normalized = body.lower()
    return any(
        term in normalized
        for term in ("oauthlogin", "cas.ruc.edu.cn", "my.ruc.edu.cn", "v.ruc.edu.cn")
    )


def _looks_like_rate_limit(error_code: str, message: str) -> bool:
    normalized = f"{error_code} {message}".lower()
    return "http_status.429" in normalized or "too many requests" in normalized or "限流" in normalized


# 官方 errorMessage.zh_CN.json 实测导出的选课相关错误码映射（2026-12-24）
_BUSY_401_CODES = frozenset({
    "security.httpstatu.401.3011",
    "security.httpstatu.401.3021",
    "security.httpstatu.401.3031",
})

_EXACT_SUBMIT_ERRORS: dict[str, SubmitResult] = {
    # ALREADY_SELECTED
    "eywxt.save.cantXkByCopy.error": SubmitResult.ALREADY_SELECTED,
    "eywxt.stuIsAlreadyXk.error": SubmitResult.ALREADY_SELECTED,
    # NO_CAPACITY
    "eywxt.save.stuLimit.error": SubmitResult.NO_CAPACITY,
    "eywxt.save.xkrsDyPkrs.error": SubmitResult.NO_CAPACITY,
    # CATEGORY_LIMIT
    "eywxt.save.xfLimit.error": SubmitResult.CATEGORY_LIMIT,
    "eywxt.save.msLimit.error": SubmitResult.CATEGORY_LIMIT,
    "eywxt.save.zmsCckz.error": SubmitResult.CATEGORY_LIMIT,
    # CONFLICT / 先修 / 互斥 / 志愿 / 资格限制
    "eywxt.save.kbCt.error": SubmitResult.CONFLICT,
    "eywxt.save.jcsjconflict.error": SubmitResult.CONFLICT,
    "eywxt.save.hckcExists.error": SubmitResult.CONFLICT,
    "eywxt.save.isExistsHckc.error": SubmitResult.CONFLICT,
    "eywxt.save.notXxkc.error": SubmitResult.CONFLICT,
    "eywxt.save.notXkZy.error": SubmitResult.CONFLICT,
    "eywxt.save.notXkZyCf.error": SubmitResult.CONFLICT,
    "eywxt.save.notEnoughBfb.error": SubmitResult.CONFLICT,
    "eywxt.save.notEnoughJf.error": SubmitResult.CONFLICT,
    "eywxt.save.xkzLimit.error": SubmitResult.CONFLICT,
    "eywxt.save.noScope.error": SubmitResult.CONFLICT,
    "eywxt.save.cantXkByTzd.error": SubmitResult.CONFLICT,
    "eywxt.save.noPj.error": SubmitResult.CONFLICT,
    "eywxt.save.noSf.error": SubmitResult.CONFLICT,
    "eywxt.save.noXj.error": SubmitResult.CONFLICT,
    "eywxt.save.noZc.error": SubmitResult.CONFLICT,
    "eywxt.save.noZx.error": SubmitResult.CONFLICT,
    # BUSY / 缓存重建 / 过载重试
    "eywxt.query.xkCacheCreate.error": SubmitResult.BUSY,
    "eywxt.save.xkCache.error": SubmitResult.BUSY,
    "eywxt.save.xkTimeLimit.error": SubmitResult.BUSY,
    "eywxt.save.apsjkz.error": SubmitResult.BUSY,
    "security.httpstatu.401.3011": SubmitResult.BUSY,
    "security.httpstatu.401.3021": SubmitResult.BUSY,
    "security.httpstatu.401.3031": SubmitResult.BUSY,
    # RATE_LIMITED
    "HTTP_STATUS.429": SubmitResult.RATE_LIMITED,
}

_ERROR_MESSAGES_ZH: dict[str, str] = {
    "HTTP_STATUS.429": "网络繁忙，请稍后再试",
    "eywxt.query.xkCacheCreate.error": "选课数据初始化中，请稍等片刻再进行操作！",
    "eywxt.save.apsjkz.error": "当前时间不在控制范围内",
    "eywxt.save.cantXkByCopy.error": "无法进行重复选课！",
    "eywxt.save.cantXkByTzd.error": "通知单与课程不匹配无法进行选课！",
    "eywxt.save.hckcExists.error": "存在互斥课程，无法选择该课程",
    "eywxt.save.isExistsHckc.error": "已存在互斥课程",
    "eywxt.save.jcsjconflict.error": "该模式下节次时间冲突！",
    "eywxt.save.kbCt.error": "该课程的上课时间与课程 [%s] 上课时间冲突，无法选择此课程！",
    "eywxt.save.msLimit.error": "选课门数已经超过要求控制",
    "eywxt.save.noPj.error": "未评教学生，无法进行选课",
    "eywxt.save.noScope.error": "不在本次选课范围内，无法进行选课",
    "eywxt.save.noSf.error": "未缴费学生，无法进行选课",
    "eywxt.save.noXj.error": "无学籍学生，无法进行选课",
    "eywxt.save.noZc.error": "未注册学生，无法进行选课",
    "eywxt.save.noZx.error": "未在校学生，无法进行选课",
    "eywxt.save.notEnoughBfb.error": "剩余百分比权重不够",
    "eywxt.save.notEnoughJf.error": "剩余积分不够",
    "eywxt.save.notXkZy.error": "未选择选课志愿！",
    "eywxt.save.notXkZyCf.error": "选课志愿重复！",
    "eywxt.save.notXxkc.error": "先修课程没有全部修读完，无法选择本课程",
    "eywxt.save.stuLimit.error": "选课人数已经到达上限",
    "eywxt.save.xfLimit.error": "选课学分已经超过要求控制",
    "eywxt.save.xkCache.error": "选课缓存生成失败，请联系管理员",
    "eywxt.save.xkTimeLimit.error": "当前时间没有开放处理！",
    "eywxt.save.xkrsDyPkrs.error": "该课程限选人数已满，不能进行选课。",
    "eywxt.save.xkzLimit.error": "不符合选课组条件，无法进行选课",
    "eywxt.save.zmsCckz.error": "总门数超出控制门数限额",
    "eywxt.stuIsAlreadyXk.error": "该学生已选择这门课程！",
    "security.httpstatu.401.1006": "无效请求，可能没有登录或登录已过期(token无效)",
    "security.httpstatu.401.3011": "在线人数过多。处理建议: 重试",
    "security.httpstatu.401.3021": "在线终端数过多。处理建议: 重试",
    "security.httpstatu.401.3031": "超限失败。处理建议: 重试",
}


def format_error_message(
    error_code: str, raw_message: str = "", params: list[object] | None = None
) -> str:
    """将教务后端 i18n errorCode 翻译为可读中文提示（保留 %s 参数插值）。"""
    template = _ERROR_MESSAGES_ZH.get(error_code.strip())
    if not template:
        return raw_message or error_code
    if params and "%s" in template:
        rendered = template
        for item in params:
            rendered = rendered.replace("%s", str(item), 1)
        return f"{rendered} ({error_code})"
    return f"{template} ({error_code})"


def _looks_like_session_error(error_code: str, message: str) -> bool:
    code_stripped = error_code.strip()
    if code_stripped in _BUSY_401_CODES:
        return False
    code_lower = code_stripped.lower()
    if code_lower == "401" or code_lower.startswith("security.httpstatu.401"):
        return True
    normalized = f"{error_code} {message}".lower()
    return any(
        term in normalized
        for term in (
            "security.httpstatu.401",
            "token",
            "session",
            "登录",
            "登陆",
            "未登录",
            "login",
            "超时",
        )
    )


def _classify_submit_error(error_code: str, message: str) -> SubmitResult:
    code_stripped = error_code.strip()
    if code_stripped == "success":
        return SubmitResult.SUCCESS
    exact = _EXACT_SUBMIT_ERRORS.get(code_stripped)
    if exact is not None:
        return exact
    if _looks_like_rate_limit(error_code, message):
        return SubmitResult.RATE_LIMITED
    if _looks_like_session_error(error_code, message):
        return SubmitResult.SESSION_EXPIRED
    combined = f"{error_code} {message}"
    combined_lower = combined.lower()
    if any(term in combined for term in ("已选", "重复选课", "cantXkByCopy")):
        return SubmitResult.ALREADY_SELECTED
    if any(term in combined for term in ("已满", "无余量", "名额", "容量")) or "stulimit" in combined_lower:
        return SubmitResult.NO_CAPACITY
    if any(term in combined for term in ("频繁", "繁忙", "稍后", "拥堵", "排队", "busy")):
        return SubmitResult.BUSY
    if any(term in combined for term in ("上限", "学分", "限选", "门数", "类别")):
        return SubmitResult.CATEGORY_LIMIT
    if any(term in combined for term in ("冲突", "先修", "志愿")):
        return SubmitResult.CONFLICT
    return SubmitResult.UNKNOWN
