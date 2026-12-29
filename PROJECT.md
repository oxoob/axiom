# 904 Art Project
This document outlines the goals for the 904 Art Project ("904" is simply the project name; the repository is called axiom). The plotter is a **Bantam Tools NextDraw™ 1117** (11×17 in / A3), the successor of the Evil Mad Scientist AxiDraw.
It is under development and during the development process, the (im)possibilities of chosen path will determine the course of the project. It is an art project after all.

# Documentation
- NextDraw documentation home: https://bantam.tools/nddocs
- NextDraw user guide: https://bantam.tools/ndguide
- NextDraw Python API: https://bantam.tools/nd_py (machine-readable version: https://bantam.tools/nd_py_llm/), CLI: https://bantam.tools/nd_cli
- migrating from the AxiDraw API: https://bantam.tools/nd_migrate
- legacy AxiDraw docs (background only): https://wiki.evilmadscientist.com/AxiDraw; local file AxiDraw_Guide_v571.pdf

# What is the NextDraw
The NextDraw is a pen-plotter device (the successor of the AxiDraw), that can be addressed through a Python API or CLI, or through a plugin in Inkscape. Unlike the AxiDraw, NextDraw models support automatic homing.
It is used to create digital art expressed with analogue techniques (pen on paper).

# Goals
- this project implements the drawing of (geometrical) shapes using pens and paint on paper or canvas.
- it uses the NextDraw Python library (`nextdraw`, package `nextdraw-api`) to implement this project.
- for working with paint or watercolor, it will have a method to regularly return to a specific area or areas, to get fresh paint, water, etc.
- it provides an interactive LLM powered iterative process to define the art.
- the LLM will be run locally, or on the local network, optionally using cloud based LLM APIs.
- by using this software stack, the process of describing the artwork through the LLM is scaffolded on an already existing framework, eliminating the need for the user to rebuild iteration, storing and retrieving versions and interaction with the hardware over and over again.

# Phasing (MVP order)
1. **Plot** – plot an existing SVG from the server, with the Plot Dashboard and manual machine controls. Phase 1 starts with the environment and deployment tooling (see Environments and deployment): a minimal server that can be set up, deployed, started, stopped and reached from the Development Machine before any plot features are built.
2. **LLM design loop** – the Design Area with numbered iterations, code generation and project storage.
3. **Preview** – the simulated artistic representation (and thumbnail).
4. **Paint** – paint/water reloading via special areas.

# Environments and deployment
Two machines on the shared LAN:
- **Development Machine.** Code is written and tested here, without the plotter (plot-context preview and the simulated motion backend).
- **Plotter Host.** The NextDraw is attached here via USB. The application runs here: server, LLM calls, generator sandbox and plotting. Project data lives here.

Source and access:
- the code lives in git, in a public GitHub repository. `main` is the deployable branch.
- the Plotter Host pulls from GitHub over HTTPS, read-only and without credentials (no deploy key, no GitHub host key to trust).
- the dev machine reaches the Plotter Host over SSH (Remote Login enabled on the Plotter Host) with key-based authentication.
- the GUI is used from the dev machine through an SSH tunnel; the server itself stays bound to localhost on the Plotter Host (see Network and security).

Scripting:
- shell scripts in `scripts/`, with a `Makefile` as the entry point. All targets run from the dev machine and act on the Plotter Host over SSH.
- machine-specific values (Plotter Host name, SSH user, app directory, port) live in a git-ignored `deploy.env`; a committed `deploy.env.example` documents them.
- targets:
  * `make setup-host` – one-time, idempotent setup of the Plotter Host:
    - checks SSH access and installs or verifies git, uv and Node.js (LTS);
    - clones the repository over HTTPS to the app directory (an existing checkout is switched to `REPO_URL`);
    - installs Python (version from `.python-version`) via uv and runs `uv sync`;
    - creates data, config and log directories **outside** the code checkout, so deploys never touch projects or configuration;
    - installs the launchd LaunchAgent;
    - configures power settings so the Plotter Host does not sleep (see below).
  * `make deploy [REF=<tag/commit>]` – on the Plotter Host: `git fetch`, check out latest `main` (or `REF`, for a specific version or a rollback), `uv sync --frozen`, `npm ci && npm run build`, restart the service, then a health check (`GET /health`). Refuses to restart while a plot is running, unless forced.
  * `make start`, `make stop`, `make restart`, `make status` – control the LaunchAgent via `launchctl`.
  * `make logs` – tail the server logs on the Plotter Host.
  * `make tunnel` – open the SSH tunnel and the GUI at `http://localhost:<port>` on the dev machine.
  * `make ssh-run CMD=...` – run a one-off command or script on the Plotter Host (e.g. hardware spikes).

Running on the Plotter Host:
- the server runs as a **launchd LaunchAgent** (`~/Library/LaunchAgents/`): starts at login, restarts on crash, logs to `~/Library/Logs/<app>/`.
- a LaunchAgent runs while the user is logged in, so the Plotter Host uses automatic login to come back after a reboot or power loss.
- the Plotter Host must not sleep during a plot: system sleep is disabled via power settings, and the server additionally holds a sleep assertion (`caffeinate`) while plotting.
- the USB serial connection to the NextDraw is opened by the server only; deploys and restarts check that no plot is running first.

Defaults (set in `deploy.env` / `config.example.yaml`):
- code checkout on the Plotter Host: `~/axiom`; data directory (`AXIOM_HOME`): `~/axiom-data`; logs: `~/Library/Logs/axiom/server.log`.
- server port: 8904. LaunchAgent label: `local.axiom.server`. Repository URL (`REPO_URL`): `https://github.com/oxoob/axiom.git`.
- local development on the dev machine keeps its data in `./data` (git-ignored).
- all scripts work with macOS's built-in bash 3.2; `DRY_RUN=1` prints what would run on the Plotter Host.

