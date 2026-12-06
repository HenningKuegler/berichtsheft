#!/usr/bin/env sh
# bApp Berichtsheft starten (Linux/macOS)
set -e
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
    echo "Python 3.10 oder neuer wird benötigt." >&2
    exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
    echo "Richte die Anwendung beim ersten Start ein ..."
    "$PY" -m venv .venv || {
        echo "venv konnte nicht angelegt werden (Debian/Ubuntu: sudo apt install python3-venv)" >&2
        exit 1
    }
    .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
fi

exec .venv/bin/python -m berichtsheft "$@"
