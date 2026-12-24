"""将放号观测事件同步导出为 CSV 文件（.data/seat-changes.csv），便于 Excel/Pandas 分析。"""

from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import Any

from src.paths import DATA_DIR

EXTENSION_INFO = {
    "name": "csv_exporter",
    "description": "将 observer 捕获的放号事件实时追加导出为 .data/seat-changes.csv",
}

CSV_COLUMNS = [
    "ts_local_iso",
    "kind",
    "category_label",
    "kcbh",
    "kth",
    "kcmc_name",
    "ktmc_name",
    "prev_xkrs",
    "xkrs",
    "prev_xxrs",
    "xxrs",
    "surplus",
    "mod_300_sec",
    "batch_size_in_poll",
    "server_check_time",
]


def _target_path() -> Path:
    override = os.environ.get("RUC_CSV_EXPORT_PATH")
    if override:
        return Path(override)
    return DATA_DIR / "seat-changes.csv"


def on_seat_change(payload: dict[str, Any]) -> None:
    path = _target_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    need_header = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        if need_header:
            writer.writeheader()
        writer.writerow({col: payload.get(col, "") for col in CSV_COLUMNS})
