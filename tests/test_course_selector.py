"""RUC-CourseSelector 完整单元测试、集成测试与真实浏览器端到端验证。"""

from __future__ import annotations

import asyncio
import base64
import copy
import gzip
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as main_mod
import src.capture as capture_mod
import src.runner as runner_mod
from src.client import (
    BrowserSessionCourseClient,
    _KeepAliveTransport,
    _classify_submit_error,
    _is_login_redirect,
    _looks_like_login_page,
    _looks_like_session_error,
    _parse_rate_limit_headers,
    format_error_message,
)
from src.models import Availability, CourseTarget, RunConfig, SubmitResult
from src.notify import Notifier
from src.analyzer import analyze_events, format_report
from src.bootstrap import (
    bootstrap_session_and_search,
    build_save_payload,
    make_seed_session,
    parse_codes,
    parse_kbinfo_to_sksj,
)
from src.browser import browser_profile_dir, launch_browser
from src.browser_click import BrowserClickSubmitter
from src.config import AppConfig, ConfigStore
from src.extensions import ExtensionManager
from src.gui import GuiController, create_gui_server
from src.power import KeepAwake
from src.observer import CourseReleaseObserver, ObserverConfig, build_observed_categories
from src.query_session import QuerySession, QuerySessionStore, QueryTemplate, parse_jwt_exp
from src.runner import CourseRunner
from src.schedule import SHANGHAI, ScheduleMode, is_active, seconds_until_active
from src.targets import TargetStore


def make_fake_jwt(exp: int, *, sid: str = "test-sid") -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"acc": "test", "exp": exp, "sid": sid}).encode()
    ).decode().rstrip("=")
    return f"{header}.{payload}.signature_placeholder_not_real_0123456789"


def make_live_schema_fixture() -> dict:
    """源自 2026-2027-2 真实 findKcInfoByflByRmdx 响应结构的脱敏夹具。"""
    return {
        "errorCode": "success",
        "errorMessage": "success",
        "errorMessageParam": [],
        "data": {
            "checkTime": "2026-12-24 10:40:00",
            "showKclist": [
                {
                    "id": "00410445838",
                    "kth": "2627221114947001",
                    "kcbh": "21114947",
                    "kcmc_name": "测试课程A",
                    "ktmc_name": "测试课程A-01班",
                    "kclbcode": "1",
                    "kclbMapper": "1",
                    "skls_name": "教师甲",
                    "xkrs": 50,
                    "xxrs": 50,
                    "xktgrs": 50,
                    "zxf": 2,
                    "zxs": 32,
                    "kkdwbh": "120100",
                    "kkdwid": "c134fffd0000WH",
                    "kkdw_name": "测试学院",
                    "xq_name": "中关村校区",
                    "falb": "1",
                },
                {
                    "id": "00410445839",
                    "kth": "2627221114947002",
                    "kcbh": "21114948",
                    "kcmc_name": "测试课程B",
                    "ktmc_name": "测试课程B-01班",
                    "kclbcode": "1",
                    "kclbMapper": "1",
                    "skls_name": "教师乙",
                    "xkrs": 40,
                    "xxrs": 40,
                    "xktgrs": 40,
                    "zxf": 2,
                    "zxs": 32,
                    "kkdwbh": "120100",
                    "kkdwid": "c134fffd0000WH",
                    "kkdw_name": "测试学院",
                    "xq_name": "中关村校区",
                    "falb": "1",
                },
            ],
        },
    }


def make_target(course: dict, *, semester: str = "2026-2027-2") -> CourseTarget:
    payload = {
        "id": course["id"],
        "jczy013id": semester,
        "kcbh": course["kcbh"],
        "kcmc_name": course["kcmc_name"],
        "ktmc_name": course["ktmc_name"],
        "kclb": course["kclbcode"],
        "kclbMapper": course["kclbMapper"],
        "xklbbh": "16",
        "xkgl017id": "c13528fd0000WH",
        "xkgl019id": "c13529590000WJ",
        "bllsZyId": "00000001",
        "skls_name": {"name": [course["skls_name"]]},
    }
    return CourseTarget.from_payload(payload)


def start_mock_server(handler_cls: type[BaseHTTPRequestHandler]) -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


class ScheduleTests(unittest.TestCase):
    def test_schedule_modes(self) -> None:
        night = datetime(2026, 12, 24, 3, 0, 10, tzinfo=SHANGHAI)
        day_inside = datetime(2026, 12, 24, 10, 5, 15, tzinfo=SHANGHAI)
        day_outside = datetime(2026, 12, 24, 10, 2, 0, tzinfo=SHANGHAI)

        self.assertFalse(is_active(night, ScheduleMode.WINDOW_5MIN))
        self.assertTrue(is_active(night, ScheduleMode.WINDOW_24H_5MIN))
        self.assertTrue(is_active(night, ScheduleMode.ALWAYS))

        self.assertTrue(is_active(day_inside, ScheduleMode.WINDOW_5MIN))
        self.assertFalse(is_active(day_outside, ScheduleMode.WINDOW_5MIN))
        self.assertEqual(seconds_until_active(day_outside, ScheduleMode.WINDOW_5MIN), 150.0)
        self.assertEqual(seconds_until_active(day_outside, ScheduleMode.ALWAYS), 0.0)


class JwtAndSessionTests(unittest.TestCase):
    def test_jwt_exp_and_token_update(self) -> None:
        future_exp = int(time.time()) + 3600
        tok = make_fake_jwt(future_exp)
        self.assertEqual(parse_jwt_exp(tok), future_exp)
        self.assertIsNone(parse_jwt_exp("not-a-jwt"))

        tpl = QueryTemplate("https://jw.ruc.edu.cn/resService/test", "{}", {"TOKEN": tok})
        qs = QuerySession({"1": tpl}, tpl)
        self.assertEqual(qs.origin(), "https://jw.ruc.edu.cn")
        rem = qs.token_remaining_seconds()
        assert rem is not None
        self.assertGreater(rem, 3500)

        tok2 = make_fake_jwt(future_exp + 7200)
        qs2 = qs.with_updated_token(tok2)
        self.assertEqual(qs2.primary_token(), tok2)
        self.assertEqual(qs2.templates["1"].headers["TOKEN"], tok2)


