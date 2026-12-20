#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 collect.py "$@"
python3 encrypt_publish.py --publish