The Plotter Host is a Mac mini M4 Pro with 48 GB. Still to verify there: the macOS version, and that the NextDraw library installs and connects to the plotter there. The scripts were tested against a simulated Plotter Host on the dev machine (local SSH stand-in and launchd stand-in), not yet against the real Plotter Host.

# Plotter constraints
These apply to every generated design and must be part of the LLM system prompt.
- Plotters draw lines, not fills. Filled areas must be expressed as hatching or other stroke patterns.
- Text must be converted to paths or use single-stroke (Hershey) fonts.
- Stroke width is ignored by the plotter: the tool draws the centerline. Stroke width is only used for the preview (tool width).
- The SVG must use physical units: `width`/`height` in mm (or in) with a matching `viewBox`.
- The design must fit within the travel of the configured plotter model (NextDraw 1117 = model 9); the server validates this and rejects designs that don't fit.
- Layers are plotted in document order: layer 1 is the first (bottom) layer. NextDraw Layer Control layer-name conventions (e.g. a pause for a pen change) are used where appropriate.

# Design generation
- The LLM does not write SVG directly. It writes a **Python generator script** that produces the SVG.
- The script is executed by the server in a sandbox: separate subprocess, time limit, restricted imports (e.g. math, a small geometry helper library provided by this project).
- The script is stored with each iteration; it *is* the formula/generative description, satisfying the "formulas in metadata" requirement, and can be re-run, compared and modified.
- Generated SVG is validated against the plotter constraints before it is shown or plotted.