class ErrorClassificationTests(unittest.TestCase):
    def test_session_error_detection(self) -> None:
        self.assertTrue(_looks_like_session_error("security.httpstatu.401.1006", "security.httpstatu.401.1006"))
        self.assertTrue(_looks_like_session_error("401", "unauthorized"))
        self.assertTrue(_looks_like_session_error("err", "登录超时"))
        self.assertFalse(_looks_like_session_error("success", "success"))

    def test_submit_error_mapping(self) -> None:
        self.assertIs(_classify_submit_error("success", "success"), SubmitResult.SUCCESS)
        self.assertIs(_classify_submit_error("eywxt.save.cantXkByCopy.error", "已选"), SubmitResult.ALREADY_SELECTED)
        self.assertIs(_classify_submit_error("eywxt.stuIsAlreadyXk.error", ""), SubmitResult.ALREADY_SELECTED)
        self.assertIs(_classify_submit_error("eywxt.save.stuLimit.error", "eywxt.save.stuLimit.error"), SubmitResult.NO_CAPACITY)
        self.assertIs(_classify_submit_error("eywxt.save.xkrsDyPkrs.error", ""), SubmitResult.NO_CAPACITY)
        self.assertIs(_classify_submit_error("eywxt.save.xfLimit.error", ""), SubmitResult.CATEGORY_LIMIT)
        self.assertIs(_classify_submit_error("eywxt.save.msLimit.error", ""), SubmitResult.CATEGORY_LIMIT)
        self.assertIs(_classify_submit_error("eywxt.save.zmsCckz.error", ""), SubmitResult.CATEGORY_LIMIT)
        self.assertIs(_classify_submit_error("eywxt.save.kbCt.error", ""), SubmitResult.CONFLICT)
        self.assertIs(_classify_submit_error("eywxt.save.hckcExists.error", ""), SubmitResult.CONFLICT)
        self.assertIs(_classify_submit_error("eywxt.save.notXxkc.error", ""), SubmitResult.CONFLICT)
        self.assertIs(_classify_submit_error("eywxt.save.noScope.error", ""), SubmitResult.CONFLICT)
        self.assertIs(_classify_submit_error("eywxt.save.xkTimeLimit.error", ""), SubmitResult.BUSY)
        self.assertIs(_classify_submit_error("eywxt.query.xkCacheCreate.error", ""), SubmitResult.BUSY)
        self.assertFalse(_looks_like_session_error("security.httpstatu.401.3011", ""))
        self.assertIs(_classify_submit_error("security.httpstatu.401.3011", ""), SubmitResult.BUSY)
        self.assertIs(_classify_submit_error("security.httpstatu.401.3021", ""), SubmitResult.BUSY)
        self.assertIs(_classify_submit_error("security.httpstatu.401.3031", ""), SubmitResult.BUSY)
        self.assertIs(_classify_submit_error("HTTP_STATUS.429", "HTTP_STATUS.429"), SubmitResult.RATE_LIMITED)
        self.assertIs(_classify_submit_error("security.httpstatu.401.1006", ""), SubmitResult.SESSION_EXPIRED)
        translated = format_error_message("eywxt.save.kbCt.error", "eywxt.save.kbCt.error", ["高等数学"])
        self.assertIn("高等数学", translated)
        self.assertIn("上课时间冲突", translated)
        self.assertIs(_classify_submit_error("err", "教学班人数已满"), SubmitResult.NO_CAPACITY)
        self.assertIs(_classify_submit_error("err", "系统繁忙，请稍后再试"), SubmitResult.BUSY)
        self.assertIs(_classify_submit_error("err", "超过课程类别学分上限"), SubmitResult.CATEGORY_LIMIT)
        self.assertIs(_classify_submit_error("err", "上课时间冲突"), SubmitResult.CONFLICT)
        self.assertIs(_classify_submit_error("err", "未知错误"), SubmitResult.UNKNOWN)

    def test_rate_limit_header_parsing(self) -> None:
        rem, retry = _parse_rate_limit_headers(
            {
                "x-ratelimit-remaining-gateway-a": "3991",
                "x-ratelimit-remaining-gateway-b": "42",
                "x-ratelimit-reset-gateway-a": "30000",
            }
        )
        self.assertEqual(rem, 42)
        self.assertEqual(retry, 30.0)

    def test_my_ruc_and_v_ruc_login_detection(self) -> None:
        for loc in (
            "https://cas.ruc.edu.cn/cas/login?service=x",
            "https://my.ruc.edu.cn/commoncallback/",
            "https://v.ruc.edu.cn/auth/login",
            "https://jw.ruc.edu.cn/secService/oauthlogin2",
        ):
            self.assertTrue(_is_login_redirect(302, {"location": loc}), loc)
            self.assertTrue(_looks_like_login_page(f'<a href="{loc}">login</a>'), loc)
        self.assertFalse(_is_login_redirect(302, {"location": "https://jw.ruc.edu.cn/Njw2017/index.html"}))
        self.assertFalse(_is_login_redirect(200, {"location": "https://cas.ruc.edu.cn/cas/login"}))


