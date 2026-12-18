#!/usr/bin/env bash
# Mode 2 (Local PC Direct Server + Tailnet) launcher for macOS / Linux.
# Usage:
#   ./deploy/local-tailnet/start-local-tailnet.sh serve [--env-dir DIR] [--start-puller]
#   ./deploy/local-tailnet/start-local-tailnet.sh funnel [--env-dir DIR] [--start-puller]
#   ./deploy/local-tailnet/start-local-tailnet.sh tailnet-ip [--env-dir DIR] [--start-puller]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

MODE="serve"
ENV_DIR="${CLHUB_STATE_DIR:-$HOME/.cloud-local-hub}"
GUARD_PORT="${GUARD_BIND_PORT:-8789}"
START_PULLER=0

if [[ $# -gt 0 && "${1:-}" != --* ]]; then
  MODE="$1"
  shift
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-dir)
      ENV_DIR="${2:?missing value for --env-dir}"
      shift 2
      ;;
    --port)
      GUARD_PORT="${2:?missing value for --port}"
      shift 2
      ;;
    --start-puller)
      START_PULLER=1
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [serve|funnel|tailnet-ip] [--env-dir DIR] [--port 8789] [--start-puller]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

resolve_python() {
  if [[ -n "${PYTHON_BIN:-}" && -x "${PYTHON_BIN}" ]]; then
    echo "$PYTHON_BIN"
    return 0
  fi
  if [[ -x "$REPO_ROOT/.venv/bin/python3" ]]; then
    echo "$REPO_ROOT/.venv/bin/python3"
    return 0
  fi
  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return 0
  fi
  echo "Could not find python3 (or $REPO_ROOT/.venv/bin/python3)." >&2
  return 1
}

resolve_tailscale() {
  if [[ -n "${TAILSCALE_BIN:-}" && -x "${TAILSCALE_BIN}" ]]; then
    echo "$TAILSCALE_BIN"
    return 0
  fi
  if command -v tailscale >/dev/null 2>&1; then
    command -v tailscale
    return 0
  fi
  for cand in \
    /opt/homebrew/bin/tailscale \
    /usr/local/bin/tailscale \
    /Applications/Tailscale.app/Contents/MacOS/Tailscale; do
    if [[ -x "$cand" ]]; then
      echo "$cand"
      return 0
    fi
  done
  echo "Could not locate Tailscale CLI (checked PATH, /opt/homebrew/bin, /usr/local/bin, and /Applications/Tailscale.app)." >&2
  return 1
}

PYTHON_BIN="$(resolve_python)"
TAILSCALE_BIN="$(resolve_tailscale)"

GUARD_ENV="$ENV_DIR/guard.env"
if [[ ! -f "$GUARD_ENV" ]]; then
  echo "Missing $GUARD_ENV. Run: clhub setup --out-dir \"$ENV_DIR\"" >&2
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
    "$TAILSCALE_BIN" serve --bg "http://127.0.0.1:${GUARD_PORT}"
    echo "[Tailscale] Private Tailnet HTTPS enabled via tailscale serve -> 127.0.0.1:${GUARD_PORT}"
    ;;
  funnel)
    export GUARD_BIND_HOST="127.0.0.1"
    export GUARD_ALLOW_TAILNET_BIND="0"
    "$TAILSCALE_BIN" funnel --bg "http://127.0.0.1:${GUARD_PORT}"
    echo "[Tailscale] Public HTTPS enabled via tailscale funnel -> 127.0.0.1:${GUARD_PORT}"
    ;;
  tailnet-ip)
    TS_IP="$("$TAILSCALE_BIN" ip -4 | head -n 1 | tr -d '[:space:]')"
    if [[ -z "$TS_IP" ]]; then
      echo "Could not resolve local Tailscale IPv4 via '$TAILSCALE_BIN ip -4'" >&2
      exit 1
    fi
    export GUARD_BIND_HOST="$TS_IP"
    export GUARD_ALLOW_TAILNET_BIND="1"
    echo "[Tailnet] Binding guard strictly to ${TS_IP}:${GUARD_PORT}"
    ;;
  *)
    echo "Usage: $0 {serve|funnel|tailnet-ip} [--env-dir DIR] [--port 8789] [--start-puller]" >&2
    exit 2
    ;;
esac

if [[ "$START_PULLER" -eq 1 && -f "$ENV_DIR/sync.env" ]]; then
  echo "[Puller] Starting background puller for $ENV_DIR/sync.env (for persistent keepalive on macOS, prefer deploy/macos/install-puller-launchd.sh)"
  nohup "$PYTHON_BIN" -m cloud_local_hub.puller --env-file "$ENV_DIR/sync.env" --daemon --interval 30 >>"$ENV_DIR/puller.log" 2>&1 &
fi

exec "$PYTHON_BIN" -m cloud_local_hub.guard
