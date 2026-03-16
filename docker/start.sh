#!/usr/bin/env sh
set -e

# Optional Tor daemon inside the same image (SOCKS on 9050)
if [ -z "$DISABLE_EMBEDDED_TOR" ]; then
  echo "[start] launching embedded tor (SOCKS 9050)"
  tor -f /etc/tor/torrc &
  TOR_PID=$!
  export ENABLE_ONION_RESOLVER=${ENABLE_ONION_RESOLVER:-1}
  export TOR_SOCKS_HOST=${TOR_SOCKS_HOST:-127.0.0.1}
  export TOR_SOCKS_PORT=${TOR_SOCKS_PORT:-9050}
fi

echo "[start] starting API on port ${PORT:-6500}"
exec uvicorn leakscan.api.app:app --host 0.0.0.0 --port ${PORT:-6500}