class ClientAndRunnerTests(unittest.TestCase):
    def test_keepalive_gzip_redirect_and_reconnect(self) -> None:
        state = {"count": 0}

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                state["count"] += 1
                if self.path == "/drop-once" and state["count"] == 1:
                    self.close_connection = True
                    return
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "https://cas.ruc.edu.cn/login")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                payload = gzip.compress(b'{"errorCode":"success","data":{"showKclist":[]}}')
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server, port = start_mock_server(Handler)
        transport = _KeepAliveTransport(timeout=5.0)
        try:
            # First call succeeds and caches keep-alive socket; second drops and auto-reconnects
            st, _hdrs, body = transport.request("POST", f"http://127.0.0.1:{port}/ok", {"Accept-Encoding": "gzip"}, b"{}")
            self.assertEqual(st, 200)
            self.assertIn('"success"', body)

            # Force disconnect test
            state["count"] = 0
            st2, _hdrs2, body2 = transport.request("POST", f"http://127.0.0.1:{port}/drop-once", {"Accept-Encoding": "gzip"}, b"{}")
            self.assertEqual(st2, 200)
            self.assertIn('"success"', body2)

            # 302 redirect is not auto-followed
            st3, hdrs3, _ = transport.request("POST", f"http://127.0.0.1:{port}/redirect", {}, b"{}")
            self.assertEqual(st3, 302)
            self.assertIn("cas.ruc.edu.cn", hdrs3.get("location", ""))
        finally:
            transport.close()
            server.shutdown()
            server.server_close()

    def test_category_grouping_backoff_renew_dryrun_watch_and_webhook(self) -> None:
        fixture = make_live_schema_fixture()
        t1 = make_target(fixture["data"]["showKclist"][0])
        t2 = make_target(fixture["data"]["showKclist"][1])
        fresh_jwt = make_fake_jwt(int(time.time()) + 43200, sid="renewed")
        old_jwt = make_fake_jwt(int(time.time()) + 60, sid="old")

        state = {
            "list_calls": 0,
            "submit_calls": 0,
            "renew_calls": 0,
            "last_list_tok": None,
            "webhooks": [],
        }

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                if "webhook" in self.path:
                    state["webhooks"].append(json.loads(raw))
                    self._send_json(200, {"ok": True})
                    return
                if "kaptcha/renew" in self.path:
                    state["renew_calls"] += 1
                    self._send_json(200, {"errorCode": "success", "data": fresh_jwt})
                    return
                if "findKcInfoByflByRmdx" in self.path:
                    state["list_calls"] += 1
                    tok = self.headers.get("TOKEN", "")
                    if state["list_calls"] == 1:
                        # Trigger 401.1006 -> should auto-renew!
                        self._send_json(
                            200,
                            {"errorCode": "security.httpstatu.401.1006", "errorMessage": "security.httpstatu.401.1006", "data": None},
                        )
                        return
                    if state["list_calls"] == 2:
                        # Trigger transient 502 -> should backoff & retry, NOT exit!
                        self._send_json(502, {"error": "bad gateway"})
                        return
                    if state["list_calls"] == 3:
                        # Trigger HTTP_STATUS.429 -> should backoff & retry!
                        self._send_json(200, {"errorCode": "HTTP_STATUS.429", "errorMessage": "HTTP_STATUS.429"})
                        return
                    state["last_list_tok"] = tok
                    resp = copy.deepcopy(fixture)
                    # Open spot on BOTH courses in same category
                    resp["data"]["showKclist"][0]["xkrs"] = 49
                    resp["data"]["showKclist"][1]["xkrs"] = 39
                    self._send_json(200, resp)
                    return
                if "saveStuXkByRmdx" in self.path:
                    state["submit_calls"] += 1
                    self._send_json(200, {"errorCode": "success", "errorMessage": "success", "data": None})
                    return
                self._send_json(404, {"error": "not found"})

            def _send_json(self, status: int, obj: dict) -> None:
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server, port = start_mock_server(Handler)
        try:
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                tstore = TargetStore(tmp / "targets.json")
                qstore = QuerySessionStore(tmp / "query-session.json")
                status_path = tmp / "status.json"
                tstore.add(t1)
                tstore.add(t2)

                list_tpl = QueryTemplate(
                    f"http://127.0.0.1:{port}/resService/jwxtpt/v1/xsd/stuCourseCenterController/findKcInfoByflByRmdx",
                    json.dumps({"kclbCodeMapper": "1"}),
                    {"Content-Type": "application/json", "TOKEN": old_jwt},
                )
                save_tpl = QueryTemplate(
                    f"http://127.0.0.1:{port}/resService/jwxtpt/v1/xsd/stuCourseCenterController/saveStuXkByRmdx",
                    "",
                    {"Content-Type": "application/json", "TOKEN": old_jwt},
                )
                qs = QuerySession({"1": list_tpl}, save_tpl)
                qstore.save(qs)

                client = BrowserSessionCourseClient(qs)
                cfg = RunConfig(
                    query_interval_seconds=0.05,
                    global_requests_per_second=50,
                    rate_limit_backoff_seconds=0.05,
                    max_backoff_seconds=0.1,
                    schedule_mode=ScheduleMode.ALWAYS.value,
                    dry_run=True,
                    webhook_url=f"http://127.0.0.1:{port}/webhook",
                )
                runner = CourseRunner(
                    client, tstore, cfg, session_store=qstore, status_path=status_path, stats_path=tmp / "stats-history.json"
                )
                asyncio.run(runner.run([t1, t2]))
                client.close()

                # 4 calls total: 401 -> renew -> 502 backoff -> 429 backoff -> 1 merged poll for BOTH t1 & t2!
                self.assertEqual(state["renew_calls"], 1)
                self.assertEqual(state["last_list_tok"], fresh_jwt)
                self.assertEqual(state["list_calls"], 4)
                self.assertEqual(state["submit_calls"], 0)  # dry-run MUST NOT submit
                self.assertEqual(len(state["webhooks"]), 2)
                self.assertEqual(qstore.load().primary_token(), fresh_jwt)
                self.assertTrue(status_path.exists())
                hb = json.loads(status_path.read_text(encoding="utf-8"))
                self.assertEqual(hb["polls_total"], 4)
                self.assertEqual(hb["submits_total"], 0)
        finally:
            server.shutdown()
            server.server_close()

    def test_watch_session_hot_reload(self) -> None:
        fixture = make_live_schema_fixture()
        t1 = make_target(fixture["data"]["showKclist"][0])
        bad_tok = make_fake_jwt(int(time.time()) + 3600, sid="bad")
        good_tok = make_fake_jwt(int(time.time()) + 3600, sid="good")

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                if "findKcInfoByflByRmdx" in self.path:
                    if self.headers.get("TOKEN") == good_tok:
                        resp = copy.deepcopy(fixture)
                        resp["data"]["showKclist"][0]["xkrs"] = 49
                        self._send(200, resp)
                    else:
                        self._send(200, {"errorCode": "security.httpstatu.401.1006", "errorMessage": "security.httpstatu.401.1006"})
                    return
                if "saveStuXkByRmdx" in self.path:
                    self._send(200, {"errorCode": "success", "errorMessage": "success", "data": None})
                    return
                self._send(404, {})

            def _send(self, code: int, obj: dict) -> None:
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server, port = start_mock_server(Handler)
        try:
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                tstore = TargetStore(tmp / "targets.json")
                qstore = QuerySessionStore(tmp / "query-session.json")
                tstore.add(t1)
                list_tpl = QueryTemplate(
                    f"http://127.0.0.1:{port}/findKcInfoByflByRmdx",
                    "{}",
                    {"Content-Type": "application/json", "TOKEN": bad_tok},
                )
                save_tpl = QueryTemplate(
                    f"http://127.0.0.1:{port}/saveStuXkByRmdx",
                    "",
                    {"Content-Type": "application/json", "TOKEN": bad_tok},
                )
                bad_qs = QuerySession({"1": list_tpl}, save_tpl)
                qstore.save(bad_qs)

                def replace_later() -> None:
                    time.sleep(0.5)
                    qstore.save(bad_qs.with_updated_token(good_tok))

                threading.Thread(target=replace_later, daemon=True).start()
                client = BrowserSessionCourseClient(bad_qs)
                cfg = RunConfig(
                    query_interval_seconds=0.05,
                    schedule_mode=ScheduleMode.ALWAYS.value,
                    auto_renew_token=False,
                    watch_session=True,
                )
                runner = CourseRunner(client, tstore, cfg, session_store=qstore, status_path=tmp / "status.json", stats_path=tmp / "stats-history.json")
                asyncio.run(asyncio.wait_for(runner.run([t1]), timeout=12.0))
                client.close()
                self.assertEqual(tstore.list(), [])
        finally:
            server.shutdown()
            server.server_close()

    def test_cli_status_and_list(self) -> None:
        self.assertEqual(main_mod.main(["list"]), 0)
        self.assertEqual(main_mod.main(["status"]), 0)


class RealBrowserE2ETest(unittest.TestCase):
    """Test C：真实浏览器启动 + CDP 抓包 + 落盘 + 轮询 + 提交 + 清理全链路验证。"""

    def test_full_browser_capture_and_run_pipeline(self) -> None:
        fixture = make_live_schema_fixture()
        course = fixture["data"]["showKclist"][0]
        target = make_target(course)
        req_payload = {
            "jczy013id": "2026-2027-2",
            "xkfl": [],
            "xklbbh": "16",
            "xkgl017id": "c13528fd0000WH",
            "xkgl019id": "c13529590000WJ",
            "bllsZyId": "00000001",
            "kclbCodeMapper": "1",
            "page": {"pageIndex": 0, "pageSize": 0, "conditions": ""},
        }
        state = {
            "capturing": True,
            "cap_list": 0,
            "cap_save": 0,
            "run_list": 0,
            "run_save": 0,
            "saved_body": None,
            "saved_token": None,
        }
        html_page = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>E2E</title></head>
