<script lang="ts">
  import {
    CARD_PX,
    describePenSettings,
    formatDate,
    formatDuration,
    formatLength,
    projects,
    projectUrls,
    type Iteration,
    type Message,
    type PlotSettings,
    type Project,
  } from '../api'
  import { handoff } from '../handoff.svelte'
  import { go } from '../router.svelte'

  let { slug }: { slug: string } = $props()

  let project = $state<Project | null>(null)
  let messages = $state<Message[]>([])
  let error = $state<string | null>(null)
  let notice = $state<{ kind: 'ok' | 'error'; text: string } | null>(null)
  let busy = $state(false)

  // Newest first; the parent link shows how the history branches.
  const iterations = $derived(project ? [...project.iterations].reverse() : [])

  async function load() {
    try {
      const [p, m] = await Promise.all([projects.get(slug), projects.conversation(slug)])
      project = p
      messages = m
      error = null
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
    }
  }

  $effect(() => {
    load()
  })

  async function run(label: string, action: () => Promise<void>) {
    busy = true
    notice = null
    try {
      await action()
    } catch (e) {
      notice = { kind: 'error', text: `${label}: ${e instanceof Error ? e.message : String(e)}` }
    } finally {
      busy = false
    }
  }

  function finalize(it: Iteration) {
    run('Make final', async () => {
      project = await projects.finalize(slug, it.number)
      notice = { kind: 'ok', text: `Iteration ${it.number} is now the final artwork.` }
    })
  }

  // Plot settings: empty = the machine's default.
  const PLOT_FIELDS: { key: keyof PlotSettings; label: string; max: number; hint: string }[] = [
    { key: 'pen_pos_up', label: 'Pen up height', max: 100, hint: '% of the pen lift range' },
    { key: 'pen_pos_down', label: 'Pen down height', max: 100, hint: '% (lower = deeper)' },
    { key: 'speed_pendown', label: 'Speed, pen down', max: 100, hint: '% of the maximum' },
    { key: 'speed_penup', label: 'Speed, pen up', max: 100, hint: '% of the maximum' },
    { key: 'reordering', label: 'Reordering', max: 4, hint: '0 none … 4 full: fewer pen-up moves' },
  ]
  // Number inputs bind numbers (null when empty).
  let plotForm = $state<Record<string, number | string | null>>({})
  let editingPlot = $state(false)

  function editPlotSettings() {
    if (!project) return
    const current = project.plot_settings
    plotForm = Object.fromEntries(PLOT_FIELDS.map((f) => [f.key, current[f.key]]))
    editingPlot = true
  }

  function savePlotSettings() {
    run('Plot settings', async () => {
      const values = Object.fromEntries(
        PLOT_FIELDS.map((f) => {
          const raw = plotForm[f.key]
          return [f.key, raw == null || raw === '' ? null : Number(raw)]
        }),
      ) as unknown as PlotSettings
      const saved = await projects.setPlotSettings(slug, values)
      if (project) project = { ...project, plot_settings: saved }
      editingPlot = false
      notice = { kind: 'ok', text: 'Plot settings saved: plots from this project use them.' }
    })
  }

  function unfinalize() {
    run('Unmake final', async () => {
      project = await projects.unfinalize(slug)
      notice = { kind: 'ok', text: 'The project has no final artwork any more; its iterations are unchanged.' }
    })
  }

  function plot(it: Iteration) {
    run('Plot', async () => {
      const svg = await projects.iterationSvgText(slug, it.number)
      handoff.artwork = { name: `${project?.title ?? slug} #${it.number}`, svg, project: slug }
      go('plot')
    })
  }

  function remove() {
    if (!project) return
    const ok = confirm(
      `Delete “${project.title}”?\n\nThe project folder is moved to the trash folder on the server ` +
        '(projects/.trash) and can be restored from there by hand.',
    )
    if (!ok) return
    run('Delete', async () => {
      await projects.remove(slug)
      go('projects')
    })
  }

  function bringBack() {
    run('Bring back', async () => {
      project = await projects.bringBack(slug)
      notice = { kind: 'ok', text: 'The project is active again.' }
    })
  }

  function scrollToIteration(n: number) {
    document.getElementById(`iteration-${n}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }
</script>

<p>
  {#if project?.archived}<a href="#/projects/_archive">← Archive</a>{:else}<a href="#/projects">← Projects</a>{/if}
</p>

{#if error}
  <p class="msg error">Could not load project: {error}</p>
{:else if !project}
  <p class="muted">Loading…</p>
{:else}
  <header class="head">
    <div>
      <h3 class="title">{project.title}</h3>
      <p class="muted small">
        {project.size.width_mm} × {project.size.height_mm} mm · {project.surface} ·
        created {formatDate(project.created)} · updated {formatDate(project.updated)}
      </p>
    </div>
    <div class="buttons">
      <button class="primary" onclick={() => go(`design/${slug}`)}>Open in Design</button>
      <button onclick={() => go(`projects/${slug}/edit`)}>Edit</button>
      <a class="button" href={projects.exportUrl(slug)} download
        title="Download everything about this project as one file">Export</a>
      <button class="danger" onclick={remove} disabled={busy}>Delete</button>
    </div>
  </header>

  {#if project.archived}
    <p class="msg archived">
      Archived: unchanged since {formatDate(project.updated)}. Any change makes it active again.
      <button onclick={bringBack} disabled={busy}>Bring back</button>
    </p>
  {/if}

  {#if notice}<p class="msg {notice.kind}" role="status">{notice.text}</p>{/if}

  <div class="layout">
    <div class="main">
      <section class="card">
        <h3>Iterations <span class="muted small">{project.iterations.length}</span></h3>
        {#if iterations.length === 0}
          <p class="muted small">No iterations yet. They are created in the <a href="#/design/{slug}">Design Area</a>.</p>
        {/if}
        <ol class="iterations">
          {#each iterations as it (it.number)}
            {@const final = project.final_iteration === it.number}
            <li id="iteration-{it.number}" class="iteration" class:final>
              <div class="thumb">
                {#if it.has_svg}
                  <img src={projectUrls.iterationPreview(slug, it.number, CARD_PX)} alt="Iteration {it.number}" loading="lazy" />
                {:else}
                  <span class="muted small">no SVG</span>
                {/if}
              </div>
              <div class="info">
                <div class="line">
                  <strong>#{it.number}</strong>
                  {#if it.parent != null}
                    <button class="link small" onclick={() => scrollToIteration(it.parent!)}>based on #{it.parent}</button>
                  {:else}
                    <span class="muted small">fresh start</span>
                  {/if}
                  {#if it.status === 'error'}<span class="badge error">failed</span>{/if}
                  {#if final}<span class="badge final">final</span>{/if}
                </div>
                {#if it.summary}<p class="summary">{it.summary}</p>{/if}
                {#if it.error}<p class="msg error small">{it.error}</p>{/if}
                {#if it.estimate}
                  <p class="muted small">
                    {formatDuration(it.estimate.time_s)} · {formatLength(it.estimate.pendown_mm)} drawing ·
                    {it.estimate.pen_lifts} pen lifts
                  </p>
                {/if}
                {#if it.check && !it.check.ok}
                  {#each it.check.errors as e}<p class="msg error small">{e}</p>{/each}
                {/if}
                {#if it.check?.warnings.length}
                  <p class="muted small">{it.check.warnings.length} warning{it.check.warnings.length === 1 ? '' : 's'}:
                    {it.check.warnings.join('; ')}</p>
                {/if}
                <p class="muted small">{formatDate(it.created)}</p>
                <div class="buttons">
                  {#if it.has_svg}
                    <button onclick={() => plot(it)} disabled={busy || !it.check?.ok || it.status !== 'ok'}>Plot</button>
                    {#if final}
                      <button onclick={unfinalize} disabled={busy} title="The project gets no final artwork (final.svg and the thumbnail go); the iteration stays">Unmake final</button>
                    {:else}
                      <button onclick={() => finalize(it)} disabled={busy || it.status !== 'ok'} title="Make this iteration the project's finished artwork: its SVG becomes the final plot file (final.svg) and its preview the project's thumbnail. Iterations are kept; you can change or undo this any time.">Make final</button>
                    {/if}
                    <a class="button" href={projectUrls.iterationSvg(slug, it.number)} target="_blank" rel="noopener">SVG</a>
                  {/if}
                  <a class="button" href={projectUrls.iterationGenerator(slug, it.number)} target="_blank" rel="noopener">Generator</a>
                  {#if it.has_reasoning}
                    <a class="button" href={projectUrls.iterationReasoning(slug, it.number)} target="_blank" rel="noopener">Reasoning</a>
                  {/if}
                </div>
              </div>
            </li>
          {/each}
        </ol>
      </section>
    </div>

    <aside class="side">
      <section class="card">
        <h3>Final artwork</h3>
        {#if project.has_final && project.final_iteration != null}
          <img class="final-art" src={projectUrls.thumbnail(slug)}
            alt="Final artwork" />
          <p class="muted small">Iteration #{project.final_iteration} · {formatDate(project.finalized)}</p>
          <p class="muted small">The finished artwork: its SVG is the project's final plot file and its preview the project's thumbnail.</p>
          <button onclick={unfinalize} disabled={busy}>Unmake final</button>
        {:else}
          <p class="muted small">Not finalized yet. “Make final” on an iteration marks it as the finished artwork: its SVG becomes the final plot file and its preview the project's thumbnail. It can be changed or undone.</p>
        {/if}
      </section>

      <section class="card">
        <h3>Plot settings</h3>
        {#if editingPlot}
          <form class="plot-settings" onsubmit={(e) => { e.preventDefault(); savePlotSettings() }}>
            {#each PLOT_FIELDS as f (f.key)}
              <label class="small">
                <span>{f.label}</span>
                <input type="number" min="0" max={f.max} step="1" bind:value={plotForm[f.key]}
                  placeholder="machine default" />
                <span class="muted">{f.hint}</span>
              </label>
            {/each}
            <div class="buttons">
              <button class="primary" type="submit" disabled={busy}>Save</button>
              <button type="button" onclick={() => (editingPlot = false)}>Cancel</button>
            </div>
          </form>
        {:else}
          <p class="small">{describePenSettings(Object.fromEntries(Object.entries(project.plot_settings).filter(([, v]) => v != null)))}</p>
          <p class="muted small">Used when an iteration of this project is plotted, and by Pen up/down on the Plot Dashboard. Empty fields use the machine's defaults.</p>
          <button onclick={editPlotSettings} disabled={busy}>Edit</button>
        {/if}
      </section>

      <section class="card">
        <h3>Tools</h3>
        <ul class="plain">
          {#each project.tools as tool}
            <li>
              <span class="swatch" style="background: {tool.color}"></span>
              Layer {tool.layer}: {tool.kind}{tool.name ? ` — ${tool.name}` : ''}, {tool.width_mm} mm
              {#if tool.capacity_mm}
                <span class="muted small">· {tool.capacity_mm} mm per dip{tool.paint_area ? ` from ${tool.paint_area}` : ''}</span>
              {/if}
            </li>
          {/each}
        </ul>
        {#if project.special_areas.length}
          <h3>Special areas</h3>
          <ul class="plain">
            {#each project.special_areas as area}
              <li>
                {area.name}
                <span class="muted small">
                  ({area.kind}{area.x_mm == null || area.y_mm == null
                    ? ', position not taught'
                    : ` at ${area.x_mm}, ${area.y_mm} mm`}{area.dip_depth != null ? `, dip depth ${area.dip_depth} %` : ''})
                </span>
              </li>
            {/each}
          </ul>
        {/if}
        {#if project.notes}
          <h3>Notes</h3>
          <p class="notes">{project.notes}</p>
        {/if}
      </section>

      <section class="card">
        <h3>Conversation <span class="muted small">{messages.length}</span></h3>
        {#if messages.length === 0}
          <p class="muted small">No messages yet.</p>
        {/if}
        <ol class="chat">
          {#each messages as m (m.id)}
            <li class="message {m.role}">
              <span class="who small">{m.role === 'artist' ? 'The Artist' : m.role === 'robot' ? 'The Robot' : 'system'}</span>
              <p>{m.text}</p>
              {#if m.iteration != null}
                <button class="link small" onclick={() => scrollToIteration(m.iteration!)}>→ iteration #{m.iteration}</button>
              {/if}
            </li>
          {/each}
        </ol>
      </section>
    </aside>
  </div>
{/if}

<style>
  .head {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: flex-start;
    gap: 0.5rem 1rem;
    margin-bottom: 0.5rem;
  }

  .title {
    margin: 0;
    font-size: 1.3rem;
  }

  .layout {
    display: grid;
    grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
    gap: 1rem;
    align-items: start;
  }

  @media (max-width: 52rem) {
    .layout {
      grid-template-columns: minmax(0, 1fr);
    }
  }

  .side {
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }

  .iterations {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
  }

  .iteration {
    display: grid;
    grid-template-columns: 8rem minmax(0, 1fr);
    gap: 0.75rem;
    padding: 0.5rem;
    border: 1px solid var(--line);
    border-radius: 6px;
  }

  .iteration.final {
    border-color: var(--accent);
  }

  .thumb {
    aspect-ratio: 1;
    background: #fff;
    border: 1px solid var(--line);
    border-radius: 4px;
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;
  }

  .thumb img {
    width: 100%;
    height: 100%;
    object-fit: contain;
  }

  .line {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem;
  }

  .summary {
    margin: 0.25rem 0;
  }

  .info p {
    margin: 0.2rem 0;
  }

  .info .buttons {
    margin-bottom: 0;
  }

  .info .buttons button,
  .info .buttons .button {
    font-size: 0.85rem;
    padding: 0.25rem 0.6rem;
  }

  button.link {
    background: none;
    border: 0;
    padding: 0;
    color: var(--accent);
    cursor: pointer;
  }

  .final-art {
    display: block;
    width: 100%;
    max-height: 16rem;
    object-fit: contain;
    background: #fff;
    border: 1px solid var(--line);
    border-radius: 4px;
  }

  .plain {
    list-style: none;
    padding: 0;
    margin: 0 0 0.75rem;
  }

  .plain li {
    margin: 0.25rem 0;
  }

  .swatch {
    display: inline-block;
    width: 0.8rem;
    height: 0.8rem;
    border-radius: 50%;
    border: 1px solid var(--line);
    vertical-align: middle;
  }

  .notes {
    white-space: pre-wrap;
    margin: 0;
  }

  .chat {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    max-height: 28rem;
    overflow-y: auto;
  }

  .message {
    padding: 0.4rem 0.6rem;
    border-radius: 6px;
    background: var(--bg);
    border: 1px solid var(--line);
  }

  .message.artist {
    margin-right: 1.5rem;
  }

  .message.robot {
    margin-left: 1.5rem;
    border-color: var(--accent);
  }

  .message p {
    margin: 0.15rem 0;
    white-space: pre-wrap;
  }

  .who {
    color: var(--muted);
  }

  @media (max-width: 30rem) {
    .iteration {
      grid-template-columns: minmax(0, 1fr);
    }

    .thumb {
      max-width: 12rem;
    }
  }

  .plot-settings label {
    display: grid;
    grid-template-columns: 8.5rem 5.5rem 1fr;
    align-items: center;
    gap: 0.5rem;
    margin-bottom: 0.35rem;
  }

  .plot-settings input {
    width: 100%;
  }
</style>
