#!/usr/bin/env bash
# Open an SSH tunnel to the server on the Plotter Host and the GUI in the browser: make tunnel
# LOCAL_PORT=<port> picks another local port; NO_OPEN=1 skips opening the browser.
source "$(dirname "$0")/lib.sh"

LOCAL_PORT="${LOCAL_PORT:-$AXIOM_PORT}"
url="http://localhost:$LOCAL_PORT"
forward="$LOCAL_PORT:127.0.0.1:$AXIOM_PORT"

info "GUI at $url (tunnel to $TARGET, port $AXIOM_PORT); Ctrl-C closes it"
if dry_run; then
  echo "--- DRY_RUN: would run: ssh -N -o ExitOnForwardFailure=yes -L $forward $TARGET"
  exit 0
fi
if [[ "${NO_OPEN:-0}" != 1 ]]; then
  (sleep 2 && open "$url") &
fi
exec ssh -N -o ExitOnForwardFailure=yes "${SSH_OPTS[@]}" -L "$forward" "$TARGET"
