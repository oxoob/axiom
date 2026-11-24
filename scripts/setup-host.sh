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

# Kept in a function: macOS's bash 3.2 can't parse a heredoc inside $(...).
deploy_key_script() {
  cat <<'EOF'
mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
if ! ssh-keygen -F github.com >/dev/null 2>&1; then
  scanned="$(mktemp)"
  ssh-keyscan -t ed25519 github.com 2>/dev/null >"$scanned"
  fingerprint="$(ssh-keygen -lf "$scanned" | awk '{print $2}')"
  # GitHub's published ED25519 host key fingerprint.
  if [[ "$fingerprint" != "SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU" ]]; then
    echo "error: unexpected github.com host key fingerprint: $fingerprint" >&2
    exit 1
  fi
  cat "$scanned" >>"$HOME/.ssh/known_hosts"
  rm -f "$scanned"
  say "github.com host key verified and trusted"
fi
if [[ ! -f "$DEPLOY_KEY" ]]; then
  ssh-keygen -q -t ed25519 -N '' -C "axiom-deploy@$(hostname -s)" -f "$DEPLOY_KEY"
  say "generated $DEPLOY_KEY"
fi
if ssh -i "$DEPLOY_KEY" -o IdentitiesOnly=yes -o BatchMode=yes -T git@github.com 2>&1 \
    | grep -q "successfully authenticated"; then
  echo "DEPLOY_KEY_OK"
else
  echo "DEPLOY_KEY_MISSING"
  cat "$DEPLOY_KEY.pub"
fi
EOF
}

info "Preparing the Plotter Host's GitHub deploy key"
repo_path="${REPO_URL#git@github.com:}"
repo_path="${repo_path%.git}"
while true; do
  output="$(deploy_key_script | remote)"
  printf '%s\n' "$output" | grep -v '^DEPLOY_KEY_' || true
  if dry_run || grep -q '^DEPLOY_KEY_OK' <<<"$output"; then
    break
  fi
  cat <<EOF

Add the public key above as a read-only deploy key:
  https://github.com/$repo_path/settings/keys  ->  "Add deploy key" (leave "Allow write access" off)
EOF
  read -r -p "Press Enter once it's added (Ctrl-C to abort)... " _
done

info "Cloning the repository and creating data directories"
remote <<'EOF'
ssh_cmd="ssh -i $DEPLOY_KEY -o IdentitiesOnly=yes"
if [[ -d "$APP_DIR/.git" ]]; then
  say "repository already at $APP_DIR"
else
  GIT_SSH_COMMAND="$ssh_cmd" git clone --quiet "$REPO_URL" "$APP_DIR"
  say "cloned into $APP_DIR"
fi
git -C "$APP_DIR" config core.sshCommand "$ssh_cmd"
mkdir -p "$AXIOM_HOME/projects" "$LOG_DIR"
if [[ ! -f "$AXIOM_HOME/config.yaml" ]]; then
  cp "$APP_DIR/config.example.yaml" "$AXIOM_HOME/config.yaml"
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
