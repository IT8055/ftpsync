#!/usr/bin/env bash
# Launcher for ftpsync.py
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$DIR/ftpsync.py" "$@"
