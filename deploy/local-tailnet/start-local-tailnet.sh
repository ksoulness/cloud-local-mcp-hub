#!/usr/bin/env bash
# Mode 2 (Local PC Direct Server + Tailnet) launcher for macOS / Linux.
# Usage:
#   ./start-local-tailnet.sh serve      # Tailnet-private HTTPS (tailscale serve)
#   ./start-local-tailnet.sh funnel     # Public HTTPS via Tailscale Funnel (no VPS needed)
#   ./start-local-tailnet.sh tailnet-ip # Bind strictly to local Tailscale 100.x.y.z IP
set -euo pipefail

MODE="${1:-serve}"
ENV_DIR="${CLHUB_STATE_DIR:-$HOME/.cloud-local-hub}"
GUARD_PORT="${GUARD_BIND_PORT:-8789}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

GUARD_ENV="$ENV_DIR/guard.env"
if [[ ! -f "$GUARD_ENV" ]]; then
  echo "Missing $GUARD_ENV. Run: clhub init-tokens --out-dir \"$ENV_DIR\"" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "$GUARD_ENV"
set +a

export GUARD_BIND_PORT="$GUARD_PORT"

case "$MODE" in
  serve)
    export GUARD_BIND_HOST="127.0.0.1"
    export GUARD_ALLOW_TAILNET_BIND="0"
    tailscale serve --bg "http://127.0.0.1:${GUARD_PORT}"
    echo "[Tailscale] Private Tailnet HTTPS enabled via tailscale serve -> 127.0.0.1:${GUARD_PORT}"
    ;;
  funnel)
    export GUARD_BIND_HOST="127.0.0.1"
    export GUARD_ALLOW_TAILNET_BIND="0"
    tailscale funnel --bg "http://127.0.0.1:${GUARD_PORT}"
    echo "[Tailscale] Public HTTPS enabled via tailscale funnel -> 127.0.0.1:${GUARD_PORT}"
    ;;
  tailnet-ip)
    TS_IP="$(tailscale ip -4 | head -n 1 | tr -d '[:space:]')"
    if [[ -z "$TS_IP" ]]; then
      echo "Could not resolve local Tailscale IPv4 via 'tailscale ip -4'" >&2
      exit 1
    fi
    export GUARD_BIND_HOST="$TS_IP"
    export GUARD_ALLOW_TAILNET_BIND="1"
    echo "[Tailnet] Binding guard strictly to ${TS_IP}:${GUARD_PORT}"
    ;;
  *)
    echo "Usage: $0 {serve|funnel|tailnet-ip}" >&2
    exit 2
    ;;
esac

exec "$PYTHON_BIN" -m cloud_local_hub.guard
