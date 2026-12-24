"""人民大学选课辅助 CLI（支持交互模式与服务器持久化守护模式）。"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import json
import logging
import os
import signal
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from src.analyzer import analyze_events, format_report
from src.bootstrap import (
    DEFAULT_ENTRY,
    DEFAULT_SEMESTER,
    DEFAULT_STAGE,
    bootstrap_session_and_search,
    make_seed_session,
    parse_codes,
)
from src.capture import collect_targets, silent_reauth_from_profile
from src.client import BrowserSessionCourseClient
from src.config import ConfigStore
from src.extensions import ExtensionManager
from src.gui import serve_gui
from src.models import RunConfig
from src.observer import CourseReleaseObserver, ObserverConfig, build_observed_categories
from src.paths import (
    COMMAND_HISTORY_PATH,
    RELEASE_EVENTS_PATH,
    RUN_LOG_PATH,
    STATUS_PATH,
    ensure_data_dirs,
)
from src.power import KeepAwake
from src.query_session import QuerySessionStore
from src.runner import CourseRunner
from src.schedule import ScheduleMode
from src.targets import TargetStore

try:
    import readline
except ImportError:
    readline = None


HELP_TEXT = """可用命令：
  gui           启动零依赖本地 Web 图形化管理控制台（127.0.0.1）。
  config        查看/修改/重置 .data/config.json 中的功能开关与参数。
  choose        启动浏览器；采集目标课程、余量查询/提交模板及当前会话。
  add           按课程编号(kcbh)/教学班号(kth)/教学班ID 自动查找并加入目标列表。
  list          显示待选课程，每行包含课程编号、课程、教师和教学班信息。
  delete <编号> 删除 list 中对应编号的课程。
  run           在配置的时间窗内运行待选课程任务；支持 --code 与 --watch-targets。
  observe       只读观测全量课程余量变化并写入 release-events.jsonl。
  analyze       分析 release-events.jsonl，检验整 5/10 分钟放号、延迟与昼夜规律。
  status        显示当前目标课程、JWT 剩余寿命与运行心跳。
  check         校验模板覆盖率并只读探测会话有效性。
  exit          退出程序。

非交互/服务器模式示例：
  uv run main.py gui --open
  uv run main.py config show
  uv run main.py config set features.enable_dry_run true
  uv run main.py add --code 21114947
  uv run main.py run --code 00410448089 --schedule always --dry-run --once
  uv run main.py choose --observe-only
  uv run main.py observe --interval 3.0 --rps 2.0 --watch-session
  uv run main.py analyze
  uv run main.py run --schedule window_24h_5min --watch-session --watch-targets
  uv run main.py status
  uv run main.py check
"""

COMMANDS = ("gui", "config", "choose", "add", "list", "delete", "run", "observe", "analyze", "status", "check", "exit", "help")


def _configure_console_utf8() -> None:
    """在英文区域 Windows（默认 cp1252）等环境下避免输出中文触发 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass


