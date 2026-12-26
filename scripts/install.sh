#!/bin/bash
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
export LC_ALL=C.UTF-8
# The release builder invokes this inside a fresh immutable snapshot.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
export UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
if [[ -n "${XDG_CACHE_HOME:-}" ]]; then
  export UV_CACHE_DIR="$XDG_CACHE_HOME/uv"
fi
if [[ ! -x .venv/bin/python ]]; then
  python3.13 -I -m venv --without-pip --copies .venv
fi
requirements=$(mktemp)
trap 'rm -f "$requirements"' EXIT
env -u UV_DEFAULT_INDEX -u UV_INDEX_URL uv --no-config export --offline --locked --no-dev --no-emit-project --python .venv/bin/python --format requirements-txt > "$requirements"
uv --no-config pip install --python .venv/bin/python --no-deps --require-hashes -r "$requirements"
.venv/bin/python -EsB -c 'import src.mcp.http_server'
