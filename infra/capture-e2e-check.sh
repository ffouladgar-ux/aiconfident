#!/bin/bash
# Stable public URL guard. No cloudflared PID assertions for a non-Cloudflare route.
set -euo pipefail
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
PYTHON="${QUIZ_PYTHON:-$HOME/venvs/hermes-cron/bin/python}"
[ -x "$PYTHON" ] || PYTHON=/usr/bin/python3
exec "$PYTHON" "$SCRIPT_DIR/quiz-stable-health.py" "$@"
