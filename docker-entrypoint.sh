#!/usr/bin/env bash
# 容器入口：先幂等初始化 SQLite 并写入样例试验，再启动 WSGI 服务。
set -euo pipefail
cd /app

echo "[entrypoint] initializing database at ${DB_PATH:-/app/data/circulating_water.db}"
python -m app.seed

exec "$@"