Implementation (phase 2):
- **Drawing library** `axiom.draw` (`src/axiom/draw.py`, standard library only): `generate(d)` receives a `Drawing` for the project page. Millimetres, origin top-left, y down, angles counter-clockwise. Layers numbered from 1 take their colour and width from the project's tools. Shapes: polyline, polygon, line, rect, circle, ellipse, arc, parametric curve, cubic Bézier, hatch (even-odd, holes, cross-hatching), plus helpers (polar, regular_polygon, star, rotate, translate, scale, clip_polyline, ...). Curves are flattened to 0.4 mm segments; lines are clipped at the page edge (counted and reported); at most 2 million points. The SVG gets `width`/`height` in mm, a matching viewBox, and NextDraw layer names (`1 name`, `!2 name`: a pause before each later layer for the tool change).
- **Sandbox** (`src/axiom/sandbox/`), four layers: (1) a separate `python -I -S -B` process without environment, in its own process group, with a wall-clock timeout; (2) on macOS, `sandbox-exec` with a profile that denies network, file writes, fork/exec and reading the home folder, `/tmp`, `/Volumes` (except the Python install and the drawing library); (3) resource limits (CPU time, no file writes, no child processes) plus a memory watchdog in the server (libproc), since macOS does not enforce `RLIMIT_AS`; (4) inside the child, an audit hook that refuses every event outside a short allowlist (no `open`, sockets, `os.system`, new imports, ...), and restricted builtins whose import only allows `axiom.draw` and pure modules (math, random, itertools, functools, collections, ...). `random` is seeded (904), so a script always gives the same drawing. Tested escapes: importing os, reaching os through `random._os`, `object.__subclasses__()` tricks, reading `~` (blocked by the OS layer alone), endless loops, an 80 GB allocation.
- **The boundary is layer 2** (`sandbox-exec`): it keeps the home folder (projects, the config with the API key) and the network out of reach. Layer 4 is defence in depth: a script can reach the runner's module and the builtins module (e.g. via `random._os.sys.modules`), so the audit hook binds everything it uses (allowlists, `type`, `str`, its exception) as default arguments when installed, refuses rewriting any function's `__code__`/`__defaults__`, accepts only exact `str` import names, and is kept in no variable; the builtins are restored before the result is reported. The 2026-11 audit found that the earlier hook (which looked its allowlist up in module globals) could be switched off in four lines: with `os_sandbox: off`, a script could then read `~` and use the network. Tests now try that and other bypasses (patched globals and builtins, `gc` via `_imp`, rewritten defaults, a str subclass as import name). `design.os_sandbox` defaults to `required` (refuse to run without `sandbox-exec`); `off` is for debugging only.
- **Design loop** (`src/axiom/design/`): one turn per request, as a background job (one per project). The Artist's message is stored; the LLM gets the system prompt (persona, geometry expertise, plotter constraints, script contract, the drawing library reference, the project's page and tools), the recent conversation (`design.history_messages`), the working iteration's script, and the scripts of iterations the request mentions as `#n`. The reply is streamed (reasoning output kept apart, also `<think>` tags) and parsed: text, `Summary:` line, one complete ```python script. No script = a question or answer, no iteration. A script is run, checked and estimated and stored as an iteration (with model and drawing statistics). If it fails or its SVG fails the check, the error goes back to the LLM for up to `design.max_repairs` (default 2) more attempts, each kept as an iteration based on the failed one; then The Robot reports the error and asks The Artist how to continue. An answer **cut off at max tokens** (usually: all of it went to thinking) is rescued once: a system note says so, the job's phase becomes `finishing`, and the model gets its own notes so far (and the start of its answer, if any) with the request to write the complete answer now, always with a short thinking budget (512 tokens, or the configured one if smaller): asked to stop thinking, Qwen thought again until it was cut off a second time. A server that refuses the field (HTTP 4xx) gets the request once more without it, unless a budget was configured by hand. Both parts of the reasoning are kept with the iteration; the rescue finishes the same attempt (not a repair) and is counted in the job's `rescues`. Cut off again, the turn fails. A turn can be stopped; LLM errors become a system message.
- **One layer at a time**: a request can apply to one layer ("Applies to" in the Design Area; `layer` in the API, only layers with a tool). The model is told that only that layer may change; after the generator runs, the app compares every other layer's paths with the iteration the turn builds on (or, on a fresh start, requires them empty). Any difference (changed, missing or added layer) fails the iteration with a precise message, so it goes to automatic repair, and the request is stored with its layer ("[layer 2 only]" in the history sent to the model). With "all layers", a follow-up that loses a layer the iteration it builds on drew gets a warning. Requests that span layers (follow, move or swap) use "all layers".
- **Prompt line**: every answer with a script also gives a "Prompt:" line, the single precise request that would make the iteration from scratch (including what earlier iterations established), stored with the iteration and shown with Copy and "Try from scratch", so The Artist learns the vocabulary that gets results directly.
- **LLM client** (`src/axiom/llm.py`): OpenAI-compatible streaming chat over httpx (`/models`, `/chat/completions`), per-model settings (temperature, max tokens, thinking budget, extra request fields), and a **fake** backend with canned answers for tests and demos (`llm.backend: fake` or `AXIOM_LLM_BACKEND=fake`; "break" or "fail" in a request shows the repair path). The **thinking budget** (`llm.thinking_budget`, per model too) is sent as the request field `thinking_budget` only when set: oMLX then closes the model's thinking after that many tokens and lets it write the answer in the same request (servers that don't know the field may refuse it, so it is never sent by default). It must leave at least 2,000 tokens of max tokens for the answer.
- **API**: `POST /api/projects/{slug}/design` (text, parent `latest`/null/n, model) starts a turn (409 while one runs); `GET …/design` the job snapshot, `GET …/design/events` live snapshots (SSE), `POST …/design/cancel`; `GET /api/llm/models`, `POST /api/llm/models` (test unsaved settings); `GET /api/config`, `PUT /api/config/llm|persona|design`.
- **Model benchmark** (`scripts/bench_models.py`, cases in `scripts/bench/cases.yaml`): runs representative turns per model, in its own data folder with the real design loop and the simulated plotter, favouring interpretation over reproducing a known formula (hatching with a hole, two layers, a follow-up that must keep iteration #1, an ambiguous request, recursion, 3D maths in code, and composing a scene: the well-known public pelican-on-a-bicycle test as a *control*, plus fresh combinations in the git-ignored `scripts/bench/private-cases.yaml`, kept out of the public repository so future models are not trained on them, copied to the Plotter Host by hand and varied between comparisons). Composition cases carry a checklist, ticked per drawing in the blind A/B sheet; the report scores control and fresh cases apart, so a model that has learned the public test shows up. A case with one right answer can name a **reference** generator script (`reference`, in `scripts/bench/reference/`). The report runs it and scores each drawing against it: the reference's edges found on the same layer, divided by the reference's edges plus the drawing's edges that are not in the reference (100% = the same edges on the same layers, no drawing = 0%). An edge's ends may lie 2 mm off, which accepts a valid variant of the construction. The score is computed when the report is built, so `--report-only` also scores older runs. The first such case is the geodesic ball (320 triangles in perspective, front and back on two layers; 207 front and 273 back edges): a wrong ball can still run and pass the plotter check, so OK alone does not show it. Each model gets its maker's recommended sampling (`scripts/bench/models.yaml`, matched by model id; command-line flags override it for every model), and `--probe` asks each model one short question before a long run, to check that its thinking arrives apart from the answer. Sequential runs, models alternating, an uncounted warm-up per model. On oMLX only the model under test is loaded during a turn (its model API unloads the others, pinned ones excepted, and the originally loaded models are loaded again afterwards), so memory is per model. Measures: OK on the first try and in the end, attempts, rescued turns (`--thinking-budget` sets oMLX's thinking budget for a run), thinking/writing/total time, reasoning length, kept-intact share, match with the reference, stated reading, layers used, oMLX memory with the model loaded and its peak during a turn (macOS's physical footprint, which includes GPU memory: the resident size missed most of a 27.6 GB model on the Plotter Host), oMLX's own figure for the loaded model (`actual_size` from its model status), the model's own share (peak minus oMLX's base, or oMLX's figure when larger) checked against a memory budget (default 16 GB, the Plotter Host is a Mac mini M4 Pro with 48 GB); plus a blind A/B sheet for judging the drawings. Results in `bench-out/<time>/` (git-ignored), written after every turn.
- **Design Area UI** (`frontend/src/design/`, `#/design`, `#/design/<slug>`): project picker; conversation with live streaming, phase and repair attempt, the reasoning folded away, Stop; message box with "Based on" (latest working iteration, fresh start, or any #n) and a model picker (remembered in the browser; falls back to the host's default when the host's server does not have it); the selected iteration in a pan/zoom viewer with the tools' colours and widths on a paper-coloured page and per-layer toggles (the SVG is shown only through `<img>`, never inserted into the page); summary, parent, error, estimate, layer statistics, warnings; Continue from #n, Plot, Make final, SVG, Generator (code), Edit, Reasoning (the model's thinking for that attempt), and on a failed iteration "Ask The Robot to fix #n" (fills the message box); an iteration strip. In an error, `generator.py, line N` links to that line of the script.
- **Editing generators by hand** (Edit): the iteration's script opens in a code editor (CodeMirror 6: Python highlighting, line numbers, undo, Tab indenting, ⌘/Ctrl+Enter runs; loaded only when a generator is shown). Run (`POST /api/projects/<slug>/design/edit`: script, base iteration, optional summary) is a design job of its own kind: the script runs in the same sandbox, with the same check, layer warnings, estimate and preview as The Robot's, and becomes a new iteration based on the edited one, marked `edited` ("hand edit" instead of a model). No LLM, no automatic repair: a failing edit is kept as a failed iteration. The conversation gets The Artist's note ("Edited the generator of #3 by hand: …") and the app's note on the result ("#7: … runs" / "fails: …"); both reach the LLM with the history, and the next turn's context holds the edited script, so The Robot builds on it (the system prompt says to keep The Artist's changes). One job per project: an edit and a request never run at once. Unsaved editor text is kept in the browser per project and iteration until it runs or is reverted. A hand-written or pasted script is as untrusted as an LLM-written one: the sandbox is the same.

# Preview (phase 3)
The artistic representation (`src/axiom/preview.py`, Pillow): a simulated render of an iteration's plot SVG on the project's page, as a PNG (1600 px on the long side).
- **Reading the SVG** as the plotter does: every drawable element is a stroke (path with all commands, curves and arcs flattened to 0.25 mm; line, polyline, polygon, rect, circle, ellipse), Inkscape layers numbered from 1, `display: none` skipped, viewBox scaled to mm. Transforms are not applied (`axiom.draw` never writes them).
- **Tools**: each layer is drawn with its tool's width and colour, with a look per tool kind (matched on the kind's name): pen (crisp, solid), marker (translucent: every stroke composites on its own, so overlaps darken), pencil (light, broken up by the surface grain), chalk (opaque, covers what is below, grainy), brush pen and brush (soft edges, grain; with a capacity, the paint fades over each capacity length of drawing in plot order and is fresh after a dip, the distance phase 4 uses for reloading). Layers are composited in plot order, layer 1 first; inks multiply.
- **Surfaces** (matched on the surface name): paper, watercolour paper (cold-press tooth), card, canvas (weave), wood (grain), as a deterministic texture (seeded value noise) that tints the page and breaks up grainy media.
- **Strokes** are drawn at 3× and scaled down (anti-aliasing); a render takes about 0.3 s. Translucent media composite per stroke within its bounding box, up to a budget of 30 page areas, then one pass per layer. At most two renders run at once.
- **Deterministic**: the same SVG, page, surface and tools give the same PNG. Each preview stores a key (renderer version, page, surface, tools); a preview whose key no longer matches the project (tools or surface edited) is rendered again on its next request.
- **When**: the design loop renders the preview of every working iteration (phase "rendering"; a failing render never fails the iteration). Other iterations get one on their first request. The final artwork's thumbnail is the final iteration's preview, kept in step.
- **API**: `GET …/iterations/{n}/preview.png` and `GET …/thumbnail.png`, with `?width=` for a smaller copy (cards and lists use 480 px), `Cache-Control: no-cache` (browsers revalidate, so edited tools show).
- **UI**: project cards and the project page show previews; the Design Area viewer switches between Preview (the render) and Lines (the plot SVG, sharp at any zoom, with layer toggles), remembered in the browser.

