#!/usr/bin/env bash
# Deploy to the Plotter Host: make deploy [REF=<tag|commit|branch>] [FORCE=1]
# Installs the latest origin/$BRANCH by default; REF deploys a specific version or rolls back.
source "$(dirname "$0")/lib.sh"

info "Deploying ${REF:-origin/$BRANCH} to $TARGET"
remote <<'EOF'
cd "$APP_DIR"
refuse_if_plotting "deploy"
git remote set-url origin "$REPO_URL"  # deploy.env decides where the code comes from
GIT_TERMINAL_PROMPT=0 git fetch --quiet --tags --prune origin
git checkout --quiet --detach "${REF:-origin/$BRANCH}"
say "checked out $(git log -1 --format='%h %s')"
# nextdrawcore's wheel, which pyproject.toml expects in vendor/ (older versions lack the script).
if [[ -x scripts/fetch-nextdrawcore.sh ]]; then scripts/fetch-nextdrawcore.sh; fi
uv sync --quiet --frozen --no-dev
say "python environment synced"
(cd frontend && npm ci --silent --no-audit --no-fund && npm run --silent build >/dev/null)
say "frontend built"
install_plist
service_restart
wait_healthy
EOF
