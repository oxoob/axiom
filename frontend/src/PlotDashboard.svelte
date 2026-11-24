<script lang="ts">
  import {
    api,
    formatDuration,
    formatLength,
    subscribePlotter,
    type CheckResponse,
    type Machine,
    type ManualCommand,
    type PlotterSnapshot,
  } from './api'

  interface Artwork {
    name: string
    svg: string
    url: string
  }

  let machine = $state<Machine | null>(null)
  let snapshot = $state<PlotterSnapshot | null>(null)
  let live = $state(false)
  let artwork = $state<Artwork | null>(null)
  let checked = $state<CheckResponse | null>(null)
  let checking = $state(false)
  let busy = $state(false)
  let notice = $state<{ kind: 'ok' | 'error'; text: string } | null>(null)
  let jogStep = $state(10)

  const plotState = $derived(snapshot?.state ?? 'idle')
  const job = $derived(snapshot?.job ?? null)
  const plotting = $derived(plotState === 'plotting' || plotState === 'pausing')
  const canStart = $derived(
    !!artwork && !!checked?.check.ok && !busy && (plotState === 'idle' || plotState === 'error'),
  )
  const progressPct = $derived(job?.progress != null ? Math.round(job.progress * 1000) / 10 : null)

  $effect(() => {
    api.machine().then((m) => (machine = m)).catch(() => {})
    api.plotter().then((s) => (snapshot = s)).catch(() => {})
    return subscribePlotter(
      (s) => (snapshot = s),
      (connected) => (live = connected),
    )
  })

  async function act(label: string, action: () => Promise<unknown>) {
    busy = true
    notice = null
    try {
      const result = await action()
      if (result && typeof result === 'object' && 'state' in result) {
        snapshot = result as PlotterSnapshot
      }
    } catch (e) {
      notice = { kind: 'error', text: `${label}: ${e instanceof Error ? e.message : String(e)}` }
    } finally {
      busy = false
    }
  }

  async function chooseFile(event: Event) {
    const input = event.currentTarget as HTMLInputElement
    const file = input.files?.[0]
    if (!file) return
    if (artwork) URL.revokeObjectURL(artwork.url)
    const svg = await file.text()
    artwork = { name: file.name.replace(/\.svg$/i, ''), svg, url: URL.createObjectURL(file) }
    checked = null
    notice = null
    checking = true
    try {
      checked = await api.check(svg, artwork.name)
    } catch (e) {
      notice = { kind: 'error', text: `Check failed: ${e instanceof Error ? e.message : String(e)}` }
    } finally {
      checking = false
    }
  }

  function startPlot() {
    if (!artwork) return
    const { svg, name } = artwork
    act('Start', () => api.start(svg, name))
  }

  function cancelPlot() {
    if (confirm('Discard this plot? A paused plot cannot be resumed afterwards.')) {
      act('Cancel', () => api.cancel())
    }
  }

  function manual(command: ManualCommand, distance?: number) {
    act('Manual control', async () => {
      const result = await api.manual(command, distance)
      snapshot = result.plotter
      notice = { kind: result.code === 0 ? 'ok' : 'error', text: `${command}: ${result.message}` }
    })
  }
</script>

