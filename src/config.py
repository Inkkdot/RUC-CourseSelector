"""统一应用配置与功能开关（持久化于 .data/config.json）。"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from .bootstrap import DEFAULT_ENTRY, DEFAULT_SEMESTER, DEFAULT_STAGE
from .models import RunConfig
from .observer import ObserverConfig
from .paths import CONFIG_PATH, ensure_data_dirs
from .schedule import ScheduleMode


def _parse_bool(value: Any, *, field_name: str = "value") -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n"):
        return False
    raise ValueError(f"无法将 {field_name}={value!r} 解析为布尔值（可选 true/false）。")


@dataclass
class FeatureFlags:
    """可视化与 CLI 共用的 11 项功能开关。"""

    enable_selector: bool = True
    enable_observer: bool = False
    enable_auto_renew: bool = True
    enable_profile_reauth: bool = False
    enable_watch_session: bool = True
    enable_watch_targets: bool = True
    enable_burst: bool = True
    enable_dry_run: bool = False
    enable_webhook: bool = False
    enable_keep_awake: bool = False
    enable_plugins: bool = True

    def to_dict(self) -> dict[str, bool]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "FeatureFlags":
        if not isinstance(data, dict):
            return cls()
        kwargs: dict[str, bool] = {}
        for item in fields(cls):
            if item.name in data:
                kwargs[item.name] = _parse_bool(data[item.name], field_name=item.name)
        return cls(**kwargs)


@dataclass
class AppConfig:
    """完整运行配置（命令行参数 > 环境变量 > .data/config.json > 内置默认）。"""

    features: FeatureFlags = field(default_factory=FeatureFlags)
    schedule_mode: str = ScheduleMode.WINDOW_24H_5MIN.value
    query_interval_seconds: float = 1.0
    global_requests_per_second: float = 3.0
    burst_count: int = 3
    burst_interval_seconds: float = 0.25
    max_submit_attempts: int = 3
    submit_mode: str = "api"
    cdp_port: int | None = None
    observer_interval_seconds: float = 4.0
    observer_rps: float = 1.5
    observer_is_fresh: bool = False
    webhook_url: str | None = None
    proxy_url: str | None = None
    semester: str = DEFAULT_SEMESTER
    entry: str = DEFAULT_ENTRY
    stage: str = DEFAULT_STAGE
    enabled_extensions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "features": self.features.to_dict(),
            "schedule_mode": self.schedule_mode,
            "query_interval_seconds": self.query_interval_seconds,
            "global_requests_per_second": self.global_requests_per_second,
            "burst_count": self.burst_count,
            "burst_interval_seconds": self.burst_interval_seconds,
            "max_submit_attempts": self.max_submit_attempts,
            "submit_mode": self.submit_mode,
            "cdp_port": self.cdp_port,
            "observer_interval_seconds": self.observer_interval_seconds,
            "observer_rps": self.observer_rps,
            "observer_is_fresh": self.observer_is_fresh,
            "webhook_url": self.webhook_url,
            "proxy_url": self.proxy_url,
            "semester": self.semester,
            "entry": self.entry,
            "stage": self.stage,
            "enabled_extensions": list(self.enabled_extensions),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "AppConfig":
        if not isinstance(data, dict):
            return cls()
        valid_modes = {m.value for m in ScheduleMode}
        schedule_mode = str(data.get("schedule_mode") or ScheduleMode.WINDOW_24H_5MIN.value)
        if schedule_mode not in valid_modes:
            schedule_mode = ScheduleMode.WINDOW_24H_5MIN.value
        raw_ext = data.get("enabled_extensions")
        enabled_ext = (
            [str(x).strip() for x in raw_ext if str(x).strip()]
            if isinstance(raw_ext, list)
            else []
        )
        webhook_val = data.get("webhook_url")
        proxy_val = data.get("proxy_url")
        submit_mode = str(data.get("submit_mode") or "api").strip().lower()
        if submit_mode not in ("api", "click", "hybrid"):
            submit_mode = "api"
        raw_cdp = data.get("cdp_port")
        cdp_port = int(raw_cdp) if raw_cdp not in (None, "", 0, "0") else None
        return cls(
            features=FeatureFlags.from_dict(data.get("features")),
            schedule_mode=schedule_mode,
            query_interval_seconds=max(0.1, float(data.get("query_interval_seconds", 1.0))),
            global_requests_per_second=max(0.1, float(data.get("global_requests_per_second", 3.0))),
            burst_count=max(1, int(data.get("burst_count", 3))),
            burst_interval_seconds=max(0.05, float(data.get("burst_interval_seconds", 0.25))),
            max_submit_attempts=max(1, int(data.get("max_submit_attempts", 3))),
            submit_mode=submit_mode,
            cdp_port=cdp_port,
            observer_interval_seconds=max(0.5, float(data.get("observer_interval_seconds", 4.0))),
            observer_rps=max(0.1, float(data.get("observer_rps", 1.5))),
            observer_is_fresh=_parse_bool(
                data.get("observer_is_fresh", False), field_name="observer_is_fresh"
            ),
            webhook_url=str(webhook_val).strip() or None if webhook_val else None,
            proxy_url=str(proxy_val).strip() or None if proxy_val else None,
            semester=str(data.get("semester") or DEFAULT_SEMESTER),
            entry=str(data.get("entry") or DEFAULT_ENTRY),
            stage=str(data.get("stage") or DEFAULT_STAGE),
            enabled_extensions=enabled_ext,
        )

    def merge_patch(self, patch: dict[str, Any]) -> "AppConfig":
        """合并部分更新并返回新的 AppConfig（经完整校验）。"""
        merged = self.to_dict()
        for key, value in patch.items():
            if key == "features" and isinstance(value, dict):
                merged["features"].update(value)
            elif key in merged:
                merged[key] = value
            else:
                raise ValueError(f"未知配置项：{key}")
        return AppConfig.from_dict(merged)

    def set_dotted(self, key: str, raw_value: str) -> "AppConfig":
        """支持 `features.enable_dry_run true` 或 `schedule_mode always` 形式更新。"""
        clean_key = key.strip()
        if clean_key.startswith("features."):
            flag = clean_key.split(".", 1)[1]
            if flag not in {f.name for f in fields(FeatureFlags)}:
                raise ValueError(f"未知功能开关：{flag}")
            return self.merge_patch({"features": {flag: _parse_bool(raw_value, field_name=flag)}})
        if clean_key == "enabled_extensions":
            items = [x.strip() for x in raw_value.replace("，", ",").split(",") if x.strip()]
            return self.merge_patch({"enabled_extensions": items})
        if clean_key in ("webhook_url", "proxy_url"):
            val = raw_value.strip()
            return self.merge_patch({clean_key: val or None})
        if clean_key == "observer_is_fresh":
            return self.merge_patch({clean_key: _parse_bool(raw_value, field_name=clean_key)})
        if clean_key in (
            "query_interval_seconds",
            "global_requests_per_second",
            "burst_interval_seconds",
            "observer_interval_seconds",
            "observer_rps",
        ):
            return self.merge_patch({clean_key: float(raw_value)})
        if clean_key in ("burst_count", "max_submit_attempts"):
            return self.merge_patch({clean_key: int(raw_value)})
        if clean_key == "cdp_port":
            val = raw_value.strip()
            return self.merge_patch({"cdp_port": int(val) if val else None})
        return self.merge_patch({clean_key: raw_value})

    def to_run_config(self) -> RunConfig:
        webhook = (
            (os.environ.get("RUC_WEBHOOK_URL") or self.webhook_url)
            if self.features.enable_webhook
            else None
        )
        proxy = os.environ.get("RUC_PROXY_URL") or self.proxy_url
        return RunConfig(
            query_interval_seconds=self.query_interval_seconds,
            global_requests_per_second=self.global_requests_per_second,
            max_submit_attempts=self.max_submit_attempts,
            schedule_mode=self.schedule_mode,
            auto_renew_token=self.features.enable_auto_renew,
            dry_run=self.features.enable_dry_run,
            watch_session=self.features.enable_watch_session,
            watch_targets=self.features.enable_watch_targets,
            proxy_url=proxy,
            webhook_url=webhook,
            strategy="burst" if self.features.enable_burst else "safe",
            burst_count=self.burst_count,
            burst_interval_seconds=self.burst_interval_seconds,
            submit_mode=self.submit_mode,
            cdp_port=self.cdp_port,
            profile_reauth=self.features.enable_profile_reauth,
        )

    def to_observer_config(self) -> ObserverConfig:
        webhook = (
            (os.environ.get("RUC_WEBHOOK_URL") or self.webhook_url)
            if self.features.enable_webhook
            else None
        )
        proxy = os.environ.get("RUC_PROXY_URL") or self.proxy_url
        return ObserverConfig(
            interval_seconds=self.observer_interval_seconds,
            global_requests_per_second=self.observer_rps,
            is_fresh=self.observer_is_fresh,
            auto_renew_token=self.features.enable_auto_renew,
            profile_reauth=self.features.enable_profile_reauth,
            watch_session=self.features.enable_watch_session,
            proxy_url=proxy,
            webhook_url=webhook,
        )


class ConfigStore:
    """原子读写 .data/config.json。"""

    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path

    def load(self) -> AppConfig:
        if not self.path.exists():
            return AppConfig()
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return AppConfig.from_dict(raw if isinstance(raw, dict) else None)

    def save(self, config: AppConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path == CONFIG_PATH:
            ensure_data_dirs()
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(config.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(self.path)
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def reset(self) -> AppConfig:
        default_cfg = AppConfig()
        self.save(default_cfg)
        return default_cfg
