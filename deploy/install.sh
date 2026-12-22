#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

APP_PORT="8084"
PORT_ARG_SET=0
HOST_IP=""
PROD_MODE=0
SKIP_LOAD=0
WITH_DEMO_SEED=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port)
      APP_PORT="${2:?缺少 --port 参数}"
      PORT_ARG_SET=1
      shift 2
      ;;
    --host)
      HOST_IP="${2:?缺少 --host 参数}"
      shift 2
      ;;
    --prod)
      PROD_MODE=1
      shift
      ;;
    --skip-load)
      SKIP_LOAD=1
      shift
      ;;
    --with-demo-seed)
      WITH_DEMO_SEED=1
      shift
      ;;
    *)
      echo "[ERROR] 未知参数: $1" >&2
      echo "用法: ./install.sh [--prod] [--host <内网IP>] [--port <端口>] [--skip-load] [--with-demo-seed]" >&2
      exit 1
      ;;
  esac
done

command -v docker >/dev/null 2>&1 || { echo "[ERROR] 未检测到 docker，请先安装 Docker Engine" >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "[ERROR] 未检测到 docker compose 插件" >&2; exit 1; }

detect_primary_ip() {
  local ip=""
  if command -v ip >/dev/null 2>&1; then
    ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}' || true)"
  fi
  if [[ -z "$ip" ]] && command -v hostname >/dev/null 2>&1; then
    ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  fi
  if [[ -z "$ip" ]]; then
    ip="127.0.0.1"
  fi
  echo "$ip"
}

gen_random() {
  local n="$1"
  python3 - "$n" <<'PY'
import secrets, string, sys
n = int(sys.argv[1])
alphabet = string.ascii_letters + string.digits
print(''.join(secrets.choice(alphabet) for _ in range(n)))
PY
}

