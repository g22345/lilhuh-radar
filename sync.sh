#!/usr/bin/env bash
set -euo pipefail
export PATH="/Users/matthewlam/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd "$(dirname "$0")"
echo "=== [$(date '+%Y-%m-%d %H:%M:%S %Z')] sync start ==="
/usr/local/bin/python3 collect.py "$@"
/usr/local/bin/python3 encrypt_publish.py --publish
echo "=== [$(date '+%Y-%m-%d %H:%M:%S %Z')] sync done ==="
