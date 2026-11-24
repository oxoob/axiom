#!/usr/bin/env bash
# Run a one-off command on the Plotter Host, inside the deployed checkout: make ssh-run CMD='...'
# Example: make ssh-run CMD='uv run python scripts/spikes/plot_control.py'
source "$(dirname "$0")/lib.sh"

: "${CMD:?usage: make ssh-run CMD='<command>'}"
export CMD

remote <<'EOF'
cd "$APP_DIR"
export AXIOM_HOME
eval "$CMD"
EOF
