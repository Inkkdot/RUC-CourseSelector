"""零依赖 Webhook 通知器（支持通用 JSON、飞书、钉钉、Bark）。"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen


class Notifier:
    """异步发送运维事件通知；失败仅记录警告，绝不阻断抢课主流程。"""

    def __init__(
        self,
        webhook_url: str | None = None,
        *,
        timeout: float = 5.0,
        logger: logging.Logger | None = None,
    ) -> None:
        self.webhook_url = webhook_url.strip() if webhook_url else None
        self.timeout = timeout
        self.logger = logger or logging.getLogger(__name__)

    @property
    def enabled(self) -> bool:
        return bool(self.webhook_url)

    async def notify(self, event: str, title: str, message: str) -> bool:
        if not self.webhook_url:
            return False
        try:
            return await asyncio.to_thread(self._send_sync, event, title, message)
        except Exception as error:
            self.logger.warning("通知发送失败（%s）：%s", event, error)
            return False

    def _build_request(self, event: str, title: str, message: str) -> Request:
        assert self.webhook_url is not None
        url = self.webhook_url
        parsed = urlsplit(url)
        host = parsed.netloc.lower()
        text = f"[{title}] {message}"

        if "{title}" in url or "{body}" in url:
            formatted_url = url.replace("{title}", quote(title, safe="")).replace(
                "{body}", quote(message, safe="")
            )
            return Request(formatted_url, method="GET")

        payload: dict[str, Any]
        if "open.feishu.cn" in host or "open.larksuite.com" in host:
            payload = {"msg_type": "text", "content": {"text": text}}
        elif "oapi.dingtalk.com" in host:
            payload = {"msgtype": "text", "text": {"content": text}}
        elif "bark" in host or "api.day.app" in host:
            payload = {"title": title, "body": message, "group": "RUC-CourseSelector"}
        else:
            payload = {
                "event": event,
                "title": title,
                "message": message,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return Request(
            url,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )

    def _send_sync(self, event: str, title: str, message: str) -> bool:
        request = self._build_request(event, title, message)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return 200 <= response.status < 300
        except HTTPError as error:
            self.logger.warning("通知端点返回 HTTP %s（%s）", error.code, event)
            return False
        except URLError as error:
            self.logger.warning("通知端点不可达（%s）：%s", event, error.reason)
            return False