<body><div id="s">init</div>
<script>
(async () => {{
  const h = {{ 'Content-Type': 'application/json', 'TOKEN': 'dummy-e2e-token-xyz' }};
  await fetch('/resService/jwxtpt/v1/xsd/stuCourseCenterController/findKcInfoByflByRmdx?resourceCode=XSMH0303&apiCode=t', {{
    method: 'POST', headers: h, body: {json.dumps(json.dumps(req_payload, ensure_ascii=False))}
  }});
  await fetch('/resService/jwxtpt/v1/xsd/stuCourseCenterController/saveStuXkByRmdx?resourceCode=XSMH0303&apiCode=t', {{
    method: 'POST', headers: h, body: {json.dumps(json.dumps(target.payload, ensure_ascii=False))}
  }});
  document.getElementById('s').textContent = 'done';
}})();
</script></body></html>"""

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_GET(self):
                raw = html_page.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                if "findKcInfoByflByRmdx" in self.path:
                    resp = copy.deepcopy(fixture)
                    if state["capturing"]:
                        state["cap_list"] += 1
                    else:
                        state["run_list"] += 1
                        if state["run_list"] >= 2:
                            resp["data"]["showKclist"][0]["xkrs"] = 49
                    self._send(200, resp)
                elif "saveStuXkByRmdx" in self.path:
                    if state["capturing"]:
                        state["cap_save"] += 1
                    else:
                        state["run_save"] += 1
                        state["saved_body"] = json.loads(raw)
                        state["saved_token"] = self.headers.get("TOKEN")
                    self._send(200, {"errorCode": "success", "errorMessage": "success", "data": None})
                else:
                    self._send(404, {})

            def _send(self, code: int, obj: dict) -> None:
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server, port = start_mock_server(Handler)
        orig_site_url = capture_mod.SITE_URL
        try:
            capture_mod.SITE_URL = f"http://127.0.0.1:{port}/"

            def wait_for_requests(_msg: str) -> str:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if state["cap_list"] >= 1 and state["cap_save"] >= 1:
                        time.sleep(0.5)
                        return ""
                    time.sleep(0.1)
                return ""

            captured = capture_mod.collect_targets(prompt=wait_for_requests, headless=True)
            state["capturing"] = False

            self.assertEqual(len(captured.targets), 1)
            self.assertEqual(len(captured.query_session.templates), 1)
            self.assertIsNotNone(captured.query_session.submit_template)

            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                tstore = TargetStore(tmp / "targets.json")
                qstore = QuerySessionStore(tmp / "query-session.json")
                tstore.add(captured.targets[0])
                qstore.save(captured.query_session)

                loaded_qs = qstore.load()
                assert loaded_qs is not None
                client = BrowserSessionCourseClient(loaded_qs)
                cfg = RunConfig(
                    query_interval_seconds=0.05,
                    global_requests_per_second=20,
                    max_submit_attempts=1,
                    schedule_mode=ScheduleMode.ALWAYS.value,
                    auto_renew_token=False,
                )
                runner = CourseRunner(client, tstore, cfg, status_path=tmp / "status.json", stats_path=tmp / "stats-history.json")
                asyncio.run(runner.run(tstore.list()))
                client.close()

                self.assertEqual(state["run_list"], 2)
                self.assertEqual(state["run_save"], 1)
                self.assertEqual(state["saved_token"], "dummy-e2e-token-xyz")
                self.assertEqual(state["saved_body"], target.payload)
                self.assertEqual(tstore.list(), [])
        finally:
            capture_mod.SITE_URL = orig_site_url
            server.shutdown()
            server.server_close()

    def test_burst_strategy_and_stats_history(self) -> None:
        fixture = make_live_schema_fixture()
        t1 = make_target(fixture["data"]["showKclist"][0])
        state = {"polls": 0, "submits": 0}

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                if "findKcInfoByflByRmdx" in self.path:
                    state["polls"] += 1
                    resp = copy.deepcopy(fixture)
                    if state["polls"] == 1:
                        resp["data"]["showKclist"][0]["xkrs"] = 50
                    else:
                        resp["data"]["showKclist"][0]["xkrs"] = 49
                    self._send(200, resp)
                elif "saveStuXkByRmdx" in self.path:
                    state["submits"] += 1
                    if state["submits"] < 3:
                        self._send(200, {"errorCode": "err", "errorMessage": "教学班人数已满"})
                    else:
                        self._send(200, {"errorCode": "success", "errorMessage": "success", "data": None})
                else:
                    self._send(404, {})

            def _send(self, code: int, obj: dict) -> None:
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server, port = start_mock_server(Handler)
        try:
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                tstore = TargetStore(tmp / "targets.json")
                stats_path = tmp / "stats-history.json"
                tstore.add(t1)
                list_tpl = QueryTemplate(
                    f"http://127.0.0.1:{port}/findKcInfoByflByRmdx",
                    "{}",
                    {"Content-Type": "application/json", "TOKEN": "tok"},
                )
                save_tpl = QueryTemplate(
                    f"http://127.0.0.1:{port}/saveStuXkByRmdx",
                    "",
                    {"Content-Type": "application/json", "TOKEN": "tok"},
                )
                client = BrowserSessionCourseClient(QuerySession({"1": list_tpl}, save_tpl))
                cfg = RunConfig(
                    query_interval_seconds=0.05,
                    global_requests_per_second=50,
                    max_submit_attempts=5,
                    schedule_mode=ScheduleMode.ALWAYS.value,
                    auto_renew_token=False,
                    strategy="burst",
                    burst_count=3,
                    burst_interval_seconds=0.05,
                )
                runner = CourseRunner(client, tstore, cfg, status_path=tmp / "status.json", stats_path=stats_path)
                asyncio.run(runner.run([t1]))
                client.close()

                # Poll #1: 50/50 (surplus 0); Poll #2: 49/50 (surplus 1 -> burst 3 submits: full, full, SUCCESS)
                self.assertEqual(state["polls"], 2)
                self.assertEqual(state["submits"], 3)
                self.assertEqual(tstore.list(), [])
                stats = json.loads(stats_path.read_text(encoding="utf-8"))
                hist = stats[t1.key]["history"]
                self.assertEqual([h["surplus"] for h in hist], [0.0, 1.0])
        finally:
            server.shutdown()
            server.server_close()

    def test_tier2_silent_reauth_success_and_login_wall_abort(self) -> None:
        fresh_tok = make_fake_jwt(int(time.time()) + 43200, sid="tier2")

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.path == "/silent/oauthlogin2":
                    self.send_response(302)
                    self.send_header("Set-Cookie", "test_sess=ok; Path=/")
                    self.send_header("Location", "/Njw2017/app")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/Njw2017/app":
                    html = f"""<!doctype html><html><body><script>
                    fetch('/secService/assert.json', {{ headers: {{ 'TOKEN': '{fresh_tok}' }} }});
                    </script></body></html>""".encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)
                    return
                if self.path == "/secService/assert.json":
                    data = b'{"errorCode":"success"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if self.path == "/wall/oauthlogin2":
                    self.send_response(302)
                    self.send_header("Location", "/cas/login?service=x")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path.startswith("/cas/login"):
                    html = b"<html><body>login wall</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)
                    return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        server, port = start_mock_server(Handler)
        try:
            with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
                tok, cookie = capture_mod.silent_reauth_from_profile(
                    f"http://127.0.0.1:{port}/silent/oauthlogin2",
                    timeout=10.0,
                    profile_dir_override=Path(td1),
                )
                self.assertEqual(tok, fresh_tok)
                self.assertIsNotNone(cookie)
                self.assertIn("test_sess=ok", cookie)

                tok_wall, cookie_wall = capture_mod.silent_reauth_from_profile(
                    f"http://127.0.0.1:{port}/wall/oauthlogin2",
                    timeout=10.0,
                    profile_dir_override=Path(td2),
                )
                self.assertIsNone(tok_wall)
                self.assertIsNone(cookie_wall)
        finally:
            server.shutdown()
            server.server_close()

    def test_browser_click_with_confirm_dialog_and_hybrid_fallback(self) -> None:
        fixture = make_live_schema_fixture()
        course = fixture["data"]["showKclist"][0]
        target = make_target(course)
        state = {"save_called": 0, "confirm_clicked": 0}
        html_page = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>student-select-course</title></head>
<body>
<table><tbody>
  <tr>
    <td>{course["kcbh"]}</td>
    <td>{course["kth"]}</td>
    <td>{course["ktmc_name"]}</td>
    <td><button class="el-button" onclick="openBox()">选课</button></td>
  </tr>
</tbody></table>
<div id="modal" class="el-message-box__wrapper" style="display:none;position:fixed;inset:0;width:400px;height:200px;">
  <div class="el-message-box__btns">
    <button class="el-button el-button--primary" onclick="confirmSelect()">确定</button>
  </div>
</div>
<div id="toast" class="el-message__content" style="display:none;"></div>
<script>
function openBox() {{
  document.getElementById('modal').style.display = 'block';
}}
async function confirmSelect() {{
  document.getElementById('modal').style.display = 'none';
  await fetch('/saveStuXkByRmdx', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{ id: '{course["id"]}', confirmed: true }})
  }});
  const t = document.getElementById('toast');
  t.textContent = '已选成功';
  t.style.display = 'block';
}}
</script>
</body></html>"""

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_GET(self):
                raw = html_page.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if "findKcInfoByflByRmdx" in self.path:
                    resp = copy.deepcopy(fixture)
                    resp["data"]["showKclist"][0]["xkrs"] = 49
                    self._send(200, resp)
                    return
                if "saveStuXkByRmdx" in self.path:
                    if body.get("confirmed"):
                        state["save_called"] += 1
                        state["confirm_clicked"] += 1
                        self._send(200, {"errorCode": "success", "errorMessage": "success", "data": None})
                    else:
                        # Force API path to return unknown so hybrid falls back to click!
                        self._send(200, {"errorCode": "custom.api.fallback", "errorMessage": "need ui"})
                    return
                self._send(404, {})

            def _send(self, code: int, obj: dict) -> None:
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server, port = start_mock_server(Handler)
        browser = None
        td = tempfile.mkdtemp()
        try:
            tmp = Path(td)
            browser = launch_browser(
                f"http://127.0.0.1:{port}/student-select-course.html",
                headless=True,
                profile_dir_override=tmp / "prof",
            )
            time.sleep(0.8)

            # Direct click mode test
            clicker = BrowserClickSubmitter(browser.debugger_port)
            res = clicker.submit_sync(target)
            self.assertIs(res.status, SubmitResult.SUCCESS, f"click failed: {res}")
            self.assertEqual(state["confirm_clicked"], 1)

            # Hybrid fallback via CourseRunner
            tstore = TargetStore(tmp / "targets.json")
            tstore.add(target)
            list_tpl = QueryTemplate(f"http://127.0.0.1:{port}/findKcInfoByflByRmdx", "{}", {"Content-Type": "application/json", "TOKEN": "t"})
            save_tpl = QueryTemplate(f"http://127.0.0.1:{port}/saveStuXkByRmdx", "", {"Content-Type": "application/json", "TOKEN": "t"})
            client = BrowserSessionCourseClient(QuerySession({"1": list_tpl}, save_tpl))
            cfg = RunConfig(
                query_interval_seconds=0.05,
                max_submit_attempts=2,
                schedule_mode=ScheduleMode.ALWAYS.value,
                auto_renew_token=False,
                submit_mode="hybrid",
                cdp_port=browser.debugger_port,
            )
            runner = CourseRunner(client, tstore, cfg, status_path=tmp / "status.json", stats_path=tmp / "stats.json")
            asyncio.run(runner.run([target]))
            client.close()

            self.assertEqual(state["confirm_clicked"], 2)
            self.assertEqual(tstore.list(), [])
        finally:
            if browser is not None:
                browser.close()
            server.shutdown()
            server.server_close()
            import shutil
            shutil.rmtree(td, ignore_errors=True)


