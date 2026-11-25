<script lang="ts">
  /**
   * Shows an iteration: its preview (the server's simulated render: tools, surface) or its
   * lines (the plot SVG with its tool colours and widths, per-layer visibility), with panning
   * (drag) and zooming (wheel, buttons).
   *
   * The SVG may be LLM-generated, so it is never put into the page's DOM: it is parsed
   * (inert, DOMParser), hidden layers are removed, and the result is shown through <img>,
   * where scripts never run.
   */
  let {
    url,
    previewUrl = null,
    surface = 'paper',
    emptyText = 'No drawing yet.',
  }: { url: string | null; previewUrl?: string | null; surface?: string; emptyText?: string } =
    $props()

  const VIEW_KEY = 'axiom.design.view'
  const PREVIEW_PX = 1600 // the long side of a server preview

  function storedView(): 'preview' | 'lines' {
    try {
      return localStorage.getItem(VIEW_KEY) === 'lines' ? 'lines' : 'preview'
    } catch {
      return 'preview'
    }
  }

  let view = $state<'preview' | 'lines'>(storedView())
  let previewFailed = $state(false)
  const showPreview = $derived(view === 'preview' && !!previewUrl && !previewFailed)

  function setView(next: 'preview' | 'lines') {
    view = next
    try {
      localStorage.setItem(VIEW_KEY, next)
    } catch {
      // private mode: not remembered
    }
  }

  $effect(() => {
    void previewUrl
    previewFailed = false
  })

  interface LayerInfo {
    id: string
    label: string
    color: string
  }

  const INKSCAPE = 'http://www.inkscape.org/namespaces/inkscape'

  let svgText = $state<string | null>(null)
  let error = $state<string | null>(null)
  let layers = $state<LayerInfo[]>([])
  let hidden = $state<Record<string, boolean>>({})
  let pageMm = $state<{ w: number; h: number } | null>(null)

  let viewport: HTMLDivElement | undefined = $state()
  let zoom = $state(1)
  let panX = $state(0)
  let panY = $state(0)
  let dragging: { x: number; y: number; panX: number; panY: number } | null = null

  // Base size: the page fitted into the viewport at zoom 1.
  let viewW = $state(600)
  let viewH = $state(500)
  const fit = $derived.by(() => {
    if (!pageMm) return { w: viewW, h: viewH }
    const s = Math.min((viewW - 24) / pageMm.w, (viewH - 24) / pageMm.h)
    return { w: pageMm.w * s, h: pageMm.h * s }
  })
  const pxPerMm = $derived(pageMm ? (fit.w * zoom) / pageMm.w : 0)

  $effect(() => {
    const target = url
    svgText = null
    error = null
    if (!target) return
    let stale = false
    fetch(target)
      .then((r) => (r.ok ? r.text() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((text) => {
        if (stale) return
        svgText = text
        readLayers(text)
      })
      .catch((e) => {
        if (!stale) error = e instanceof Error ? e.message : String(e)
      })
    return () => {
      stale = true
    }
  })

  function parse(text: string): Document | null {
    const doc = new DOMParser().parseFromString(text, 'image/svg+xml')
    return doc.querySelector('parsererror') ? null : doc
  }

  function layerGroups(doc: Document): Element[] {
    return [...doc.documentElement.children].filter(
      (el) => el.localName === 'g' && el.getAttributeNS(INKSCAPE, 'groupmode') === 'layer',
    )
  }

  function toMm(value: string | null): number | null {
    if (!value) return null
    const m = /^\s*([\d.]+)\s*(mm|cm|in|px)?\s*$/.exec(value)
    if (!m) return null
    const n = parseFloat(m[1])
    return { mm: n, cm: n * 10, in: n * 25.4, px: (n * 25.4) / 96 }[m[2] ?? 'px'] ?? null
  }

  function readLayers(text: string) {
    const doc = parse(text)
    if (!doc) {
      error = 'not a valid SVG'
      return
    }
    const root = doc.documentElement
    const w = toMm(root.getAttribute('width'))
    const h = toMm(root.getAttribute('height'))
    pageMm = w && h ? { w, h } : null
    const found = layerGroups(doc).map((g, i) => ({
      id: g.getAttribute('id') ?? `layer-${i}`,
      label: (g.getAttributeNS(INKSCAPE, 'label') ?? `layer ${i + 1}`).replace(/^!/, ''),
      color: g.getAttribute('stroke') ?? '#000000',
    }))
    // Keep visibility choices when the same layers come back (next iteration).
    const same = found.length === layers.length && found.every((l, i) => l.id === layers[i].id)
    if (!same) hidden = {}
    layers = found
  }

  const imageUrl = $derived.by(() => {
    if (!svgText) return null
    let text = svgText
    const doc = parse(svgText)
    if (doc) {
      for (const g of layerGroups(doc)) {
        if (hidden[g.getAttribute('id') ?? '']) g.remove()
        // Layers blend like ink: a later layer darkens, never covers, the ones below.
        else g.setAttribute('style', `${g.getAttribute('style') ?? ''};mix-blend-mode:multiply`)
      }
      text = new XMLSerializer().serializeToString(doc)
    }
    return URL.createObjectURL(new Blob([text], { type: 'image/svg+xml' }))
  })

  $effect(() => {
    const current = imageUrl
    return () => {
      if (current) URL.revokeObjectURL(current)
    }
  })

  $effect(() => {
    if (!viewport) return
    const observer = new ResizeObserver(([entry]) => {
      viewW = entry.contentRect.width
      viewH = entry.contentRect.height
    })
    observer.observe(viewport)
    return () => observer.disconnect()
  })

  function reset() {
    zoom = 1
    panX = 0
    panY = 0
  }

  function zoomAt(factor: number, cx = viewW / 2, cy = viewH / 2) {
    const next = Math.min(80, Math.max(0.2, zoom * factor))
    const f = next / zoom
    // Keep the point under the cursor in place (pan is relative to the centre).
    panX = (panX - (cx - viewW / 2)) * f + (cx - viewW / 2)
    panY = (panY - (cy - viewH / 2)) * f + (cy - viewH / 2)
    zoom = next
  }

  function onWheel(e: WheelEvent) {
    e.preventDefault()
    const rect = viewport!.getBoundingClientRect()
    zoomAt(Math.exp(-e.deltaY * 0.0015), e.clientX - rect.left, e.clientY - rect.top)
  }

  function onPointerDown(e: PointerEvent) {
    dragging = { x: e.clientX, y: e.clientY, panX, panY }
    ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
  }

  function onPointerMove(e: PointerEvent) {
    if (!dragging) return
    panX = dragging.panX + e.clientX - dragging.x
    panY = dragging.panY + e.clientY - dragging.y
  }

  function onKey(e: KeyboardEvent) {
    if (e.key === '+' || e.key === '=') zoomAt(1.25)
    else if (e.key === '-') zoomAt(0.8)
    else if (e.key === '0') reset()
    else return
    e.preventDefault()
  }

  const surfaceColor = $derived(
    /canvas/i.test(surface) ? '#f3efe6' : /black|dark/i.test(surface) ? '#1e1e1e' : '#ffffff',
  )
</script>

<div class="viewer">
  <!-- A pan/zoom surface: pointer, wheel and keyboard input are its purpose. -->
  <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
  <div
    class="viewport"
    bind:this={viewport}
    onwheel={onWheel}
    onpointerdown={onPointerDown}
    onpointermove={onPointerMove}
    onpointerup={() => (dragging = null)}
    onpointercancel={() => (dragging = null)}
    ondblclick={reset}
    onkeydown={onKey}
    role="application"
    tabindex="0"
    aria-label="Artwork preview: drag to pan, scroll or +/- to zoom, double-click or 0 to fit"
  >
    {#if error}
      <p class="msg error center">Cannot show the SVG: {error}</p>
    {:else if showPreview && svgText}
      <img
        src={previewUrl}
        alt=""
        draggable="false"
        onerror={() => (previewFailed = true)}
        style="width: {fit.w * zoom}px; height: {fit.h * zoom}px;
          transform: translate(-50%, -50%) translate({panX}px, {panY}px);"
      />
    {:else if imageUrl}
      <img
        src={imageUrl}
        alt=""
        draggable="false"
        style="width: {fit.w * zoom}px; height: {fit.h * zoom}px; background: {surfaceColor};
          transform: translate(-50%, -50%) translate({panX}px, {panY}px);"
      />
    {:else if url}
      <p class="muted center">Loading…</p>
    {:else}
      <p class="muted center">{emptyText}</p>
    {/if}
  </div>
  <div class="bar">
    <div class="zoom">
      <button onclick={() => zoomAt(0.8)} title="Zoom out (-)">−</button>
      <span class="small muted">{Math.round(zoom * 100)}%</span>
      <button onclick={() => zoomAt(1.25)} title="Zoom in (+)">+</button>
      <button onclick={reset} title="Fit the page (0)">Fit</button>
      {#if pageMm}<span class="small muted">{pageMm.w} × {pageMm.h} mm · {pxPerMm.toFixed(1)} px/mm</span>{/if}
    </div>
    {#if previewUrl}
      <div class="views" role="group" aria-label="View">
        <button class:active={view === 'preview'} onclick={() => setView('preview')}
          title="Simulated render with the project's tools and surface">Preview</button>
        <button class:active={view === 'lines'} onclick={() => setView('lines')}
          title="The plot lines, sharp at any zoom, with layer toggles">Lines</button>
      </div>
      {#if previewFailed && view === 'preview'}
        <span class="small muted">No preview for this drawing: showing the lines.</span>
      {:else if showPreview && pageMm && fit.w * zoom * devicePixelRatio > PREVIEW_PX * 1.5}
        <span class="small muted">Zoomed past the preview's detail: Lines stays sharp.</span>
      {/if}
    {/if}
    {#if layers.length > 1 && !showPreview}
      <div class="layers">
        {#each layers as layer (layer.id)}
          <label class="small">
            <input type="checkbox" checked={!hidden[layer.id]}
              onchange={(e) => (hidden = { ...hidden, [layer.id]: !e.currentTarget.checked })} />
            <span class="swatch" style="background: {layer.color}"></span>{layer.label}
          </label>
        {/each}
      </div>
    {/if}
  </div>
</div>

<style>
  .viewer {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    min-width: 0;
  }

  .viewport {
    position: relative;
    height: min(68vh, 44rem);
    min-height: 20rem;
    overflow: hidden;
    border: 1px solid var(--line);
    border-radius: 8px;
    background:
      repeating-conic-gradient(var(--line) 0% 25%, transparent 0% 50%) 0 0 / 24px 24px,
      var(--bg);
    cursor: grab;
    touch-action: none;
    user-select: none;
  }

  .viewport:active {
    cursor: grabbing;
  }

  .viewport:focus-visible {
    outline: 2px solid var(--accent);
  }

  img {
    position: absolute;
    left: 50%;
    top: 50%;
    transform-origin: center;
    box-shadow: 0 1px 6px rgb(0 0 0 / 25%);
    pointer-events: none;
  }

  .center {
    position: absolute;
    inset: 45% 0 auto;
    text-align: center;
  }

  .bar {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem 1.5rem;
    align-items: center;
  }

  .views {
    display: flex;
  }

  .views button {
    padding: 0.2rem 0.7rem;
    border-radius: 0;
  }

  .views button:first-child {
    border-radius: 6px 0 0 6px;
  }

  .views button:last-child {
    border-radius: 0 6px 6px 0;
    border-left: none;
  }

  .views button.active {
    background: var(--accent);
    border-color: var(--accent);
    color: white;
  }

  .zoom,
  .layers {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem;
  }

  .zoom button {
    padding: 0.2rem 0.6rem;
  }

  .layers label {
    display: flex;
    align-items: center;
    gap: 0.3rem;
  }

  .swatch {
    display: inline-block;
    width: 0.8rem;
    height: 0.8rem;
    border-radius: 2px;
    border: 1px solid var(--line);
  }
</style>
