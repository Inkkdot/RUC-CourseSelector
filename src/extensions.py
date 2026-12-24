"""轻量级本地插件/扩展管理器（严格隔离异常，支持同步与异步钩子）。"""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import logging
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol

from .paths import ROOT, USER_EXTENSIONS_DIR

BUILTIN_EXTENSIONS_DIR = ROOT / "extensions"
SUPPORTED_HOOKS = (
    "on_startup",
    "on_available",
    "on_submit_result",
    "on_seat_change",
    "on_session_expired",
)


class ExtensionHook(Protocol):
    async def on_startup(self, payload: dict[str, Any]) -> None: ...
    async def on_available(self, payload: dict[str, Any]) -> None: ...
    async def on_submit_result(self, payload: dict[str, Any]) -> None: ...
    async def on_seat_change(self, payload: dict[str, Any]) -> None: ...
    async def on_session_expired(self, payload: dict[str, Any]) -> None: ...


@dataclass(frozen=True)
class DiscoveredExtension:
    name: str
    description: str
    path: Path
    source: str
    enabled: bool


def _read_metadata(path: Path) -> tuple[str, str]:
    """安全静态提取模块级 docstring/EXTENSION_INFO；仅在加载启用插件时执行 import。"""
    default_desc = "本地 Python 扩展插件"
    try:
        import ast

        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        doc = ast.get_docstring(tree)
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "EXTENSION_INFO":
                        val = ast.literal_eval(node.value)
                        if isinstance(val, dict):
                            title = str(val.get("name") or path.stem)
                            desc = str(val.get("description") or doc or default_desc)
                            return title, desc
        return path.stem, (doc.splitlines()[0] if doc else default_desc)
    except Exception:
        return path.stem, default_desc


def _load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"ruc_ext_{name}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载扩展模块：{path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ExtensionManager:
    """发现并隔离调用 `extensions/` 与 `.data/extensions/` 中的用户扩展。"""

    def __init__(
        self,
        enabled_names: list[str] | tuple[str, ...] = (),
        *,
        enabled: bool = True,
        search_dirs: tuple[tuple[str, Path], ...] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.enabled = enabled
        self.enabled_names = [str(n).strip() for n in enabled_names if str(n).strip()]
        self.search_dirs = search_dirs or (
            ("builtin", BUILTIN_EXTENSIONS_DIR),
            ("user", USER_EXTENSIONS_DIR),
        )
        self.logger = logger or logging.getLogger(__name__)
        self._modules: dict[str, ModuleType] = {}
        if self.enabled:
            self._load_enabled()

    def discover(self) -> list[DiscoveredExtension]:
        found: dict[str, DiscoveredExtension] = {}
        enabled_set = set(self.enabled_names)
        for source, directory in self.search_dirs:
            if not directory.exists() or not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.py")):
                if path.name.startswith("_"):
                    continue
                stem = path.stem
                _title, desc = _read_metadata(path)
                found[stem] = DiscoveredExtension(
                    name=stem,
                    description=desc,
                    path=path,
                    source=source,
                    enabled=(self.enabled and stem in enabled_set),
                )
        return list(found.values())

    def list_available(self) -> list[dict[str, Any]]:
        return [
            {
                "name": ext.name,
                "description": ext.description,
                "source": ext.source,
                "path": str(ext.path),
                "enabled": ext.enabled,
                "loaded": ext.name in self._modules,
            }
            for ext in self.discover()
        ]

    def _load_enabled(self) -> None:
        discovered = {ext.name: ext for ext in self.discover()}
        for name in self.enabled_names:
            ext = discovered.get(name)
            if ext is None:
                self.logger.warning("未找到已启用的扩展：%s", name)
                continue
            try:
                self._modules[name] = _load_module(name, ext.path)
                self.logger.info("已加载扩展插件：%s（%s）", name, ext.source)
            except Exception as error:
                self.logger.warning("加载扩展 %s 失败（已跳过）：%s", name, error)

    async def emit(self, event_name: str, payload: dict[str, Any]) -> None:
        if not self.enabled or not self._modules:
            return
        if event_name not in SUPPORTED_HOOKS:
            return
        for name, module in list(self._modules.items()):
            hook = getattr(module, event_name, None)
            if not callable(hook):
                continue
            try:
                result = hook(dict(payload))
                if inspect.isawaitable(result):
                    await result
            except Exception as error:
                self.logger.warning("扩展 %s 处理事件 %s 异常（已隔离）：%s", name, event_name, error)

    def emit_sync(self, event_name: str, payload: dict[str, Any]) -> None:
        if not self.enabled or not self._modules:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self.emit(event_name, payload))
            return
        asyncio.create_task(self.emit(event_name, payload))
