<script lang="ts">
  import { untrack } from 'svelte'
  import {
    api,
    projects,
    describePenSettings,
    formatDuration,
    formatLength,
    subscribePlotter,
    type CheckResponse,
    type Machine,
    type ManualCommand,
    type PlotterSnapshot,
    type Position,
    type SpecialArea,
  } from './api'
  import { handoff } from './handoff.svelte'

  interface Artwork {
    name: string
    svg: string
    url: string
    project?: string // its plot settings apply (check, plot, pen up/down)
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
  let areas = $state<SpecialArea[]>([]) // the artwork's project's special areas

  const plotState = $derived(snapshot?.state ?? 'idle')
  const job = $derived(snapshot?.job ?? null)
  const plotting = $derived(plotState === 'plotting' || plotState === 'pausing')
  const canStart = $derived(
    !!artwork &&
      !!checked?.check.ok &&
      (!checked.reload || checked.reload.ok) &&
      !busy &&
      (plotState === 'idle' || plotState === 'error'),
  )
  const position = $derived(snapshot?.position ?? null)

  function xy(p: Position): string {
    return `${p.x_mm.toFixed(1)}, ${p.y_mm.toFixed(1)} mm`
  }

  // A reload plot needs the plot origin at home: check again when jogging moves it.
  let lastOrigin = 'unset'
  $effect(() => {
    const origin = snapshot?.origin
    const key = origin ? `${origin.x_mm},${origin.y_mm}` : 'unknown'
    untrack(() => {
      if (key === lastOrigin) return
      const first = lastOrigin === 'unset'
      lastOrigin = key
      if (!first && artwork && checked && !checking) refreshCheck()
    })
  })
  const progressPct = $derived(job?.progress != null ? Math.round(job.progress * 1000) / 10 : null)

  $effect(() => {
    api.machine().then((m) => (machine = m)).catch(() => {})
    api.plotter().then((s) => (snapshot = s)).catch(() => {})
    return subscribePlotter(
      (s) => (snapshot = s),
      (connected) => (live = connected),
    )
  })

  // Artwork handed over from another area (e.g. "Plot" on a project iteration).
  $effect(() => {
    const pending = handoff.artwork
    if (pending) {
      handoff.artwork = null
      loadArtwork(pending.name, pending.svg, pending.project)
    }
  })

  async function loadArtwork(name: string, svg: string, project?: string) {
    if (artwork) URL.revokeObjectURL(artwork.url)
    const url = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' }))
    artwork = { name, svg, url, project }
    checked = null
    notice = null
    areas = []
    if (project) loadAreas(project)
    checking = true
    try {
      checked = await api.check(svg, name, project)
    } catch (e) {
      notice = { kind: 'error', text: `Check failed: ${e instanceof Error ? e.message : String(e)}` }
    } finally {
      checking = false
    }
  }

  async function loadAreas(slug: string) {
    try {
      areas = (await projects.get(slug)).special_areas
    } catch {
      areas = []
    }
  }

  /** Check the artwork again (positions or the plot origin changed), keeping the old result meanwhile. */
  async function refreshCheck() {
    if (!artwork) return
    const { svg, name, project } = artwork
    try {
      checked = await api.check(svg, name, project)
    } catch (e) {
      notice = { kind: 'error', text: `Check failed: ${e instanceof Error ? e.message : String(e)}` }
    }
  }

  function areaAction(label: string, area: SpecialArea, call: (project: string, area: string) => Promise<unknown>) {
    const project = artwork?.project
    if (!project) return
    act(label, async () => {
      const result = await call(project, area.name)
      if (result && typeof result === 'object' && 'special_areas' in result) {
        areas = (result as { special_areas: SpecialArea[] }).special_areas
        notice = { kind: 'ok', text: `${area.name}: position set` }
        await refreshCheck()
      } else if (result && typeof result === 'object' && 'plotter' in result) {
        const r = result as { code: number; message: string; plotter: PlotterSnapshot }
        snapshot = r.plotter
        notice = { kind: r.code === 0 ? 'ok' : 'error', text: `${label} ${area.name}: ${r.message}` }
      }
    })
  }

  function teach(area: SpecialArea) {
    if (area.x_mm != null && !confirm(`Replace the position of ${area.name} (${area.x_mm}, ${area.y_mm} mm)?`)) return
    areaAction('Set position of', area, api.teachArea)
  }

  async function chooseFile(event: Event) {
    const input = event.currentTarget as HTMLInputElement
    const file = input.files?.[0]
    if (file) await loadArtwork(file.name.replace(/\.svg$/i, ''), await file.text())
  }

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

  function startPlot() {
    if (!artwork) return
    const { svg, name, project } = artwork
    act('Start', () => api.start(svg, name, project))
  }

  function cancelPlot() {
    if (confirm('Discard this plot? A paused plot cannot be resumed afterwards.')) {
      act('Cancel', () => api.cancel())
    }
  }

  function manual(command: ManualCommand, distance?: number) {
    act('Manual control', async () => {
      const result = await api.manual(command, distance, artwork?.project)
      snapshot = result.plotter
      notice = { kind: result.code === 0 ? 'ok' : 'error', text: `${command}: ${result.message}` }
    })
  }
</script>

<div class="dashboard">
  <section class="card artwork">
    <h3>Artwork</h3>
    <label class="file">
      <span class="muted small">{artwork ? 'Choose another SVG file' : 'Choose an SVG file'}</span>
      <input type="file" accept=".svg,image/svg+xml" onchange={chooseFile} disabled={plotting} />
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
        {#if checked.reload}
          <dt>Paint reloading</dt>
          <dd>
            {checked.reload.ok ? `${checked.reload.dips} dips` : 'not possible yet'}
            {#if checked.reload.layers.length}
              <ul class="reload">
                {#each checked.reload.layers as layer}
                  <li>
                    Layer {layer.layer} ({layer.tool}): {layer.dips} dips from {layer.area ?? '–'},
                    {formatLength(layer.capacity_mm)} each{layer.rinsed ? ', rinsed first' : ''}
                  </li>
                {/each}
              </ul>
            {/if}
          </dd>
        {/if}
        <dt>Plot settings</dt>
        <dd>
          {describePenSettings(checked.settings)}
          {#if artwork?.project}
            <span class="muted small">(from the project; <a href="#/projects/{artwork.project}">edit</a>)</span>
          {/if}
        </dd>
      </dl>
      {#each checked.check.errors as error}
        <p class="msg error">{error}</p>
      {/each}
      {#each checked.check.warnings as warning}
        <p class="msg warning">{warning}</p>
      {/each}
      {#each checked.reload?.problems ?? [] as problem}
        <p class="msg error">{problem}</p>
      {/each}
      {#each checked.reload?.warnings ?? [] as warning}
        <p class="msg warning">{warning}</p>
      {/each}
    {/if}

    <div class="buttons">
      <button class="primary" onclick={startPlot} disabled={!canStart}>Start plot</button>
    </div>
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
        <dt>Settings</dt>
        <dd>{describePenSettings(job.settings)}</dd>
        {#if job.dips != null}
          <dt>Paint dips</dt>
          <dd>{job.dips}</dd>
        {/if}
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
    {#if artwork?.project && checked}
      <p class="muted small">Pen up and down use the project's pen heights: {describePenSettings(checked.settings)}.</p>
    {/if}
    <p class="small">
      Position:
      {#if position}
        <strong>{xy(position)}</strong> <span class="muted">from home</span>
      {:else}
        <span class="muted">unknown — Go home to find it</span>
      {/if}
      {#if snapshot?.origin && (snapshot.origin.x_mm !== 0 || snapshot.origin.y_mm !== 0)}
        <br /><span class="muted">The next plot starts at {xy(snapshot.origin)} (moved by jogging).</span>
      {/if}
    </p>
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

  {#if artwork?.project && areas.length}
    <section class="card areas">
      <h3>Special areas</h3>
      <p class="muted small">
        To teach a position: Go home, jog the brush over the area, then Set here. Dip lowers the pen to the
        area's dip depth; Pen up raises it again.
        <a href="#/projects/{artwork.project}/edit">Edit areas</a>
      </p>
      <fieldset disabled={plotting || busy}>
        <ul class="plain">
          {#each areas as area (area.name)}
            <li>
              <div>
                <strong>{area.name}</strong> <span class="muted small">{area.kind}</span><br />
                <span class="small {area.x_mm == null ? 'muted' : ''}">
                  {area.x_mm != null && area.y_mm != null ? xy(area as Position) : 'not taught'}
                  {area.dip_depth != null ? ` · depth ${area.dip_depth} %` : ''}
                </span>
              </div>
              <div class="buttons">
                <button onclick={() => teach(area)} disabled={!position}
                  title={position ? `Store ${xy(position)}` : 'Go home first'}>Set here</button>
                <button onclick={() => areaAction('Go to', area, api.gotoArea)}
                  disabled={!position || area.x_mm == null || area.y_mm == null}>Go to</button>
                <button onclick={() => areaAction('Dip at', area, api.dipArea)}>Dip</button>
              </div>
            </li>
          {/each}
        </ul>
      </fieldset>
    </section>
  {/if}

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

  .file {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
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

  fieldset {
    border: 0;
    padding: 0;
    margin: 0;
    min-width: 0;
  }

  .jog {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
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

  .notice {
    grid-column: 1 / -1;
  }

  .reload {
    margin: 0.25rem 0 0;
    padding-left: 1.1rem;
    font-size: 0.9rem;
  }

  .areas ul {
    list-style: none;
    padding: 0;
    margin: 0;
  }

  .areas li {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 0.5rem;
    padding: 0.4rem 0;
    border-bottom: 1px dashed var(--line);
  }

  .areas .buttons {
    margin: 0;
  }
</style>
