<script lang="ts">
  import {
    api,
    projects,
    type Machine,
    type ProjectInput,
    type SpecialArea,
    type SpecialAreaKind,
    type Tool,
  } from '../api'
  import { go } from '../router.svelte'

  let { slug = null }: { slug?: string | null } = $props()

  const PRESETS: Record<string, [number, number] | null> = {
    A5: [148, 210],
    A4: [210, 297],
    A3: [297, 420],
    Letter: [215.9, 279.4],
    'Square 150': [150, 150],
    'Square 200': [200, 200],
    Custom: null,
  }
  const TOOL_KINDS = ['pen', 'pencil', 'marker', 'brush', 'brush pen', 'chalk']
  const SURFACES = ['paper', 'watercolour paper', 'card', 'canvas', 'wood']
  const AREA_KINDS: SpecialAreaKind[] = ['paint', 'water', 'rag', 'other']

  function newTool(layer: number): Tool {
    return { layer, kind: 'pen', name: '', width_mm: 0.5, color: '#000000', capacity_mm: null, paint_area: null }
  }

  let form = $state<ProjectInput>({
    title: '',
    size: { width_mm: 210, height_mm: 297 },
    surface: 'paper',
    tools: [newTool(1)],
    special_areas: [],
    notes: '',
  })
  // Each area's name as tools know it (same order as form.special_areas): renaming an area
  // renames it in the tools' paint wells too.
  let areaNames: string[] = []
  let preset = $state('A4')
  let landscape = $state(false)
  let machine = $state<Machine | null>(null)
  let loading = $state(false)
  let saving = $state(false)
  let error = $state<string | null>(null)

  const editing = $derived(slug !== null)
  const paintAreas = $derived(form.special_areas.filter((a) => a.kind === 'paint' && a.name.trim()).map((a) => a.name.trim()))
  const fits = $derived.by(() => {
    if (!machine) return true
    const { width_mm: w, height_mm: h } = form.size
    const x = machine.travel_x_mm + 0.5
    const y = machine.travel_y_mm + 0.5
    return (w <= x && h <= y) || (w <= y && h <= x)
  })
  const valid = $derived(form.title.trim().length > 0 && form.size.width_mm > 0 && form.size.height_mm > 0 && fits)

  $effect(() => {
    api.machine().then((m) => (machine = m)).catch(() => {})
  })

  $effect(() => {
    if (slug === null) return
    loading = true
    projects
      .get(slug)
      .then((p) => {
        form = {
          title: p.title,
          size: { ...p.size },
          surface: p.surface,
          tools: p.tools.map((t) => ({ ...t })),
          special_areas: p.special_areas.map((a) => ({ ...a })),
          notes: p.notes,
        }
        areaNames = p.special_areas.map((a) => a.name)
        detectPreset()
        loading = false
      })
      .catch((e) => {
        error = e instanceof Error ? e.message : String(e)
        loading = false
      })
  })

  function detectPreset() {
    const { width_mm: w, height_mm: h } = form.size
    for (const [name, dims] of Object.entries(PRESETS)) {
      if (!dims) continue
      if (dims[0] === w && dims[1] === h) {
        preset = name
        landscape = false
        return
      }
      if (dims[0] === h && dims[1] === w) {
        preset = name
        landscape = true
        return
      }
    }
    preset = 'Custom'
  }

  function applyPreset() {
    const dims = PRESETS[preset]
    if (!dims) return
    const [short, long] = dims
    form.size = landscape ? { width_mm: long, height_mm: short } : { width_mm: short, height_mm: long }
  }

  function addTool() {
    const next = Math.max(0, ...form.tools.map((t) => t.layer)) + 1
    form.tools.push(newTool(next))
  }

  function removeTool(index: number) {
    form.tools.splice(index, 1)
  }

  function addArea() {
    const area: SpecialArea = { name: '', kind: 'paint', x_mm: null, y_mm: null, dip_depth: null }
    form.special_areas.push(area)
    areaNames.push('')
  }

  function removeArea(index: number) {
    form.special_areas.splice(index, 1)
    areaNames.splice(index, 1)
  }

  /** An area's name was changed: tools that reload from it follow the new name. */
  function renameArea(index: number) {
    const before = areaNames[index]
    const after = form.special_areas[index].name.trim()
    if (before && after && before !== after) {
      for (const tool of form.tools) if (tool.paint_area === before) tool.paint_area = after
    }
    areaNames[index] = after
  }

  function cleaned(): ProjectInput {
    const num = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : null)
    return {
      ...form,
      title: form.title.trim(),
      surface: form.surface.trim() || 'paper',
      tools: form.tools.map((t) => ({
        ...t,
        kind: t.kind.trim() || 'pen',
        capacity_mm: num(t.capacity_mm),
        paint_area: t.paint_area || null,
      })),
      special_areas: form.special_areas
        .filter((a) => a.name.trim())
        .map((a) => ({ ...a, name: a.name.trim(), x_mm: num(a.x_mm), y_mm: num(a.y_mm), dip_depth: num(a.dip_depth) })),
    }
  }

  async function save(event: SubmitEvent) {
    event.preventDefault()
    if (!valid) return
    saving = true
    error = null
    try {
      const project = slug === null ? await projects.create(cleaned()) : await projects.update(slug, cleaned())
      go(`projects/${project.slug}`)
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
    } finally {
      saving = false
    }
  }

  function cancel() {
    go(slug === null ? 'projects' : `projects/${slug}`)
  }
