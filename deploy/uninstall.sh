#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

COMPOSE_ARGS=(-f docker-compose.yml)
if [[ -f "docker-compose.prod.yml" ]]; then
  COMPOSE_ARGS+=(-f docker-compose.prod.yml)
fi

read -r -p "确定停止并移除策衡四容器及网络（默认保留 data/ 与 .env）？输入 yes 确认: " CONFIRM
if [[ "$CONFIRM" != "yes" ]]; then
  echo "[INFO] 已取消卸载。"
  exit 0
fi

docker compose "${COMPOSE_ARGS[@]}" down
echo "[OK] 四容器与网络已移除；业务数据（data/）与配置（.env）已保留。"
