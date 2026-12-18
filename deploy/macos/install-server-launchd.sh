#!/usr/bin/env bash
# Registers (or uninstalls) macOS LaunchAgents for Mode B (Local Mac Server + Tailnet):
#   1) com.cloudlocalhub.backend (optional built-in SQLite backend on 127.0.0.1:8788)
#   2) com.cloudlocalhub.guard   (default-deny gateway on 127.0.0.1:8789 or Tailnet IP)
#
# Ideal for an always-on Mac mini / Mac Studio / MacBook running Mode B headlessly on boot.
#
# Usage:
#   ./deploy/macos/install-server-launchd.sh --env-dir "$HOME/.cloud-local-hub" --tailnet-mode funnel
#   ./deploy/macos/install-server-launchd.sh --env-dir "$HOME/.cloud-local-hub" --tailnet-mode serve --no-backend
#   ./deploy/macos/install-server-launchd.sh --uninstall
set -euo pipefail

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "This script is intended for macOS (launchd)." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

ENV_DIR="${CLHUB_STATE_DIR:-$HOME/.cloud-local-hub}"
TAILNET_MODE="serve"
PYTHON_BIN=""
INSTALL_BACKEND=1
UNINSTALL=0
BACKEND_LABEL="com.cloudlocalhub.backend"
GUARD_LABEL="com.cloudlocalhub.guard"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-dir)
      ENV_DIR="${2:?missing value for --env-dir}"
      shift 2
      ;;
    --tailnet-mode)
      TAILNET_MODE="${2:?missing value for --tailnet-mode}"
      shift 2
      ;;
    --python)
      PYTHON_BIN="${2:?missing value for --python}"
      shift 2
      ;;
    --no-backend)
      INSTALL_BACKEND=0
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [--env-dir DIR] [--tailnet-mode serve|funnel|tailnet-ip] [--python PATH] [--no-backend] [--uninstall]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

PLIST_DIR="$HOME/Library/LaunchAgents"
UID_NUM="$(id -u)"

unload_label() {
  local lbl="$1"
  local plist="$PLIST_DIR/${lbl}.plist"
  launchctl bootout "gui/${UID_NUM}/${lbl}" >/dev/null 2>&1 || \
    launchctl bootout "gui/${UID_NUM}" "$plist" >/dev/null 2>&1 || \
    launchctl unload -w "$plist" >/dev/null 2>&1 || true
}

if [[ "$UNINSTALL" -eq 1 ]]; then
  for lbl in "$GUARD_LABEL" "$BACKEND_LABEL"; do
    unload_label "$lbl"
    rm -f "$PLIST_DIR/${lbl}.plist"
  done
  echo "[ok] Removed macOS server LaunchAgents ($BACKEND_LABEL, $GUARD_LABEL)."
  exit 0
fi

case "$TAILNET_MODE" in
  serve|funnel|tailnet-ip) ;;
  *)
    echo "Invalid --tailnet-mode '$TAILNET_MODE' (expected serve, funnel, or tailnet-ip)." >&2
    exit 2
    ;;
esac

if [[ -z "$PYTHON_BIN" ]]; then
  if [[ -x "$REPO_ROOT/.venv/bin/python3" ]]; then
    PYTHON_BIN="$REPO_ROOT/.venv/bin/python3"
  elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
  else
    echo "Could not locate python3. Create .venv or pass --python /path/to/python3." >&2
    exit 1
  fi
fi

if [[ ! -f "$ENV_DIR/guard.env" ]]; then
  echo "Missing $ENV_DIR/guard.env. Run 'clhub setup --role local-tailnet' first." >&2
  exit 1
fi

ENV_DIR_ABS="$(cd "$ENV_DIR" && pwd)"
mkdir -p "$PLIST_DIR"

xml_escape() {
  local s="$1"
  s="${s//&/&amp;}"
  s="${s//</&lt;}"
  s="${s//>/&gt;}"
  s="${s//\"/&quot;}"
  echo "$s"
}

PATH_VAL="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/Applications/Tailscale.app/Contents/MacOS"

if [[ "$INSTALL_BACKEND" -eq 1 && -f "$ENV_DIR_ABS/backend.env" ]]; then
  unload_label "$BACKEND_LABEL"
  BACKEND_PLIST="$PLIST_DIR/${BACKEND_LABEL}.plist"
  cat >"$BACKEND_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$(xml_escape "$BACKEND_LABEL")</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>-lc</string>
    <string>$(xml_escape "set -a; source \"$ENV_DIR_ABS/backend.env\"; set +a; exec \"$PYTHON_BIN\" -m cloud_local_hub.backend --db \"$ENV_DIR_ABS/backend_board.db\"")</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$(xml_escape "$REPO_ROOT")</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>$(xml_escape "$PATH_VAL")</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>10</integer>
  <key>StandardOutPath</key>
  <string>$(xml_escape "$ENV_DIR_ABS/backend.log")</string>
  <key>StandardErrorPath</key>
  <string>$(xml_escape "$ENV_DIR_ABS/backend.log")</string>
</dict>
</plist>
EOF
  chmod 644 "$BACKEND_PLIST"
  launchctl bootstrap "gui/${UID_NUM}" "$BACKEND_PLIST" 2>/dev/null || launchctl load -w "$BACKEND_PLIST"
  echo "[ok] Installed built-in backend LaunchAgent: $BACKEND_LABEL"
fi

unload_label "$GUARD_LABEL"
GUARD_PLIST="$PLIST_DIR/${GUARD_LABEL}.plist"
START_SCRIPT="$REPO_ROOT/deploy/local-tailnet/start-local-tailnet.sh"
chmod +x "$START_SCRIPT"

cat >"$GUARD_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$(xml_escape "$GUARD_LABEL")</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$(xml_escape "$START_SCRIPT")</string>
    <string>$(xml_escape "$TAILNET_MODE")</string>
    <string>--env-dir</string>
    <string>$(xml_escape "$ENV_DIR_ABS")</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$(xml_escape "$REPO_ROOT")</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>$(xml_escape "$PATH_VAL")</string>
    <key>PYTHON_BIN</key>
    <string>$(xml_escape "$PYTHON_BIN")</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>10</integer>
  <key>StandardOutPath</key>
  <string>$(xml_escape "$ENV_DIR_ABS/guard.log")</string>
  <key>StandardErrorPath</key>
  <string>$(xml_escape "$ENV_DIR_ABS/guard.log")</string>
</dict>
</plist>
EOF

chmod 644 "$GUARD_PLIST"
launchctl bootstrap "gui/${UID_NUM}" "$GUARD_PLIST" 2>/dev/null || launchctl load -w "$GUARD_PLIST"

echo "[ok] Installed guard LaunchAgent: $GUARD_LABEL (mode=$TAILNET_MODE)"
echo "     Logs: $ENV_DIR_ABS/guard.log (and backend.log if enabled)"