<div class="dashboard">
  <section class="card artwork">
    <h3>Artwork</h3>
    <label class="file">
      <input type="file" accept=".svg,image/svg+xml" onchange={chooseFile} disabled={plotting} />
      <span>{artwork ? 'Choose another SVG…' : 'Choose an SVG file…'}</span>
    </label>

    {#if artwork}
      <figure>
        <img src={artwork.url} alt="Preview of {artwork.name}" />
        <figcaption>{artwork.name}</figcaption>
      </figure>
    {/if}

    {#if checking}
      <p class="muted">Checking and estimating…</p>
    {:else if checked}
      <dl>
        <dt>Size</dt>
        <dd>
          {checked.check.width_mm != null && checked.check.height_mm != null
            ? `${checked.check.width_mm} × ${checked.check.height_mm} mm`
            : 'unknown'}
        </dd>
        <dt>Shapes</dt>
        <dd>{checked.check.shapes}</dd>
        {#if checked.estimate}
          <dt>Estimated time</dt>
          <dd>{formatDuration(checked.estimate.time_s)}</dd>
          <dt>Drawing</dt>
          <dd>{formatLength(checked.estimate.pendown_mm)} ({checked.estimate.pen_lifts} pen lifts)</dd>
          <dt>Total travel</dt>
          <dd>{formatLength(checked.estimate.total_mm)}</dd>
        {/if}
      </dl>
      {#each checked.check.errors as error}
        <p class="msg error">{error}</p>
      {/each}
      {#each checked.check.warnings as warning}
        <p class="msg warning">{warning}</p>
      {/each}
    {/if}

    <button class="primary" onclick={startPlot} disabled={!canStart}>Start plot</button>
    {#if plotState === 'paused' && artwork}
      <p class="muted small">A paused plot is waiting: resume or cancel it before starting another.</p>
    {/if}
  </section>

  <section class="card status">
    <h3>
      Plotter
      <span class="badge {plotState}">{plotState}</span>
      {#if !live}<span class="badge offline" title="Live updates unavailable; polling">polling</span>{/if}
    </h3>
    {#if machine}
      <p class="muted small">
        {machine.name} · {machine.travel_x_mm} × {machine.travel_y_mm} mm
        {#if snapshot?.backend === 'simulated'}· <strong>simulated</strong>{/if}
      </p>
    {/if}

    {#if job}
      <p class="job-name">{job.name} <span class="muted small">#{job.id}{job.runs > 1 ? ` · run ${job.runs}` : ''}</span></p>
      <div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow={progressPct ?? 0}>
        <div class="fill" style="width: {progressPct ?? 0}%"></div>
      </div>
      <dl>
        <dt>Progress</dt>
        <dd>{progressPct != null ? `${progressPct} %` : '–'}</dd>
        <dt>Travel</dt>
        <dd>{formatLength(job.travel_mm)} of {formatLength(job.estimate?.total_mm)}</dd>
        <dt>Elapsed</dt>
        <dd>{formatDuration(job.elapsed_s)}</dd>
        <dt>Remaining</dt>
        <dd>{formatDuration(job.remaining_s)}</dd>
        {#if job.resume_position_mm != null && plotState === 'paused'}
          <dt>Resumes at</dt>
          <dd>{formatLength(job.resume_position_mm)} of drawing</dd>
        {/if}
      </dl>
    {:else}
      <p class="muted">No plot running.</p>
    {/if}

    {#if snapshot?.error}
      <p class="msg error">{snapshot.error}</p>
    {/if}

    <div class="buttons">
      {#if plotState === 'plotting'}
        <button onclick={() => act('Pause', () => api.pause())} disabled={busy}>Pause</button>
      {:else if plotState === 'pausing'}
        <button disabled>Pausing…</button>
      {:else if plotState === 'paused'}
        <button class="primary" onclick={() => act('Resume', () => api.resume())} disabled={busy}>Resume</button>
        <button onclick={cancelPlot} disabled={busy}>Cancel plot</button>
      {:else if plotState === 'error'}
        {#if job}<button onclick={cancelPlot} disabled={busy}>Dismiss</button>{/if}
      {/if}
    </div>

    {#if snapshot?.last_job && !job}
      <p class="muted small">
        Last plot: {snapshot.last_job.name} — {snapshot.last_job.message ?? 'unknown'}
        ({formatDuration(snapshot.last_job.plot_time_s)})
      </p>
    {/if}
  </section>

  <section class="card manual">
    <h3>Manual controls</h3>
    <fieldset disabled={plotting || busy}>
      <div class="buttons">
        <button onclick={() => manual('raise_pen')}>Pen up</button>
        <button onclick={() => manual('lower_pen')}>Pen down</button>
        <button onclick={() => manual('toggle')}>Toggle pen</button>
      </div>
      <div class="buttons">
        <button onclick={() => manual('walk_home')}>Go home</button>
        <button onclick={() => manual('enable_xy')}>Motors on</button>
        <button onclick={() => manual('disable_xy')}>Motors off</button>
      </div>
      <div class="jog">
        <span class="muted small">Jog</span>
        {#each [1, 10, 50] as step}
          <label class="step">
            <input type="radio" name="jog-step" value={step} bind:group={jogStep} />
            {step} mm
          </label>
        {/each}
      </div>
      <div class="jog-pad">
        <button class="up" onclick={() => manual('walk_mmy', -jogStep)} title="Toward home">Y−</button>
        <button class="left" onclick={() => manual('walk_mmx', -jogStep)}>X−</button>
        <button class="right" onclick={() => manual('walk_mmx', jogStep)}>X+</button>
        <button class="down" onclick={() => manual('walk_mmy', jogStep)} title="Away from home">Y+</button>
      </div>
    </fieldset>
    {#if plotting}<p class="muted small">Disabled while plotting.</p>{/if}
  </section>

  {#if notice}
    <p class="msg {notice.kind} notice" role="status">{notice.text}</p>
  {/if}
</div>

<style>
  .dashboard {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr));
    gap: 1rem;
    align-items: start;
  }

  .card {
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 1rem;
    background: var(--card);
  }

  h3 {
    margin: 0 0 0.75rem;
    font-size: 1rem;
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }

  .file input {
    display: block;
    margin-bottom: 0.25rem;
  }

  .file span {
    font-size: 0.85rem;
    color: var(--muted);
  }

  figure {
    margin: 0.75rem 0;
  }

  figure img {
    display: block;
    width: 100%;
    max-height: 18rem;
    object-fit: contain;
    background: #fff;
    border: 1px solid var(--line);
    border-radius: 4px;
  }

  figcaption {
    font-size: 0.85rem;
    color: var(--muted);
    margin-top: 0.25rem;
  }

  .job-name {
    margin: 0.5rem 0;
    font-weight: 600;
  }

  .bar {
    height: 0.6rem;
    border-radius: 999px;
    background: var(--line);
    overflow: hidden;
    margin-bottom: 0.75rem;
  }

  .fill {
    height: 100%;
    background: var(--accent);
    transition: width 0.4s ease;
  }

  .badge {
    font-size: 0.75rem;
    font-weight: 500;
    padding: 0.1rem 0.5rem;
    border-radius: 999px;
    background: var(--line);
    color: var(--fg);
  }

  .badge.plotting,
  .badge.pausing {
    background: var(--accent);
    color: var(--bg);
  }

  .badge.paused {
    background: var(--warn);
    color: var(--bg);
  }

  .badge.error {
    background: var(--down);
    color: var(--bg);
  }

  .badge.offline {
    background: transparent;
    border: 1px solid var(--line);
    color: var(--muted);
  }

  .buttons {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    margin: 0.5rem 0;
  }

  button {
    font: inherit;
    padding: 0.4rem 0.85rem;
    border-radius: 6px;
    border: 1px solid var(--line);
    background: var(--bg);
    color: var(--fg);
    cursor: pointer;
  }

  button:hover:not(:disabled) {
    border-color: var(--accent);
  }

  button:disabled {
    opacity: 0.5;
    cursor: default;
  }

  button.primary {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--bg);
    margin-top: 0.5rem;
  }

  fieldset {
    border: 0;
    padding: 0;
    margin: 0;
  }

  .jog {
    display: flex;
    align-items: center;
    gap: 0.75rem;
    margin-top: 0.75rem;
  }

  .step {
    font-size: 0.9rem;
  }

  .jog-pad {
    display: grid;
    grid-template-columns: repeat(3, 3.5rem);
    grid-template-rows: repeat(3, 2.5rem);
    gap: 0.25rem;
    margin-top: 0.5rem;
  }

  .jog-pad .up {
    grid-area: 1 / 2;
  }

  .jog-pad .left {
    grid-area: 2 / 1;
  }

  .jog-pad .right {
    grid-area: 2 / 3;
  }

  .jog-pad .down {
    grid-area: 3 / 2;
  }

  .msg {
    font-size: 0.9rem;
    margin: 0.4rem 0;
    padding: 0.4rem 0.6rem;
    border-radius: 4px;
    border-left: 3px solid var(--line);
  }

  .msg.error {
    border-left-color: var(--down);
    color: var(--down);
  }

  .msg.warning {
    border-left-color: var(--warn);
  }

  .msg.ok {
    border-left-color: var(--ok);
  }

  .notice {
    grid-column: 1 / -1;
  }

  .small {
    font-size: 0.85rem;
  }
</style>
