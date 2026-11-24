<script lang="ts">
  import { coverUrl, formatDate, projects, type ProjectSummary } from '../api'
  import { go } from '../router.svelte'

  let list = $state<ProjectSummary[] | null>(null)
  let error = $state<string | null>(null)

  $effect(() => {
    projects
      .list()
      .then((result) => (list = result))
      .catch((e) => (error = e instanceof Error ? e.message : String(e)))
  })
</script>

<div class="toolbar">
  <button class="primary" onclick={() => go('projects/new')}>New project</button>
  {#if list}<span class="muted small">{list.length} project{list.length === 1 ? '' : 's'}</span>{/if}
</div>

{#if error}
  <p class="msg error">Could not load projects: {error}</p>
{:else if list === null}
  <p class="muted">Loading…</p>
{:else if list.length === 0}
  <div class="card empty">
    <p>No projects yet.</p>
    <p class="muted small">
      A project holds one artwork: its page size, surface and tools, the conversation with The Robot,
      and every iteration of the design.
    </p>
    <button class="primary" onclick={() => go('projects/new')}>Create the first project</button>
  </div>
{:else}
  <ul class="grid">
    {#each list as project (project.slug)}
      {@const cover = coverUrl(project)}
      <li>
        <a class="card tile" href="#/projects/{encodeURIComponent(project.slug)}">
          <div class="cover">
            {#if cover}
              <img src={cover} alt="" loading="lazy" />
            {:else}
              <span class="muted small">no artwork yet</span>
            {/if}
          </div>
          <div class="meta">
            <strong>{project.title}</strong>
            {#if project.final_iteration != null}<span class="badge final">final #{project.final_iteration}</span>{/if}
          </div>
          <div class="muted small">
            {project.size.width_mm} × {project.size.height_mm} mm ·
            {project.iterations} iteration{project.iterations === 1 ? '' : 's'}
          </div>
          <div class="muted small">Updated {formatDate(project.updated)}</div>
        </a>
      </li>
    {/each}
  </ul>
{/if}

<style>
  .toolbar {
    display: flex;
    align-items: center;
    gap: 1rem;
    margin-bottom: 1rem;
  }

  .empty {
    max-width: 32rem;
  }

  .grid {
    list-style: none;
    padding: 0;
    margin: 0;
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 14rem), 1fr));
    gap: 1rem;
  }

  .tile {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
    color: inherit;
    text-decoration: none;
    height: 100%;
  }

  .tile:hover {
    border-color: var(--accent);
  }

  .cover {
    aspect-ratio: 4 / 3;
    background: #fff;
    border: 1px solid var(--line);
    border-radius: 4px;
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;
    margin-bottom: 0.4rem;
  }

  .cover img {
    width: 100%;
    height: 100%;
    object-fit: contain;
  }

  .meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
  }
</style>