def configure_logging() -> logging.Logger:
    _configure_console_utf8()
    ensure_data_dirs()
    logger = logging.getLogger("ruccourse")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = RotatingFileHandler(
        RUN_LOG_PATH, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger


def configure_command_history() -> None:
    if readline is None:
        return
    ensure_data_dirs()
    try:
        readline.read_history_file(COMMAND_HISTORY_PATH)
    except OSError:
        pass
    readline.set_history_length(100)
    readline.set_completer(complete_command)
    try:
        if "libedit" in (readline.__doc__ or "").lower():
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")
    except (AttributeError, ValueError):
        pass
    atexit.register(save_command_history)


def complete_command(text: str, state: int) -> str | None:
    if readline is None or readline.get_line_buffer()[: readline.get_begidx()].strip():
        return None
    matches = [command for command in COMMANDS if command.startswith(text.lower())]
    try:
        return matches[state]
    except IndexError:
        return None


def save_command_history() -> None:
    if readline is None:
        return
    try:
        readline.write_history_file(COMMAND_HISTORY_PATH)
    except OSError:
        pass


def collect(
    store: TargetStore,
    query_sessions: QuerySessionStore,
    *,
    cdp_port: int | None = None,
    headless: bool = False,
    observe_only: bool = False,
    proxy_server: str | None = None,
) -> None:
    result = collect_targets(
        cdp_port=cdp_port, headless=headless, proxy_server=proxy_server
    )
    if observe_only:
        if not result.query_session.templates:
            print("未捕获到课程列表查询请求（findKcInfoByflByRmdx）。请确认已在选课页面打开至少一个课程分类。")
            return
        try:
            previous_session = query_sessions.load()
        except ValueError:
            previous_session = None
        session_to_save = (
            previous_session.merged_with(result.query_session)
            if previous_session is not None
            else result.query_session
        )
        query_sessions.save(session_to_save)
        print(f"只读观测会话已保存（共 {len(session_to_save.templates)} 个分类模板，未触发选课提交）。")
        return
    if not result.targets:
        print("未捕获到选课提交请求。请确认已在目标课程上点击“选课”。")
        return
    confirmed = False
    for target in result.targets:
        print(f"捕获到：{target.class_name}（教学班 {target.teaching_class_id}，{target.semester_id}）")
        if input("保存到目标列表？[Y/n] ").strip().lower() not in ("n", "no"):
            confirmed = True
            if store.add(target):
                print("已保存。")
            else:
                print("该课程已在目标列表中。")
    if confirmed:
        if result.query_session.templates:
            try:
                previous_session = query_sessions.load()
            except ValueError:
                previous_session = None
            session_to_save = (
                previous_session.merged_with(result.query_session)
                if previous_session is not None
                else result.query_session
            )
            query_sessions.save(session_to_save)
            print("余量查询会话已保存。")
            if session_to_save.submit_template is None:
                print("未捕获选课提交模板；run 不会提交。请重新 choose 并手动点击目标课程。")
        else:
            print("未捕获课程列表查询模板；run 无法查询余量。请重新 choose 并打开目标课程所属分类。")


def teacher_names(payload: dict) -> str:
    teachers = payload.get("skls_name", {})
    if isinstance(teachers, dict):
        names = teachers.get("name", [])
        if isinstance(names, list):
            return "、".join(map(str, names)) or "未知教师"
    if isinstance(teachers, str):
        return teachers or "未知教师"
    return "未知教师"


def list_targets(store: TargetStore) -> None:
    targets = store.list()
    if not targets:
        print("目标列表为空。")
        return
    for index, target in enumerate(targets, start=1):
        kcbh = str(target.payload.get("kcbh") or "-")
        print(
            f"{index}. {target.class_name} | 课程编号：{kcbh} | 课程：{target.course_name} | "
            f"教师：{teacher_names(target.payload)} | 教学班：{target.teaching_class_id}"
        )


def delete_target(store: TargetStore, argument: str, *, assume_yes: bool = False) -> None:
    if not argument:
        print("用法：delete <编号>")
        return
    try:
        index = int(argument) - 1
    except (ValueError, TypeError):
        print("请输入 list 中显示的有效课程编号。")
        return
    targets = store.list()
    if index < 0 or index >= len(targets):
        print("请输入 list 中显示的有效课程编号。")
        return
    target = targets[index]
    if not assume_yes:
        if input(f"确认删除 {target.class_name}？[y/N] ").strip().lower() not in ("y", "yes"):
            print("已取消删除。")
            return
    removed = store.delete(index)
    print(f"已删除：{removed.class_name}")
    list_targets(store)


def show_status(store: TargetStore, query_sessions: QuerySessionStore) -> int:
    targets = store.list()
    print(f"目标课程数：{len(targets)}")
    try:
        qs = query_sessions.load()
    except ValueError:
        print("会话文件：无效 JSON")
        return 1
    if qs is None:
        print("会话文件：未找到")
    else:
        rem = qs.token_remaining_seconds()
        ttl_desc = f"{rem:.0f}s（约 {rem / 3600:.2f}h）" if rem is not None else "未知（非 JWT 或无 exp）"
        print(f"查询模板数：{len(qs.templates)} | 提交模板：{'已配置' if qs.submit_template else '缺失'}")
        print(f"JWT 剩余寿命：{ttl_desc}")
        missing = [t.class_name for t in targets if qs.template_for(t) is None]
        if missing:
            print(f"缺少分类模板的课程：{', '.join(missing)}")
    if STATUS_PATH.exists():
        try:
            heartbeat = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
            print(
                f"最近心跳：state={heartbeat.get('state')} pid={heartbeat.get('pid')} "
                f"polls={heartbeat.get('polls_total')} submits={heartbeat.get('submits_total')} "
                f"errors={heartbeat.get('errors_total')} updated_at={heartbeat.get('updated_at')}"
            )
        except (OSError, json.JSONDecodeError):
            print("最近心跳：读取失败")
    return 0


def check_health(
    store: TargetStore, query_sessions: QuerySessionStore, *, proxy_url: str | None = None
) -> int:
    targets = store.list()
    try:
        qs = query_sessions.load()
    except ValueError:
        print("会话文件无效，请重新执行 choose。")
        return 1
    if qs is None:
        print("未找到会话文件，请先执行 choose。")
        return 1
    if qs.submit_template is None:
        print("缺少选课提交模板。")
        return 1
    missing = [t.class_name for t in targets if qs.template_for(t) is None]
    if missing:
        print(f"以下课程缺少对应分类查询模板：{', '.join(missing)}")
        return 1
    client = BrowserSessionCourseClient(qs, proxy_url=proxy_url)
    try:
        ok, message = asyncio.run(client.check_session())
    finally:
        client.close()
    print(f"会话校验：{'OK' if ok else 'FAILED'}（{message}）")
    return 0 if ok else 1


def _print_matches(matches: list[tuple[object, dict]]) -> None:
    print(f"匹配到 {len(matches)} 个教学班：")
    for idx, (_target, info) in enumerate(matches, start=1):
        print(
            f"  {idx}. {info['class_name']} | 课程：{info['course_name']} | "
            f"课程编号：{info.get('kcbh') or '-'} | 教学班号：{info.get('kth') or '-'} | "
            f"教师：{info['teachers']} | 时间：{info['time']} | 校区：{info['campus']} | "
            f"已选/最大：{info['xkrs']}/{info['xxrs']} | ID：{info['teaching_class_id']} | "
            f"分类：{info['category_label']}"
        )


def _lookup_courses(
    query_sessions: QuerySessionStore,
    *,
    semester: str = DEFAULT_SEMESTER,
    entry: str = DEFAULT_ENTRY,
    stage: str = DEFAULT_STAGE,
    category_keyword: str | None = None,
    course_keyword: str | None = None,
    course_codes: tuple[str, ...] = (),
    proxy_url: str | None = None,
) -> tuple[dict | None, int]:
    try:
        qs = query_sessions.load()
    except ValueError:
        print("会话文件无效。")
        return None, 1
    if qs is None:
        print("未找到会话文件，请先加 --from-profile 或运行 choose --observe-only。")
        return None, 1

    client = BrowserSessionCourseClient(qs, proxy_url=proxy_url)
    try:
        res = asyncio.run(
            bootstrap_session_and_search(
                client,
                jczy013id=semester,
                xkgl017id=entry,
                xkgl019id=stage,
                category_keyword=category_keyword,
                course_keyword=course_keyword,
                course_codes=course_codes,
            )
        )
    finally:
        client.close()

    merged = qs.merged_with(res["query_session"])
    query_sessions.save(merged)
    print(f"已发现分类数：{len(res['categories'])} | 已更新查询模板数：{len(merged.templates)}")
    res["merged_session"] = merged
    return res, 0


def bootstrap(
    store: TargetStore,
    query_sessions: QuerySessionStore,
    *,
    from_profile: bool = False,
    proxy_server: str | None = None,
    proxy_url: str | None = None,
    semester: str = DEFAULT_SEMESTER,
    entry: str = DEFAULT_ENTRY,
    stage: str = DEFAULT_STAGE,
    category_keyword: str | None = None,
    course_keyword: str | None = None,
    course_codes: tuple[str, ...] = (),
    save_all: bool = False,
    save_single: bool = False,
    save_unique_per_code: bool = False,
    dry_run: bool = False,
) -> int:
    normalized_codes = parse_codes(course_codes)
    if from_profile:
        print("正在复用浏览器 profile 静默获取 OAuth2 会话（若出现登录墙会立即中止）……")
        token, cookie = silent_reauth_from_profile(
            proxy_server=proxy_server, timeout=60.0
        )
        if not token:
            print("未能从浏览器 profile 静默获取会话（可能尚未登录完成或已跳转至登录墙）。")
            return 1
        seed = make_seed_session(token, cookie)
        query_sessions.save(seed)
        print("种子会话已保存至 query-session.json（未输出任何令牌/Cookie）。")
        if not category_keyword and not course_keyword and not normalized_codes:
            return 0

    res, rc = _lookup_courses(
        query_sessions,
        semester=semester,
        entry=entry,
        stage=stage,
        category_keyword=category_keyword,
        course_keyword=course_keyword,
        course_codes=normalized_codes,
        proxy_url=proxy_url,
    )
    if rc != 0 or res is None:
        return rc

    matches = res["matches"]
    unmatched = res.get("unmatched_codes") or []
    matches_by_code = res.get("matches_by_code") or {}
    if unmatched:
        print(f"未找到以下编号对应的教学班：{', '.join(unmatched)}")

    if matches:
        _print_matches(matches)
        if dry_run:
            print("dry-run 模式：未写入 targets.json。")
            return 0
        ambiguous = [code for code, count in matches_by_code.items() if count > 1]
        should_save = False
        if save_all:
            should_save = True
        elif save_unique_per_code:
            if normalized_codes:
                if ambiguous:
                    print(
                        f"以下课程编号匹配到多个教学班：{', '.join(ambiguous)}；"
                        "请改用更精确的教学班号(kth)/教学班ID(id)，或显式添加 --all。"
                    )
                else:
                    should_save = True
            elif len(matches) == 1:
                should_save = True
            else:
                print("匹配到多个教学班，未自动写入 targets.json；请使用 --code 指定编号或加 --all。")
        elif save_single:
            if len(matches) == 1:
                should_save = True
            else:
                print("匹配到多个教学班，未自动写入 targets.json，请确认目标编号后再保存。")

        if should_save:
            for target, _info in matches:
                if store.add(target):
                    print(f"已加入目标列表：{target.class_name}（{target.teaching_class_id}）")
                else:
                    print(f"已在目标列表中：{target.class_name}（{target.teaching_class_id}）")
    elif course_keyword or normalized_codes:
        label_desc = (
            f"编号「{', '.join(normalized_codes)}」"
            if normalized_codes
            else f"关键词「{course_keyword}」"
        )
        print(f"未匹配到{label_desc}的课程。")
        if res["category_courses"]:
            print(f"分类「{category_keyword}」下共有 {len(res['category_courses'])} 个教学班：")
            for info in res["category_courses"][:30]:
                print(
                    f"  - {info['class_name']} | 编号：{info.get('kcbh') or '-'} | "
                    f"教学班号：{info.get('kth') or '-'} | 教师：{info['teachers']} | "
                    f"时间：{info['time']} | {info['xkrs']}/{info['xxrs']} | ID：{info['teaching_class_id']}"
                )
        if normalized_codes and not matches:
            return 1
    return 0


def observe(
    query_sessions: QuerySessionStore,
    logger: logging.Logger,
    *,
    config: ObserverConfig = ObserverConfig(),
    events_path: Path = RELEASE_EVENTS_PATH,
    once: bool = False,
    keep_awake: bool = False,
    extensions: ExtensionManager | None = None,
) -> int:
    try:
        query_session = query_sessions.load()
    except ValueError:
        print("会话文件无效，请重新执行 choose --observe-only。")
        return 1
    if query_session is None or not query_session.templates:
        print("未找到课程列表查询模板。请先执行 choose --observe-only，并在浏览器打开至少一个课程分类。")
        return 1

    client = BrowserSessionCourseClient(query_session, proxy_url=config.proxy_url)
    try:
        with KeepAwake(enabled=keep_awake, logger=logger):
            categories = asyncio.run(build_observed_categories(client, query_session, config))
            if not categories:
                print("未发现任何可观测课程分类。")
                return 1
            print(
                f"开始只读观测 {len(categories)} 个分类（interval={config.interval_seconds}s, "
                f"rps={config.global_requests_per_second}, is_fresh={config.is_fresh}）；事件写入：{events_path}"
            )
            observer = CourseReleaseObserver(
                client,
                categories,
                config,
                logger=logger,
                session_store=query_sessions,
                extensions=extensions,
                events_path=events_path,
            )

            async def _run_obs() -> None:
                _install_signal_handlers(observer, asyncio.get_running_loop())
                await observer.run(once=once)

            asyncio.run(_run_obs())
    except (asyncio.CancelledError, KeyboardInterrupt):
        logger.info("只读观测被用户中断。")
        return 0
    finally:
        client.close()
    print("只读观测已结束。")
    return 0


def analyze(file_path: Path, *, as_json: bool = False) -> int:
    summary = analyze_events(file_path)
    if as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(format_report(summary))
    return 0


def _install_signal_handlers(
    runner: object, loop: asyncio.AbstractEventLoop | None = None
) -> None:
    def _handle(_signum: int, _frame: object) -> None:
        stop_event = getattr(runner, "stop_event", None)
        if stop_event is None:
            return
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(stop_event.set)
                return
            except RuntimeError:
                pass
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle)
        except (ValueError, OSError):
            pass


