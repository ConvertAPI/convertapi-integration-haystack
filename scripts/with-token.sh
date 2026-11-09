#!/bin/zsh
# Runs a command with CONVERTAPI_TOKEN read from a token file (default: the integration tests).
# The token is never echoed, and it is masked if anything prints it.
#   scripts/with-token.sh                        # live integration tests
#   scripts/with-token.sh .venv/bin/python x.py  # any command
set -o pipefail
cd "${0:A:h}/.."
TOKEN_FILE="${CONVERTAPI_TOKEN_FILE:-$HOME/.config/convertapi/convertapi-production-api-token}"
[[ -s "$TOKEN_FILE" ]] || { echo "token file missing: $TOKEN_FILE" >&2; exit 2; }
export CONVERTAPI_TOKEN="$(tr -d '\r\n' < "$TOKEN_FILE")"
(( $# )) || set -- .venv/bin/python -m pytest -m integration -p no:cacheprovider
"$@" 2>&1 | python3 -I -c '
import os, sys
token = os.environ.get("CONVERTAPI_TOKEN", "")
for line in sys.stdin:
    sys.stdout.write(line.replace(token, "***MASKED***") if token else line)
    sys.stdout.flush()
'
