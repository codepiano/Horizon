#!/bin/sh
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
export LC_ALL=C.UTF-8
set -eu
cd "$(dirname "$0")/.."
exec python3.13 -IB scripts/service.py init
