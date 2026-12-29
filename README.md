# axiom

LLM-assisted generative line art for the Bantam Tools NextDraw pen plotter (the 904 Art Project).
See [PROJECT.md](PROJECT.md) for the plan.

Development happens on the Development Machine; the app runs on the Plotter Host, which has the plotter attached.

## Local development

Requirements: [uv](https://docs.astral.sh/uv/) and Node.js. uv provides Python 3.12.

```bash
make install     # Python and frontend dependencies (fetches nextdrawcore into vendor/ first)
make dev-api     # API server with auto-reload on http://127.0.0.1:8904 (data in ./data)
make dev-web     # Vite dev server on http://localhost:5173, proxies /api to the API server
make check       # ruff, ty (non-blocking), svelte-check, pytest
make build-web   # build the frontend into frontend/dist (served by the API server)
```

The dev API server uses the simulated plotter. For the Design Area, set the LLM in the
Configuration area (oMLX: server URL `http://127.0.0.1:<port>/v1`, its API key, a default model),
or try it without a model: `AXIOM_LLM_BACKEND=fake make dev-api`.

### Comparing LLM models

`scripts/bench_models.py` runs representative design turns (cases in `scripts/bench/cases.yaml`,
plus `scripts/bench/private-cases.yaml` when present: git-ignored, for cases that must stay out
of future training data; copy it to the Plotter Host by hand) against several models and writes
a report to `bench-out/<time>/report.html`: success, repairs, thinking and total time, reasoning
length, keep-intact and layer checks, the match with a reference drawing, oMLX memory, and a
blind A/B sheet to judge the drawings. `--home` is the data folder with the LLM settings.
On oMLX it loads one model at a time (other models are unloaded during the run and loaded
again at the end; `--no-isolate` to skip), and marks models whose own peak memory exceeds
`--memory-budget` (default 16 GB). Each model gets its maker's recommended sampling
(`scripts/bench/models.yaml`); `--probe` asks each model one short question first, to check that
its thinking arrives apart from the answer.

A case with one right answer can name a generator script that draws it (`reference` in
`cases.yaml`, scripts in `scripts/bench/reference/`). The report then shows per drawing how much
of it matches, edge by edge and per layer. `--report-only` rebuilds a report without running any
model, and also scores runs made before their case had a reference.

```bash
uv run python scripts/bench_models.py --home data/demo --dry-run
uv run python scripts/bench_models.py --home data/demo --probe
uv run python scripts/bench_models.py --home data/demo --runs 2
uv run python scripts/bench_models.py --report-only bench-out/<time>
```

On the Plotter Host: `make ssh-run CMD='uv run python scripts/bench_models.py --runs 2'`
(it uses `~/axiom-data`).

## Plotter Host

One-time: copy `deploy.env.example` to `deploy.env` and fill in the Plotter Host's address.
The Plotter Host needs Remote Login enabled, your SSH key (`ssh-copy-id <plotter-host>`) and Homebrew.

```bash
make setup-host            # tools, HTTPS clone, data dirs, LaunchAgent, power settings
make deploy                # install latest origin/main; REF=<tag|commit> for a specific version
make start | stop | restart | status
make logs                  # follow the server log
make tunnel                # SSH tunnel + open the GUI at http://localhost:8904
make ssh-run CMD='...'     # run a command in the deployed checkout
```

`deploy`, `stop` and `restart` refuse while a plot is running; add `FORCE=1` to override.
Add `DRY_RUN=1` to any Plotter Host target to print what would run on the Plotter Host instead.
