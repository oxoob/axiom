<script lang="ts">
  import { route } from '../router.svelte'
  import ProjectDetail from './ProjectDetail.svelte'
  import ProjectForm from './ProjectForm.svelte'
  import ProjectList from './ProjectList.svelte'

  const [first, second] = $derived(route.parts)
</script>

{#if first === '_archive'}
  <ProjectList archive />
{:else if first === 'new'}
  <ProjectForm />
{:else if first && second === 'edit'}
  {#key first}<ProjectForm slug={first} />{/key}
{:else if first}
  {#key first}<ProjectDetail slug={first} />{/key}
{:else}
  <ProjectList />
{/if}
