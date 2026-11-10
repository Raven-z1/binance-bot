#!/usr/bin/env bash
set -e

PORT=${1:-${PORT:-8000}}
HOST=${2:-${HOST:-"0.0.0.0"}}

echo "=========================================================="
echo " Starting Binance USD-M Futures Bot..."
echo " Web UI running at: http://${HOST}:${PORT}"
echo " Mobile optimized dashboard"
echo "=========================================================="

export PORT HOST
exec python3 app.py
