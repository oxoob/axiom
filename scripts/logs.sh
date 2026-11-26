#!/usr/bin/env bash
# Follow the server log on the Plotter Host: make logs [N=200]
source "$(dirname "$0")/lib.sh"

N="${N:-200}"
if [[ ! "$N" =~ ^[0-9]+$ ]]; then
  echo "error: N must be a number of lines (got '$N')" >&2
  exit 2
fi
cmd="tail -n $N -F \$HOME/Library/Logs/axiom/server.log"
if dry_run; then
  echo "--- DRY_RUN: would run on $TARGET: $cmd"
  exit 0
fi
exec ssh -t "${SSH_OPTS[@]}" "$TARGET" "$cmd"