def run(
    store: TargetStore,
    query_sessions: QuerySessionStore,
    logger: logging.Logger,
    *,
    config: RunConfig = RunConfig(),
    once: bool = False,
    targets_override: list | None = None,
    keep_awake: bool = False,
    extensions: ExtensionManager | None = None,
) -> int:
    targets = list(targets_override) if targets_override is not None else store.list()
    if not targets and not (config.watch_targets and not once):
        print("目标列表为空，请先采集目标课程或使用 --code 指定课程编号。")
        return 1
    try:
        query_session = query_sessions.load()
    except ValueError:
        print("余量查询会话文件无效。请重新执行 choose；若需要登录，请在浏览器中完成登录。")
        return 1
    if query_session is None:
        print("未找到余量查询会话。请先执行 choose，并在浏览器打开目标课程所属分类。")
        return 1
    if query_session.submit_template is None:
        print("未找到选课提交模板。请重新执行 choose，并手动点击一次目标课程。")
        return 1

    print(
        f"将监控 {min(len(targets), config.max_courses)} 门课程"
        f"（schedule={config.schedule_mode}, dry_run={config.dry_run}, "
        f"watch_session={config.watch_session}, watch_targets={config.watch_targets}）；Ctrl+C 可停止。"
    )
    client = BrowserSessionCourseClient(query_session, proxy_url=config.proxy_url)
    runner = CourseRunner(
        client,
        store,
        config,
        logger=logger,
        session_store=query_sessions,
        extensions=extensions,
    )
    try:
        with KeepAwake(enabled=keep_awake, logger=logger):
            async def _run_sel() -> None:
                _install_signal_handlers(runner, asyncio.get_running_loop())
                await runner.run(targets, once=once)

            asyncio.run(_run_sel())
    except (asyncio.CancelledError, KeyboardInterrupt):
        logger.info("抢课任务被用户中断。")
        print("\n抢课任务已停止，已返回主菜单。")
        return 0
    except Exception:
        logger.exception("抢课任务异常结束。")
        print(f"抢课任务异常结束。详情见日志：{RUN_LOG_PATH}")
        return 1
    finally:
        client.close()
    print("抢课任务已结束。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="RUC Course Selector CLI")
    sub = parser.add_subparsers(dest="subcommand")

    p_gui = sub.add_parser("gui", help="启动零依赖本地 Web 图形化管理界面")
    p_gui.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅限本机 127.0.0.1）")
    p_gui.add_argument("--port", type=int, default=18080, help="监听端口（默认 18080）")
    p_gui.add_argument("--open", action="store_true", help="启动后自动打开系统默认浏览器")

    p_cfg = sub.add_parser("config", help="查看/修改/重置 .data/config.json 功能开关与配置")
    cfg_sub = p_cfg.add_subparsers(dest="config_action")
    cfg_sub.add_parser("show", help="显示当前配置与功能开关")
    p_cfg_set = cfg_sub.add_parser("set", help="设置单个配置项（如 features.enable_dry_run true）")
    p_cfg_set.add_argument("key", help="配置键（支持 features.<name>）")
    p_cfg_set.add_argument("value", help="新值")
    cfg_sub.add_parser("reset", help="重置为默认配置")

    p_choose = sub.add_parser("choose", help="采集目标课程与会话模板")
    p_choose.add_argument("--cdp-port", type=int, default=None, help="复用已有 DevTools 端口")
    p_choose.add_argument("--headless", action="store_true", help="使用 headless 模式启动浏览器")
    p_choose.add_argument("--observe-only", action="store_true", help="仅采集只读查询会话（无需点击选课）")
    p_choose.add_argument("--proxy-server", default=None, help="浏览器代理（例如 socks5://127.0.0.1:10808）")

    sub.add_parser("list", help="显示目标课程列表")

    p_delete = sub.add_parser("delete", help="删除指定编号的目标课程")
    p_delete.add_argument("index", help="list 中的课程编号")
    p_delete.add_argument("-y", "--yes", action="store_true", help="跳过确认提示")

    p_status = sub.add_parser("status", help="显示课程、JWT 剩余寿命与心跳状态")
    p_status.set_defaults()

    p_check = sub.add_parser("check", help="校验模板与在线会话有效性（只读）")
    p_check.add_argument("--proxy", default=None, help="HTTP(S) 代理地址")

    p_run = sub.add_parser("run", help="运行选课监控任务")
    p_run.add_argument(
        "--schedule",
        default=None,
        choices=[m.value for m in ScheduleMode],
        help="运行时间窗模式（默认读取 RUC_SCHEDULE_MODE 或 .data/config.json）",
    )
    p_run.add_argument("--interval", type=float, default=None, help="分类轮询间隔（秒）")
    p_run.add_argument("--rps", type=float, default=None, help="全局最大每秒请求数")
    p_run.add_argument("--max-submits", type=int, default=None, help="单门课最大提交次数")
    p_run.add_argument("--strategy", choices=["safe", "burst"], default=None, help="抢课策略：safe 单次 / burst 连击")
    p_run.add_argument("--burst-count", type=int, default=None, help="burst 模式单轮连击次数")
    p_run.add_argument("--burst-interval", type=float, default=None, help="burst 模式连击间隔（秒）")
    p_run.add_argument("--submit-mode", choices=["api", "click", "hybrid"], default=None, help="提交方式：api 直发 / click 浏览器点击确认 / hybrid API 优先失败回退点击")
    p_run.add_argument("--cdp-port", type=int, default=None, help="click/hybrid 模式复用的 Chrome/Edge CDP 端口")
    p_run.add_argument("--profile-reauth", action="store_true", help="Tier 2：JWT 续期失败时尝试用 browser-profile 的 7 天 rememberMe 静默 OAuth2 重进")
    p_run.add_argument("--dry-run", action="store_true", help="发现余量仅记录/通知，不提交选课")
    p_run.add_argument("--watch-session", action="store_true", help="会话失效后监听 query-session.json 热重载")
    p_run.add_argument("--watch-targets", action="store_true", help="监听 targets.json 与 query-session.json 变更并自动热重载")
    p_run.add_argument("--keep-awake", action="store_true", help="运行期间开启本机防休眠（Windows）")
    p_run.add_argument("--code", action="append", default=[], help="按课程编号(kcbh)/教学班号(kth)/教学班ID自动定位并监控（可多次传入或逗号分隔）")
    p_run.add_argument("--all-matches", action="store_true", help="与 --code 配合：若同一课程编号匹配多个教学班，全部监控")
    p_run.add_argument("--semester", default=DEFAULT_SEMESTER, help="与 --code 配合：学期 ID")
    p_run.add_argument("--entry", default=DEFAULT_ENTRY, help="与 --code 配合：选课入口 xkgl017id")
    p_run.add_argument("--stage", default=DEFAULT_STAGE, help="与 --code 配合：选课阶段 xkgl019id")
    p_run.add_argument("--no-renew", action="store_true", help="禁用 JWT 自动续期")
    p_run.add_argument("--proxy", default=None, help="HTTP(S) 代理地址")
    p_run.add_argument("--webhook", default=None, help="Webhook 通知地址")
    p_run.add_argument("--once", action="store_true", help="仅执行一轮轮询后退出")

    p_obs = sub.add_parser("observe", help="只读观测全量课程放号变化并写入 JSONL")
    p_obs.add_argument("--categories", default="", help="仅观测指定 kclbCodeMapper（逗号分隔）")
    p_obs.add_argument("--no-discover", action="store_true", help="禁用通过 findXsxkjdByOne 自动发现全部分类")
    p_obs.add_argument("--interval", type=float, default=None, help="全分类每轮采样周期（秒）")
    p_obs.add_argument("--rps", type=float, default=None, help="全局最大每秒请求数")
    p_obs.add_argument("--duration-minutes", type=float, default=None, help="运行指定分钟数后自动停止")
    p_obs.add_argument("--is-fresh", action="store_true", help="请求体携带 isFresh=1（用于缓存对照实验）")
    p_obs.add_argument("--profile-reauth", action="store_true", help="Tier 2：JWT 续期失败时尝试 rememberMe 静默 OAuth2 重进")
    p_obs.add_argument("--watch-session", action="store_true", help="会话失效后监听 query-session.json 热重载")
    p_obs.add_argument("--keep-awake", action="store_true", help="运行期间开启本机防休眠（Windows）")
    p_obs.add_argument("--no-renew", action="store_true", help="禁用 JWT 自动续期")
    p_obs.add_argument("--proxy", default=None, help="HTTP(S) 代理地址")
    p_obs.add_argument("--webhook", default=None, help="Webhook 通知地址")
    p_obs.add_argument("--out", default=str(RELEASE_EVENTS_PATH), help="JSONL 输出路径")
    p_obs.add_argument("--once", action="store_true", help="仅抓取一轮基线后退出")

    p_ana = sub.add_parser("analyze", help="统计分析 release-events.jsonl 放号规律")
    p_ana.add_argument("--file", default=str(RELEASE_EVENTS_PATH), help="JSONL 输入路径")
    p_ana.add_argument("--json", action="store_true", help="以 JSON 格式输出统计结果")

    p_add = sub.add_parser("add", help="按课程编号(kcbh)/教学班号(kth)/教学班ID 自动查找并加入 targets.json")
    p_add.add_argument("--code", action="append", default=[], help="课程编号(kcbh)/教学班号(kth)/教学班ID（可多次传入或逗号分隔）")
    p_add.add_argument("--category", default=None, help="可选：按分类名缩小检索范围")
    p_add.add_argument("--keyword", default=None, help="可选：按课程名/教学班名筛选")
    p_add.add_argument("--semester", default=DEFAULT_SEMESTER, help="学期 ID")
    p_add.add_argument("--entry", default=DEFAULT_ENTRY, help="选课入口 xkgl017id")
    p_add.add_argument("--stage", default=DEFAULT_STAGE, help="选课阶段 xkgl019id")
    p_add.add_argument("--proxy", default=os.environ.get("RUC_PROXY_URL"), help="HTTP(S) 代理地址")
    p_add.add_argument("--all", action="store_true", help="若匹配多个教学班，全部加入 targets.json")
    p_add.add_argument("--dry-run", action="store_true", help="仅查找并展示匹配结果，不写入 targets.json")

    p_boot = sub.add_parser("bootstrap", help="纯 API 构造完整会话、分类模板与目标提交体（免手动点选课）")
    p_boot.add_argument("--from-profile", action="store_true", help="从已有浏览器 profile 静默获取 OAuth2 种子会话")
    p_boot.add_argument("--proxy-server", default=None, help="浏览器代理（如 socks5://127.0.0.1:10808）")
    p_boot.add_argument("--proxy", default=os.environ.get("RUC_PROXY_URL"), help="HTTP(S) 代理地址")
    p_boot.add_argument("--semester", default=DEFAULT_SEMESTER, help="学期 ID")
    p_boot.add_argument("--entry", default=DEFAULT_ENTRY, help="选课入口 xkgl017id")
    p_boot.add_argument("--stage", default=DEFAULT_STAGE, help="选课阶段 xkgl019id")
    p_boot.add_argument("--category", default=None, help="按分类名筛选（例如 劳动教育）")
    p_boot.add_argument("--keyword", default=None, help="按课程名/教学班名筛选（例如 烘焙）")
    p_boot.add_argument("--code", action="append", default=[], help="按课程编号(kcbh)/教学班号(kth)/教学班ID 筛选（可多次传入或逗号分隔）")
    p_boot.add_argument("--save-all", action="store_true", help="将全部匹配教学班写入 targets.json")
    p_boot.add_argument("--save-single", action="store_true", help="仅当唯一匹配时写入 targets.json")
    p_boot.add_argument("--dry-run", action="store_true", help="仅查找并展示匹配结果，不写入 targets.json")

    return parser


def interactive_loop(
    store: TargetStore, query_sessions: QuerySessionStore, logger: logging.Logger
) -> None:
    configure_command_history()
    print("输入 help 以查看帮助。")
    while True:
        try:
            command, _, argument = input("CourseSelector> ").strip().partition(" ")
        except (KeyboardInterrupt, EOFError):
            print()
            return
        command = command.lower()
        if command in ("exit", "quit"):
            return
        try:
            if command == "choose":
                collect(store, query_sessions)
            elif command == "list":
                list_targets(store)
            elif command == "delete":
                delete_target(store, argument.strip())
            elif command == "status":
                show_status(store, query_sessions)
            elif command == "check":
                check_health(store, query_sessions)
            elif command == "run":
                run(store, query_sessions, logger)
            elif command in ("help", ""):
                print(HELP_TEXT)
            else:
                print("未知命令。输入 help 查看命令。")
        except (FileNotFoundError, RuntimeError, TimeoutError) as error:
            logger.error("%s", error)
            print(f"操作失败：{error}")
        except Exception:
            logger.exception("操作出现未处理异常")
            print(f"操作失败，详情见日志：{RUN_LOG_PATH}")


def main(argv: list[str] | None = None) -> int:
    _configure_console_utf8()
    logger = configure_logging()
    store = TargetStore()
    query_sessions = QuerySessionStore()
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        interactive_loop(store, query_sessions, logger)
        return 0

    parser = build_parser()
    args = parser.parse_args(args_list)
    config_store = ConfigStore()
    if args.subcommand == "gui":
        return serve_gui(host=args.host, port=args.port, open_browser=args.open)
    if args.subcommand == "config":
        action = args.config_action or "show"
        if action == "show":
            print(json.dumps(config_store.load().to_dict(), ensure_ascii=False, indent=2))
            return 0
        if action == "reset":
            cfg = config_store.reset()
            print("已重置 .data/config.json 为默认配置。")
            print(json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2))
            return 0
        if action == "set":
            try:
                cfg = config_store.load().set_dotted(args.key, args.value)
            except ValueError as error:
                print(f"参数错误：{error}")
                return 1
            config_store.save(cfg)
            print(f"已更新 {args.key} 并写入 .data/config.json。")
            return 0
    if args.subcommand == "choose":
        collect(
            store,
            query_sessions,
            cdp_port=args.cdp_port,
            headless=args.headless,
            observe_only=args.observe_only,
            proxy_server=args.proxy_server,
        )
        return 0
    if args.subcommand == "list":
        list_targets(store)
        return 0
    if args.subcommand == "delete":
        delete_target(store, args.index, assume_yes=args.yes)
        return 0
    if args.subcommand == "status":
        return show_status(store, query_sessions)
    if args.subcommand == "check":
        return check_health(store, query_sessions, proxy_url=args.proxy)
    if args.subcommand == "run":
        app_cfg = config_store.load()
        base_run = app_cfg.to_run_config()
        resolved_proxy = args.proxy or os.environ.get("RUC_PROXY_URL") or app_cfg.proxy_url
        resolved_webhook = args.webhook or os.environ.get("RUC_WEBHOOK_URL") or base_run.webhook_url
        resolved_schedule = args.schedule or os.environ.get("RUC_SCHEDULE_MODE") or base_run.schedule_mode
        codes = parse_codes(args.code)
        targets_override = None
        if codes:
            res, rc = _lookup_courses(
                query_sessions,
                semester=args.semester,
                entry=args.entry,
                stage=args.stage,
                course_codes=codes,
                proxy_url=resolved_proxy,
            )
            if rc != 0 or res is None:
                return rc
            matches = res["matches"]
            unmatched = res.get("unmatched_codes") or []
            matches_by_code = res.get("matches_by_code") or {}
            if unmatched:
                print(f"未找到以下编号对应的教学班：{', '.join(unmatched)}")
            if not matches:
                print("未匹配到任何可监控教学班。")
                return 1
            _print_matches(matches)
            ambiguous = [code for code, count in matches_by_code.items() if count > 1]
            if ambiguous and not args.all_matches:
                print(
                    f"以下课程编号匹配到多个教学班：{', '.join(ambiguous)}；"
                    "请改用精确教学班号(kth)/ID 或显式添加 --all-matches。"
                )
                return 1
            if args.dry_run:
                targets_override = [t for t, _info in matches]
                print("dry-run 模式：仅在内存中演练所选编号，未写入 targets.json。")
            else:
                for target, _info in matches:
                    if store.add(target):
                        print(f"已加入目标列表：{target.class_name}（{target.teaching_class_id}）")
        config = RunConfig(
            query_interval_seconds=(
                args.interval if args.interval is not None else base_run.query_interval_seconds
            ),
            global_requests_per_second=(
                args.rps if args.rps is not None else base_run.global_requests_per_second
            ),
            max_submit_attempts=(
                args.max_submits if args.max_submits is not None else base_run.max_submit_attempts
            ),
            schedule_mode=resolved_schedule,
            auto_renew_token=False if args.no_renew else base_run.auto_renew_token,
            dry_run=True if args.dry_run else base_run.dry_run,
            watch_session=True if args.watch_session else base_run.watch_session,
            watch_targets=True if args.watch_targets else base_run.watch_targets,
            proxy_url=resolved_proxy,
            webhook_url=resolved_webhook,
            strategy=args.strategy or base_run.strategy,
            burst_count=args.burst_count if args.burst_count is not None else base_run.burst_count,
            burst_interval_seconds=(
                args.burst_interval
                if args.burst_interval is not None
                else base_run.burst_interval_seconds
            ),
            submit_mode=args.submit_mode or base_run.submit_mode,
            cdp_port=args.cdp_port if args.cdp_port is not None else base_run.cdp_port,
            profile_reauth=True if args.profile_reauth else base_run.profile_reauth,
        )
        ext_mgr = ExtensionManager(
            app_cfg.enabled_extensions, enabled=app_cfg.features.enable_plugins, logger=logger
        )
        return run(
            store,
            query_sessions,
            logger,
            config=config,
            once=args.once,
            targets_override=targets_override,
            keep_awake=(args.keep_awake or app_cfg.features.enable_keep_awake),
            extensions=ext_mgr,
        )
    if args.subcommand == "observe":
        app_cfg = config_store.load()
        base_obs = app_cfg.to_observer_config()
        resolved_proxy = args.proxy or os.environ.get("RUC_PROXY_URL") or app_cfg.proxy_url
        resolved_webhook = args.webhook or os.environ.get("RUC_WEBHOOK_URL") or base_obs.webhook_url
        cat_filter = tuple(
            c.strip() for c in str(args.categories or "").split(",") if c.strip()
        )
        duration_sec = (
            args.duration_minutes * 60.0 if args.duration_minutes is not None else None
        )
        obs_cfg = ObserverConfig(
            interval_seconds=(
                args.interval if args.interval is not None else base_obs.interval_seconds
            ),
            global_requests_per_second=(
                args.rps if args.rps is not None else base_obs.global_requests_per_second
            ),
            discover_categories=not args.no_discover,
            category_filter=cat_filter,
            is_fresh=True if args.is_fresh else base_obs.is_fresh,
            duration_seconds=duration_sec,
            auto_renew_token=False if args.no_renew else base_obs.auto_renew_token,
            profile_reauth=True if args.profile_reauth else base_obs.profile_reauth,
            watch_session=True if args.watch_session else base_obs.watch_session,
            proxy_url=resolved_proxy,
            webhook_url=resolved_webhook,
        )
        ext_mgr = ExtensionManager(
            app_cfg.enabled_extensions, enabled=app_cfg.features.enable_plugins, logger=logger
        )
        return observe(
            query_sessions,
            logger,
            config=obs_cfg,
            events_path=Path(args.out),
            once=args.once,
            keep_awake=(args.keep_awake or app_cfg.features.enable_keep_awake),
            extensions=ext_mgr,
        )
    if args.subcommand == "analyze":
        return analyze(Path(args.file), as_json=args.json)
    if args.subcommand == "add":
        codes = parse_codes(args.code)
        if not codes and not args.keyword:
            print("请至少提供 --code <kcbh/kth/id> 或 --keyword <关键词>。")
            return 1
        return bootstrap(
            store,
            query_sessions,
            proxy_url=args.proxy,
            semester=args.semester,
            entry=args.entry,
            stage=args.stage,
            category_keyword=args.category,
            course_keyword=args.keyword,
            course_codes=codes,
            save_all=args.all,
            save_unique_per_code=not args.all,
            dry_run=args.dry_run,
        )
    if args.subcommand == "bootstrap":
        return bootstrap(
            store,
            query_sessions,
            from_profile=args.from_profile,
            proxy_server=args.proxy_server,
            proxy_url=args.proxy,
            semester=args.semester,
            entry=args.entry,
            stage=args.stage,
            category_keyword=args.category,
            course_keyword=args.keyword,
            course_codes=parse_codes(args.code),
            save_all=args.save_all,
            save_single=args.save_single,
            dry_run=args.dry_run,
        )
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