if [[ "$SKIP_LOAD" -eq 0 && -d "images" ]]; then
  echo "[INFO] 正在导入离线 Docker 镜像..."
  for archive in images/*.tar.gz images/*.tar; do
    [[ -f "$archive" ]] || continue
    echo "  -> docker load: $archive"
    docker load -i "$archive"
  done
fi

GENERATED_ENV=0
if [[ ! -f ".env" ]]; then
  echo "[INFO] 未检测到 .env，正在从 deploy/.env.prod.example 生成随机强凭据配置..."
  cp deploy/.env.prod.example .env
  GENERATED_ENV=1

  if [[ -z "$HOST_IP" ]]; then
    HOST_IP="$(detect_primary_ip)"
  fi

  AUTH_SEC="$(gen_random 48)"
  SSO_SEC="$(gen_random 32)"
  PG_PW="$(gen_random 24)"
  ADM_PW="$(gen_random 16)"
  REV_PW="$(gen_random 16)"
  RDR_PW="$(gen_random 16)"

  if [[ "$APP_PORT" == "80" ]]; then
    CORS_VAL="http://${HOST_IP},http://127.0.0.1"
  else
    CORS_VAL="http://${HOST_IP}:${APP_PORT},http://127.0.0.1:${APP_PORT}"
  fi
  SEED_VAL="0"
  if [[ "$WITH_DEMO_SEED" -eq 1 ]]; then
    SEED_VAL="1"
  fi

  python3 - "$APP_PORT" "$CORS_VAL" "$AUTH_SEC" "$SSO_SEC" "$PG_PW" "$ADM_PW" "$REV_PW" "$RDR_PW" "$SEED_VAL" <<'PY'
from pathlib import Path
import sys

app_port, cors_val, auth_sec, sso_sec, pg_pw, adm_pw, rev_pw, rdr_pw, seed_val = sys.argv[1:]
p = Path('.env')
replacements = {
    'APP_PORT': app_port,
    'CORS_ORIGINS': cors_val,
    'AUTH_SECRET': auth_sec,
    'SSO_SECRET': sso_sec,
    'POSTGRES_PASSWORD': pg_pw,
    'DATABASE_URL': f'postgresql+psycopg2://policyguard:{pg_pw}@postgres:5432/policyguard',
    'POLICYGUARD_ADMIN_PASSWORD': adm_pw,
    'POLICYGUARD_REVIEWER_PASSWORD': rev_pw,
    'POLICYGUARD_READER_PASSWORD': rdr_pw,
    'SEED_DEMO_DATA': seed_val,
}
lines = []
for ln in p.read_text(encoding='utf-8').splitlines():
    if '=' in ln and not ln.lstrip().startswith('#'):
        k = ln.split('=', 1)[0].strip()
        if k in replacements:
            lines.append(f'{k}={replacements[k]}')
            continue
    lines.append(ln)
p.write_text('\n'.join(lines) + '\n', encoding='utf-8')
PY
  chmod 600 .env
  echo "[INFO] 已生成 .env（权限 600）；CORS_ORIGINS=${CORS_VAL}"
else
  echo "[INFO] 检测到已有 .env，保留现有配置不覆盖。"
  EXISTING_PORT="$(grep -E '^APP_PORT=' .env | tail -n1 | cut -d= -f2- | tr -d '\r' || true)"
  if [[ -n "$EXISTING_PORT" ]]; then
    if [[ "$PORT_ARG_SET" -eq 1 && "$EXISTING_PORT" != "$APP_PORT" ]]; then
      echo "[NOTICE] 检测到同时传入 --port ${APP_PORT}，但已有 .env 配置 APP_PORT=${EXISTING_PORT}，将以 .env 为准。"
    fi
    APP_PORT="$EXISTING_PORT"
  fi
fi

COMPOSE_ARGS=(-f docker-compose.yml)
if [[ "$PROD_MODE" -eq 1 ]]; then
  COMPOSE_ARGS+=(-f docker-compose.prod.yml)
  echo "[INFO] 正在执行生产环境安全预检..."
  python3 scripts/check_prod_env.py --env-file .env
fi

if [[ -d "deploy/searxng" ]]; then
  chmod -R a+rwX deploy/searxng || true
fi

mkdir -p data/pgdata data/redis-data data/storage

echo "[INFO] 正在启动五容器（--no-build）..."
docker compose "${COMPOSE_ARGS[@]}" up -d --no-build

READY_URL="http://127.0.0.1:${APP_PORT}/api/health/ready"
echo "[INFO] 等待服务就绪: ${READY_URL}"
OK=0
for _ in $(seq 1 45); do
  if curl -fsS "$READY_URL" >/dev/null 2>&1; then
    OK=1
    break
  fi
  sleep 2
done
if [[ "$OK" -ne 1 ]]; then
  echo "[ERROR] 服务在 90 秒内未就绪，请运行 ./ctl.sh logs app 排查" >&2
  exit 1
fi

echo "[INFO] 正在执行全量幂等初始化（迁移 + 政策包导入）..."
docker compose "${COMPOSE_ARGS[@]}" exec -T app python scripts/init_prod.py

echo "[INFO] 正在执行生产安全冒烟..."
curl -fsS "$READY_URL" | grep -q '"status":"ready"'
EXPECTED_VERSION="$(grep -E '^APP_VERSION=' .env | tail -n1 | cut -d= -f2- | tr -d '\r' || true)"
if [[ -z "$EXPECTED_VERSION" ]]; then
  EXPECTED_VERSION="1.0.0"
fi
HEALTH_JSON="$(curl -fsS "http://127.0.0.1:${APP_PORT}/api/health")"
if ! echo "$HEALTH_JSON" | grep -q "\"version\":\"${EXPECTED_VERSION}\""; then
  echo "[ERROR] /api/health 版本号核验失败，期望 \"version\":\"${EXPECTED_VERSION}\"，实际返回：${HEALTH_JSON}" >&2
  exit 1
fi
if [[ "$PROD_MODE" -eq 1 ]]; then
  UI_JSON="$(curl -fsS "http://127.0.0.1:${APP_PORT}/api/config/ui")"
  echo "$UI_JSON" | grep -q '"show_demo_login":false'
  BRAND_JSON="$(curl -fsS "http://127.0.0.1:${APP_PORT}/api/platform/branding")"
  echo "$BRAND_JSON" | grep -q '"captcha_required":true'
  echo "$BRAND_JSON" | grep -q '"agreement_required":true'
  DOCS_CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${APP_PORT}/docs")"
  if [[ "$DOCS_CODE" != "404" ]]; then
    echo "[ERROR] 生产态 /docs 期望 404，实际返回 ${DOCS_CODE}" >&2
    exit 1
  fi
fi

echo "[OK] 策衡部署与初始化完成！访问地址：http://${HOST_IP:-<内网IP>}:${APP_PORT}"
if [[ "$GENERATED_ENV" -eq 1 ]]; then
  echo "[NOTICE] 初始三角色随机密码已写入 .env（chmod 600），请安全提取并交付客户首登修改。"
  echo "[NOTICE] 如需启用内网 LLM 解读与问答，请补填 .env 中的 PRIVATE_API_KEY 后执行："
  echo "         docker compose ${COMPOSE_ARGS[*]} up -d --force-recreate app"
fi
