#!/usr/bin/env bash
# Registers (or uninstalls) a decoupled macOS LaunchAgent for `cloud_local_hub.puller --daemon`.
#
# Why launchd LaunchAgent instead of starting from Terminal / Orca?
# Processes spawned inside Terminal, IDE, or an AI agent session can be terminated when the host
# app restarts or closes. A LaunchAgent runs independently under launchd (`RunAtLoad` + `KeepAlive`
# + `ThrottleInterval=10`), includes Homebrew & Orca.app in PATH, and logs cleanly to `puller.log`.
#
# Usage:
#   ./deploy/macos/install-puller-launchd.sh
#   ./deploy/macos/install-puller-launchd.sh --env-file "$HOME/.cloud-local-hub/sync.env" --interval 30
#   ./deploy/macos/install-puller-launchd.sh --uninstall
set -euo pipefail

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "This script is intended for macOS (launchd). On Linux use systemd; on Windows use deploy/windows/install-puller-task.ps1." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

LABEL="com.cloudlocalhub.puller"
ENV_FILE="${CLHUB_STATE_DIR:-$HOME/.cloud-local-hub}/sync.env"
PYTHON_BIN=""
INTERVAL=30
UNINSTALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --label)
      LABEL="${2:?missing value for --label}"
      shift 2
      ;;
    --env-file)
      ENV_FILE="${2:?missing value for --env-file}"
      shift 2
      ;;
    --python)
      PYTHON_BIN="${2:?missing value for --python}"
      shift 2
      ;;
    --interval)
      INTERVAL="${2:?missing value for --interval}"
      shift 2
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [--env-file PATH] [--python PATH] [--interval 30] [--label com.cloudlocalhub.puller] [--uninstall]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/${LABEL}.plist"
UID_NUM="$(id -u)"

unload_agent() {
  launchctl bootout "gui/${UID_NUM}/${LABEL}" >/dev/null 2>&1 || \
    launchctl bootout "gui/${UID_NUM}" "$PLIST_PATH" >/dev/null 2>&1 || \
    launchctl unload -w "$PLIST_PATH" >/dev/null 2>&1 || true
}

if [[ "$UNINSTALL" -eq 1 ]]; then
  unload_agent
  if [[ -f "$PLIST_PATH" ]]; then
    rm -f "$PLIST_PATH"
    echo "[ok] Removed LaunchAgent '${LABEL}' ($PLIST_PATH)."
  else
    echo "[info] LaunchAgent plist not found: $PLIST_PATH"
  fi
  exit 0
fi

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

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "Python binary is not executable: $PYTHON_BIN" >&2
  exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Env file not found: $ENV_FILE. Run 'clhub setup' first." >&2
  exit 1
fi

ENV_DIR="$(cd "$(dirname "$ENV_FILE")" && pwd)"
ENV_FILE_ABS="$ENV_DIR/$(basename "$ENV_FILE")"
LOG_FILE="$ENV_DIR/puller.log"

if ! [[ "$INTERVAL" =~ ^[0-9]+$ ]] || [[ "$INTERVAL" -lt 5 ]]; then
  INTERVAL=30
fi

xml_escape() {
  local s="$1"
  s="${s//&/&amp;}"
  s="${s//</&lt;}"
  s="${s//>/&gt;}"
  s="${s//\"/&quot;}"
  echo "$s"
}

mkdir -p "$PLIST_DIR" "$ENV_DIR"
unload_agent

cat >"$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$(xml_escape "$LABEL")</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml_escape "$PYTHON_BIN")</string>
    <string>-m</string>
    <string>cloud_local_hub.puller</string>
    <string>--env-file</string>
    <string>$(xml_escape "$ENV_FILE_ABS")</string>
    <string>--daemon</string>
    <string>--interval</string>
    <string>${INTERVAL}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$(xml_escape "$REPO_ROOT")</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>$(xml_escape "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/Applications/Orca.app/Contents/Resources/bin:$HOME/Applications/Orca.app/Contents/Resources/bin:$HOME/.local/bin")</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>10</integer>
  <key>ProcessType</key>
  <string>Background</string>
  <key>StandardOutPath</key>
  <string>$(xml_escape "$LOG_FILE")</string>
  <key>StandardErrorPath</key>
  <string>$(xml_escape "$LOG_FILE")</string>
</dict>
</plist>
EOF

chmod 644 "$PLIST_PATH"

if ! launchctl bootstrap "gui/${UID_NUM}" "$PLIST_PATH" 2>/dev/null; then
  launchctl load -w "$PLIST_PATH"
fi
launchctl kickstart -k "gui/${UID_NUM}/${LABEL}" >/dev/null 2>&1 || true

echo "[ok] LaunchAgent '${LABEL}' installed and started."
echo "     Plist      : $PLIST_PATH"
echo "     Python     : $PYTHON_BIN"
echo "     EnvFile    : $ENV_FILE_ABS"
echo "     Interval   : ${INTERVAL}s"
echo "     LogFile    : $LOG_FILE"
echo "     Status cmd : launchctl print gui/${UID_NUM}/${LABEL} | head -n 30"
