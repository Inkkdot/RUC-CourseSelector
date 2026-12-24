#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "用法: $0 <user@host> [remote_project_dir] [local_data_dir]"
  exit 1
fi

REMOTE_HOST="$1"
REMOTE_DIR="${2:-/opt/RUC-CourseSelector}"
DATA_DIR="${3:-$(cd "$(dirname "$0")/.." && pwd)/.data}"

SESSION_FILE="${DATA_DIR}/query-session.json"
TARGETS_FILE="${DATA_DIR}/targets.json"

[[ -f "$SESSION_FILE" ]] || { echo "未找到 ${SESSION_FILE}，请先运行 choose 或 choose --observe-only。"; exit 1; }

ssh "$REMOTE_HOST" "mkdir -p '${REMOTE_DIR}/.data' && chmod 700 '${REMOTE_DIR}/.data'"
if [[ -f "$TARGETS_FILE" ]]; then
  scp "$TARGETS_FILE" "${REMOTE_HOST}:${REMOTE_DIR}/.data/targets.json.tmp"
  ssh "$REMOTE_HOST" "chmod 600 '${REMOTE_DIR}/.data/targets.json.tmp' && mv '${REMOTE_DIR}/.data/targets.json.tmp' '${REMOTE_DIR}/.data/targets.json'"
else
  echo "未找到 targets.json，仅同步 query-session.json（适用于 observe 只读观测模式）。"
fi

scp "$SESSION_FILE" "${REMOTE_HOST}:${REMOTE_DIR}/.data/query-session.json.tmp"
ssh "$REMOTE_HOST" "chmod 600 '${REMOTE_DIR}/.data/query-session.json.tmp' && mv '${REMOTE_DIR}/.data/query-session.json.tmp' '${REMOTE_DIR}/.data/query-session.json'"

echo "同步完成。远端 --watch-session 进程将在 5 秒内自动热重载新会话。"
