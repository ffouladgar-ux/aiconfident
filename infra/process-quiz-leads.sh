#!/bin/bash
# Scheduled transactional queue sender. Credential and policy files are read
# by the processor each invocation; no gateway environment is required.
set -euo pipefail
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
exec "$HOME/venvs/hermes-cron/bin/python" "$SCRIPT_DIR/process-quiz-leads.py" "$@"
