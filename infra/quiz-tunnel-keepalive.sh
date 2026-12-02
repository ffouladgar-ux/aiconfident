#!/bin/bash
# Legacy scheduler entry point; stable URL checks replace quick-tunnel churn.
set -euo pipefail
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
exec "$HOME/venvs/hermes-cron/bin/python" "$SCRIPT_DIR/quiz-stable-supervisor.py"
