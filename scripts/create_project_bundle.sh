#!/usr/bin/env bash
set -Eeuo pipefail
exec python3 -B "$(dirname "$0")/project.py" "$@"
