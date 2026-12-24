"""选课运行时间窗。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _load_shanghai_tz() -> tzinfo:
    try:
        return ZoneInfo("Asia/Shanghai")
    except (ZoneInfoNotFoundError, ModuleNotFoundError):
        return timezone(timedelta(hours=8), name="Asia/Shanghai")


SHANGHAI: tzinfo = _load_shanghai_tz()


class ScheduleMode(StrEnum):
    WINDOW_5MIN = "window_5min"
    WINDOW_24H_5MIN = "window_24h_5min"
    ALWAYS = "always"


def _normalize_mode(mode: ScheduleMode | str) -> ScheduleMode:
    if isinstance(mode, ScheduleMode):
        return mode
    try:
        return ScheduleMode(mode)
    except ValueError as error:
        valid = ", ".join(m.value for m in ScheduleMode)
        raise ValueError(f"不支持的时间窗模式：{mode}（可选：{valid}）") from error


def is_active(
    now: datetime | None = None,
    mode: ScheduleMode | str = ScheduleMode.WINDOW_5MIN,
) -> bool:
    resolved = _normalize_mode(mode)
    if resolved is ScheduleMode.ALWAYS:
        return True
    current = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    if resolved is ScheduleMode.WINDOW_5MIN and not 7 <= current.hour < 23:
        return False
    seconds_in_hour = current.minute * 60 + current.second
    offset = seconds_in_hour % 300
    return offset <= 30 or offset >= 270


def seconds_until_active(
    now: datetime | None = None,
    mode: ScheduleMode | str = ScheduleMode.WINDOW_5MIN,
) -> float:
    resolved = _normalize_mode(mode)
    if resolved is ScheduleMode.ALWAYS:
        return 0.0
    current = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    if is_active(current, resolved):
        return 0.0
    probe = current.replace(microsecond=0)
    # 最长只扫描至下一天 07:00；以秒级精度实现简单且容易验证。
    for seconds in range(1, 24 * 60 * 60 + 1):
        candidate = probe + timedelta(seconds=seconds)
        if is_active(candidate, resolved):
            return float(seconds)
    raise RuntimeError("无法找到下一个选课时间窗。")
