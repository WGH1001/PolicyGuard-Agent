#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

COMPOSE_ARGS=(-f docker-compose.yml)
if [[ -f "docker-compose.prod.yml" && -f ".env" ]] && grep -qE '^DEBUG=0\s*$' .env; then
  COMPOSE_ARGS+=(-f docker-compose.prod.yml)
fi
if [[ "${PROD:-0}" == "1" ]]; then
  COMPOSE_ARGS=(-f docker-compose.yml -f docker-compose.prod.yml)
fi

CMD="${1:-status}"
shift || true

case "$CMD" in
  status)
    docker compose "${COMPOSE_ARGS[@]}" ps
    ;;
  logs)
    docker compose "${COMPOSE_ARGS[@]}" logs -f --tail=200 "$@"
    ;;
  restart)
    docker compose "${COMPOSE_ARGS[@]}" restart "$@"
    ;;
  up)
    docker compose "${COMPOSE_ARGS[@]}" up -d --no-build
    ;;
  down)
    docker compose "${COMPOSE_ARGS[@]}" down
    ;;
  init)
    docker compose "${COMPOSE_ARGS[@]}" exec -T app python scripts/init_prod.py "$@"
    ;;
  check)
    python3 scripts/check_prod_env.py --env-file .env
    ;;
  backup)
    mkdir -p backups
    TS="$(date +%Y%m%d_%H%M%S)"
    OUT="backups/policyguard_${TS}.sql.gz"
    PG_USER="$(grep -E '^POSTGRES_USER=' .env | tail -n1 | cut -d= -f2- | tr -d '\r' || echo policyguard)"
    PG_DB="$(grep -E '^POSTGRES_DB=' .env | tail -n1 | cut -d= -f2- | tr -d '\r' || echo policyguard)"
    docker compose "${COMPOSE_ARGS[@]}" exec -T postgres pg_dump -U "${PG_USER:-policyguard}" "${PG_DB:-policyguard}" | gzip > "$OUT"
    echo "[OK] 数据库已备份至: $OUT"
    ;;
  restore)
    DUMP_FILE="${1:?请指定备份文件路径，如 ./ctl.sh restore backups/policyguard_xxx.sql.gz}"
    [[ -f "$DUMP_FILE" ]] || { echo "[ERROR] 备份文件不存在: $DUMP_FILE" >&2; exit 1; }
    read -r -p "确定使用 ${DUMP_FILE} 覆盖恢复当前数据库？输入 yes 确认: " CONFIRM
    [[ "$CONFIRM" == "yes" ]] || { echo "[INFO] 已取消恢复。"; exit 0; }
    PG_USER="$(grep -E '^POSTGRES_USER=' .env | tail -n1 | cut -d= -f2- | tr -d '\r' || echo policyguard)"
    PG_DB="$(grep -E '^POSTGRES_DB=' .env | tail -n1 | cut -d= -f2- | tr -d '\r' || echo policyguard)"
    gunzip -c "$DUMP_FILE" | docker compose "${COMPOSE_ARGS[@]}" exec -T postgres psql -U "${PG_USER:-policyguard}" -d "${PG_DB:-policyguard}"
    echo "[OK] 数据库恢复完成。"
    ;;
  smoke)
    PORT="$(grep -E '^APP_PORT=' .env 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '\r' || true)"
    PORT="${PORT:-8084}"
    curl -fsS "http://127.0.0.1:${PORT}/api/health/ready"
    echo ""
    curl -fsS "http://127.0.0.1:${PORT}/api/config/ui"
    echo ""
    curl -fsS "http://127.0.0.1:${PORT}/api/platform/branding"
    echo ""
    ;;
  *)
    echo "用法: ./ctl.sh {status|logs [svc]|restart [svc]|up|down|init|check|backup|restore <file>|smoke}" >&2
    exit 1
    ;;
esac
