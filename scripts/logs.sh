#!/usr/bin/env bash
# Follow the server log on the Plotter Host: make logs [N=200]
source "$(dirname "$0")/lib.sh"

cmd="tail -n ${N:-200} -F \$HOME/Library/Logs/axiom/server.log"
if dry_run; then
  echo "--- DRY_RUN: would run on $TARGET: $cmd"
  exit 0
fi
exec ssh -t "${SSH_OPTS[@]}" "$TARGET" "$cmd"
