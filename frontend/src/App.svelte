<script lang="ts">
  import { api, type ServerStatus } from './api'
  import PlotDashboard from './PlotDashboard.svelte'

  const areas = [
    { id: 'projects', label: 'Projects', note: 'Create, list and open projects.', phase: 2 },
    { id: 'design', label: 'Design', note: 'The Robot and The Artist iterate on the artwork.', phase: 2 },
    { id: 'plot', label: 'Plot', note: 'Check an SVG, plot it and follow its progress.', phase: 1 },
    { id: 'config', label: 'Configuration', note: 'Edit and save the configuration.', phase: 1 },
  ] as const

  type AreaId = (typeof areas)[number]['id']

  function areaFromHash(): AreaId {
    const id = location.hash.replace('#/', '')
    return areas.some((a) => a.id === id) ? (id as AreaId) : 'plot'
  }

  let current = $state<AreaId>(areaFromHash())
  let status = $state<ServerStatus | null>(null)
  let error = $state<string | null>(null)

  const area = $derived(areas.find((a) => a.id === current)!)

  async function refresh() {
    try {
      status = await api.status()
      error = null
    } catch (e) {
      status = null
      error = e instanceof Error ? e.message : String(e)
    }
  }

  $effect(() => {
    const onHash = () => (current = areaFromHash())
    window.addEventListener('hashchange', onHash)
    refresh()
    const timer = setInterval(refresh, 5000)
    return () => {
      window.removeEventListener('hashchange', onHash)
      clearInterval(timer)
    }
  })
</script>

<header>
  <h1>axiom</h1>
  <nav>
    {#each areas as a (a.id)}
      <a href="#/{a.id}" class:active={a.id === current}>{a.label}</a>
    {/each}
  </nav>
  <span class="status" class:ok={status} class:down={error}>
    {#if status}
      server {status.version} · {status.plotting ? 'plotting' : 'idle'}
      {#if status.plotter_backend === 'simulated'}· simulated plotter{/if}
    {:else if error}
      server unreachable
    {:else}
      connecting…
    {/if}
  </span>
</header>

<main>
  <h2>{area.label}</h2>
  <p class="muted">{area.note}</p>

  {#if current === 'plot'}
    <PlotDashboard />
  {:else}
    <p class="muted">Placeholder — arrives in phase {area.phase}.</p>
  {/if}

  {#if current === 'config' && status}
    <dl>
      <dt>Plotter backend</dt>
      <dd>{status.plotter_backend}</dd>
      <dt>Plotter model</dt>
      <dd>{status.plotter_model}</dd>
      <dt>Plotter library (nextdraw-api)</dt>
      <dd>{status.plotter_library ?? 'not installed'}</dd>
    </dl>
  {/if}
</main>
