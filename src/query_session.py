"""余量查询所需的浏览器会话与请求模板。"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .models import CourseTarget
from .paths import QUERY_SESSION_PATH, ensure_data_dirs


def parse_jwt_exp(token: str | None) -> int | None:
    """安全解析 JWT 的 exp 时间戳；不输出也不校验签名，失败返回 None。"""
    if not token or not isinstance(token, str):
        return None
    parts = token.strip().split(".")
    if len(parts) != 3:
        return None
    payload_segment = parts[1]
    padded = payload_segment + "=" * ((4 - len(payload_segment) % 4) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    exp = payload.get("exp") if isinstance(payload, dict) else None
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    return int(exp)


@dataclass(frozen=True)
class QueryTemplate:
    """一条由浏览器实际发出的、可安全重放的 JSON POST 模板。"""

    url: str
    body: str
    headers: dict[str, str]

    def with_auth(
        self, *, token: str | None = None, cookie: str | None = None
    ) -> "QueryTemplate":
        updated_headers: dict[str, str] = {}
        replaced_token = False
        replaced_cookie = False
        for name, value in self.headers.items():
            lower = name.lower()
            if token is not None and lower == "token":
                if not replaced_token:
                    updated_headers[name] = token
                    replaced_token = True
                continue
            if cookie is not None and lower == "cookie":
                if not replaced_cookie:
                    updated_headers[name] = cookie
                    replaced_cookie = True
                continue
            updated_headers[name] = value
        if token is not None and not replaced_token:
            updated_headers["TOKEN"] = token
        if cookie is not None and not replaced_cookie:
            updated_headers["Cookie"] = cookie
        return QueryTemplate(self.url, self.body, updated_headers)

    def with_token(self, new_token: str) -> "QueryTemplate":
        return self.with_auth(token=new_token)

    def to_dict(self) -> dict[str, Any]:
        return {"url": self.url, "body": self.body, "headers": self.headers}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "QueryTemplate":
        url = value.get("url")
        body = value.get("body")
        headers = value.get("headers")
        if not isinstance(url, str) or not isinstance(body, str) or not isinstance(headers, dict):
            raise ValueError("查询模板格式不完整。")
        return cls(url, body, {str(name): str(header) for name, header in headers.items()})


@dataclass(frozen=True)
class QuerySession:
    """按课程分类索引的余量查询模板，以及真实选课提交模板。"""

    templates: dict[str, QueryTemplate]
    submit_template: QueryTemplate | None = None

    def category_for(self, target: CourseTarget) -> str | None:
        category = target.payload.get("kclbMapper") or target.payload.get("kclbcode")
        if category is None:
            return None
        sub = str(target.payload.get("xxklbcode") or "").strip()
        return f"{category}:{sub}" if sub else str(category)

    def template_for(self, target: CourseTarget) -> QueryTemplate | None:
        key = self.category_for(target)
        if key is None:
            return None
        template = self.templates.get(key)
        if template is None and ":" in key:
            template = self.templates.get(key.split(":", 1)[0])
        return template

    def primary_token(self) -> str | None:
        candidates: list[QueryTemplate] = []
        if self.submit_template is not None:
            candidates.append(self.submit_template)
        candidates.extend(self.templates.values())
        for template in candidates:
            for name, value in template.headers.items():
                if name.lower() == "token" and value:
                    return value
        return None

    def token_remaining_seconds(self, now: float | None = None) -> float | None:
        exp = parse_jwt_exp(self.primary_token())
        if exp is None:
            return None
        current = time.time() if now is None else now
        return float(exp) - current

    def origin(self) -> str | None:
        sample = self.submit_template or next(iter(self.templates.values()), None)
        if sample is None:
            return None
        parsed = urlsplit(sample.url)
        if not parsed.scheme or not parsed.netloc:
            return None
        return f"{parsed.scheme}://{parsed.netloc}"

    def with_updated_auth(
        self, *, token: str | None = None, cookie: str | None = None
    ) -> "QuerySession":
        return QuerySession(
            {
                category: template.with_auth(token=token, cookie=cookie)
                for category, template in self.templates.items()
            },
            (
                self.submit_template.with_auth(token=token, cookie=cookie)
                if self.submit_template is not None
                else None
            ),
        )

    def with_updated_token(self, new_token: str) -> "QuerySession":
        return self.with_updated_auth(token=new_token)

    def merged_with(self, newer: "QuerySession") -> "QuerySession":
        """以较新的采集结果更新会话，同时保留未再次打开的课程分类。"""
        return QuerySession(
            {**self.templates, **newer.templates},
            newer.submit_template or self.submit_template,
        )

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "templates": {
                category: template.to_dict() for category, template in self.templates.items()
            },
        }
        if self.submit_template is not None:
            result["submit_template"] = self.submit_template.to_dict()
        return result

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "QuerySession":
        templates = value.get("templates")
        if not isinstance(templates, dict):
            raise ValueError("查询会话不含模板。")
        submit_template_data = value.get("submit_template")
        return cls(
            {
                str(category): QueryTemplate.from_dict(template)
                for category, template in templates.items()
                if isinstance(template, dict)
            },
            (
                QueryTemplate.from_dict(submit_template_data)
                if isinstance(submit_template_data, dict)
                else None
            ),
        )


class QuerySessionStore:
    """保存会话凭据和模板到仅当前用户可读的私有文件。"""

    def __init__(self, path: Path = QUERY_SESSION_PATH) -> None:
        self.path = path

    def mtime(self) -> float | None:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return None

    def load(self) -> QuerySession | None:
        if not self.path.exists():
            return None
        return QuerySession.from_dict(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self, session: QuerySession) -> None:
        ensure_data_dirs()
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(session.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        temporary.replace(self.path)
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
