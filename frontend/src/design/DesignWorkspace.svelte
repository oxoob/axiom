<script lang="ts">
  import {
    config,
    design,
    formatDate,
    formatDuration,
    formatLength,
    projects,
    projectUrls,
    subscribeDesign,
    type DesignJob,
    type Iteration,
    type Message,
    type ModelList,
    type Parent,
    type Project,
  } from '../api'
  import { handoff } from '../handoff.svelte'
  import { go } from '../router.svelte'
  import type CodeEditor from './CodeEditor.svelte'
  import SvgViewer from './SvgViewer.svelte'

  let { slug }: { slug: string } = $props()

  const MODEL_KEY = 'axiom.design.model'
  const PHASES: Record<string, string> = {
    starting: 'Starting…',
    thinking: 'Thinking…',
    finishing: 'Writing the answer from its notes…',
    writing: 'Writing…',
    running: 'Running the generator…',
    checking: 'Checking the SVG…',
    estimating: 'Estimating the plot…',
    rendering: 'Rendering the preview…',
    done: 'Done',
  }

  let project = $state<Project | null>(null)
  let messages = $state<Message[]>([])
  let job = $state<DesignJob>({ state: 'idle' })
  let models = $state<ModelList | null>(null)
  let model = $state<string | null>(readStored(MODEL_KEY))
  let parent = $state<Parent>('latest')
  let selected = $state<number | null>(null)
  let text = $state('')
  let error = $state<string | null>(null)
  let notice = $state<{ kind: 'ok' | 'error'; text: string } | null>(null)
  // The text panel under the iteration: its generator script or the LLM's reasoning.
  let panel = $state<'generator' | 'reasoning' | null>(null)
  let panelText = $state<string | null>(null)
  let chat: HTMLDivElement | undefined = $state()

  const running = $derived(job.state === 'running')
  const iterations = $derived(project?.iterations ?? [])
  const newestFirst = $derived([...iterations].reverse())
  const current = $derived(iterations.find((i) => i.number === selected) ?? null)
  const latestOk = $derived([...iterations].reverse().find((i) => i.status === 'ok') ?? null)
  let persona = $state({ robot: 'The Robot', artist: 'The Artist' })
  const robot = $derived(persona.robot)
  const modelChoices = $derived.by(() => {
    const list = models?.models ?? []
    return model && !list.includes(model) ? [model, ...list] : list
  })
  const effectiveModel = $derived(model ?? models?.default ?? models?.models[0] ?? null)

  function readStored(key: string): string | null {
    try {
      return localStorage.getItem(key)
    } catch {
      return null
    }
  }

  function store(key: string, value: string | null) {
    try {
      if (value) localStorage.setItem(key, value)
      else localStorage.removeItem(key)
    } catch {
      /* private mode: the choice is just not remembered */
    }
  }

  async function load() {
    try {
      const [p, m] = await Promise.all([projects.get(slug), projects.conversation(slug)])
      const known = new Set(project?.iterations.map((i) => i.number) ?? [])
      const fresh = p.iterations.filter((i) => !known.has(i.number))
      project = p
      messages = m
      error = null
      // Show the newest iteration on load, and whenever new ones arrive.
      if (selected == null || (known.size && fresh.length)) selected = p.iterations.at(-1)?.number ?? null
      scrollChat()
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
    }
  }

  async function loadModels() {
    try {
      models = await design.models()
      if (model && !models.models.includes(model) && !models.error) {
        model = null // not on this host's server: back to the default
        store(MODEL_KEY, null)
      }
    } catch (e) {
      models = { backend: '?', base_url: '?', default: null, models: [], error: String(e) }
    }
  }

  $effect(() => {
    const s = slug
    selected = null
    project = null
    load()
    loadModels()
    config
      .get()
      .then((c) => (persona = { robot: c.persona.robot_name, artist: c.persona.artist_name }))
      .catch(() => {})
    let seen = ''
    return subscribeDesign(s, (snapshot) => {
      job = snapshot
      // Reload when the job stored something new or ended.
      const key = `${snapshot.id}:${snapshot.state}:${snapshot.messages?.length}:${snapshot.iterations?.length}`
      if (key !== seen) {
        const first = seen === ''
        seen = key
        if (!first) load()
        if (!first && snapshot.state !== 'running') editFinished(snapshot)
      }
      if (snapshot.state === 'running') scrollChat()
    })
  })

  /**
   * Keeps a growing text box scrolled to its end (like tail -f), until the reader scrolls
   * up; scrolling back to the end follows again.
   */
  function tail(node: HTMLElement, _content: unknown) {
    let follow = true
    const onScroll = () => {
      follow = node.scrollTop + node.clientHeight >= node.scrollHeight - 24
    }
    node.addEventListener('scroll', onScroll, { passive: true })
    node.scrollTop = node.scrollHeight
    return {
      update() {
        if (follow) node.scrollTop = node.scrollHeight
      },
      destroy() {
        node.removeEventListener('scroll', onScroll)
      },
    }
  }

  function scrollChat() {
    requestAnimationFrame(() => chat?.scrollTo({ top: chat.scrollHeight }))
  }

  $effect(() => {
    const it = current
    const kind = panel
    panelText = null
    if (!it || !kind) return
    if (kind === 'reasoning' && !it.has_reasoning) {
      panelText = 'No reasoning stored for this iteration: the model sent none, or the iteration is older than this feature.'
      return
    }
    let stale = false
    const url =
      kind === 'generator'
        ? projectUrls.iterationGenerator(slug, it.number)
        : projectUrls.iterationReasoning(slug, it.number)
    fetch(url)
      .then((r) => (r.ok ? r.text() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((t) => {
        if (!stale) panelText = t
      })
      .catch((e) => {
        if (!stale) panelText = `Could not load: ${e instanceof Error ? e.message : String(e)}`
      })
    return () => {
      stale = true
    }
  })

  // --- editing the generator by hand ----------------------------------------------------
  // The editor works on one iteration's script (`base`); Run makes a new iteration from it,
  // through the same sandbox and checks as The Robot's scripts. Unsaved text is kept in the
  // browser per project and iteration, so switching iterations or reloading loses nothing.

  type Editing = { base: number; original: string; text: string; summary: string; restored: boolean }
  let editing = $state<Editing | null>(null)
  let editor: CodeEditor | undefined = $state()
  // CodeMirror is most of the editor's weight: it is loaded when a generator is first shown.
  let Editor = $state<typeof CodeEditor | null>(null)
  $effect(() => {
    if (panel === 'generator' && !Editor) {
      import('./CodeEditor.svelte')
        .then((m) => (Editor = m.default))
        .catch((e) => (notice = { kind: 'error', text: `The code editor did not load: ${e}` }))
    }
  })
  let ranScript: string | null = null // the script of the edit run that is in progress
  let pendingLine = $state<number | null>(null)
  const dirty = $derived(editing != null && editing.text !== editing.original)

  const draftKey = (base: number) => `axiom.edit.${slug}.${base}`

  function saveDraft(e: Editing) {
    store(draftKey(e.base), e.text !== e.original || e.summary ? JSON.stringify({ text: e.text, summary: e.summary }) : null)
  }

  function readDraft(base: number): { text: string; summary: string } | null {
    try {
      const d = JSON.parse(readStored(draftKey(base)) ?? 'null')
      return d && typeof d.text === 'string' ? { text: d.text, summary: String(d.summary ?? '') } : null
    } catch {
      return null
    }
  }

  async function generatorText(n: number): Promise<string> {
    const r = await fetch(projectUrls.iterationGenerator(slug, n))
    if (!r.ok) throw new Error(`HTTP ${r.status}`)
    return r.text()
  }

  async function startEdit(it: Iteration) {
    try {
      const original = await generatorText(it.number)
      const draft = readDraft(it.number)
      editing = {
        base: it.number,
        original,
        text: draft?.text ?? original,
        summary: draft?.summary ?? '',
        restored: draft != null && draft.text !== original,
      }
      panel = 'generator'
    } catch (e) {
      notice = { kind: 'error', text: `Edit: ${e instanceof Error ? e.message : String(e)}` }
    }
  }

  function changeEdit(text: string) {
    if (!editing) return
    editing.text = text
    saveDraft(editing)
  }

  function changeSummary(summary: string) {
    if (!editing) return
    editing.summary = summary
    saveDraft(editing)
  }

  function revertEdit() {
    if (!editing) return
    editing.text = editing.original
    editing.summary = ''
    editing.restored = false
    store(draftKey(editing.base), null)
  }

  async function runEdit() {
    if (!editing || running || !editing.text.trim()) return
    notice = null
    const { base, text: script, summary } = editing
    try {
      ranScript = script
      job = await design.edit(slug, script, base, summary)
      store(draftKey(base), null) // it is an iteration now
    } catch (e) {
      ranScript = null
      notice = { kind: 'error', text: `Run: ${e instanceof Error ? e.message : String(e)}` }
    }
  }

  /** After our edit ran: show its iteration, with the editor open on its script. */
  function editFinished(snapshot: DesignJob) {
    if (snapshot.kind !== 'edit' || ranScript == null) return
    const n = snapshot.iterations?.at(-1)
    const script = ranScript
    ranScript = null
    if (n == null) return
    selected = n
    editing = { base: n, original: script, text: script, summary: '', restored: false }
    panel = 'generator'
  }

  // The editor belongs to its iteration: selecting another one closes it (the draft stays).
  $effect(() => {
    if (editing && current && current.number !== editing.base && ranScript == null) editing = null
  })

  /** Select an iteration by hand. */
  function select(n: number | null) {
    selected = n
  }

  /** An error with its `generator.py, line N` references as links into the script. */
  function errorParts(text: string): { text: string; line: number | null }[] {
    const parts: { text: string; line: number | null }[] = []
    const re = /File "generator\.py", line (\d+)/g
    let last = 0
    for (const m of text.matchAll(re)) {
      if (m.index > last) parts.push({ text: text.slice(last, m.index), line: null })
      parts.push({ text: m[0], line: Number(m[1]) })
      last = m.index + m[0].length
    }
    if (last < text.length) parts.push({ text: text.slice(last), line: null })
    return parts
  }

  function gotoLine(line: number) {
    panel = 'generator'
    pendingLine = line
  }

  $effect(() => {
    const line = pendingLine
    if (line != null && editor && (editing || panelText != null)) {
      editor.goto(line)
      pendingLine = null
    }
  })

  function askToFix(it: Iteration) {
    text = `Fix the error in #${it.number}.`
    parent = it.number
    composeBox?.focus()
  }

  async function send() {
    const request = text.trim()
    if (!request || running) return
    notice = null
    try {
      job = await design.start(slug, request, parent, model, layer)
      text = ''
      parent = 'latest'
      await load()
    } catch (e) {
      notice = { kind: 'error', text: e instanceof Error ? e.message : String(e) }
    }
  }

  function onKey(e: KeyboardEvent) {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault()
      send()
    }
  }

  async function stop() {
    job = await design.cancel(slug)
  }

  function chooseModel(value: string) {
    model = value || null
    store(MODEL_KEY, model)
  }

  function parentValue(p: Parent): string {
    return p === null ? 'fresh' : String(p)
  }

  let copied = $state(false)
  let composeBox: HTMLTextAreaElement | undefined = $state()

  async function copyPrompt(prompt: string) {
    try {
      await navigator.clipboard.writeText(prompt)
      copied = true
      setTimeout(() => (copied = false), 1500)
    } catch {
      useAsRequest(prompt) // no clipboard access: put it in the message box instead
    }
  }

  /** Put the prompt in the message box as a fresh start: does it make the same result? */
  function useAsRequest(prompt: string) {
    text = prompt
    parent = null
    composeBox?.focus()
  }

  // The layer a request applies to (null: all layers). It stays chosen between requests:
  // work on one layer usually takes several iterations.
  let layer = $state<number | null>(null)
  const layerTools = $derived(project ? [...project.tools].sort((a, b) => a.layer - b.layer) : [])
  $effect(() => {
    if (layer != null && !layerTools.some((t) => t.layer === layer)) layer = null
  })

  function setParent(value: string) {
    parent = value === 'fresh' ? null : value === 'latest' ? 'latest' : Number(value)
  }

  async function plot(it: Iteration) {
    try {
      const svg = await projects.iterationSvgText(slug, it.number)
      handoff.artwork = { name: `${project?.title ?? slug} #${it.number}`, svg, project: slug }
      go('plot')
    } catch (e) {
      notice = { kind: 'error', text: `Plot: ${e instanceof Error ? e.message : String(e)}` }
    }
  }

  async function finalize(it: Iteration) {
    try {
      project = await projects.finalize(slug, it.number)
      notice = { kind: 'ok', text: `Iteration #${it.number} is now the final artwork.` }
    } catch (e) {
      notice = { kind: 'error', text: `Make final: ${e instanceof Error ? e.message : String(e)}` }
    }
  }

  async function unfinalize() {
    try {
      project = await projects.unfinalize(slug)
      notice = { kind: 'ok', text: 'The project has no final artwork any more; its iterations are unchanged.' }
    } catch (e) {
      notice = { kind: 'error', text: `Unmake final: ${e instanceof Error ? e.message : String(e)}` }
    }
  }

  function firstLine(s: string | null): string {
    return (s ?? '').trim().split('\n').at(-1) ?? ''
  }
</script>

{#if error}
  <p class="msg error">Could not load the project: {error}</p>
{:else if !project}
  <p class="muted">Loading…</p>
{:else}
  <div class="top">
    <div>
      <h3 class="title">{project.title}</h3>
      <p class="muted small">
        {project.size.width_mm} × {project.size.height_mm} mm · {project.surface} ·
        {project.tools.length} layer{project.tools.length === 1 ? '' : 's'} ·
        <a href="#/projects/{slug}">project page</a>
      </p>
    </div>
    <label class="model small">
      <span class="muted">Model</span>
      <select value={model ?? ''} onchange={(e) => chooseModel(e.currentTarget.value)} disabled={running}>
        <option value="">Default{models?.default ? ` (${models.default})` : ''}</option>
        {#each modelChoices as m (m)}<option value={m}>{m}</option>{/each}
      </select>
    </label>
  </div>
  {#if models?.error}
    <p class="msg warning small">
      LLM server: {models.error}. Check the <a href="#/config">configuration</a>.
    </p>
  {/if}
  {#if notice}<p class="msg {notice.kind}" role="status">{notice.text}</p>{/if}

  <div class="workspace">
    <section class="card conversation">
      <h3>Conversation</h3>
      <div class="chat" bind:this={chat}>
        {#if messages.length === 0 && !running}
          <p class="muted small">
            Describe the artwork to {robot}: shapes, density, layers, mood. Each answer with a
            drawing becomes a numbered iteration.
          </p>
        {/if}
        {#each messages as m (m.id)}
          <div class="bubble {m.role}">
            {#if m.role !== 'system'}<span class="who">{m.role === 'artist' ? persona.artist : robot}</span>{/if}
            <span class="text">{m.text}</span>
            {#if m.layer != null}<span class="badge layer-badge">layer {m.layer} only</span>{/if}
            {#if m.iteration != null}
              <button class="chip" class:active={selected === m.iteration} onclick={() => select(m.iteration)}>
                {m.role === 'artist' ? `on #${m.iteration}` : `#${m.iteration}`}
              </button>
            {/if}
          </div>
        {/each}
        {#if running}
          <div class="bubble robot live" aria-live="polite">
            <span class="who">
              {job.kind === 'edit' ? `${persona.artist}'s edit` : robot} · {PHASES[job.phase ?? 'starting']}
              {#if (job.attempt ?? 1) > 1}<span class="badge paused">repair {job.attempt! - 1} of {job.max_attempts! - 1}</span>{/if}
              <span class="muted">{formatDuration(job.elapsed_s)}</span>
            </span>
            {#if job.reasoning}
              <details class="reasoning">
                <summary class="small muted">Thinking</summary>
                <pre use:tail={job.reasoning}>{job.reasoning}</pre>
              </details>
            {/if}
            {#if job.reply}<pre class="stream" use:tail={job.reply}>{job.reply}</pre>{/if}
          </div>
        {/if}
      </div>

      <div class="compose">
        <textarea
          bind:this={composeBox}
          bind:value={text}
          onkeydown={onKey}
          rows="3"
          placeholder="Message {robot}… (Enter sends, Shift+Enter: new line, #n refers to an iteration)"
          disabled={running}
        ></textarea>
        <div class="compose-bar">
          <label class="small">
            <span class="muted">Based on</span>
            <select value={parentValue(parent)} onchange={(e) => setParent(e.currentTarget.value)} disabled={running}>
              <option value="latest">latest{latestOk ? ` (#${latestOk.number})` : ''}</option>
              <option value="fresh">fresh start</option>
              {#each newestFirst as it (it.number)}
                <option value={String(it.number)}>#{it.number}{it.status === 'error' ? ' (failed)' : ''}{it.summary ? ` — ${it.summary}` : ''}</option>
              {/each}
            </select>
          </label>
          {#if layerTools.length > 1}
            <label class="small" title="One layer: only that layer may change; the app checks that every other layer stays exactly as it is, and has the model repair it otherwise">
              <span class="muted">Applies to</span>
              <select value={layer == null ? 'all' : String(layer)} disabled={running}
                onchange={(e) => (layer = e.currentTarget.value === 'all' ? null : Number(e.currentTarget.value))}>
                <option value="all">all layers</option>
                {#each layerTools as t (t.layer)}
                  <option value={String(t.layer)}>layer {t.layer}: {t.name || t.kind}</option>
                {/each}
              </select>
              {#if layer != null}
                <span class="swatch" style="background: {layerTools.find((t) => t.layer === layer)?.color}"></span>
              {/if}
            </label>
          {/if}
          {#if running}
            <button class="danger" onclick={stop}>Stop</button>
          {:else}
            <button class="primary" onclick={send} disabled={!text.trim() || !effectiveModel}>Send</button>
          {/if}
        </div>
        {#if job.state === 'failed' && job.error}<p class="msg error small">{job.error}</p>{/if}
      </div>
    </section>

    <section class="card artwork">
      <h3>
        {#if current}Iteration #{current.number}{:else}Artwork{/if}
        {#if current?.status === 'error'}<span class="badge error">failed</span>{/if}
        {#if current && project.final_iteration === current.number}<span class="badge final">final</span>{/if}
      </h3>
      <SvgViewer
        url={current?.has_svg ? projectUrls.iterationSvg(slug, current.number) : null}
        previewUrl={current?.has_svg && current.status === 'ok' ? projectUrls.iterationPreview(slug, current.number) : null}
        surface={project.surface}
        emptyText={current ? 'The generator failed: no drawing.' : 'No drawing yet: send The Robot a request.'}
      />

      {#if current}
        <div class="details">
          {#if current.summary}<p class="summary">{current.summary}</p>{/if}
          <p class="muted small">
            {#if current.parent != null}
              based on <button class="link" onclick={() => select(current.parent)}>#{current.parent}</button>
            {:else}fresh start{/if}
            · {formatDate(current.created)}{#if current.edited} · <span class="badge edited">hand edit</span>{:else if current.model} · {current.model}{/if}
          </p>
          {#if current.error}
            <pre class="msg error small error-text">{#each errorParts(current.error) as part, i (i)}{#if part.line != null}<button class="link line-link" onclick={() => gotoLine(part.line!)} title="Show line {part.line} in the generator">{part.text}</button>{:else}{part.text}{/if}{/each}</pre>
          {/if}
          {#if current.prompt}
            <div class="prompt">
              <p class="small"><span class="muted">Prompt for this result:</span> {current.prompt}</p>
              <div class="buttons">
                <button class="small-button" onclick={() => copyPrompt(current.prompt!)}>{copied ? 'Copied' : 'Copy'}</button>
                <button class="small-button" onclick={() => useAsRequest(current.prompt!)} disabled={running}
                  title="Put it in the message box as a fresh start, to see whether it makes the same result"
                  >Try from scratch</button>
              </div>
            </div>
          {/if}
          {#if current.estimate}
            <p class="small">
              Plot: {formatDuration(current.estimate.time_s)} · {formatLength(current.estimate.pendown_mm)} drawing ·
              {current.estimate.pen_lifts} pen lifts
            </p>
          {/if}
          {#if current.stats?.layers}
            <p class="muted small">
              {#each current.stats.layers as l, i}{i ? ' · ' : ''}layer {l.layer}: {l.paths} paths, {formatLength(l.length_mm)}{/each}
              {#if current.stats.clipped}· {current.stats.clipped} clipped at the edge{/if}
            </p>
          {/if}
          {#if current.check?.warnings.length}
            {#each current.check.warnings as w}<p class="msg warning small">{w}</p>{/each}
          {/if}
          <div class="buttons">
            <button onclick={() => (parent = current.number)} disabled={running || parent === current.number}
              title="The next message builds on this iteration">Continue from #{current.number}</button>
            {#if current.has_svg && current.status === 'ok'}
              <button onclick={() => plot(current)} disabled={!current.check?.ok}>Plot</button>
              {#if project.final_iteration === current.number}
                <button onclick={unfinalize} title="The project gets no final artwork (final.svg and the thumbnail go); the iteration stays">Unmake final</button>
              {:else}
                <button onclick={() => finalize(current)} title="Make this iteration the project's finished artwork: its SVG becomes the final plot file (final.svg) and its preview the project's thumbnail. Iterations are kept; you can change or undo this any time.">Make final</button>
              {/if}
              <a class="button" href={projectUrls.iterationSvg(slug, current.number)} target="_blank" rel="noopener">SVG</a>
            {/if}
            <button onclick={() => (panel = panel === 'generator' ? null : 'generator')}
              aria-pressed={panel === 'generator'}>Generator</button>
            <button onclick={() => startEdit(current)} disabled={editing?.base === current.number}
              title="Edit this iteration's generator by hand; Run makes a new iteration from it">Edit</button>
            {#if current.status === 'error'}
              <button onclick={() => askToFix(current)} disabled={running}
                title="Put a request to fix this iteration in the message box">Ask {robot} to fix #{current.number}</button>
            {/if}
            <button onclick={() => (panel = panel === 'reasoning' ? null : 'reasoning')}
              aria-pressed={panel === 'reasoning'} title="What the model thought while making this iteration"
              >Reasoning</button>
          </div>
          {#if panel === 'generator' && editing && editing.base === current.number && Editor}
            <div class="edit-bar">
              <input class="edit-summary" type="text" maxlength="200" placeholder="What did you change? (optional)"
                value={editing.summary} oninput={(e) => changeSummary(e.currentTarget.value)} aria-label="What did you change" />
              <button class="primary" onclick={runEdit} disabled={running || !editing.text.trim()}
                title="Run the script as a new iteration based on #{editing.base} (⌘/Ctrl+Enter)">Run</button>
              <button onclick={revertEdit} disabled={!dirty && !editing.summary} title="Back to #{editing.base}'s script">Revert</button>
              <button onclick={() => (editing = null)} title="Close the editor; unsaved changes are kept as a draft">Close</button>
            </div>
            <p class="muted small edit-note">
              {#if running && job.kind === 'edit'}Running…
              {:else if dirty}Unsaved changes to #{editing.base}'s generator{#if editing.restored}{' '}(restored draft){/if} · ⌘/Ctrl+Enter runs
              {:else}Editing #{editing.base}'s generator · ⌘/Ctrl+Enter runs{/if}
            </p>
            <Editor bind:this={editor} value={editing.text} onchange={changeEdit} onrun={runEdit}
              label="Generator script of #{editing.base}" />
          {:else if panel === 'generator' && panelText != null && !panelText.startsWith('Could not load') && Editor}
            <Editor bind:this={editor} value={panelText} readonly label="Generator script of #{current.number}" />
          {:else if panel}
            <pre class="code" class:prose={panel === 'reasoning'}>{panelText ?? 'Loading…'}</pre>
          {/if}
        </div>
      {/if}

      {#if newestFirst.length}
        <ol class="strip" aria-label="Iterations">
          {#each newestFirst as it (it.number)}
            <li>
              <button class="thumb" class:active={selected === it.number} class:failed={it.status === 'error'}
                onclick={() => select(it.number)} title={(it.summary || firstLine(it.error)) + (it.edited ? ' (hand edit)' : '')}>
                {#if it.has_svg}
                  <img src={projectUrls.iterationSvg(slug, it.number)} alt="" loading="lazy" />
                {:else}
                  <span class="none">✕</span>
                {/if}
                <span class="num">#{it.number}</span>
              </button>
            </li>
          {/each}
        </ol>
      {/if}
    </section>
  </div>
{/if}

<style>
  .top {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: flex-end;
    gap: 0.5rem 1rem;
    margin-bottom: 0.5rem;
  }

  .title {
    margin: 0;
    font-size: 1.15rem;
  }

  .top p {
    margin: 0;
  }

  .model {
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }

  .model select {
    max-width: 22rem;
  }

  .workspace {
    display: grid;
    grid-template-columns: minmax(20rem, 2fr) minmax(0, 3fr);
    gap: 1rem;
    align-items: start;
  }

  @media (max-width: 900px) {
    .workspace {
      grid-template-columns: 1fr;
    }
  }

  .conversation {
    display: flex;
    flex-direction: column;
    position: sticky;
    top: 0.5rem;
    max-height: calc(100vh - 1rem);
  }

  .chat {
    flex: 1;
    min-height: 16rem;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    padding-right: 0.25rem;
  }

  .bubble {
    max-width: 92%;
    padding: 0.45rem 0.65rem;
    border-radius: 8px;
    border: 1px solid var(--line);
    background: var(--bg);
    font-size: 0.92rem;
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
  }

  .bubble.artist {
    align-self: flex-end;
    background: color-mix(in srgb, var(--accent) 12%, var(--card));
    border-color: color-mix(in srgb, var(--accent) 35%, var(--line));
  }

  .bubble.system {
    align-self: center;
    background: none;
    border-style: dashed;
    color: var(--muted);
    font-size: 0.85rem;
  }

  .who {
    font-size: 0.75rem;
    color: var(--muted);
    display: flex;
    gap: 0.4rem;
    align-items: center;
    flex-wrap: wrap;
  }

  .text {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .chip {
    align-self: flex-start;
    font-size: 0.75rem;
    padding: 0 0.45rem;
    border-radius: 999px;
  }

  .chip.active {
    border-color: var(--accent);
    color: var(--accent);
  }

  pre {
    margin: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    font-size: 0.8rem;
  }

  .stream {
    max-height: 16rem;
    overflow-y: auto;
  }

  .reasoning pre {
    max-height: 8rem;
    overflow-y: auto;
    color: var(--muted);
  }

  .compose {
    margin-top: 0.75rem;
    display: flex;
    flex-direction: column;
    gap: 0.4rem;
  }

  .compose textarea {
    width: 100%;
    resize: vertical;
  }

  .compose-bar {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 0.5rem;
    flex-wrap: wrap;
  }

  .compose-bar label {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    min-width: 0;
  }

  .compose-bar select {
    max-width: 16rem;
  }

  .swatch {
    display: inline-block;
    width: 0.8rem;
    height: 0.8rem;
    border-radius: 2px;
    border: 1px solid var(--line);
  }

  .layer-badge {
    margin-left: 0.3rem;
  }

  .details {
    margin-top: 0.5rem;
  }

  .details p {
    margin: 0.25rem 0;
  }

  .summary {
    font-weight: 500;
  }

  .prompt {
    border-left: 3px solid var(--accent);
    padding: 0.3rem 0 0.3rem 0.7rem;
    margin: 0.5rem 0;
  }

  .prompt p {
    margin: 0 0 0.35rem;
  }

  .small-button {
    padding: 0.15rem 0.6rem;
    font-size: 0.8rem;
  }

  .error-text {
    font-family: ui-monospace, monospace;
    max-height: 12rem;
    overflow-y: auto;
  }

  .code {
    font-family: ui-monospace, monospace;
    background: var(--bg);
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 0.5rem;
    max-height: 24rem;
    overflow: auto;
    white-space: pre;
  }

  .code.prose {
    font-family: inherit;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .edit-bar {
    display: flex;
    gap: 0.4rem;
    flex-wrap: wrap;
    margin-top: 0.5rem;
  }

  .edit-summary {
    flex: 1 1 12rem;
    min-width: 0;
  }

  .edit-note {
    margin: 0.25rem 0;
  }

  .line-link {
    font: inherit;
    color: inherit;
    text-decoration: underline;
  }

  .badge.edited {
    border-color: var(--accent);
    color: var(--accent);
  }

  button[aria-pressed='true'] {
    border-color: var(--accent);
    color: var(--accent);
  }

  button.link {
    border: 0;
    padding: 0;
    background: none;
    color: var(--accent);
    font-size: inherit;
  }

  .strip {
    list-style: none;
    margin: 0.75rem 0 0;
    padding: 0 0 0.25rem;
    display: flex;
    gap: 0.5rem;
    overflow-x: auto;
  }

  .thumb {
    position: relative;
    width: 5rem;
    height: 5rem;
    padding: 0.2rem;
    background: #fff;
    display: flex;
    align-items: center;
    justify-content: center;
  }

  .thumb.active {
    border: 2px solid var(--accent);
  }

  .thumb.failed {
    border-color: var(--down);
  }

  .thumb img {
    max-width: 100%;
    max-height: 100%;
  }

  .thumb .none {
    color: var(--down);
  }

  .num {
    position: absolute;
    left: 0.15rem;
    bottom: 0.1rem;
    font-size: 0.7rem;
    background: var(--card);
    color: var(--fg);
    padding: 0 0.25rem;
    border-radius: 3px;
  }
</style>
