#!/bin/bash
# Start the dashboard server.
# Usage: ./start-dashboard.sh [port] [--lan] [--cert cert.pem --key key.pem]
#   default: http://localhost:8000, this machine only; --lan also listens on the local network.
cd "$(dirname "$0")"
PY=python3; [ -x .venv/bin/python ] && PY=.venv/bin/python
exec "$PY" src/web_server.py "$@"
