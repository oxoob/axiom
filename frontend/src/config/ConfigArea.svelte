<script lang="ts">
  import {
    config,
    design,
    type AppConfig,
    type DesignSettings,
    type LLMInput,
    type ModelList,
    type ModelSettings,
    type PersonaSettings,
    type ServerStatus,
  } from '../api'

  let { status }: { status: ServerStatus | null } = $props()

  interface ModelRow {
    name: string
    temperature: string
    max_tokens: string
    thinking_budget: string
    extra: string
  }

  let loaded = $state<AppConfig | null>(null)
  let error = $state<string | null>(null)
  let llm = $state<LLMInput | null>(null)
  let temperature = $state('')
  let thinkingBudget = $state('')
  let apiKey = $state('')
  let removeKey = $state(false)
  let rows = $state<ModelRow[]>([])
  let persona = $state<PersonaSettings | null>(null)
  let designSettings = $state<DesignSettings | null>(null)
  let tested = $state<ModelList | null>(null)
  let testing = $state(false)
  let notices = $state<Record<string, { kind: 'ok' | 'error'; text: string } | null>>({})

  const modelNames = $derived(tested?.models ?? [])

  function apply(c: AppConfig) {
    loaded = c
    const { api_key_set, api_key_from_env, backend_from_env, ...rest } = c.llm
    llm = structuredClone(rest)
    temperature = rest.temperature == null ? '' : String(rest.temperature)
    thinkingBudget = rest.thinking_budget == null ? '' : String(rest.thinking_budget)
    apiKey = ''
    removeKey = false
    rows = Object.entries(rest.models).map(([name, m]) => toRow(name, m))
    persona = { ...c.persona }
    designSettings = { ...c.design }
  }

  function toRow(name: string, m: ModelSettings): ModelRow {
    return {
      name,
      temperature: m.temperature == null ? '' : String(m.temperature),
      max_tokens: m.max_tokens == null ? '' : String(m.max_tokens),
      thinking_budget: m.thinking_budget == null ? '' : String(m.thinking_budget),
      extra: Object.keys(m.extra ?? {}).length ? JSON.stringify(m.extra) : '',
    }
  }

  async function reload() {
    try {
      apply(await config.get())
      error = null
      test()
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
    }
  }

  $effect(() => {
    reload()
  })

  function numberOrNull(value: string, label: string): number | null {
    if (value.trim() === '') return null
    const n = Number(value)
    if (!Number.isFinite(n)) throw new Error(`${label}: not a number`)
    return n
  }

  function llmInput(): LLMInput {
    if (!llm) throw new Error('not loaded')
    const models: Record<string, ModelSettings> = {}
    for (const row of rows) {
      if (!row.name.trim()) continue
      let extra: Record<string, unknown> = {}
      if (row.extra.trim()) {
        try {
          extra = JSON.parse(row.extra)
        } catch {
          throw new Error(`${row.name}: extra must be JSON, e.g. {"top_k": 20}`)
        }
      }
      const settings = {
        temperature: numberOrNull(row.temperature, `${row.name} temperature`),
        max_tokens: numberOrNull(row.max_tokens, `${row.name} max tokens`),
        thinking_budget: numberOrNull(row.thinking_budget, `${row.name} thinking budget`),
        extra,
      }
      const set = [settings.temperature, settings.max_tokens, settings.thinking_budget].some((v) => v != null)
      if (set || Object.keys(extra).length) {
        models[row.name.trim()] = settings
      }
    }
    return {
      ...llm,
      model: llm.model || null,
      temperature: numberOrNull(temperature, 'Temperature'),
      thinking_budget: numberOrNull(thinkingBudget, 'Thinking budget'),
      models,
      api_key: removeKey ? '' : apiKey ? apiKey : null,
    }
  }

  async function test() {
    testing = true
    try {
      tested = await design.testModels(llmInput())
    } catch (e) {
      tested = { backend: '', base_url: '', default: null, models: [], error: e instanceof Error ? e.message : String(e) }
    } finally {
      testing = false
    }
  }

  async function save(section: 'llm' | 'persona' | 'design') {
    notices = { ...notices, [section]: null }
    try {
      let c: AppConfig
      if (section === 'llm') c = await config.saveLLM(llmInput())
      else if (section === 'persona') c = await config.savePersona(persona!)
      else c = await config.saveDesign(designSettings!)
      apply(c)
      notices = { ...notices, [section]: { kind: 'ok', text: `Saved to ${c.file}.` } }
      if (section === 'llm') test()
    } catch (e) {
      notices = { ...notices, [section]: { kind: 'error', text: e instanceof Error ? e.message : String(e) } }
    }
  }

  function addRow(name = '') {
    if (name && rows.some((r) => r.name === name)) return
    rows = [...rows, { name, temperature: '', max_tokens: '', thinking_budget: '', extra: '' }]
  }