class ObserverAndAnalyzerTests(unittest.TestCase):
    def test_observer_discovery_diff_and_analyzer(self) -> None:
        fixture = make_live_schema_fixture()
        state = {"save_called": 0, "discover_called": 0, "poll_by_cat": {}}

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                if "saveStuXkByRmdx" in self.path:
                    state["save_called"] += 1
                    self._send(200, {"errorCode": "success"})
                    return
                if "findXsxkjdByOne" in self.path:
                    state["discover_called"] += 1
                    self._send(
                        200,
                        {
                            "errorCode": "success",
                            "errorMessage": "success",
                            "data": {
                                "xfyqMap": {
                                    "xkgl011011List": [
                                        {
                                            "xklbbh": "16",
                                            "xkgl011021List": [
                                                {"kclbcode": "1", "kclb_name": "思政", "ms": 1, "sfxkcode": "1"},
                                                {"kclbcode": "2", "kclb_name": "通识", "ms": 2, "sfxkcode": "1"},
                                                {"kclbcode": "9", "kclb_name": "禁用类", "ms": 0, "sfxkcode": "0"},
                                            ],
                                        }
                                    ]
                                },
                                "kclbMap": {
                                    "2": [{"xxklbcode": "201", "xxklb_name": "人文"}]
                                },
                            },
                        },
                    )
                    return
                if "findKcInfoByflByRmdx" in self.path:
                    body = json.loads(raw or "{}")
                    cat = str(body.get("kclbCodeMapper") or "")
                    sub = str(body.get("xxklbcode") or "")
                    key = f"{cat}:{sub}" if sub else cat
                    idx = state["poll_by_cat"].get(key, 0) + 1
                    state["poll_by_cat"][key] = idx
                    resp = copy.deepcopy(fixture)
                    if key == "1":
                        if idx == 1:
                            # baseline: course0 full (50/50), course1 open (30/40)
                            resp["data"]["showKclist"][0]["xkrs"] = 50
                            resp["data"]["showKclist"][1]["xkrs"] = 30
                        elif idx == 2:
                            # course0 full_to_open (49/50), course1 open_drop (29/40) -> batch=2
                            resp["data"]["showKclist"][0]["xkrs"] = 49
                            resp["data"]["showKclist"][1]["xkrs"] = 29
                        elif idx == 3:
                            # course0 open_to_full (50/50), course1 capacity_up (29/45)
                            resp["data"]["showKclist"][0]["xkrs"] = 50
                            resp["data"]["showKclist"][1]["xxrs"] = 45
                    self._send(200, resp)
                    return
                self._send(404, {})

            def _send(self, code: int, obj: dict) -> None:
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server, port = start_mock_server(Handler)
        try:
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                events_path = tmp / "release-events.jsonl"
                status_path = tmp / "observer-status.json"
                base_tpl = QueryTemplate(
                    f"http://127.0.0.1:{port}/resService/jwxtpt/v1/xsd/stuCourseCenterController/findKcInfoByflByRmdx",
                    json.dumps(
                        {
                            "jczy013id": "2026-2027-2",
                            "xkfl": [],
                            "xklbbh": "16",
                            "xkgl017id": "c13528fd0000WH",
                            "xkgl019id": "c13529590000WJ",
                            "bllsZyId": "00000001",
                            "kclbCodeMapper": "1",
                            "page": {"pageIndex": 0, "pageSize": 0, "conditions": ""},
                        }
                    ),
                    {"Content-Type": "application/json", "TOKEN": "obs-tok"},
                )
                qs = QuerySession({"1": base_tpl}, None)
                client = BrowserSessionCourseClient(qs)
                cfg = ObserverConfig(
                    interval_seconds=0.05,
                    global_requests_per_second=50,
                    discover_categories=True,
                    auto_renew_token=False,
                )
                cats = asyncio.run(build_observed_categories(client, qs, cfg))
                self.assertEqual([c.key for c in cats], ["1", "2:201"])
                self.assertEqual(state["discover_called"], 1)

                observer = CourseReleaseObserver(
                    client, cats, cfg, events_path=events_path, status_path=status_path
                )
                # Run exactly 3 sweeps
                async def run_three() -> None:
                    task = asyncio.create_task(observer.run())
                    deadline = time.monotonic() + 5.0
                    while state["poll_by_cat"].get("1", 0) < 3 and time.monotonic() < deadline:
                        await asyncio.sleep(0.05)
                    observer.stop_event.set()
                    await task

                asyncio.run(run_three())
                client.close()

                self.assertEqual(state["save_called"], 0)
                records = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
                baselines = [r for r in records if r["event"] == "baseline_loaded"]
                changes = [r for r in records if r["event"] == "seat_change"]
                self.assertEqual(len(baselines), 2)
                kinds = [c["kind"] for c in changes]
                self.assertIn("full_to_open", kinds)
                self.assertIn("open_drop", kinds)
                self.assertIn("open_to_full", kinds)
                self.assertIn("capacity_up", kinds)
                f2o = next(c for c in changes if c["kind"] == "full_to_open")
                self.assertEqual(f2o["batch_size_in_poll"], 2)
                self.assertEqual(f2o["server_check_time"], "2026-12-24 10:40:00")

                summary = analyze_events(events_path)
                self.assertEqual(summary["total_change_events"], 4)
                self.assertEqual(summary["full_to_open_boundary"]["count"], 1)
                self.assertEqual(summary["open_drop_control_boundary"]["count"], 1)
                report = format_report(summary)
                self.assertIn("课程放号规律统计报告", report)
                self.assertEqual(main_mod.main(["analyze", "--file", str(events_path)]), 0)
                self.assertEqual(main_mod.main(["analyze", "--file", str(events_path), "--json"]), 0)
        finally:
            server.shutdown()
            server.server_close()

    def test_bootstrap_payload_construction(self) -> None:
        sksj = parse_kbinfo_to_sksj(
            "1-16@1,2,3,4@30304@303,304@教三3405@1000@1130@1@中关村校区@id@楼~"
        )
        self.assertEqual(len(sksj), 1)
        self.assertEqual(sksj[0]["xq"], "3")
        self.assertEqual(sksj[0]["kssj"], 1000)
        self.assertEqual(sksj[0]["jssj"], 1130)
        self.assertIn("星期三", sksj[0]["name"])

        course = make_live_schema_fixture()["data"]["showKclist"][0]
        course["kbinfo"] = "1-16@1,2@30304@303,304@教三3405@1000@1130@1@中关村校区@id@楼~"
        zxxk_data = {
            "isTqxd": "0",
            "xkkzMap": {"xkcscode7": "0", "xkfs_name": "3", "xkfscode": "21", "xkcscode23": "0", "xkgl017id": "c13528fd0000WH"},
        }
        save_payload = build_save_payload(
            course,
            zxxk_data,
            jczy013id="2026-2027-2",
            xkgl017id="c13528fd0000WH",
            xkgl019id="c13529590000WJ",
            xklbbh="16",
            blls_zy_id="00000001",
            kclb_mapper="1",
        )
        target = CourseTarget.from_payload(save_payload)
        self.assertEqual(target.teaching_class_id, course["id"])
        self.assertEqual(target.semester_id, "2026-2027-2")
        self.assertEqual(save_payload["skls_name"]["name"], [course["skls_name"]])
        self.assertEqual(len(save_payload["sksj"]), 1)
        seed = make_seed_session(make_fake_jwt(int(time.time()) + 3600), "a=b")
        self.assertIsNotNone(seed.template_for(target))
        self.assertIsNotNone(seed.submit_template)

    def test_subcategory_template_disambiguation(self) -> None:
        tok = make_fake_jwt(int(time.time()) + 3600)
        t_sub_a = QueryTemplate("https://jw.ruc.edu.cn/a", '{"kclbCodeMapper":"5","xxklbcode":"subA"}', {"TOKEN": tok})
        t_sub_b = QueryTemplate("https://jw.ruc.edu.cn/b", '{"kclbCodeMapper":"5","xxklbcode":"subB"}', {"TOKEN": tok})
        t_legacy = QueryTemplate("https://jw.ruc.edu.cn/legacy", '{"kclbCodeMapper":"5"}', {"TOKEN": tok})

        qs = QuerySession({"5:subA": t_sub_a, "5:subB": t_sub_b}, None)
        target_a = CourseTarget.from_payload(
            {"id": "101", "jczy013id": "2026-2027-2", "kclbMapper": "5", "xxklbcode": "subA"}
        )
        target_b = CourseTarget.from_payload(
            {"id": "102", "jczy013id": "2026-2027-2", "kclbMapper": "5", "xxklbcode": "subB"}
        )
        self.assertEqual(qs.category_for(target_a), "5:subA")
        self.assertEqual(qs.category_for(target_b), "5:subB")
        self.assertIs(qs.template_for(target_a), t_sub_a)
        self.assertIs(qs.template_for(target_b), t_sub_b)

        # Backwards compatibility fallback when legacy session only has base code "5"
        qs_legacy = QuerySession({"5": t_legacy}, None)
        self.assertIs(qs_legacy.template_for(target_a), t_legacy)

    def test_bootstrap_search_by_course_codes(self) -> None:
        self.assertEqual(parse_codes(["21114947, 00410448089", "21114947", "  ABC123  "]), ("21114947", "00410448089", "ABC123"))

        fixture = make_live_schema_fixture()
        sub_course = {
            "id": "00999900001",
            "kth": "2627299990001001",
            "kcbh": "99990001",
            "kcmc_name": "子分类通识课",
            "ktmc_name": "子分类通识课-01班",
            "kclbcode": "5",
            "kclbMapper": "5",
            "skls_name": "教师丙",
            "xkrs": 30,
            "xxrs": 30,
            "xktgrs": 30,
            "zxf": 2,
            "zxs": 32,
            "kkdwbh": "120200",
            "kkdwid": "c134fffd0000WI",
            "kkdw_name": "通识学院",
            "xq_name": "中关村校区",
            "falb": "1",
        }
        sub_course_b = copy.deepcopy(sub_course)
        sub_course_b.update(
            {
                "id": "00999900002",
                "kth": "2627299990002001",
                "kcbh": "99990002",
                "kcmc_name": "另一子分类课",
                "ktmc_name": "另一子分类课-01班",
            }
        )

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                if "findZxxkByEntry" in self.path:
                    self._send(
                        200,
                        {
                            "errorCode": "success",
                            "data": {
                                "bllsList": [{"jczy005id": "00000001"}],
                                "showXklbList": [{"xklbbh": "16"}],
                                "isTqxd": "0",
                                "xkkzMap": {
                                    "xkcscode7": "0",
                                    "xkfs_name": "3",
                                    "xkfscode": "21",
                                    "xkcscode23": "0",
                                    "xkgl017id": "c13528fd0000WH",
                                },
                            },
                        },
                    )
                    return
                if "findXsxkjdByOne" in self.path:
                    self._send(
                        200,
                        {
                            "errorCode": "success",
                            "data": {
                                "xfyqMap": {
                                    "xkgl011011List": [
                                        {
                                            "xklbbh": "16",
                                            "xkgl011021List": [
                                                {"kclbcode": "1", "kclb_name": "思政", "ms": 1, "sfxkcode": "1"},
                                                {"kclbcode": "5", "kclb_name": "通识核心课", "ms": 2, "sfxkcode": "1"},
                                            ],
                                        }
                                    ]
                                },
                                "kclbMap": {
                                    "5": [
                                        {"xxklbcode": "subA", "xxklb_name": "科学与技术"},
                                        {"xxklbcode": "subB", "xxklb_name": "世界与中国"},
                                    ]
                                },
                            },
                        },
                    )
                    return
                if "findKcInfoByflByRmdx" in self.path:
                    body = json.loads(raw or "{}")
                    cat = str(body.get("kclbCodeMapper") or "")
                    sub = str(body.get("xxklbcode") or "")
                    resp = copy.deepcopy(fixture)
                    if cat == "5" and sub == "subA":
                        resp["data"]["showKclist"] = [sub_course]
                    elif cat == "5" and sub == "subB":
                        resp["data"]["showKclist"] = [sub_course_b]
                    self._send(200, resp)
                    return
                self._send(404, {})

            def _send(self, code: int, obj: dict) -> None:
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server, port = start_mock_server(Handler)
        try:
            seed = make_seed_session(make_fake_jwt(int(time.time()) + 3600), origin=f"http://127.0.0.1:{port}")
            client = BrowserSessionCourseClient(seed)
            try:
                res = asyncio.run(
                    bootstrap_session_and_search(
                        client,
                        course_codes=("21114947", "2627299990001001", "00999900002", "NOT_EXIST"),
                    )
                )
            finally:
                client.close()

            qs = res["query_session"]
            self.assertIn("1", qs.templates)
            self.assertIn("5:subA", qs.templates)
            self.assertIn("5:subB", qs.templates)
            self.assertEqual(res["unmatched_codes"], ["NOT_EXIST"])
            matched_ids = [t.teaching_class_id for t, _info in res["matches"]]
            self.assertEqual(matched_ids, ["00410445838", "00999900001", "00999900002"])
            # Ensure sub-category target resolves to the exact sub-category template
            target_sub_a = next(t for t, _ in res["matches"] if t.teaching_class_id == "00999900001")
            target_sub_b = next(t for t, _ in res["matches"] if t.teaching_class_id == "00999900002")
            self.assertIs(qs.template_for(target_sub_a), qs.templates["5:subA"])
            self.assertIs(qs.template_for(target_sub_b), qs.templates["5:subB"])
            self.assertEqual(target_sub_a.payload.get("xxklbcode"), "subA")
            self.assertNotIn("kth", target_sub_a.payload)
        finally:
            server.shutdown()
            server.server_close()

    def test_watch_targets_hot_reload(self) -> None:
        fixture = make_live_schema_fixture()
        sub_course = copy.deepcopy(fixture["data"]["showKclist"][0])
        sub_course.update({"id": "00888800001", "kcbh": "88880001", "kclbcode": "5", "kclbMapper": "5", "xkrs": 49, "xxrs": 50})
        sub_payload = {
            "id": "00888800001",
            "jczy013id": "2026-2027-2",
            "kcbh": "88880001",
            "kcmc_name": "热重载测试课",
            "ktmc_name": "热重载测试课-01班",
            "kclb": "5",
            "kclbMapper": "5",
            "xxklbcode": "subA",
            "xklbbh": "16",
            "xkgl017id": "c13528fd0000WH",
            "xkgl019id": "c13529590000WJ",
            "bllsZyId": "00000001",
            "skls_name": {"name": ["教师丁"]},
        }
        target_sub = CourseTarget.from_payload(sub_payload)
        state = {"saved_ids": []}

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                body = json.loads(raw or "{}")
                if "findKcInfoByflByRmdx" in self.path:
                    resp = copy.deepcopy(fixture)
                    if body.get("kclbCodeMapper") == "5" and body.get("xxklbcode") == "subA":
                        resp["data"]["showKclist"] = [sub_course]
                    self._send(200, resp)
                    return
                if "saveStuXkByRmdx" in self.path:
                    state["saved_ids"].append(body.get("id"))
                    self._send(200, {"errorCode": "success", "errorMessage": "success", "data": None})
                    return
                self._send(404, {})

            def _send(self, code: int, obj: dict) -> None:
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server, port = start_mock_server(Handler)
        try:
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                tstore = TargetStore(tmp / "targets.json")
                qstore = QuerySessionStore(tmp / "query-session.json")
                status_path = tmp / "status.json"
                base_tpl = QueryTemplate(
                    f"http://127.0.0.1:{port}/findKcInfoByflByRmdx",
                    json.dumps({"kclbCodeMapper": "1"}),
                    {"Content-Type": "application/json", "TOKEN": "tok"},
                )
                save_tpl = QueryTemplate(
                    f"http://127.0.0.1:{port}/saveStuXkByRmdx",
                    "",
                    {"Content-Type": "application/json", "TOKEN": "tok"},
                )
                qs_initial = QuerySession({"1": base_tpl}, save_tpl)
                qstore.save(qs_initial)

                client = BrowserSessionCourseClient(qs_initial)
                cfg = RunConfig(
                    query_interval_seconds=0.05,
                    global_requests_per_second=50,
                    schedule_mode=ScheduleMode.ALWAYS.value,
                    auto_renew_token=False,
                    watch_targets=True,
                )
                runner = CourseRunner(
                    client, tstore, cfg, session_store=qstore, status_path=status_path, stats_path=tmp / "stats.json"
                )

                async def run_scenario() -> None:
                    task = asyncio.create_task(runner.run([]))
                    # Wait until daemon enters idle
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        if status_path.exists():
                            hb = json.loads(status_path.read_text(encoding="utf-8"))
                            if hb.get("state") == "idle":
                                break
                        await asyncio.sleep(0.05)
                    # Now add sub-category template and new target while running
                    time.sleep(0.05)
                    sub_tpl = QueryTemplate(
                        f"http://127.0.0.1:{port}/findKcInfoByflByRmdx",
                        json.dumps({"kclbCodeMapper": "5", "xxklbcode": "subA"}),
                        {"Content-Type": "application/json", "TOKEN": "tok"},
                    )
                    qstore.save(QuerySession({"1": base_tpl, "5:subA": sub_tpl}, save_tpl))
                    tstore.add(target_sub)
                    # Wait for hot reload + snipe
                    deadline2 = time.monotonic() + 6.0
                    while not state["saved_ids"] and time.monotonic() < deadline2:
                        await asyncio.sleep(0.1)
                    runner.stop_event.set()
                    await task

                asyncio.run(run_scenario())
                client.close()
                self.assertEqual(state["saved_ids"], ["00888800001"])
                self.assertEqual(tstore.list(), [])
        finally:
            server.shutdown()
            server.server_close()


