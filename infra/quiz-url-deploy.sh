#!/bin/bash
# Stable capture URL verifier. Publishing is an explicit reviewed deployment,
# never an automated git reset/commit/push from a background health check.
set -euo pipefail
URL_FILE="${URL_FILE:-$HOME/.hermes/quiz-tunnel-url.txt}"
PAGE_URL="${PAGE_URL:-https://ffouladgar-ux.github.io/aiconfident/quiz.html}"
NEW="${1:-}"
if [ -z "$NEW" ]; then
  [ -s "$URL_FILE" ] || { echo 'quiz-url-deploy: FAIL URL file missing'; exit 1; }
  NEW=$(tr -d '[:space:]' < "$URL_FILE")
fi
if [ "$NEW" != 'https://leahs-macbook-pro.taild256a4.ts.net/quiz' ]; then
  echo 'quiz-url-deploy: FAIL unexpected endpoint; refusing automatic publication'
  exit 1
fi
HTML=$(curl -fsSL --max-time 25 "$PAGE_URL")
if ! printf '%s' "$HTML" | grep -F "const WEBHOOK_URL = '$NEW';" >/dev/null; then
  echo 'quiz-url-deploy: FAIL published quiz does not use the stable endpoint'
  exit 1
fi
echo 'quiz-url-deploy: OK stable endpoint present in published quiz (no repository mutation)'
