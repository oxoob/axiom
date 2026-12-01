# axiom — development on the Development Machine, runtime on the Plotter Host.
# Plotter Host targets read deploy.env (copy deploy.env.example). Add DRY_RUN=1 to print instead of run.

# Local development keeps its data in ./data (git-ignored).
export AXIOM_HOME ?= $(CURDIR)/data

.PHONY: help install dev-api dev-web build-web test lint format check \
        setup-host deploy start stop restart status logs tunnel ssh-run

help:
	@echo "Local:  install dev-api dev-web build-web test lint format check"
	@echo "Host:   setup-host deploy [REF=..] start stop restart status logs tunnel ssh-run CMD=.."
	@echo "        (FORCE=1 overrides the running-plot check; DRY_RUN=1 prints remote scripts)"

# --- Local development -------------------------------------------------------------

install:
	scripts/fetch-nextdrawcore.sh
	uv sync
	cd frontend && npm ci

# The dev API server uses the simulated plotter unless AXIOM_PLOTTER_BACKEND says otherwise.
dev-api:
	AXIOM_PLOTTER_BACKEND="$${AXIOM_PLOTTER_BACKEND:-simulated}" uv run axiom serve --reload

dev-web:
	cd frontend && npm run dev

build-web:
	cd frontend && npm run build

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .
	-uv run ty check
	cd frontend && npm run check

format:
	uv run ruff format .
	uv run ruff check --fix .

check: lint test

# --- Plotter Host -----------------------------------------------------------------------

setup-host:
	scripts/setup-host.sh

deploy:
	REF="$(REF)" FORCE="$(FORCE)" scripts/deploy.sh

start stop restart status:
	FORCE="$(FORCE)" scripts/service.sh $@

logs:
	N="$(N)" scripts/logs.sh

tunnel:
	scripts/tunnel.sh

ssh-run:
	CMD='$(CMD)' scripts/ssh-run.sh