class ConfigGuiAndExtensionTests(unittest.TestCase):
    def test_config_store_and_feature_toggles(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cstore = ConfigStore(Path(td) / "config.json")
            cfg = cstore.load()
            self.assertTrue(cfg.features.enable_selector)
            self.assertFalse(cfg.features.enable_dry_run)

            updated = cfg.set_dotted("features.enable_dry_run", "true").set_dotted(
                "enabled_extensions", "desktop_beep, csv_exporter"
            ).set_dotted("schedule_mode", "always")
            cstore.save(updated)
            reloaded = cstore.load()
            self.assertTrue(reloaded.features.enable_dry_run)
            self.assertEqual(reloaded.enabled_extensions, ["desktop_beep", "csv_exporter"])
            self.assertEqual(reloaded.schedule_mode, "always")
            self.assertTrue(reloaded.to_run_config().dry_run)
            self.assertEqual(reloaded.to_run_config().schedule_mode, "always")
            self.assertEqual(reloaded.to_observer_config().interval_seconds, 4.0)

            patched = reloaded.merge_patch({"features": {"enable_burst": False}, "burst_count": 5})
            self.assertEqual(patched.to_run_config().strategy, "safe")
            self.assertEqual(patched.burst_count, 5)
            with self.assertRaises(ValueError):
                patched.merge_patch({"unknown_key": 1})

    def test_extension_manager_isolation_and_csv_exporter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ext_dir = tmp / "exts"
            ext_dir.mkdir()
            (ext_dir / "bad_ext.py").write_text(
                'EXTENSION_INFO = {"name": "bad_ext", "description": "boom"}\n'
                'def on_seat_change(payload):\n'
                '    raise RuntimeError("intentional failure")\n',
                encoding="utf-8",
            )
            csv_path = tmp / "seat-changes.csv"
            old_env = os.environ.get("RUC_CSV_EXPORT_PATH")
            os.environ["RUC_CSV_EXPORT_PATH"] = str(csv_path)
            try:
                mgr = ExtensionManager(
                    ["bad_ext", "csv_exporter"],
                    enabled=True,
                    search_dirs=(("builtin", ROOT / "extensions"), ("user", ext_dir)),
                )
                names = {item["name"] for item in mgr.list_available()}
                self.assertIn("csv_exporter", names)
                self.assertIn("bad_ext", names)
                asyncio.run(
                    mgr.emit(
                        "on_seat_change",
                        {
                            "ts_local_iso": "2026-12-24T12:00:00+08:00",
                            "kind": "full_to_open",
                            "category_label": "测试分类",
                            "kcbh": "00001111",
                            "kth": "00001111001",
                            "kcmc_name": "测试课",
                            "ktmc_name": "测试课01",
                            "prev_xkrs": 30,
                            "xkrs": 29,
                            "prev_xxrs": 30,
                            "xxrs": 30,
                            "surplus": 1,
                            "mod_300_sec": 5,
                            "batch_size_in_poll": 1,
                            "server_check_time": "2026-12-24 12:00:05",
                        },
                    )
                )
                self.assertTrue(csv_path.exists())
                content = csv_path.read_text(encoding="utf-8-sig")
                self.assertIn("full_to_open", content)
                self.assertIn("00001111", content)
            finally:
                if old_env is None:
                    os.environ.pop("RUC_CSV_EXPORT_PATH", None)
                else:
                    os.environ["RUC_CSV_EXPORT_PATH"] = old_env

    def test_keep_awake_context_manager(self) -> None:
        with KeepAwake(enabled=True) as ka:
            if KeepAwake.is_supported():
                self.assertTrue(ka.active)
        self.assertFalse(ka.active)

    def test_gui_server_csrf_endpoints_and_no_secret_leak(self) -> None:
        import urllib.error
        import urllib.request

        secret_tok = make_fake_jwt(int(time.time()) + 7200, sid="secret-gui-test")
        secret_cookie = "SECRET_COOKIE_VALUE_DO_NOT_LEAK=xyz"
        fixture = make_live_schema_fixture()
        t1 = make_target(fixture["data"]["showKclist"][0])

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tstore = TargetStore(tmp / "targets.json")
            qstore = QuerySessionStore(tmp / "query-session.json")
            cstore = ConfigStore(tmp / "config.json")
            log_path = tmp / "run.log"
            events_path = tmp / "events.jsonl"
            log_path.write_text(
                f"2026-12-24 12:00:00 INFO normal log line\n"
                f"2026-12-24 12:00:01 DEBUG Cookie: {secret_cookie}\n",
                encoding="utf-8",
            )
            tstore.add(t1)
            tpl = QueryTemplate(
                "https://jw.ruc.edu.cn/resService/test",
                "{}",
                {"TOKEN": secret_tok, "Cookie": secret_cookie},
            )
            qstore.save(QuerySession({"1": tpl}, tpl))

            ctrl = GuiController(
                target_store=tstore,
                session_store=qstore,
                config_store=cstore,
                status_path=tmp / "status.json",
                observer_status_path=tmp / "obs-status.json",
                events_path=events_path,
                log_path=log_path,
            )
            server, _ctrl, csrf = create_gui_server("127.0.0.1", 0, controller=ctrl)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            try:
                # 1. GET / returns HTML with CSRF token and zero secret leak
                html = urllib.request.urlopen(f"{base}/", timeout=5).read().decode("utf-8")
                self.assertIn("__GUI_TOKEN__", html)
                self.assertNotIn(secret_tok, html)
                self.assertNotIn(secret_cookie, html)

                # 2. GET /api/overview returns sanitized session & targets
                ov_raw = urllib.request.urlopen(f"{base}/api/overview", timeout=5).read().decode("utf-8")
                self.assertNotIn(secret_tok, ov_raw)
                self.assertNotIn(secret_cookie, ov_raw)
                ov = json.loads(ov_raw)
                self.assertTrue(ov["session"]["present"])
                self.assertEqual(len(ov["targets"]), 1)

                # 3. POST /api/config without CSRF MUST fail 403
                req_no_csrf = urllib.request.Request(
                    f"{base}/api/config",
                    data=json.dumps({"features": {"enable_dry_run": True}}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_no_csrf, timeout=5)
                self.assertEqual(ctx.exception.code, 403)

                # 4. POST /api/config WITH CSRF succeeds and persists
                req_ok = urllib.request.Request(
                    f"{base}/api/config",
                    data=json.dumps({"features": {"enable_dry_run": True}}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-GUI-Token": csrf},
                    method="POST",
                )
                resp_ok = json.loads(urllib.request.urlopen(req_ok, timeout=5).read().decode("utf-8"))
                self.assertTrue(resp_ok["ok"])
                self.assertTrue(cstore.load().features.enable_dry_run)

                # 5. GET /api/analyze and /api/logs (redacted)
                ana = json.loads(urllib.request.urlopen(f"{base}/api/analyze", timeout=5).read().decode("utf-8"))
                self.assertEqual(ana["total_change_events"], 0)
                logs_raw = urllib.request.urlopen(f"{base}/api/logs", timeout=5).read().decode("utf-8")
                self.assertNotIn(secret_cookie, logs_raw)
                self.assertIn("normal log line", logs_raw)

                # 6. DELETE /api/targets/1 WITH CSRF deletes target
                req_del = urllib.request.Request(
                    f"{base}/api/targets/1",
                    headers={"X-GUI-Token": csrf},
                    method="DELETE",
                )
                resp_del = json.loads(urllib.request.urlopen(req_del, timeout=5).read().decode("utf-8"))
                self.assertTrue(resp_del["ok"])
                self.assertEqual(tstore.list(), [])
            finally:
                ctrl.shutdown()
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
