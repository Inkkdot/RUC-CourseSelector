#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v uv >/dev/null 2>&1; then
  echo "[错误] 未检测到 uv，请先安装：curl -LsSf https://astral.sh/uv/install.sh | sh"
  exit 1
fi

if [[ ! -d ".venv" ]]; then
  uv sync
fi

echo "正在启动本地 Web 控制台（http://127.0.0.1:18080）..."
exec uv run --no-sync main.py gui --open
