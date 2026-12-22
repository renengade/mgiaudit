#!/usr/bin/env bash
# One-command Docker deployment (build image if needed and start in background).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if ! command -v docker >/dev/null 2>&1; then
  echo "未找到 docker，请先安装 Docker Desktop / Docker Engine。" >&2
  exit 1
fi

if docker compose version >/dev/null 2>&1; then
  COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE=(docker-compose)
else
  echo "未找到 docker compose，请升级 Docker 或安装 docker-compose。" >&2
  exit 1
fi

# 默认让容器运行在宿主当前用户 UID/GID，便于直接编辑挂载目录里的配置文件。
export DATAMASK_UID="${DATAMASK_UID:-$(id -u)}"
export DATAMASK_GID="${DATAMASK_GID:-$(id -g)}"
# 国内网络默认使用阿里云 PyPI 镜像；可用 PIP_INDEX_URL=https://pypi.org/simple 覆盖。
export PIP_INDEX_URL="${PIP_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple/}"

"${COMPOSE[@]}" up -d --build
PORT="${DATAMASK_PORT:-8501}"
BIND="${DATAMASK_BIND:-127.0.0.1}"
echo
echo "datamask 已启动：http://${BIND}:${PORT}"
echo "持久化数据目录：${DATAMASK_HOST_DATA:-$ROOT_DIR/docker-data}"
echo "查看日志：${COMPOSE[*]} logs -f datamask"
echo "停止服务：${COMPOSE[*]} down"
