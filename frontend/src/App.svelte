<script lang="ts">
  import { api, type ServerStatus } from './api'
  import PlotDashboard from './PlotDashboard.svelte'
  import ProjectsArea from './projects/ProjectsArea.svelte'
  import { route } from './router.svelte'

  const areas = [
    { id: 'projects', label: 'Projects', note: 'Create, browse and open projects.', phase: 2 },
    { id: 'design', label: 'Design', note: 'The Robot and The Artist iterate on the artwork.', phase: 2 },
    { id: 'plot', label: 'Plot', note: 'Check an SVG, plot it and follow its progress.', phase: 1 },
    { id: 'config', label: 'Configuration', note: 'Edit and save the configuration.', phase: 1 },
  ] as const

  let status = $state<ServerStatus | null>(null)
  let error = $state<string | null>(null)

  const area = $derived(areas.find((a) => a.id === route.area) ?? areas[2])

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
    refresh()
    const timer = setInterval(refresh, 5000)
    return () => clearInterval(timer)
  })
</script>

<header>
  <h1>axiom</h1>
  <nav>
    {#each areas as a (a.id)}
      <a href="#/{a.id}" class:active={a.id === area.id}>{a.label}</a>
    {/each}
  </nav>
  <span class="server-status" class:ok={status} class:down={error}>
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
  {#if area.id === 'projects'}
    <h2>Projects</h2>
    <ProjectsArea />
  {:else}
    <h2>{area.label}</h2>
    <p class="muted">{area.note}</p>
    {#if area.id === 'plot'}
      <PlotDashboard />
    {:else}
      <p class="muted">Placeholder — arrives in phase {area.phase}.</p>
    {/if}
  {/if}

  {#if area.id === 'config' && status}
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
