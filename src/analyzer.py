"""课程放号事件流（release-events.jsonl）统计检验与可读报告生成。"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from statistics import mean
from typing import Any


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    idx = (len(sorted_vals) - 1) * pct
    low = int(idx)
    high = min(low + 1, len(sorted_vals) - 1)
    frac = idx - low
    return float(sorted_vals[low] * (1.0 - frac) + sorted_vals[high] * frac)


def _boundary_stats(events: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(events)
    if total == 0:
        return {
            "count": 0,
            "near_5min_count": 0,
            "near_5min_pct": 0.0,
            "near_5min_enrichment": 0.0,
            "near_10min_count": 0,
            "near_10min_pct": 0.0,
            "near_10min_enrichment": 0.0,
            "mod_300_30s_buckets": [0] * 10,
            "minute_mod_10": [0] * 10,
            "delay_0_60s_after_5min": {"count": 0, "p10": None, "median": None, "p90": None},
            "delay_0_60s_after_10min": {"count": 0, "p10": None, "median": None, "p90": None},
            "mean_batch_near_5min": None,
            "mean_batch_other_5min": None,
        }

    near_5 = 0
    near_10 = 0
    buckets_30s = [0] * 10
    min_mod_10 = [0] * 10
    delay_5: list[float] = []
    delay_10: list[float] = []
    batch_near_5: list[int] = []
    batch_other_5: list[int] = []

    for ev in events:
        m300 = int(ev.get("mod_300_sec", 0)) % 300
        m600 = int(ev.get("mod_600_sec", 0)) % 600
        minute = int(ev.get("minute", 0)) % 10
        batch = int(ev.get("batch_size_in_poll", 1))

        buckets_30s[min(9, m300 // 30)] += 1
        min_mod_10[minute] += 1

        if m300 <= 30 or m300 >= 270:
            near_5 += 1
            batch_near_5.append(batch)
        else:
            batch_other_5.append(batch)
        if m600 <= 30 or m600 >= 570:
            near_10 += 1

        if 0 <= m300 <= 60:
            delay_5.append(float(m300))
        if 0 <= m600 <= 60:
            delay_10.append(float(m600))

    delay_5.sort()
    delay_10.sort()
    exp_5 = 61.0 / 300.0
    exp_10 = 61.0 / 600.0
    near_5_ratio = near_5 / total
    near_10_ratio = near_10 / total

    return {
        "count": total,
        "near_5min_count": near_5,
        "near_5min_pct": round(near_5_ratio * 100, 1),
        "near_5min_enrichment": round(near_5_ratio / exp_5, 2),
        "near_10min_count": near_10,
        "near_10min_pct": round(near_10_ratio * 100, 1),
        "near_10min_enrichment": round(near_10_ratio / exp_10, 2),
        "mod_300_30s_buckets": buckets_30s,
        "minute_mod_10": min_mod_10,
        "delay_0_60s_after_5min": {
            "count": len(delay_5),
            "p10": _percentile(delay_5, 0.1),
            "median": _percentile(delay_5, 0.5),
            "p90": _percentile(delay_5, 0.9),
        },
        "delay_0_60s_after_10min": {
            "count": len(delay_10),
            "p10": _percentile(delay_10, 0.1),
            "median": _percentile(delay_10, 0.5),
            "p90": _percentile(delay_10, 0.9),
        },
        "mean_batch_near_5min": round(mean(batch_near_5), 2) if batch_near_5 else None,
        "mean_batch_other_5min": round(mean(batch_other_5), 2) if batch_other_5 else None,
    }


def analyze_events(path: Path) -> dict[str, Any]:
    """读取 JSONL 事件流并输出整 5/10 分钟边界检验、延迟分位数与昼夜分布。"""
    baselines = 0
    changes: list[dict[str, Any]] = []
    categories_seen: set[str] = set()
    courses_changed: set[str] = set()
    kind_counts: Counter[str] = Counter()
    hourly: dict[int, Counter[str]] = {h: Counter() for h in range(24)}
    top_releases: Counter[str] = Counter()
    timestamps_ms: list[int] = []

    if path.exists():
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            if "ts_epoch_ms" in rec and isinstance(rec["ts_epoch_ms"], (int, float)):
                timestamps_ms.append(int(rec["ts_epoch_ms"]))
            cat_key = str(rec.get("category_key") or "")
            if cat_key:
                categories_seen.add(cat_key)
            if rec.get("event") == "baseline_loaded":
                baselines += 1
                continue
            if rec.get("event") != "seat_change":
                continue
            changes.append(rec)
            kind = str(rec.get("kind") or "mixed")
            kind_counts[kind] += 1
            hour = int(rec.get("hour", 0)) % 24
            hourly[hour][kind] += 1
            cid = str(rec.get("course_id") or "")
            if cid:
                courses_changed.add(cid)
            if kind in ("full_to_open", "capacity_up"):
                label = str(rec.get("ktmc_name") or rec.get("kcmc_name") or cid)
                top_releases[label] += 1

    first_ts = min(timestamps_ms) if timestamps_ms else None
    last_ts = max(timestamps_ms) if timestamps_ms else None
    duration_hours = (
        round((last_ts - first_ts) / 3_600_000.0, 2)
        if first_ts is not None and last_ts is not None and last_ts >= first_ts
        else 0.0
    )

    full_to_open_events = [e for e in changes if e.get("kind") == "full_to_open"]
    open_drop_events = [e for e in changes if e.get("kind") == "open_drop"]

    day_hours = range(7, 23)
    night_hours = list(range(0, 7)) + [23]

    def _sum_kinds(hours: Any, kind: str) -> int:
        return sum(hourly[h][kind] for h in hours)

    return {
        "file": str(path),
        "baseline_records": baselines,
        "total_change_events": len(changes),
        "categories_seen": len(categories_seen),
        "unique_courses_changed": len(courses_changed),
        "duration_hours": duration_hours,
        "kind_counts": dict(kind_counts),
        "full_to_open_boundary": _boundary_stats(full_to_open_events),
        "open_drop_control_boundary": _boundary_stats(open_drop_events),
        "hourly": {
            f"{h:02d}": {
                "full_to_open": hourly[h]["full_to_open"],
                "open_drop": hourly[h]["open_drop"],
                "open_to_full": hourly[h]["open_to_full"],
                "capacity_up": hourly[h]["capacity_up"],
            }
            for h in range(24)
        },
        "day_vs_night": {
            "day_07_23": {
                "full_to_open": _sum_kinds(day_hours, "full_to_open"),
                "open_drop": _sum_kinds(day_hours, "open_drop"),
                "open_to_full": _sum_kinds(day_hours, "open_to_full"),
                "capacity_up": _sum_kinds(day_hours, "capacity_up"),
            },
            "night_23_07": {
                "full_to_open": _sum_kinds(night_hours, "full_to_open"),
                "open_drop": _sum_kinds(night_hours, "open_drop"),
                "open_to_full": _sum_kinds(night_hours, "open_to_full"),
                "capacity_up": _sum_kinds(night_hours, "capacity_up"),
            },
        },
        "top_released_courses": [
            {"course": name, "count": count} for name, count in top_releases.most_common(10)
        ],
    }


def format_report(summary: dict[str, Any]) -> str:
    lines = [
        "=== 课程放号规律统计报告 ===",
        f"数据文件：{summary['file']}",
        f"观测跨度：{summary['duration_hours']} 小时 | 分类数：{summary['categories_seen']} | 变动课程数：{summary['unique_courses_changed']}",
        f"总变动事件：{summary['total_change_events']} | 分类分布：{summary['kind_counts']}",
        "",
        "--- 整 5 / 10 分钟边界检验（对比均匀随机基准：±30s 内 5min=20.3%, 10min=10.2%）---",
    ]
    for title, key in (
        ("目标组 full_to_open（满员放出）", "full_to_open_boundary"),
        ("对照组 open_drop（未满退课）", "open_drop_control_boundary"),
    ):
        b = summary[key]
        lines.append(
            f"{title}: n={b['count']} | "
            f"5min±30s={b['near_5min_count']} ({b['near_5min_pct']}%, 富集比 {b['near_5min_enrichment']}x) | "
            f"10min±30s={b['near_10min_count']} ({b['near_10min_pct']}%, 富集比 {b['near_10min_enrichment']}x)"
        )
        d5 = b["delay_0_60s_after_5min"]
        d10 = b["delay_0_60s_after_10min"]
        lines.append(
            f"  5min后0-60s延迟(n={d5['count']}): p10={d5['p10']}s median={d5['median']}s p90={d5['p90']}s | "
            f"10min后0-60s延迟(n={d10['count']}): p10={d10['p10']}s median={d10['median']}s p90={d10['p90']}s"
        )
        lines.append(
            f"  单轮批量数均值: 边界={b['mean_batch_near_5min']} vs 非边界={b['mean_batch_other_5min']}"
        )
        lines.append(f"  mod_300 每30s桶: {b['mod_300_30s_buckets']}")
        lines.append(f"  minute%10 分布:  {b['minute_mod_10']}")

    dvn = summary["day_vs_night"]
    lines.extend(
        [
            "",
            "--- 昼夜对比 ---",
            f"日间 07:00-23:00: {dvn['day_07_23']}",
            f"夜间 23:00-07:00: {dvn['night_23_07']}",
            "",
            "--- 按小时分布（满员放出 / 未满退课 / 满额 / 扩容）---",
        ]
    )
    for h in range(24):
        k = f"{h:02d}"
        row = summary["hourly"][k]
        if any(row.values()):
            lines.append(
                f"  {k}:00  full_to_open={row['full_to_open']}  open_drop={row['open_drop']}  "
                f"open_to_full={row['open_to_full']}  capacity_up={row['capacity_up']}"
            )
    if summary["top_released_courses"]:
        lines.append("")
        lines.append("--- 放出最频繁课程 Top 10 ---")
        for item in summary["top_released_courses"]:
            lines.append(f"  {item['course']}: {item['count']}")
    return "\n".join(lines)
