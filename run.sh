#!/usr/bin/env bash
# 本地直接运行（需先 pip install -r requirements.txt）。
set -euo pipefail
cd "$(dirname "$0")"
export DB_PATH="${DB_PATH:-$PWD/data/circulating_water.db}"
PORT="${PORT:-8000}"
export PORT
exec python3 -m app.server
