#!/bin/sh
# A loopback host is deliberately independent of the desktop window.
set -eu
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.npm-global/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/nohup python3 -I -B ./host/nestra_update.py --bundle ui --host 127.0.0.1 --port "${1:-8787}"
