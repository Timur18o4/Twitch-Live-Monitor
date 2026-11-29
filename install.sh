#!/bin/sh
set -eu

SOURCE_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PYTHON="$(command -v python3 || true)"
if [ -z "$PYTHON" ]; then
    printf '%s\n' "Python 3 wurde nicht gefunden. Installiere Python 3.10 oder neuer und starte install.sh erneut." >&2
    exit 1
fi

exec "$PYTHON" "$SOURCE_DIR/install.py"
