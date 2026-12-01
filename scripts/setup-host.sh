#!/usr/bin/env bash
# One-time, idempotent setup of the Plotter Host. Run from the dev machine: make setup-host
source "$(dirname "$0")/lib.sh"

info "Checking SSH access to $TARGET"
require_ssh

info "Checking the Plotter Host's system and tools (git, uv, node)"
remote <<'EOF'
say "macOS $(sw_vers -productVersion), $(uname -m)"
if ! command -v brew >/dev/null; then
  echo "error: Homebrew is not installed on the Plotter Host; install it from https://brew.sh, then rerun." >&2
  exit 1
fi
for tool in git uv node; do
  if "$tool" --version >/dev/null 2>&1; then
    say "$tool: $("$tool" --version | head -1)"
  else
    say "installing $tool"
    brew install "$tool"
  fi
done
EOF

info "Cloning the repository (HTTPS, read-only) and creating data directories"
remote <<'EOF'
if [[ -d "$APP_DIR/.git" ]]; then
  # Keep an existing checkout on the configured URL (e.g. one cloned over SSH before).
  git -C "$APP_DIR" remote set-url origin "$REPO_URL"
  git -C "$APP_DIR" config --unset core.sshCommand || true
  say "repository already at $APP_DIR (origin: $REPO_URL)"
else
  GIT_TERMINAL_PROMPT=0 git clone --quiet "$REPO_URL" "$APP_DIR"
  say "cloned $REPO_URL into $APP_DIR"
fi
mkdir -p "$AXIOM_HOME/projects" "$LOG_DIR"
if [[ ! -f "$AXIOM_HOME/config.yaml" ]]; then
  cp "$APP_DIR/config.example.yaml" "$AXIOM_HOME/config.yaml"
  chmod 600 "$AXIOM_HOME/config.yaml"
  say "created $AXIOM_HOME/config.yaml"
fi
EOF

info "First deploy"
"$ROOT/scripts/deploy.sh"

info "Power settings"
pmset_cmd='sudo pmset -a sleep 0 disksleep 0 autorestart 1 && pmset -g | grep -E "^ *(sleep|disksleep|autorestart) "'
if dry_run; then
  echo "--- DRY_RUN: would ask, then run on $TARGET (with a terminal for sudo): $pmset_cmd"
else
  read -r -p "Disable system sleep and enable restart after power failure on the Plotter Host (sudo)? [y/N] " answer
  if [[ "$answer" == [yY]* ]]; then
    ssh -t "${SSH_OPTS[@]}" "$TARGET" "$pmset_cmd"
  else
    echo "Skipped; the Plotter Host may sleep during long plots."
  fi
fi

cat <<EOF

Setup complete. Remaining manual step on the Plotter Host, so the server comes back after a reboot:
  System Settings > Users & Groups > Automatically log in as: <your user>
Open the GUI with: make tunnel
EOF
