#!/usr/bin/env bash
# Shared helpers for the scripts that act on the Plotter Host. Sourced by the other scripts.
#
# Scripts run on the dev machine. Work on the Plotter Host is sent as a bash script over SSH via `remote`,
# prefixed with a prelude that defines the settings and helper functions used there.
# DRY_RUN=1 prints the scripts that would run on the Plotter Host instead of connecting.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${DEPLOY_ENV:-$ROOT/deploy.env}"
if [[ ! -f "$ENV_FILE" ]]; then
  echo "error: $ENV_FILE not found; copy deploy.env.example to deploy.env and fill it in." >&2
  exit 1
fi
# shellcheck source=/dev/null
source "$ENV_FILE"

: "${PLOTTER_HOST:?PLOTTER_HOST must be set in deploy.env}"
PLOTTER_USER="${PLOTTER_USER:-}"
APP_DIR="${APP_DIR:-axiom}"
AXIOM_HOME_DIR="${AXIOM_HOME_DIR:-axiom-data}"
AXIOM_PORT="${AXIOM_PORT:-8904}"
REPO_URL="${REPO_URL:-git@github.com:oxoob/axiom.git}"
BRANCH="${BRANCH:-main}"
SERVICE_LABEL="local.axiom.server"
DRY_RUN="${DRY_RUN:-0}"
FORCE="${FORCE:-0}"
REF="${REF:-}"
TARGET="${PLOTTER_USER:+$PLOTTER_USER@}$PLOTTER_HOST"
SSH_OPTS=(-o ConnectTimeout=10)

info() { printf '\033[1m==> %s\033[0m\n' "$*"; }

dry_run() { [[ "$DRY_RUN" == 1 ]]; }

remote_prelude() {
  printf 'set -euo pipefail\n'
  local v
  for v in APP_DIR AXIOM_HOME_DIR AXIOM_PORT REPO_URL BRANCH SERVICE_LABEL REF FORCE ACTION CMD; do
    printf '%s=%q\n' "$v" "${!v:-}"
  done
  cat <<'PRELUDE'
# Non-interactive SSH shells don't load the login profile: add Homebrew and ~/.local/bin.
for brew in /opt/homebrew/bin/brew /usr/local/bin/brew; do
  if [[ -x "$brew" ]]; then eval "$("$brew" shellenv)"; break; fi
done
export PATH="$HOME/.local/bin:$PATH"

abs() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$HOME" "$1" ;; esac; }
APP_DIR="$(abs "$APP_DIR")"
AXIOM_HOME="$(abs "$AXIOM_HOME_DIR")"
LOG_DIR="$HOME/Library/Logs/axiom"
PLIST="$HOME/Library/LaunchAgents/$SERVICE_LABEL.plist"
DEPLOY_KEY="$HOME/.ssh/axiom_deploy_key"

say() { printf '\033[1m==> [host] %s\033[0m\n' "$*"; }

launchd_domain() {
  # gui/<uid> exists while the user is logged in at the console (automatic login);
  # fall back to the user domain otherwise.
  if launchctl print "gui/$(id -u)" >/dev/null 2>&1; then echo "gui/$(id -u)"; else echo "user/$(id -u)"; fi
}
service_loaded() { launchctl print "$(launchd_domain)/$SERVICE_LABEL" >/dev/null 2>&1; }
service_start() {
  if [[ ! -f "$PLIST" ]]; then echo "error: $PLIST missing; run make setup-host" >&2; return 1; fi
  if service_loaded; then launchctl kickstart "$(launchd_domain)/$SERVICE_LABEL"
  else launchctl bootstrap "$(launchd_domain)" "$PLIST"; fi
}
service_stop() {
  if service_loaded; then launchctl bootout "$(launchd_domain)/$SERVICE_LABEL"; fi
}
service_restart() {
  if service_loaded; then launchctl kickstart -k "$(launchd_domain)/$SERVICE_LABEL"
  else service_start; fi
}

install_plist() {
  local tmp
  tmp="$(mktemp)"
  sed -e "s|@LABEL@|$SERVICE_LABEL|g" -e "s|@APP_DIR@|$APP_DIR|g" \
      -e "s|@AXIOM_HOME@|$AXIOM_HOME|g" -e "s|@LOG_DIR@|$LOG_DIR|g" \
      -e "s|@PORT@|$AXIOM_PORT|g" "$APP_DIR/deploy/launchagent.plist.template" >"$tmp"
  plutil -lint -s "$tmp"
  mkdir -p "$(dirname "$PLIST")" "$LOG_DIR"
  if cmp -s "$tmp" "$PLIST"; then
    rm -f "$tmp"
  else
    service_stop  # reload with the new definition on the next start
    mv "$tmp" "$PLIST"
    say "LaunchAgent installed: $PLIST"
  fi
}

plot_running() {
  curl -fsS --max-time 3 "http://127.0.0.1:$AXIOM_PORT/api/status" 2>/dev/null \
    | grep -q '"plotting":true'
}
refuse_if_plotting() {
  if [[ "$FORCE" != 1 ]] && plot_running; then
    echo "error: a plot is running; $1 refused (add FORCE=1 to override)" >&2
    exit 3
  fi
}

wait_healthy() {
  local _
  for _ in $(seq 1 40); do
    if curl -fsS --max-time 2 "http://127.0.0.1:$AXIOM_PORT/health" >/dev/null 2>&1; then
      say "server healthy on port $AXIOM_PORT"
      return 0
    fi
    sleep 0.5
  done
  echo "error: server did not become healthy; see $LOG_DIR/server.log" >&2
  return 1
}
PRELUDE
}

# Run a bash script (read from stdin) on the Plotter Host, after the prelude.
# The script travels base64-encoded as the SSH command, so the remote stdin stays free
# (commands on the Plotter Host can't accidentally consume the rest of the script).
remote() {
  local script encoded
  script="$(remote_prelude)"$'\n'"$(cat)"
  if dry_run; then
    printf '%s\n' "--- DRY_RUN: would run on $TARGET:" "$script" "--- end"
    return 0
  fi
  encoded="$(printf '%s' "$script" | base64 | tr -d '\n')"
  ssh "${SSH_OPTS[@]}" "$TARGET" "bash -c \"\$(echo $encoded | base64 -D)\"" </dev/null
}

require_ssh() {
  dry_run && return 0
  if ! ssh "${SSH_OPTS[@]}" -o BatchMode=yes "$TARGET" true </dev/null; then
    cat >&2 <<EOF
error: cannot log in to $TARGET with an SSH key.
  1. On the Plotter Host: System Settings > General > Sharing > Remote Login: on.
  2. On the dev machine: ssh-copy-id $TARGET
EOF
    exit 1
  fi
}
