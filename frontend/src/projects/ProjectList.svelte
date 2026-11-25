<script lang="ts">
  import { coverUrl, formatDate, projects, type ProjectSummary } from '../api'
  import { go } from '../router.svelte'
  import ImportProject from './ImportProject.svelte'

  /** archive: show the archived projects (unchanged for longer than the cutoff). */
  let { archive = false }: { archive?: boolean } = $props()

  let all = $state<ProjectSummary[] | null>(null)
  let error = $state<string | null>(null)
  let busy = $state<string | null>(null) // the project being archived or brought back

  const list = $derived(all?.filter((p) => p.archived === archive) ?? null)
  const archivedCount = $derived(all?.filter((p) => p.archived).length ?? 0)

  function load() {
    projects
      .list()
      .then((result) => (all = result))
      .catch((e) => (error = e instanceof Error ? e.message : String(e)))
  }

  $effect(load)

  /** Archive, or bring back from the archive; the card moves to the other list. */
  async function move(project: ProjectSummary) {
    busy = project.slug
    try {
      await (archive ? projects.bringBack(project.slug) : projects.archive(project.slug))
      load()
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
    } finally {
      busy = null
    }
  }
</script>

<div class="toolbar">
  {#if archive}
    <a class="button" href="#/projects">← Projects</a>
    <h3 class="title">Archive</h3>
    <span class="muted small">projects unchanged for a while; any change makes them active again</span>
  {:else}
    <button class="primary" onclick={() => go('projects/new')}>New project</button>
    <ImportProject />
    {#if list}<span class="muted small">{list.length} project{list.length === 1 ? '' : 's'}</span>{/if}
    <a class="archive-link small" href="#/projects/_archive">Archive{archivedCount ? ` (${archivedCount})` : ''}</a>
  {/if}
</div>

{#if error}
  <p class="msg error">Could not load projects: {error}</p>
{:else if list === null}
  <p class="muted">Loading…</p>
{:else if list.length === 0}
  {#if archive}
    <p class="muted">The archive is empty.</p>
  {:else}
    <div class="card empty">
      <p>{archivedCount ? 'No active projects.' : 'No projects yet.'}</p>
      <p class="muted small">
        A project holds one artwork: its page size, surface and tools, the conversation with The Robot,
        and every iteration of the design.
      </p>
      <button class="primary" onclick={() => go('projects/new')}>Create a project</button>
    </div>
  {/if}
{:else}
  <ul class="grid">
    {#each list as project (project.slug)}
      {@const cover = coverUrl(project)}
      <li class="card tile">
        <a class="open" href="#/projects/{encodeURIComponent(project.slug)}">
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
          <div class="muted small">{archive ? 'Unchanged since' : 'Updated'} {formatDate(project.updated)}</div>
        </a>
        <div class="actions">
          <button class="link small" onclick={() => move(project)} disabled={busy !== null}
            title={archive ? 'Make it active again' : 'Hide it in the archive; any change makes it active again'}>
            {busy === project.slug ? '…' : archive ? 'Bring back' : 'Archive'}
          </button>
          <a class="small" href={projects.exportUrl(project.slug)} download
            title="Download everything about this project as one file">Export</a>
        </div>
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

  .toolbar {
    flex-wrap: wrap;
  }

  .title {
    margin: 0;
  }

  .archive-link {
    margin-left: auto;
  }

  .tile {
    display: flex;
    flex-direction: column;
    height: 100%;
  }

  .tile:hover {
    border-color: var(--accent);
  }

  .open {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
    color: inherit;
    text-decoration: none;
    flex: 1;
  }

  .actions {
    display: flex;
    justify-content: flex-end;
    align-items: baseline;
    gap: 1rem;
    margin-top: 0.4rem;
  }

  .actions a {
    color: var(--accent);
  }

  .link {
    background: none;
    border: 0;
    padding: 0;
    color: var(--accent);
    text-decoration: underline;
    cursor: pointer;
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
