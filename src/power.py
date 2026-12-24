"""本机笔记本防休眠控制（Windows 原生 SetThreadExecutionState，其余平台安全降级）。"""

from __future__ import annotations

import ctypes
import logging
import sys

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


class KeepAwake:
    """在抢课或只读观测期间阻止系统自动睡眠（合盖策略仍以系统电源设置为准）。"""

    def __init__(self, *, enabled: bool = True, logger: logging.Logger | None = None) -> None:
        self.enabled = enabled
        self.logger = logger or logging.getLogger(__name__)
        self._active = False

    @staticmethod
    def is_supported() -> bool:
        return sys.platform == "win32"

    @property
    def active(self) -> bool:
        return self._active

    def acquire(self) -> bool:
        if not self.enabled or self._active:
            return self._active
        if not self.is_supported():
            self.logger.info(
                "当前平台（%s）暂不支持自动防休眠；macOS 可改用 `caffeinate -i uv run main.py ...`。",
                sys.platform,
            )
            return False
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            res = kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            self._active = bool(res)
            if self._active:
                self.logger.info("已开启本机防休眠模式（Windows ES_SYSTEM_REQUIRED）。")
            return self._active
        except Exception as error:
            self.logger.warning("开启防休眠失败：%s", error)
            return False

    def release(self) -> None:
        if not self._active:
            return
        if self.is_supported():
            try:
                kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
                kernel32.SetThreadExecutionState(ES_CONTINUOUS)
            except Exception as error:
                self.logger.warning("释放防休眠状态失败：%s", error)
        self._active = False
        self.logger.info("已释放本机防休眠模式。")

    def __enter__(self) -> "KeepAwake":
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()
