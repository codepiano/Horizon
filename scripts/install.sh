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
env -u UV_DEFAULT_INDEX -u UV_INDEX_URL uv --no-config export --offline --locked --no-dev --extra openbb --no-emit-project --python .venv/bin/python --format requirements-txt > "$requirements"
uv --no-config pip install --python .venv/bin/python --no-deps --require-hashes -r "$requirements"
# OpenBB generates extension modules on first import. Do this before sealing
# the release, with a disposable settings directory and no user credentials.
.venv/bin/python -EsB - <<'PY'
import os
import tempfile
import src.mcp.http_server

with tempfile.TemporaryDirectory() as settings:
    os.environ["HOME"] = settings
    from openbb import obb
    assert callable(obb.news.company) and callable(obb.equity.fundamental.filings)
PY