</script>

<p><a href="#/projects">← Projects</a></p>
<h3 class="title">{editing ? 'Edit project' : 'New project'}</h3>

{#if loading}
  <p class="muted">Loading…</p>
{:else}
  <form onsubmit={save}>
    <section class="card">
      <label class="field">
        <span>Title</span>
        <input bind:value={form.title} required maxlength="120" placeholder="e.g. Rose curves" />
      </label>
      {#if editing}
        <p class="muted small">The project folder keeps its original name when the title changes.</p>
      {/if}

      <div class="row">
        <label class="field">
          <span>Page size</span>
          <select bind:value={preset} onchange={applyPreset}>
            {#each Object.keys(PRESETS) as name}
              <option value={name}>{name}</option>
            {/each}
          </select>
        </label>
        {#if preset !== 'Custom'}
          <label class="field orientation">
            <span>Orientation</span>
            <select bind:value={landscape} onchange={applyPreset}>
              <option value={false}>portrait</option>
              <option value={true}>landscape</option>
            </select>
          </label>
        {/if}
        <label class="field narrow">
          <span>Width (mm)</span>
          <input type="number" min="1" max="2000" step="0.1" bind:value={form.size.width_mm}
            oninput={() => (preset = 'Custom')} required />
        </label>
        <label class="field narrow">
          <span>Height (mm)</span>
          <input type="number" min="1" max="2000" step="0.1" bind:value={form.size.height_mm}
            oninput={() => (preset = 'Custom')} required />
        </label>
      </div>
      {#if machine}
        <p class="msg {fits ? 'ok' : 'error'} small">
          {fits ? 'Fits' : 'Does not fit'} the {machine.name} travel of
          {Math.round(machine.travel_x_mm)} × {Math.round(machine.travel_y_mm)} mm
          {fits ? '' : '(in either orientation)'}
        </p>
      {/if}

      <label class="field">
        <span>Surface</span>
        <input bind:value={form.surface} list="surfaces" maxlength="40" />
        <datalist id="surfaces">
          {#each SURFACES as surface}<option value={surface}></option>{/each}
        </datalist>
      </label>
    </section>

    <section class="card">
      <h3>Tools <span class="muted small">one per layer; layer 1 is plotted first</span></h3>
      <datalist id="tool-kinds">
        {#each TOOL_KINDS as kind}<option value={kind}></option>{/each}
      </datalist>
      {#each form.tools as tool, i (i)}
        <div class="row tool">
          <label class="field tiny">
            <span>Layer</span>
            <input type="number" min="1" max="1000" bind:value={tool.layer} required />
          </label>
          <label class="field">
            <span>Kind</span>
            <input bind:value={tool.kind} list="tool-kinds" maxlength="40" />
          </label>
          <label class="field grow">
            <span>Name</span>
            <input bind:value={tool.name} maxlength="100" placeholder="e.g. Micron 0.3" />
          </label>
          <label class="field narrow">
            <span>Width (mm)</span>
            <input type="number" min="0.05" max="50" step="0.05" bind:value={tool.width_mm} required />
          </label>
          <label class="field tiny">
            <span>Colour</span>
            <input type="color" bind:value={tool.color} />
          </label>
          <label class="field narrow">
            <span>mm per dip</span>
            <input type="number" min="1" step="1" bind:value={tool.capacity_mm} placeholder="–"
              title="Drawing distance per dip, for paint or ink that is reloaded" />
          </label>
          {#if tool.capacity_mm}
            <label class="field">
              <span>Paint well</span>
              <select bind:value={tool.paint_area} title="The paint area this tool reloads from">
                <option value={null}>{paintAreas.length === 1 ? `${paintAreas[0]} (the only one)` : '– choose –'}</option>
                {#each paintAreas as name}<option value={name}>{name}</option>{/each}
                {#if tool.paint_area && !paintAreas.includes(tool.paint_area)}
                  <option value={tool.paint_area}>{tool.paint_area} (missing)</option>
                {/if}
              </select>
            </label>
          {/if}
          <button type="button" class="remove" onclick={() => removeTool(i)} disabled={form.tools.length === 1}
            title="Remove tool">✕</button>
        </div>
      {/each}
      <button type="button" onclick={addTool}>Add tool</button>
    </section>

    <section class="card">
      <h3>Special areas <span class="muted small">paint wells, water, rag; teach positions on the Plot Dashboard</span></h3>
      {#if form.special_areas.length === 0}
        <p class="muted small">None. Add them for paint or ink that the tool has to reload.</p>
      {/if}
      {#each form.special_areas as area, i (i)}
        <div class="row">
          <label class="field grow">
            <span>Name</span>
            <input bind:value={area.name} onchange={() => renameArea(i)} maxlength="60"
              placeholder="e.g. ultramarine well" />
          </label>
          <label class="field">
            <span>Kind</span>
            <select bind:value={area.kind}>
              {#each AREA_KINDS as kind}<option value={kind}>{kind}</option>{/each}
            </select>
          </label>
          <label class="field narrow">
            <span>X (mm)</span>
            <input type="number" step="0.1" bind:value={area.x_mm} placeholder="not taught"
              title="mm from home along the long side" />
          </label>
          <label class="field narrow">
            <span>Y (mm)</span>
            <input type="number" step="0.1" bind:value={area.y_mm} placeholder="not taught"
              title="mm from home along the short side" />
          </label>
          <label class="field narrow">
            <span>Dip depth (%)</span>
            <input type="number" min="0" max="100" step="1" bind:value={area.dip_depth} placeholder="pen down"
              title="Pen-down height when dipping here (0–100, lower is deeper); empty: the plot's pen-down height" />
          </label>
          <button type="button" class="remove" onclick={() => removeArea(i)} title="Remove area">✕</button>
        </div>
      {/each}
      <button type="button" onclick={addArea}>Add special area</button>
    </section>

    <section class="card">
      <label class="field">
        <span>Notes</span>
        <textarea bind:value={form.notes} rows="3" maxlength="10000"></textarea>
      </label>
    </section>

    {#if error}<p class="msg error">{error}</p>{/if}
    <div class="buttons">
      <button type="submit" class="primary" disabled={!valid || saving}>
        {saving ? 'Saving…' : editing ? 'Save changes' : 'Create project'}
      </button>
      <button type="button" onclick={cancel}>Cancel</button>
    </div>
  </form>
{/if}

<style>
  .title {
    margin: 0 0 0.75rem;
  }

  form {
    display: flex;
    flex-direction: column;
    gap: 1rem;
    max-width: 52rem;
  }

  .row {
    display: flex;
    flex-wrap: wrap;
    gap: 0 0.75rem;
    align-items: flex-end;
  }

  .field.grow {
    flex: 1 1 10rem;
  }

  .field.narrow input {
    width: 6.5rem;
  }

  .field.tiny input[type='number'] {
    width: 4rem;
  }

  .tool {
    border-bottom: 1px dashed var(--line);
    margin-bottom: 0.75rem;
  }

  .remove {
    margin-bottom: 0.75rem;
  }
</style>
