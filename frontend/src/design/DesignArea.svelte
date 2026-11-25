<script lang="ts">
  import { coverUrl, formatDate, projects, type ProjectSummary } from '../api'
  import { go, route } from '../router.svelte'
  import DesignWorkspace from './DesignWorkspace.svelte'

  const LAST_KEY = 'axiom.design.last'

  let all = $state<ProjectSummary[] | null>(null)
  const list = $derived(all?.filter((p) => !p.archived) ?? null) // archived: via the archive
  const archived = $derived(all?.filter((p) => p.archived).length ?? 0)
  let error = $state<string | null>(null)
  const slug = $derived(route.parts[0] ?? null)

  function lastOpened(): string | null {
    try {
      return localStorage.getItem(LAST_KEY)
    } catch {
      return null
    }
  }

  $effect(() => {
    if (slug) {
      try {
        localStorage.setItem(LAST_KEY, slug)
      } catch {
        /* not remembered */
      }
      return
    }
    projects
      .list()
      .then((l) => (all = l))
      .catch((e) => (error = e instanceof Error ? e.message : String(e)))
  })
</script>

{#if slug}
  {#key slug}<DesignWorkspace {slug} />{/key}
{:else}
  <p class="muted">Pick a project to work on with The Robot, or <a href="#/projects/new">create one</a>.</p>
  {#if error}
    <p class="msg error">Could not load projects: {error}</p>
  {:else if !list}
    <p class="muted">Loading…</p>
  {:else if list.length === 0}
    <p class="muted">No {archived ? 'active ' : ''}projects yet.</p>
  {:else}
    <ul class="picker">
      {#each list as p (p.slug)}
        {@const cover = coverUrl(p)}
        <li>
          <button class="card pick" class:last={p.slug === lastOpened()} onclick={() => go(`design/${p.slug}`)}>
            <span class="cover">{#if cover}<img src={cover} alt="" loading="lazy" />{/if}</span>
            <span class="name">{p.title}</span>
            <span class="muted small">
              {p.iterations} iteration{p.iterations === 1 ? '' : 's'} · {formatDate(p.updated)}
              {#if p.slug === lastOpened()}· last opened{/if}
            </span>
          </button>
        </li>
      {/each}
    </ul>
  {/if}
  {#if archived}
    <p class="muted small">
      {archived} archived project{archived === 1 ? '' : 's'}: <a href="#/projects/_archive">browse the archive</a>
    </p>
  {/if}
{/if}

<style>
  .picker {
    list-style: none;
    padding: 0;
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(12rem, 1fr));
    gap: 0.75rem;
  }

  .pick {
    width: 100%;
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 0.25rem;
    text-align: left;
  }

  .pick.last {
    border-color: var(--accent);
  }

  .cover {
    width: 100%;
    aspect-ratio: 4 / 3;
    background: #fff;
    border-radius: 4px;
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;
  }

  .cover img {
    max-width: 100%;
    max-height: 100%;
  }

  .name {
    font-weight: 500;
  }
</style>