</script>

{#if error}
  <p class="msg error">Could not load the configuration: {error}</p>
{:else if !loaded || !llm || !persona || !designSettings}
  <p class="muted">Loading…</p>
{:else}
  <p class="muted small">
    Saved on this host in <code>{loaded.file}</code>; each host keeps its own settings.
  </p>

  <div class="grid">
    <section class="card wide">
      <h3>LLM</h3>
      <div class="form">
        <label class="field">
          <span>Backend</span>
          <select bind:value={llm.backend} disabled={loaded.llm.backend_from_env}>
            <option value="openai">OpenAI-compatible server (oMLX, Ollama, LM Studio, cloud)</option>
            <option value="fake">Fake (canned answers, for demos)</option>
          </select>
          {#if loaded.llm.backend_from_env}<span class="small muted">Set by AXIOM_LLM_BACKEND on the server.</span>{/if}
        </label>
        <label class="field">
          <span>Server URL</span>
          <input bind:value={llm.base_url} placeholder="http://127.0.0.1:1905/v1" disabled={llm.backend === 'fake'} />
        </label>
        <label class="field">
          <span>
            API key ·
            {#if loaded.llm.api_key_from_env}from AXIOM_LLM_API_KEY{:else if loaded.llm.api_key_set}stored{:else}none{/if}
          </span>
          <input type="password" bind:value={apiKey} autocomplete="off" disabled={removeKey || llm.backend === 'fake'}
            placeholder={loaded.llm.api_key_set ? 'leave empty to keep the stored key' : 'if the server needs one'} />
          {#if loaded.llm.api_key_set}
            <label class="small inline"><input type="checkbox" bind:checked={removeKey} /> remove the stored key</label>
          {/if}
        </label>
      </div>

      <div class="buttons">
        <button onclick={test} disabled={testing}>{testing ? 'Testing…' : 'Test connection'}</button>
        {#if tested}
          {#if tested.error}
            <span class="msg error small">{tested.error}</span>
          {:else}
            <span class="msg ok small">{tested.models.length} model{tested.models.length === 1 ? '' : 's'} available</span>
          {/if}
        {/if}
      </div>

      <div class="form">
        <label class="field">
          <span>Default model</span>
          <input list="model-names" bind:value={llm.model} placeholder="first model the server lists" />
          <datalist id="model-names">
            {#each modelNames as m (m)}<option value={m}></option>{/each}
          </datalist>
        </label>
        <label class="field">
          <span>Temperature</span>
          <input bind:value={temperature} inputmode="decimal" placeholder="server default" />
        </label>
        <label class="field">
          <span>Max tokens per answer</span>
          <input type="number" min="256" max="200000" bind:value={llm.max_tokens} />
        </label>
        <label class="field">
          <span>Thinking budget (tokens)</span>
          <input
            bind:value={thinkingBudget}
            inputmode="numeric"
            placeholder="none"
            title="oMLX: the model stops thinking after this many tokens and writes its answer. Leave empty for servers that don't support it."
          />
        </label>
        <label class="field">
          <span>Timeout (s)</span>
          <input type="number" min="1" bind:value={llm.timeout_s} />
        </label>
      </div>

      <h3>Per-model settings <span class="small muted">empty = use the values above</span></h3>
      {#if rows.length}
        <table>
          <thead>
            <tr><th>Model</th><th>Temperature</th><th>Max tokens</th><th>Thinking budget</th><th>Extra request fields (JSON)</th><th></th></tr>
          </thead>
          <tbody>
            {#each rows as row, i (i)}
              <tr>
                <td><input list="model-names" bind:value={row.name} placeholder="model name" /></td>
                <td><input bind:value={row.temperature} inputmode="decimal" class="short" /></td>
                <td><input bind:value={row.max_tokens} inputmode="numeric" class="short" /></td>
                <td><input bind:value={row.thinking_budget} inputmode="numeric" class="short" /></td>
                <td><input bind:value={row.extra} placeholder={'{"top_k": 20}'} /></td>
                <td><button class="danger" onclick={() => (rows = rows.filter((_, j) => j !== i))} title="Remove">✕</button></td>
              </tr>
            {/each}
          </tbody>
        </table>
      {/if}
      <div class="buttons">
        <button onclick={() => addRow()}>Add model settings</button>
        {#each modelNames.filter((m) => !rows.some((r) => r.name === m)).slice(0, 6) as m (m)}
          <button class="small" onclick={() => addRow(m)}>+ {m}</button>
        {/each}
      </div>

      <div class="buttons">
        <button class="primary" onclick={() => save('llm')}>Save LLM settings</button>
      </div>
      {#if notices.llm}<p class="msg {notices.llm.kind} small">{notices.llm.text}</p>{/if}
    </section>

    <section class="card">
      <h3>Persona</h3>
      <label class="field"><span>The LLM calls itself</span><input bind:value={persona.robot_name} /></label>
      <label class="field"><span>Its pronouns</span><input bind:value={persona.robot_pronouns} /></label>
      <label class="field"><span>It calls the user</span><input bind:value={persona.artist_name} /></label>
      <label class="field"><span>The user's pronouns</span><input bind:value={persona.artist_pronouns} /></label>
      <div class="buttons"><button class="primary" onclick={() => save('persona')}>Save persona</button></div>
      {#if notices.persona}<p class="msg {notices.persona.kind} small">{notices.persona.text}</p>{/if}
    </section>

    <section class="card">
      <h3>Design loop</h3>
      <label class="field">
        <span>Automatic repairs after a failing generator</span>
        <input type="number" min="0" max="5" bind:value={designSettings.max_repairs} />
      </label>
      <label class="field">
        <span>Generator time limit (s)</span>
        <input type="number" min="1" max="600" bind:value={designSettings.generator_timeout_s} />
      </label>
      <label class="field">
        <span>Generator memory limit (MB)</span>
        <input type="number" min="64" max="16384" bind:value={designSettings.generator_memory_mb} />
      </label>
      <label class="field">
        <span>macOS sandbox around the generator</span>
        <select bind:value={designSettings.os_sandbox}>
          <option value="required">required: refuse to run without it (recommended)</option>
          <option value="auto">auto: use it when available</option>
          <option value="off">off: only for debugging, LLM code runs unconfined</option>
        </select>
      </label>
      <label class="field">
        <span>Conversation messages sent as history</span>
        <input type="number" min="2" max="500" bind:value={designSettings.history_messages} />
      </label>
      <div class="buttons"><button class="primary" onclick={() => save('design')}>Save design settings</button></div>
      {#if notices.design}<p class="msg {notices.design.kind} small">{notices.design.text}</p>{/if}
    </section>

    <section class="card">
      <h3>Server and plotter <span class="small muted">edit config.yaml and restart</span></h3>
      <dl>
        <dt>Address</dt>
        <dd>{loaded.server.host}:{loaded.server.port}</dd>
        {#each Object.entries(loaded.plotter) as [key, value] (key)}
          <dt>Plotter {key}</dt>
          <dd>{value ?? '–'}</dd>
        {/each}
        {#if status}
          <dt>nextdraw-api</dt>
          <dd>{status.plotter_library ?? 'not installed'}</dd>
        {/if}
      </dl>
    </section>
  </div>
{/if}

<style>
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(18rem, 1fr));
    gap: 1rem;
    align-items: start;
  }

  .wide {
    grid-column: 1 / -1;
  }

  .form {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr));
    gap: 0 1rem;
  }

  .inline {
    display: flex;
    gap: 0.35rem;
    align-items: center;
  }

  table {
    border-collapse: collapse;
    width: 100%;
    font-size: 0.9rem;
  }

  th {
    text-align: left;
    font-weight: 500;
    color: var(--muted);
    font-size: 0.8rem;
  }

  td {
    padding: 0.15rem 0.25rem 0.15rem 0;
  }

  td input {
    width: 100%;
  }

  td input.short {
    width: 6rem;
  }

  .buttons .msg {
    margin: 0;
  }
</style>
