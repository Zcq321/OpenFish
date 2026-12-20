#!/bin/sh
set -eu
cd "$(dirname "$0")"
matches_lock() {
    "$1" - <<'PY'
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
if sys.version_info < (3, 11):
    sys.exit("OpenFish requires Python 3.11 or newer (tested on 3.12)")
try:
    for line in Path("requirements.lock").read_text().splitlines():
        name, wanted = line.split("==")
        if version(name) != wanted:
            sys.exit(1)
except PackageNotFoundError:
    sys.exit(1)
PY
}
if [ -x .venv/bin/python ] && matches_lock .venv/bin/python; then
    exec .venv/bin/python -m openfish
fi
if matches_lock python3; then exec python3 -m openfish; fi
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
exec .venv/bin/python -m openfish

