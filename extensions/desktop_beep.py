"""发现余量或抢课成功时播放桌面提示音（Windows winsound，其余平台退化为终端响铃）。"""

from __future__ import annotations

import sys
from typing import Any

EXTENSION_INFO = {
    "name": "desktop_beep",
    "description": "发现余量或选课成功时播放桌面提示音（零依赖）",
}


def _beep(freq: int = 880, duration_ms: int = 180) -> None:
    if sys.platform == "win32":
        try:
            import winsound

            winsound.Beep(freq, duration_ms)
            return
        except Exception:
            pass
    try:
        sys.stdout.write("\a")
        sys.stdout.flush()
    except OSError:
        pass


def on_available(_payload: dict[str, Any]) -> None:
    _beep(880, 140)


def on_submit_result(payload: dict[str, Any]) -> None:
    status = str(payload.get("status") or "")
    if status == "success":
        _beep(1175, 220)
        _beep(1568, 280)
