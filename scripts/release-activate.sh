#!/bin/sh
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
export LC_ALL=C.UTF-8
set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3.13 -IB "$SCRIPT_DIR/../tooling/release/adapter.py" activate "$@"
