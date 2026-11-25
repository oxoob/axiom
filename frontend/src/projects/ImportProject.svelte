<script lang="ts">
  import { formatDate, imports, type ImportReport } from '../api'
  import { go } from '../router.svelte'

  let report = $state<ImportReport | null>(null)
  let choices = $state<Record<string, string>>({})
  let busy = $state(false)
  let error = $state<string | null>(null)
  let input: HTMLInputElement | undefined = $state()

  const warnings = $derived(report?.findings.filter((f) => f.level === 'warning') ?? [])
  const notes = $derived(report?.findings.filter((f) => f.level === 'info') ?? [])
  const cancelling = $derived(Object.values(choices).includes('cancel'))

  function megabytes(bytes: number): string {
    return bytes >= 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} kB`
  }

  async function choose(event: Event) {
    const file = (event.currentTarget as HTMLInputElement).files?.[0]
    if (!file) return
    busy = true
    error = null
    report = null
    try {
      report = await imports.upload(file)
      choices = Object.fromEntries(report.decisions.map((d) => [d.id, d.default]))
    } catch (e) {
      error = `Can't import ${file.name}: ${e instanceof Error ? e.message : String(e)}`
    } finally {
      busy = false
      if (input) input.value = ''
    }
  }

  async function confirm() {
    if (!report) return
    busy = true
    error = null
    try {
      const result = await imports.commit(report.id, choices)
      report = null
      if (result.project) go(`projects/${result.project.slug}`)
    } catch (e) {
      error = `Import failed: ${e instanceof Error ? e.message : String(e)}`
    } finally {
      busy = false
    }
  }

  async function cancel() {
    if (!report) return
    const id = report.id
    report = null
    error = null
    await imports.cancel(id).catch(() => {})
  }
</script>

<label class="button" class:disabled={busy || report !== null}>
  {busy && !report ? 'Reading…' : 'Import project'}
  <input
    bind:this={input}
    type="file"
    accept=".zip,.axiom.zip,application/zip"
    onchange={choose}
    disabled={busy || report !== null}
  />
</label>

{#if error}
  <p class="msg error wide">{error}</p>
{/if}

{#if report}
  <section class="card report wide" aria-label="Import report">
    <h3>Import “{report.title}”</h3>
    <p class="muted small">
      {report.filename} · {report.files} files, {megabytes(report.size)}
      {#if report.exported_by}· exported by axiom {report.exported_by}{report.exported
          ? ` on ${formatDate(report.exported)}`
          : ''}{/if}
      · imported as <strong>{report.target_slug}</strong>
    </p>

    {#each report.decisions as decision (decision.id)}
      <fieldset class="decision" aria-label={decision.question}>
        <p class="question">{decision.question}</p>
        {#each decision.options as option (option.value)}
          <label>
            <input type="radio" name="decision-{decision.id}" value={option.value} bind:group={choices[decision.id]} />
            {option.label}
          </label>
        {/each}
      </fieldset>
    {/each}

    {#each warnings as finding}
      <p class="msg warning">{finding.text}</p>
    {/each}
    {#if notes.length}
      <ul class="notes small">
        {#each notes as finding}<li>{finding.text}</li>{/each}
      </ul>
    {/if}
    {#if !report.decisions.length && !warnings.length && !notes.length}
      <p class="small">Nothing to change: it imports as it was exported.</p>
    {/if}
    {#if report.set_aside}
      <p class="muted small">
        {report.set_aside} item{report.set_aside === 1 ? '' : 's'} will be kept in the project's .import/ folder, so
        nothing is lost.
      </p>
    {/if}

    <div class="buttons">
      <button class="primary" onclick={confirm} disabled={busy}>{cancelling ? 'Cancel the import' : 'Import'}</button>
      <button onclick={cancel} disabled={busy}>Cancel</button>
    </div>
  </section>
{/if}

<style>
  .button {
    position: relative;
    display: inline-flex;
    align-items: center;
    cursor: pointer;
  }

  .button input {
    position: absolute;
    inset: 0;
    opacity: 0;
    cursor: pointer;
  }

  .button.disabled {
    opacity: 0.6;
    cursor: default;
  }

  .wide {
    flex-basis: 100%;
  }

  .report {
    max-width: 44rem;
  }

  .report h3 {
    margin-top: 0;
  }

  .decision {
    border: 1px solid var(--accent);
    border-radius: 6px;
    padding: 0.5rem 0.75rem;
    margin: 0.75rem 0;
  }

  .question {
    margin: 0 0 0.4rem;
    font-weight: 600;
  }

  .decision label {
    display: block;
    margin: 0.3rem 0;
  }

  .notes {
    margin: 0.5rem 0;
    padding-left: 1.1rem;
    color: var(--muted);
  }
</style>
