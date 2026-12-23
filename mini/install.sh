#!/usr/bin/env bash
# Orcastra Mini in one command from this tree. All options: python3 mini/install.py install --help
#   ./mini/install.sh --host mini.lan [--port 6969] [--auto-unseal] [--flow]
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
command -v python3 >/dev/null || { echo "!! python3 is required" >&2; exit 1; }
exec python3 "$here/install.py" install "$@"