# Platform details
- it will run a local server, that serves four areas:
  * Projects Area
    - A way to initialize a new project.
    - A listing of saved projects.
    - Loading a saved project will load into the design area.
  * Design Area
    - a modern gui that's an entry point for the user to create new artwork.
    - it offers a way to save the design, this should include the conversation (prompts), all configuration settings, the final SVG and the representation, the representation can be used as a thumbnail.
    - the output can be multi layered, for instance a layer for each color, the layers should be numbered, where layer one is the first (or bottom) layer.
    - it is capable of rendering the SVG, representing the various drawing tools and perform basic panning and zooming to verify details.
    - load a previous design and continue working on it.
    - the entry point uses an LLM to work out the assignment in a continuous iterative process (loop) that waits for input from the user, processes the input and returns a result.
    - each iteration will be numbered, such that they can be referred to if needed.
    - each iteration stores its generator script, so formulas and generative methods are always preserved.
    - the result is expressed in both a schematic (SVG) that would be sent to the plotter and an artistic representation.
    - the artistic representation is a **simulated render** of the plot SVG: strokes at the real tool width and colour, on a texture matching the chosen surface. It is deterministic and shows what the plotter will actually produce. It is also used as the PNG thumbnail.
    - when the result is satisfactory as determined by the user, it is finalized into an SVG file.
  * Plot Dashboard
    - the server will go into the plotting phase.
    - the plotting phase is handled by the server, in a background worker (never inside a request handler). Only one plot runs at a time.
    - the plotting phase can be monitored through a dashboard available through the GUI, with live progress pushed over WebSocket or SSE.
    - before plotting, a hardware-free preview run (NextDraw plot preview) reports estimated time and pen-down distance.
    - controls: pause, resume (using the API's resume-plot support), stop, and "continue" after a pen/tool change between layers.
    - manual machine controls: pen up/down, motors off, return home, and jogging to **teach the positions of special areas** (paint wells, water, rag).
    - plotting uses the API's interactive mode where needed (paint reloading); path reordering is disabled when reload points are inserted.
  * Configuration
    - modify and save the configuration.

These details can be expanded and finetuned over time.

# Pause and progress (spike, `scripts/spikes/plot_control.py`)
Findings so far, from offline plot preview with nextdraw-api 1.7.5 (hardware run on the Plotter Host still to do):
- **Pause from software works** in two ways, both ending the plot gracefully with error code 103 and returning an SVG with resume data:
  * worker **thread** in the server process: call `nd.transmit_pause_request()` from another thread (thread-safe event; no signals needed).
  * worker **subprocess**: `keyboard_pause = True` in the child's main thread, then send it SIGINT.
- **Resume works**: `plot_setup(paused_svg)` + `mode = "res_plot"` finishes the remaining part. `res_read` reports the resume position in mm of pen-down travel.
- **Live progress** can be read from another thread via `nd.plot_status.stats` (pen-up + pen-down travel). This is library-internal, not public API, so it is wrapped in one place and pinned to the tested library version. A preview run gives the total for a percentage.
- During a resume the progress counter starts at 0 and jumps to the pause point once the already-plotted part is skipped; the dashboard shows progress as the maximum of the counter and the resume position.
- Hardware questions for the Plotter Host: real stop latency after a pause request, behaviour of the physical pause button (code 102), and homing before a resume.

# Plotter abstraction (`src/axiom/plotter/`)
- `base.py` – the `PlotterBackend` interface and shared types (`PlotOptions`, `Estimate`, `PlotResult`, `PlotCode`, `ManualCommand`). Backends are synchronous and run one plot at a time: `plot()` blocks; `request_pause()` and `travel_mm()` may be called from other threads during a plot. Units are mm and seconds.
- `nextdraw_backend.py` – the real plotter via the `nextdraw` library. Library-internal progress access is confined to one function.
- `simulated.py` – no hardware: estimates come from the NextDraw plot preview (so simulated plots take as long as real ones, divided by `simulation_speed`), plots advance over time, can be paused and resumed (resume data stored on the SVG root), mimic the library's progress jump on resume, and manual commands update a simple machine state.
- `manager.py` – `PlotManager`: one job at a time in a worker thread, with states idle → plotting → pausing → paused → plotting / idle, plus error. Progress is the maximum travel seen for the job, so it never goes backwards across a resume. A pause requested before the backend starts plotting is repeated until it lands. Manual commands are refused while plotting.
- configuration: `plotter.backend` is `nextdraw` (default) or `simulated`; the environment variable `AXIOM_PLOTTER_BACKEND` overrides it. `make dev-api` uses the simulated plotter by default.
- `models.py` – model name and travel per plotter model (from the library's model table).

# Plot API and Plot Dashboard (phase 1)
API (`src/axiom/api_plot.py`; JSON bodies, SVG sent as text):
- `GET /api/machine` – model, name and travel. `GET /api/status` – version, `plotting`, backend.
- `POST /api/plot/check` `{svg, name}` – pre-plot check (`src/axiom/svg_check.py`: well-formed, absolute width/height, fits the travel in either orientation, has shapes; warnings for px sizes, text and images) plus the offline estimate. Nothing is plotted.
- `POST /api/plot` `{svg, name}` – checks again (422 with the check if it fails) and starts the plot.
- `POST /api/plot/pause`, `/resume`, `/cancel` – return the manager snapshot; a request that doesn't fit the current state returns 409.
- `POST /api/plotter/manual` `{command, distance_mm}` – pen up/down/toggle, go home, motors on/off, jog X/Y (mm, ±500); refused (409) while plotting.
- `GET /api/plotter` – snapshot; `GET /api/plotter/events` – server-sent events with the snapshot on every change (0.5 s while plotting) and keepalives.

Plot Dashboard (`frontend/src/PlotDashboard.svelte`):
- choose an SVG → preview, size, shape count, estimated time and distance, errors and warnings; Start is enabled only when the check passes and the plotter is idle.
- live status from the event stream (falls back to polling): state, progress bar, travel, elapsed and remaining time, resume position when paused; Pause, Resume, Cancel (with confirmation).
- manual controls with a jog pad (1, 10 or 50 mm steps), disabled while plotting.
- "remaining" is based on the estimate for the real plotter, also when the simulated plotter runs faster.
- verified end to end on the simulated plotter in the browser (check, plot, pause, resume with no backwards progress, manual jog, oversized SVG rejected, phone width); not yet on the real NextDraw.

# Project plot settings
- Each project has plot settings (`config.yaml`): pen up and pen down height, speed with the pen down and up (% of the NextDraw range), and reordering (0–4). Empty means the machine's default. They are edited on the project page ("Plot settings").
- "Plot" on an iteration hands the project along to the Plot Dashboard. The check (estimate), the plot and the manual Pen up/down/toggle then use the project's settings over the machine's (`project` in `POST /api/plot/check`, `POST /api/plot`, `POST /api/plotter/manual`). The dashboard shows the settings in effect for the artwork and for the running job; an SVG chosen from a file plots with the machine's defaults.

# Paint reloading (phase 4)
The NextDraw software has no native paint-dipping support, so this project implements it (`src/axiom/reload.py`):
- **Special areas** (paint well, water, rag, other) have a position in mm from home, x along the plotter's long side (the frame the artwork is plotted in: its top-left corner at home, a portrait page turned as the library turns it), and an optional dip depth (pen-down height 0-100 when dipping; empty: the plot's pen-down height). Area names are unique in a project.
- **Tools** with a capacity (mm of drawing per dip) reload from a paint well: the one their tool names (`paint_area`), or the project's only paint area.
- **Reload points**: at path ends. Before a path that would run past the capacity, the brush is reloaded; a path longer than the capacity is split mid-stroke every capacity length (it starts on a fresh dip).
- **Each reload**: a dip in the layer's paint. Before a layer's first dip the brush is rinsed: water, then rag (the first area of each kind; a warning when there is none).
- **Motion at an area**: lowered to its dip depth, then a 2 mm circle in paint, three 4 mm circles in water, a wipe across the rag (16 mm, back and forth).
- **Compiled plot, not interactive mode** (decided in phase 4): NextDraw layer names can set the pen-down height per layer (`+h`), so a reload plot is compiled into an ordinary plot SVG: every visit to an area is a layer of its own with its dip depth, followed by the stretch it paints. Pause, resume, progress, the estimate and the simulated plotter work as for any plot. The artwork's geometry comes from the library's plot digest (`digest=2`: flattened, auto-rotated, reordered by the project's setting), so stretches are measured on exactly what the plotter draws; every compiled layer keeps that order (`+g4`). The compiled SVG's page is the machine's travel, so areas beside the paper are inside it. A layer's tool-change pause moves to the first visit of that layer.
- **When**: a plot from a project with a tool capacity (Plot on an iteration) is a reload plot; the Plot Dashboard shows the dips per layer, the problems that block it (an area without a position, a tool without a paint well, an area outside the travel, the plot origin not at home) and warnings (no water or rag, an area on the artwork's page, near the edge of travel).
- **Teaching** (Plot Dashboard, "Special areas" card, with a project's artwork): Go home, jog over the area, **Set here** stores the carriage position; **Go to** raises the pen and moves to an area; **Dip** lowers the pen to the area's dip depth (Pen up raises it). Positions can also be typed on the project's edit page.
- **Position tracking**: the plot manager follows the carriage (mm from home) and the plot origin. Go home sets both to 0, 0; each jog adds to both, because the NextDraw library moves the plot origin with every walk (a later plot starts where the jog ended); a plot that ends normally returns to the origin; a paused or failed plot, or Motors off, makes the position unknown (Motors off the origin too). A reload plot needs the origin at home (Go home first); an ordinary plot gets a warning when jogging moved it.
- **Preview**: the brush fade follows the same reload points (in document order; a plot reordered by the project's setting can dip elsewhere).
- **Estimates**: the library's offline estimate stops at the first layer pause, so estimates are made without layer pauses (before phase 4, multi-layer estimates counted only the first layer; estimates stored with older iterations still do).
- verified with tests and on the simulated plotter in the browser (teach, go to, dip, check, plot, pause); not yet on the real NextDraw: in particular that walks move the plot origin as the library's code suggests, how repeatable a taught position is, dip depths with a real brush, and what jogging during a paused plot does to the resumed plot (the walk also moves the plot origin).

# Software stack
- Python 3.12 (`.python-version`); `requires-python = ">=3.12,<3.15"`: the NextDraw library supports Python 3.10 – 3.14
- uv for project, virtual environment and dependency management
- NextDraw Python library (current release 1.7.5, Oct 2026; supports models 1–10, the 1117 is model 9), installed from Bantam Tools' permanent download link, not from PyPI:
  `python -m pip install https://software-download.bantamtools.com/nd/api/nextdraw_api.zip`
  (this also installs the NextDraw CLI; the zip contains example scripts and an example config file)
  - the distribution name is `nextdraw-api` (import `from nextdraw import NextDraw`); with uv: `uv add "nextdraw-api @ https://software-download.bantamtools.com/nd/api/nextdraw_api.zip"`
  - verified 2026-11-24 on Python 3.12.16 (macOS): installs with uv, imports, and plot preview runs without hardware
  - its `setup.py` requires `nextdrawcore` from a wheel inside the unpacked zip, by absolute path, so a lockfile would name a folder in one machine's uv cache. `pyproject.toml` overrides it (`override-dependencies`) with `vendor/nextdrawcore-<version>-py3-none-any.whl`, which `scripts/fetch-nextdrawcore.sh` extracts from the same zip after checking the zip's hash in `uv.lock` (uv checks the wheel's). `vendor/` is git-ignored: the wheel's license is not stated, so it is not redistributed. `make install` and `make deploy` run the script before `uv sync`; after a new nextdraw release, update the version in `pyproject.toml` and run `uv lock`.
  - pyaxidraw (AxiDraw API 3.9.6) was evaluated first but only supports AxiDraw models 1–6, so it was replaced
- FastAPI + uvicorn for the server
- httpx for LLM API calls
- LLM access through a single **OpenAI-compatible** client (base URL + API key + model in config); this covers oMLX, Ollama, LM Studio, llama.cpp, vLLM and most cloud providers. Both machines run **oMLX** (local MLX models); each host has its own LLM settings in its own `config.yaml`, edited in the Configuration area (server URL, API key, default model, per-model settings), and the Design Area picks the model per turn.
- frontend: **Svelte** (with Vite), built to static files that are served by FastAPI. TypeScript is kept on 6.x because svelte-check does not yet support TypeScript 7 on its own.
- Node.js (LTS) on both machines: the dev machine for frontend development, the Plotter Host to build the frontend during deploy
- uv installs and manages Python 3.12 itself on both machines
- pytest, ruff; ty for type checking (optional, not blocking CI while it matures)
- tests run without hardware:
  * plot context: NextDraw plot preview simulates the plot and reports time and pen-up/pen-down distance.
  * interactive context: has **no** preview mode (`connect()` fails without a plotter), so the project wraps interactive motion behind its own interface with a simulated backend for tests and previews.

# Network and security
- the server binds to localhost (127.0.0.1) on the Plotter Host. The GUI is reached from the dev machine through an SSH tunnel (`make tunnel`), so nothing is exposed on the shared LAN and the app needs no login of its own.
- LAN access stays an explicit configuration option; enabling it would require adding authentication first.
- SSH (dev machine to Plotter Host) uses key-based authentication only. The Plotter Host holds no GitHub credentials: it clones and fetches the public repository over HTTPS, so it can read but never push.
- LLM-generated code only runs inside the sandbox described under Design generation.
- **Only this machine's browser tab** may use the API (`src/axiom/local_only.py`, middleware). Binding to localhost does not stop other web pages in the same browser from sending requests:
  - *Host check*: only `localhost`, `127.0.0.1`, `::1`, the bind address and `server.allowed_hosts` are answered (421 otherwise). This stops DNS rebinding, where a page re-points its own domain to 127.0.0.1 and could then read the API and post JSON, e.g. a new LLM URL that would receive the API key.
  - *Origin check*: requests that change something (POST, PUT, PATCH, DELETE) from a browser must come from the app's own page (`Origin` equal to the Host, not `Sec-Fetch-Site: cross-site/same-site`; 403 otherwise). Cross-site "simple" requests (no preflight) could otherwise pause, resume or cancel a plot, archive projects or upload imports. JSON bodies sent as `text/plain` are already refused by FastAPI.
  - requests without these headers (curl, the deploy scripts, tests) are programs on this machine and pass.
- **The API key** is never sent to the browser, never written to exports, and never printed: `axiom config` shows `"api_key": "(set)"`. The config file is written with mode 0600.

# Configuration
- is in yaml format
- contains plotter settings exposed by the NextDraw API, including the **model** (default 9 = NextDraw 1117; determines travel limits), pen lift type and automatic homing
- contains LLM settings (backend, base URL, API key, default model, temperature, max tokens, timeout, per-model overrides), design-loop settings (automatic repairs, generator time and memory limits, macOS sandbox required (default)/auto/off, history length)
- the Configuration area edits and saves the LLM, persona and design sections (the file is rewritten without its comments, with mode 0600 since it may hold an API key; the key is never sent back to the browser); server and plotter settings are shown read-only (they need a restart). `AXIOM_LLM_BACKEND` and `AXIOM_LLM_API_KEY` override the file and are never written to it.
- contains server settings (bind address, port, extra Host names to answer to)
- lives on the Plotter Host, outside the code checkout; deployment settings for the scripts are separate (`deploy.env` on the dev machine, see Environments and deployment)
- contains persona settings (see Internal LLM settings)
- contains additional, to be defined, settings

# Storing projects
- projects are stored on the Plotter Host, in the data directory outside the code checkout. A project leaves the app as an export (see Export, import and archive).
- each project lives in its own folder, for example:
  ```
  projects/<slug>/
    project.yaml          # metadata: title, date, size, surface, tool, special areas, ...
    config.yaml           # relevant config data for this project
    conversation.jsonl    # append-only log of prompts and responses
    iterations/
      001/
        generator.py      # LLM-written generator script
        reasoning.txt     # the LLM's reasoning ("thinking") for this attempt, if it sent any
        out.svg           # resulting plot SVG
        preview.png       # simulated render
      002/ ...
    final.svg             # finalized artwork
    thumbnail.png         # representation of the final artwork
  ```
- meta data about the project is stored in yaml, this includes title, date, etc.
- the conversation is stored in JSONL (append-only), referenced from the metadata.
- relevant config data is also stored in yaml
- the artwork is stored in SVG
- a thumbnail (representation) is stored in PNG

Implementation (`src/axiom/projects/`, API in `src/axiom/api_projects.py`):
- `project.yaml`: title, size (mm), surface, `tools` (one per layer: kind, name, width, colour, capacity in mm of drawing per dip), `special_areas` (name, kind paint/water/rag/other, position and dip depth, taught later), notes, created/updated, `final_iteration`, `format` version.
- the folder name (slug) comes from the title when the project is created and never changes; duplicates get `-2`, `-3`, ...
- `config.yaml`: per-project plot settings (pen heights, speeds, path ordering); unset values use the machine defaults.
- `conversation.jsonl`: one message per line: id, time, role (`artist`, `robot`, `system`), text, and the iteration it produced or refers to. A torn last line (crash mid-write) is skipped.
- `iterations/NNN/iteration.yaml`: number, **parent** (the iteration it was based on; null for a fresh start, so the history can branch), summary, the conversation message that produced it, status (`ok`, or `error` with the error text when the generator failed; the generator is kept either way), and the SVG check and plot estimate at creation time, the model (none for a hand edit), `edited` (written or edited by hand), and drawing statistics. Each attempt's reasoning is kept next to it in `reasoning.txt`, so how the model read a request can be reviewed later; replies without a script (questions) keep no reasoning.
- every write goes to a temporary file and is renamed into place; an iteration exists only once its `iteration.yaml` is written, so a crash never leaves a half iteration.
- finalizing copies the iteration's `out.svg` to `final.svg` and its `preview.png` (if any) to `thumbnail.png`.
- deleting moves the project to `projects/.trash/<slug>-<time>`; the app never removes it.
- SVGs are served with a Content-Security-Policy that blocks scripts, since they can be LLM-generated.
- the SVG check warns when width/height are in mm but there is no viewBox (coordinates would then be px, not mm). This mistake showed up in the first live test.
- API: `GET/POST /api/projects`, `GET/PATCH/DELETE /api/projects/{slug}`, `GET/PUT …/plot-settings`, `GET/POST …/conversation`, `GET/POST …/iterations`, `GET …/iterations/{n}` and `…/{n}/out.svg|generator.py|preview.png`, `POST …/finalize`, `GET …/final.svg|thumbnail.png`.
- Projects Area UI (`frontend/src/projects/`, hash routes `#/projects`, `#/projects/new`, `#/projects/<slug>`, `#/projects/<slug>/edit`):
  * list: cards with a cover (thumbnail, else final SVG, else the newest iteration's SVG), size, iteration count and final badge.
  * new / edit: title, page size presets (A5, A4, A3, Letter, squares, custom) with orientation and a live check against the plotter travel, surface, one tool per layer (kind, name, width, colour, mm per dip), special areas, notes.
  * project page: iterations newest first with preview, "based on #n" links, status and error, estimate and check warnings; actions Plot (hands the SVG to the Plot Dashboard), Make final, SVG, Generator; final artwork; tools and special areas; the conversation with links to iterations; Edit and Delete (to trash, with confirmation). "Open in Design" opens the project in the Design Area.
- not yet: editing a generator script by hand.

# Export, import and archive
Implementation: `src/axiom/projects/exchange.py`, API in `src/axiom/api_projects.py`, UI in `frontend/src/projects/` (`ImportProject.svelte`, `ProjectList.svelte`).

**Export** (`GET /api/projects/{slug}/export`; Export on each project card and on the project page): one `<slug>-<yyyymmdd>.axiom.zip` with
- `manifest.json`: `kind: axiom-project`, `export_version` (the zip wrapper, 1), `store_format` (the project folder's format, `STORE_FORMAT` = `format` in project.yaml, 1), app versions (axiom, system prompt, preview renderer), the plotter (special area positions belong to it), the design context at export time (persona, design settings, default LLM model: for information, never applied; never the API key or LLM URL), and each file's path, size and sha256;
- `project/`: the project folder exactly as stored: previews, reasoning, failed iterations and an earlier import's `.import/` included.

**Import** (Import project on the Projects page): two steps, so nothing lands before the user has seen what will happen.
1. `POST /api/imports?filename=…` (the zip as the body) unpacks into `<home>/.imports/<id>/`, migrates, loads every file the way this version understands it and returns a report: notes (info), warnings, and decisions.
2. `POST /api/imports/{id}` with `{decisions}` moves the project into place; `DELETE` cancels. Staged imports older than a day are removed when the server starts.

How differences between versions are resolved:
- older folder format: migrated (`MIGRATIONS`, one step per format), automatic;
- missing fields (older export): defaults, automatic (info);
- fields this version doesn't know (newer export), at any depth (e.g. `tools[].brush_shape`): left out, the original file kept in `.import/<time>/original/` (warning);
- values this version can't use (e.g. an area kind it doesn't have): reset to the default, original kept (warning); a required value that can't be used removes its list item (e.g. one special area), or refuses the import when it is project.yaml's own (title, size);
- files and folders this version doesn't know: kept as they are in `.import/<time>/unknown/` (warning);
- unreadable iterations or conversation lines: set aside in `.import/<time>/unreadable/`, the rest imports (warning);
- iteration flags (has SVG, preview, reasoning) are corrected to the files present; a final artwork whose iteration is missing is dropped (warning);
- **decisions**: damaged files (checksum differs; default cancel), a newer folder format (import what this version understands, or cancel), the same project already here (same slug and created; keep both as `<slug>-2` (default), or replace: the one here moves to the trash). A different project with the same name is imported beside it automatically;
- an export from another plotter model: special area positions cleared (warning, old values listed); same model: kept (info: check with Go to);
- a zip without manifest (a project folder zipped by hand): found by its project.yaml.

After the import the project is active (`updated` is now), its `.import/<time>/README.txt` holds the report, and the conversation gets a system message naming the file, the exporting version and the number of notes. Refused outright: not a zip, no project.yaml, an unusable project.yaml, unsafe entries (`..`, absolute paths, symlinks), more than 20,000 files or 1 GB unpacked. Nothing imported is ever run.

**Rule for later development**: a new optional field with a default needs no new format (older exports get the default). Anything else (a renamed or removed field, a changed meaning, a new layout) raises `STORE_FORMAT` and adds a migration; each format keeps a sample export in `tests/fixtures/exports/` (`v1-sample.axiom.zip`: a synthetic project) that must keep importing.

**Archive**: a project is archived when it is unchanged (`updated`) for `projects.archive_after_days` (config, default 30), or archived by hand (Archive on its card: `archived_at` in project.yaml, set without changing `updated`). Archived projects are hidden from the Projects page and the Design Area's picker and listed under Archive (`#/projects/_archive`, always linked from the Projects toolbar). They work fully when opened; any change makes them active again (every change clears `archived_at`; an imported project is active too), and Bring back (on the card in the archive, or on the project page) does so at once. `archived` is computed when listing.

# Initialize a project
- Set the size
- Set the surface (paper/canvas/...)
- Set the tool (pen/pencil/paint/...)
- Set amount and capacity of special areas if needed

# Internal LLM settings
- this project should create and maintain a system prompt for the LLM to optimize it for creating line art, it should also have thorough knowledge of geometric methods, terms, shapes, techniques and mathematical formulas that can help with the design process.
- the system prompt includes the plotter constraints and the generator-script contract (allowed imports, helper library, output format).
- the persona is configurable. Defaults:
  * the LLM refers to itself as 'The Robot', pronouns 'it/its'.
  * the LLM refers to the user as 'The Artist', pronouns 'he/him'.
- this LLM should avoid prose and use short, clear responses.
- when a request is ambiguous or conflicting, the LLM chooses the most plausible reading quickly, without long deliberation, and states it in its reply (e.g. "Read 'offset' as an inset outline."). It does not stop to ask: The Artist corrects the phrasing in the next iteration if needed. (An intentionally ambiguous test request showed ~80% of 5 minutes of reasoning going in circles between "ask" and "choose" while the prompt still said "ask when unsure".)
- building on an iteration keeps everything it draws intact (shapes, positions, sizes, layers); only what The Artist asks for is added or changed, and existing elements change only when the request says so. New random values come from a separate generator (`random.Random(n)`), so they do not shift the existing random sequence (a test showed an added random offset changing 24 of 25 existing squares).
