"""浏览器 CDP 点击提交器（自动点击「选课」+ ElementUI「确认选课?」弹窗「确定」）。"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from urllib.request import urlopen

from websocket import WebSocketException, WebSocketTimeoutException, create_connection

from .client import SubmissionResult, _classify_submit_error
from .models import CourseTarget, SubmitResult


def _find_page_ws_url(cdp_port: int, *, url_hint: str = "student-select-course") -> str:
    with urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=5.0) as resp:
        targets = json.loads(resp.read().decode("utf-8"))
    if not isinstance(targets, list):
        raise RuntimeError("CDP /json/list 返回格式异常。")
    pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    if not pages:
        raise RuntimeError(f"CDP 端口 {cdp_port} 未找到可用页面标签。")
    for page in pages:
        if url_hint in str(page.get("url") or ""):
            return str(page["webSocketDebuggerUrl"])
    return str(pages[0]["webSocketDebuggerUrl"])


def _build_click_js(
    *,
    kth: str,
    kcbh: str,
    class_name: str,
    course_name: str,
    confirm_timeout_ms: int = 4000,
    toast_timeout_ms: int = 4000,
) -> str:
    params = json.dumps(
        {
            "kth": kth,
            "kcbh": kcbh,
            "className": class_name,
            "courseName": course_name,
            "confirmTimeoutMs": confirm_timeout_ms,
            "toastTimeoutMs": toast_timeout_ms,
        },
        ensure_ascii=False,
    )
    return f"""(async () => {{
  const p = {params};
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const loc = String(location.href || "").toLowerCase();
  if (loc.includes("cas.ruc.edu.cn") || loc.includes("my.ruc.edu.cn/commoncallback") || loc.includes("oauthlogin")) {{
    return {{ status: "login_wall", message: "当前页面处于登录墙/SSO 跳转页" }};
  }}
  const isVisible = (el) => {{
    if (!el) return false;
    const st = getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) === 0) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }};

  const rows = Array.from(document.querySelectorAll("tbody tr, table tr"));
  const needles = [p.kth, p.className, p.kcbh, p.courseName].filter(Boolean);
  let targetRow = null;
  for (const needle of needles) {{
    targetRow = rows.find(r => (r.innerText || "").includes(needle) && r.querySelector("button"));
    if (targetRow) break;
  }}
  if (!targetRow) {{
    return {{ status: "row_not_found", message: "页面表格中未找到目标课程行" }};
  }}

  const btns = Array.from(targetRow.querySelectorAll("button, .el-button"));
  const selectBtn = btns.find(b => /选课|select/i.test(b.innerText || "")) || btns[btns.length - 1];
  if (!selectBtn || selectBtn.disabled) {{
    return {{ status: "button_unavailable", message: "未找到可点击的选课按钮" }};
  }}

  selectBtn.click();

  // 等待 ElementUI 「确认选课?」弹窗出现并自动点击「确定」
  let confirmed = false;
  const confirmDeadline = Date.now() + p.confirmTimeoutMs;
  while (Date.now() < confirmDeadline) {{
    const boxes = Array.from(document.querySelectorAll(".el-message-box__wrapper")).filter(isVisible);
    if (boxes.length > 0) {{
      const box = boxes[boxes.length - 1];
      const okBtn =
        box.querySelector(".el-message-box__btns .el-button--primary") ||
        Array.from(box.querySelectorAll("button")).find(b => /确定|确认|confirm|ok/i.test(b.innerText || ""));
      if (okBtn && !okBtn.disabled) {{
        okBtn.click();
        confirmed = true;
        break;
      }}
    }}
    await sleep(60);
  }}

  // 短暂等待前端 Toast 结果提示
  let toastText = "";
  const toastDeadline = Date.now() + p.toastTimeoutMs;
  while (Date.now() < toastDeadline) {{
    const toasts = Array.from(document.querySelectorAll(".el-message__content, [role='alert']")).filter(isVisible);
    if (toasts.length > 0) {{
      toastText = (toasts[toasts.length - 1].innerText || "").trim();
      if (toastText) break;
    }}
    await sleep(80);
  }}

  return {{ status: "clicked", confirmed, toast: toastText }};
}})()"""


class BrowserClickSubmitter:
    """复用已有 Chrome/Edge CDP 端口，模拟点击选课并自动确认弹窗。"""

    def __init__(
        self,
        cdp_port: int,
        *,
        confirm_timeout_ms: int = 4000,
        toast_timeout_ms: int = 4000,
    ) -> None:
        self.cdp_port = int(cdp_port)
        self.confirm_timeout_ms = confirm_timeout_ms
        self.toast_timeout_ms = toast_timeout_ms

    def submit_sync(self, target: CourseTarget) -> SubmissionResult:
        ws_url = _find_page_ws_url(self.cdp_port)
        ws = create_connection(ws_url, timeout=5.0)
        ws.settimeout(0.5)
        msg_id = 0

        def _send(method: str, params: dict[str, Any] | None = None) -> int:
            nonlocal msg_id
            msg_id += 1
            ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
            return msg_id

        try:
            _send("Network.enable")
            _send("Runtime.enable")
            js = _build_click_js(
                kth=str(target.payload.get("kth") or ""),
                kcbh=str(target.payload.get("kcbh") or ""),
                class_name=target.class_name,
                course_name=target.course_name,
                confirm_timeout_ms=self.confirm_timeout_ms,
                toast_timeout_ms=self.toast_timeout_ms,
            )
            eval_id = _send(
                "Runtime.evaluate",
                {"expression": js, "awaitPromise": True, "returnByValue": True},
            )

            save_request_id: str | None = None
            save_body_id: int | None = None
            save_body_done = False
            save_response: dict[str, Any] | None = None
            eval_result: dict[str, Any] | None = None

            deadline = time.monotonic() + (self.confirm_timeout_ms + self.toast_timeout_ms) / 1000.0 + 4.0
            while time.monotonic() < deadline:
                try:
                    raw = ws.recv()
                except (TimeoutError, WebSocketTimeoutException):
                    if eval_result is not None and (save_request_id is None or save_body_done):
                        break
                    continue
                packet = json.loads(raw)
                method = packet.get("method")
                if method == "Network.responseReceived":
                    params = packet.get("params") or {}
                    resp = params.get("response") or {}
                    if "saveStuXkByRmdx" in str(resp.get("url") or ""):
                        save_request_id = str(params.get("requestId") or "")
                elif method == "Network.loadingFinished":
                    params = packet.get("params") or {}
                    if save_request_id and str(params.get("requestId") or "") == save_request_id and save_body_id is None:
                        save_body_id = _send("Network.getResponseBody", {"requestId": save_request_id})
                elif save_body_id is not None and packet.get("id") == save_body_id:
                    save_body_done = True
                    body_str = str(((packet.get("result") or {}).get("body")) or "")
                    if body_str:
                        try:
                            parsed = json.loads(body_str)
                            if isinstance(parsed, dict):
                                save_response = parsed
                        except json.JSONDecodeError:
                            pass
                elif packet.get("id") == eval_id:
                    eval_result = ((packet.get("result") or {}).get("result") or {}).get("value")
                    if save_request_id is None or save_body_done:
                        break
                    if save_body_id is None:
                        save_body_id = _send("Network.getResponseBody", {"requestId": save_request_id})
                    deadline = min(deadline, time.monotonic() + 2.0)
                if eval_result is not None and save_response is not None:
                    break

            if save_response is not None:
                ec = str(save_response.get("errorCode") or "")
                em = str(save_response.get("errorMessage") or "")
                return SubmissionResult(_classify_submit_error(ec, em), em or ec)

            if not isinstance(eval_result, dict):
                return SubmissionResult(SubmitResult.UNKNOWN, "浏览器点击未返回有效结果。")

            status = str(eval_result.get("status") or "")
            if status == "login_wall":
                return SubmissionResult(SubmitResult.SESSION_EXPIRED, str(eval_result.get("message") or "登录墙"))
            if status != "clicked":
                return SubmissionResult(SubmitResult.UNKNOWN, str(eval_result.get("message") or status))

            toast = str(eval_result.get("toast") or "")
            if "已选成功" in toast or "选课成功" in toast or "successfully" in toast.lower():
                return SubmissionResult(SubmitResult.SUCCESS, toast)
            if toast:
                return SubmissionResult(_classify_submit_error("", toast), toast)
            return SubmissionResult(
                SubmitResult.UNKNOWN,
                f"已点击选课（confirmed={eval_result.get('confirmed')}），但未捕获到响应。",
            )
        except (WebSocketException, OSError, ValueError) as error:
            return SubmissionResult(SubmitResult.UNKNOWN, f"CDP 点击提交异常：{error}")
        finally:
            try:
                ws.close()
            except Exception:
                pass

    async def submit(self, target: CourseTarget) -> SubmissionResult:
        return await asyncio.to_thread(self.submit_sync, target)
