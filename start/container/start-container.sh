#!/usr/bin/env bash
set -euo pipefail

# 这个脚本由 VPS 运维人员从仓库任意目录调用，统一转到 deploy/ 下执行
# Docker Compose，并确保桌面与容器共用 web-agent/.env 中的应用配置。
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
DEPLOY_DIR="$PROJECT_ROOT/deploy"
MODEL_ENV_FILE="${WEB_TEST_AGENT_MODEL_ENV_FILE:-$PROJECT_ROOT/web-agent/.env}"
DEPLOY_ENV_FILE="${WEB_TEST_AGENT_CONTAINER_ENV_FILE:-$DEPLOY_DIR/.env}"
MODE="${1:-help}"
SOURCE_SHA="$(git -C "$PROJECT_ROOT" rev-parse HEAD 2>/dev/null || printf '0000000000000000000000000000000000000000')"

if [ -f "$MODEL_ENV_FILE" ]; then
  MODEL_ENV_FILE="$(cd "$(dirname "$MODEL_ENV_FILE")" && pwd)/$(basename "$MODEL_ENV_FILE")"
fi

if [ -f "$DEPLOY_ENV_FILE" ]; then
  DEPLOY_ENV_FILE="$(cd "$(dirname "$DEPLOY_ENV_FILE")" && pwd)/$(basename "$DEPLOY_ENV_FILE")"
fi

fail() {
  printf '容器启动失败：%s\n' "$*" >&2
  exit 1
}

require_compose() {
  command -v docker >/dev/null 2>&1 || fail "未找到 Docker Engine。"
  docker compose version >/dev/null 2>&1 || fail "未找到 Docker Compose v2。"
}

require_env_files() {
  [ -f "$MODEL_ENV_FILE" ] || fail "未找到模型配置 $MODEL_ENV_FILE。请先创建 web-agent/.env。"
  [ -f "$DEPLOY_ENV_FILE" ] || fail "未找到部署配置 $DEPLOY_ENV_FILE。请先按 start/container/README.md 创建部署配置。"
}

# 校验 deploy/.env 中的 H5 登录配置，由 bootstrap、up、config 在调用 Compose 前执行。
# Caddy 只接受 bcrypt 哈希，且 Compose 会把单个 $ 当作变量插值，所以哈希里的每个 $
# 必须写成 $$；这里提前拦截空值、明文密码和未转义的哈希，避免 Web 容器起不来或密码失效。
require_basic_auth() {
  local auth_user auth_hash
  auth_user="$(sed -n 's/^H5_BASIC_AUTH_USER=//p' "$DEPLOY_ENV_FILE" | tail -n 1)"
  auth_hash="$(sed -n 's/^H5_BASIC_AUTH_HASH=//p' "$DEPLOY_ENV_FILE" | tail -n 1)"
  [ -n "$auth_user" ] || fail "部署配置缺少 H5_BASIC_AUTH_USER，H5 必须配置登录账号。"
  [ -n "$auth_hash" ] || fail "部署配置缺少 H5_BASIC_AUTH_HASH，请按 deploy/README.md 生成密码哈希。"
  printf '%s' "$auth_hash" | grep -Eq '^\$\$2[aby]\$\$[0-9]{2}\$\$[./A-Za-z0-9]{53}$' \
    || fail "H5_BASIC_AUTH_HASH 不是转义后的 bcrypt 哈希（应以 \$\$2a\$\$ 开头，每个 \$ 写成 \$\$），请按 deploy/README.md 重新生成。"
}

run_compose() {
  (
    cd "$DEPLOY_DIR"
    DEPLOYED_SHA="$SOURCE_SHA" docker compose \
        --env-file "$MODEL_ENV_FILE" \
        --env-file "$DEPLOY_ENV_FILE" \
        "$@"
  )
}

print_service_group() {
  local title="$1"
  shift
  printf '\n%s\n' "$title"
  run_compose ps "$@"
}

print_help() {
  cat <<'EOF'
用法：bash start/container/start-container.sh <操作> [参数]

操作：
  bootstrap       首次从当前源码构建并启动容器。
  up              使用模型配置与部署配置启动或恢复服务。
  down            停止服务，保留命名卷和宿主机数据。
  logs [服务...]  持续查看所有服务或指定服务的日志。
  status          查看服务状态。
  config          校验并输出 Docker Compose 解析后的配置。

版本升级由部署人员更新源码后重新执行 bootstrap，不提供 H5 在线更新入口。
完整的初始化、权限和手工升级说明见 deploy/README.md。
EOF
}

case "$MODE" in
  bootstrap)
    require_compose
    require_env_files
    require_basic_auth
    run_compose config --quiet
    run_compose build
    run_compose up -d --wait
    ;;
  up)
    require_compose
    require_env_files
    require_basic_auth
    run_compose config --quiet
    run_compose up -d --wait
    ;;
  down)
    require_compose
    require_env_files
    run_compose down
    ;;
  logs)
    require_compose
    require_env_files
    shift || true
    run_compose logs -f "$@"
    ;;
  status)
    require_compose
    require_env_files
    print_service_group "核心运行组（Agent / Scheduler）" agent scheduler
    print_service_group "访问入口组（Web）" web
    ;;
  config)
    require_compose
    require_env_files
    require_basic_auth
    run_compose config
    ;;
  help|-h|--help)
    print_help
    ;;
  *)
    print_help
    fail "不支持的操作：$MODE"
    ;;
esac
