export interface ServerStatus {
  version: string
  plotting: boolean
  plotter_backend: string
  plotter_library: string | null
  plotter_model: number
}

export interface Machine {
  model: number
  name: string
  travel_x_mm: number
  travel_y_mm: number
}

export interface Estimate {
  time_s: number
  total_mm: number
  pendown_mm: number
  pen_lifts: number
}

export interface SvgCheck {
  ok: boolean
  width_mm: number | null
  height_mm: number | null
  shapes: number
  errors: string[]
  warnings: string[]
}

export interface CheckResponse {
  check: SvgCheck
  estimate: Estimate | null
  machine: Machine
  /** Pen and plot settings in effect (a project's, over the machine's); empty: defaults. */
  settings: PenSettings
  /** The reload plan, for a project whose tools have a capacity; null: an ordinary plot. */
  reload: ReloadPlan | null
}

export interface ReloadLayer {
  layer: number
  tool: string
  capacity_mm: number
  area: string | null
  drawn_mm: number
  dips: number
  rinsed: boolean
}

export interface ReloadPlan {
  ok: boolean
  dips: number
  layers: ReloadLayer[]
  /** Block the plot (e.g. an area without a position, the carriage not homed). */
  problems: string[]
  warnings: string[]
}

export interface Position {
  x_mm: number
  y_mm: number
}

export type PenSettings = Partial<Record<keyof PlotSettings, number>>

/** Plot settings in words, e.g. "pen down 30 %, speed down 15 %". */
export function describePenSettings(s: PenSettings): string {
  const labels: Record<keyof PlotSettings, string> = {
    pen_pos_up: 'pen up',
    pen_pos_down: 'pen down',
    speed_pendown: 'speed down',
    speed_penup: 'speed up',
    reordering: 'reordering',
  }
  const parts = (Object.keys(labels) as (keyof PlotSettings)[])
    .filter((k) => s[k] != null)
    .map((k) => (k === 'reordering' ? `reordering ${s[k]}` : `${labels[k]} ${s[k]} %`))
  return parts.length ? parts.join(', ') : 'machine defaults'
}

export type PlotState = 'idle' | 'plotting' | 'pausing' | 'paused' | 'error'

export interface JobInfo {
  id: string
  name: string
  runs: number
  estimate: Estimate | null
  travel_mm: number
  progress: number | null
  elapsed_s: number
  remaining_s: number | null
  resume_position_mm: number | null
  project: string | null
  settings: PenSettings
  /** Paint dips of a reload plot; null: an ordinary plot. */
  dips: number | null
}

export interface LastJob {
  id: string
  name: string
  code: number | null
  message: string | null
  plot_time_s: number
}

export interface PlotterSnapshot {
  backend: string
  state: PlotState
  error: string | null
  job: JobInfo | null
  last_job: LastJob | null
  /** The carriage, in mm from home, when known (after Go home and jogging). */
  position: Position | null
  /** Where the next plot starts, in mm from home (jogging moves it); null: unknown. */
  origin: Position | null
}

export type ManualCommand =
  | 'raise_pen'
  | 'lower_pen'
  | 'toggle'
  | 'walk_home'
  | 'enable_xy'
  | 'disable_xy'
  | 'walk_mmx'
  | 'walk_mmy'

export interface ManualResponse {
  code: number
  message: string
  plotter: PlotterSnapshot
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly detail: unknown,
  ) {
    super(message)
  }
}

function detailMessage(detail: unknown, fallback: string): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{loc: ['body', 'size', 'width_mm'], msg: '...'}, ...]
    return detail
      .map((d) => {
        if (!d || typeof d !== 'object' || !('msg' in d)) return String(d)
        const loc = 'loc' in d && Array.isArray(d.loc) ? d.loc.filter((p: unknown) => p !== 'body') : []
        return loc.length ? `${loc.join('.')}: ${d.msg}` : String(d.msg)
      })
      .join('; ')
  }
  if (detail && typeof detail === 'object' && 'check' in detail) {
    const check = (detail as { check: SvgCheck }).check
    return check.errors.join('; ')
  }
  if (detail && typeof detail === 'object' && 'reload' in detail) {
    return (detail as { reload: ReloadPlan }).reload.problems.join('; ')
  }
  return fallback
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const response = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  return parse<T>(response)
}

async function parse<T>(response: Response): Promise<T> {
  const data = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = data && typeof data === 'object' && 'detail' in data ? data.detail : null
    throw new ApiError(detailMessage(detail, `HTTP ${response.status}`), response.status, detail)
  }
  return data as T
}

export const api = {
  status: () => request<ServerStatus>('GET', '/api/status'),
  machine: () => request<Machine>('GET', '/api/machine'),
  plotter: () => request<PlotterSnapshot>('GET', '/api/plotter'),
  check: (svg: string, name: string, project?: string) =>
    request<CheckResponse>('POST', '/api/plot/check', { svg, name, project }),
  start: (svg: string, name: string, project?: string) =>
    request<PlotterSnapshot>('POST', '/api/plot', { svg, name, project }),
  pause: () => request<PlotterSnapshot>('POST', '/api/plot/pause'),
  resume: () => request<PlotterSnapshot>('POST', '/api/plot/resume'),
  cancel: () => request<PlotterSnapshot>('POST', '/api/plot/cancel'),
  manual: (command: ManualCommand, distance_mm?: number, project?: string) =>
    request<ManualResponse>('POST', '/api/plotter/manual', { command, distance_mm, project }),
  /** Store the carriage position as the special area's position. */
  teachArea: (project: string, area: string) =>
    request<{ special_areas: SpecialArea[] }>('POST', '/api/plotter/areas/teach', { project, area }),
  /** Raise the pen and move to the special area. */
  gotoArea: (project: string, area: string) =>
    request<ManualResponse>('POST', '/api/plotter/areas/goto', { project, area }),
  /** Lower the pen to the area's dip depth. */
  dipArea: (project: string, area: string) =>
    request<ManualResponse>('POST', '/api/plotter/areas/dip', { project, area }),
}

// --- Projects ---------------------------------------------------------------------------

export interface PageSize {
  width_mm: number
  height_mm: number
}

export interface Tool {
  layer: number
  kind: string
  name: string
  width_mm: number
  color: string
  capacity_mm: number | null
  /** The paint area (by name) it reloads from; null: the project's only paint area. */
  paint_area: string | null
}

export type SpecialAreaKind = 'paint' | 'water' | 'rag' | 'other'

export interface SpecialArea {
  name: string
  kind: SpecialAreaKind
  x_mm: number | null
  y_mm: number | null
  dip_depth: number | null
}

export interface ProjectInput {
  title: string
  size: PageSize
  surface: string
  tools: Tool[]
  special_areas: SpecialArea[]
  notes: string
}

export interface ProjectSummary {
  slug: string
  title: string
  created: string
  updated: string
  size: PageSize
  iterations: number
  latest_svg_iteration: number | null
  final_iteration: number | null
  has_final: boolean
  has_thumbnail: boolean
  /** Unchanged for longer than the archive cutoff: shown only in the archive. */
  archived: boolean
}

export interface Iteration {
  number: number
  parent: number | null
  created: string
  summary: string
  /** The Robot's request that would make this iteration from scratch. */
  prompt?: string | null
  message: number | null
  status: 'ok' | 'error'
  error: string | null
  check: SvgCheck | null
  estimate: Estimate | null
  has_svg: boolean
  has_preview: boolean
  has_reasoning: boolean
  model: string | null
  /** The generator was written or edited by hand, not by the LLM. */
  edited?: boolean
  stats: IterationStats | null
}

export interface IterationStats {
  layers?: { layer: number; name: string; paths: number; length_mm: number }[]
  paths?: number
  points?: number
  clipped?: number
  log?: string
}

export interface PlotSettings {
  speed_pendown: number | null
  speed_penup: number | null
  pen_pos_up: number | null
  pen_pos_down: number | null
  reordering: number | null
}

export interface Project extends ProjectInput {
  format: number
  slug: string
  created: string
  updated: string
  final_iteration: number | null
  finalized: string | null
  plot_settings: PlotSettings
  iterations: Iteration[]
  messages: number
  has_final: boolean
  has_thumbnail: boolean
  /** Unchanged for longer than the archive cutoff (default 30 days). */
  archived: boolean
}

export interface Message {
  id: number
  time: string
  role: 'artist' | 'robot' | 'system'
  text: string
  iteration: number | null
  model: string | null
  /** An artist request for one layer only (the others stay as they are). */
  layer?: number | null
}

const projectPath = (slug: string) => `/api/projects/${encodeURIComponent(slug)}`

export const projectUrls = {
  iterationSvg: (slug: string, n: number) => `${projectPath(slug)}/iterations/${n}/out.svg`,
  iterationGenerator: (slug: string, n: number) => `${projectPath(slug)}/iterations/${n}/generator.py`,
  iterationReasoning: (slug: string, n: number) => `${projectPath(slug)}/iterations/${n}/reasoning.txt`,
  /** The simulated render; `width` asks for a smaller copy (cards, lists). */
  iterationPreview: (slug: string, n: number, width?: number) =>
    `${projectPath(slug)}/iterations/${n}/preview.png${width ? `?width=${width}` : ''}`,
  finalSvg: (slug: string) => `${projectPath(slug)}/final.svg`,
  thumbnail: (slug: string, width?: number) =>
    `${projectPath(slug)}/thumbnail.png${width ? `?width=${width}` : ''}`,
}

export const CARD_PX = 480 // preview width for cards and lists

/** Best available cover image for a project card, or null. */
export function coverUrl(p: ProjectSummary): string | null {
  // Previews are rendered by the server on first request.
  if (p.final_iteration != null) return projectUrls.thumbnail(p.slug, CARD_PX)
  if (p.latest_svg_iteration != null) return projectUrls.iterationPreview(p.slug, p.latest_svg_iteration, CARD_PX)
  return null
}

export const projects = {
  list: () => request<ProjectSummary[]>('GET', '/api/projects'),
  get: (slug: string) => request<Project>('GET', projectPath(slug)),
  create: (input: ProjectInput) => request<Project>('POST', '/api/projects', input),
  update: (slug: string, input: Partial<ProjectInput>) => request<Project>('PATCH', projectPath(slug), input),
  remove: (slug: string) => request<{ deleted: string; recoverable: boolean }>('DELETE', projectPath(slug)),
  conversation: (slug: string) => request<Message[]>('GET', `${projectPath(slug)}/conversation`),
  finalize: (slug: string, iteration: number) =>
    request<Project>('POST', `${projectPath(slug)}/finalize`, { iteration }),
  unfinalize: (slug: string) => request<Project>('DELETE', `${projectPath(slug)}/finalize`),
  setPlotSettings: (slug: string, settings: PlotSettings) =>
    request<PlotSettings>('PUT', `${projectPath(slug)}/plot-settings`, settings),
  /** Archive the project now; its next change (or Bring back) makes it active again. */
  archive: (slug: string) => request<Project>('POST', `${projectPath(slug)}/archive`),
  /** Mark an archived project as changed now: it is active again. */
  bringBack: (slug: string) => request<Project>('POST', `${projectPath(slug)}/bring-back`),
  /** Download link for the project's export (.axiom.zip). */
  exportUrl: (slug: string) => `${projectPath(slug)}/export`,
  async iterationSvgText(slug: string, n: number): Promise<string> {
    const response = await fetch(projectUrls.iterationSvg(slug, n))
    if (!response.ok) throw new ApiError(`HTTP ${response.status}`, response.status, null)
    return response.text()
  },
}

// --- Import ----------------------------------------------------------------------------

export interface ImportFinding {
  level: 'info' | 'warning'
  text: string
}

export interface ImportDecision {
  id: string
  question: string
  options: { value: string; label: string }[]
  default: string
}

/** What importing an export would do: automatic changes, and the decisions it needs. */
export interface ImportReport {
  id: string
  filename: string
  title: string
  slug: string
  target_slug: string
  created: string | null
  exported: string | null
  exported_by: string | null
  store_format: number
  files: number
  size: number
  set_aside: number
  findings: ImportFinding[]
  decisions: ImportDecision[]
}

export const imports = {
  /** Upload an export; nothing is imported until `commit`. */
  async upload(file: File): Promise<ImportReport> {
    const response = await fetch(`/api/imports?filename=${encodeURIComponent(file.name)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/zip' },
      body: file,
    })
    return parse<ImportReport>(response)
  },
  commit: (id: string, decisions: Record<string, string>) =>
    request<{ imported: boolean; project: Project | null }>('POST', `/api/imports/${id}`, { decisions }),
  cancel: (id: string) => request<{ cancelled: boolean }>('DELETE', `/api/imports/${id}`),
}

// --- Design ----------------------------------------------------------------------------

export type DesignState = 'idle' | 'running' | 'done' | 'failed' | 'cancelled'
export type DesignPhase =
  | 'starting'
  | 'thinking'
  | 'finishing'
  | 'writing'
  | 'running'
  | 'checking'
  | 'estimating'
  | 'rendering'
  | 'done'
/** 'latest' = the newest working iteration; null = a fresh start; or an iteration number. */
export type Parent = number | 'latest' | null

export interface DesignJob {
  state: DesignState
  id?: string
  slug?: string
  request?: string
  /** An LLM request, or a hand edit of a generator script. */
  kind?: 'request' | 'edit'
  model?: string | null
  phase?: DesignPhase
  attempt?: number
  max_attempts?: number
  /** Answers cut off at max tokens and then written from the notes so far. */
  rescues?: number
  elapsed_s?: number
  reply?: string
  reasoning?: string
  iterations?: number[]
  messages?: number[]
  error?: string | null
  version?: number
}

export interface ModelList {
  backend: string
  base_url: string
  default: string | null
  models: string[]
  error: string | null
}

export const design = {
  start: (slug: string, text: string, parent: Parent, model: string | null, layer: number | null = null) =>
    request<DesignJob>('POST', `${projectPath(slug)}/design`, { text, parent, model, layer }),
  /** Run a generator script edited by hand, as a new iteration based on `base`. */
  edit: (slug: string, script: string, base: number | null, summary = '') =>
    request<DesignJob>('POST', `${projectPath(slug)}/design/edit`, { script, base, summary }),
  state: (slug: string) => request<DesignJob>('GET', `${projectPath(slug)}/design`),
  cancel: (slug: string) => request<DesignJob>('POST', `${projectPath(slug)}/design/cancel`),
  models: () => request<ModelList>('GET', '/api/llm/models'),
  testModels: (llm: LLMInput) => request<ModelList>('POST', '/api/llm/models', llm),
}

/** Live design-job snapshots via SSE, with polling while the stream is down. */
export function subscribeDesign(slug: string, onSnapshot: (job: DesignJob) => void): () => void {
  let pollTimer: ReturnType<typeof setInterval> | null = null
  const source = new EventSource(`${projectPath(slug)}/design/events`)
  source.onopen = () => {
    if (pollTimer) clearInterval(pollTimer)
    pollTimer = null
  }
  source.onmessage = (event) => onSnapshot(JSON.parse(event.data) as DesignJob)
  source.onerror = () => {
    if (pollTimer) return
    pollTimer = setInterval(() => {
      design.state(slug).then(onSnapshot).catch(() => {})
    }, 1000)
  }
  return () => {
    source.close()
    if (pollTimer) clearInterval(pollTimer)
  }
}

// --- Configuration ---------------------------------------------------------------------

export interface ModelSettings {
  temperature: number | null
  max_tokens: number | null
  /** oMLX: tokens of thinking before the answer; null = the section's (or not sent). */
  thinking_budget: number | null
  extra: Record<string, unknown>
}

export interface LLMSettings {
  backend: 'openai' | 'fake'
  base_url: string
  model: string | null
  temperature: number | null
  max_tokens: number
  thinking_budget: number | null
  timeout_s: number
  models: Record<string, ModelSettings>
}

/** For saving: api_key null/undefined = keep the stored key, '' = remove it. */
export interface LLMInput extends LLMSettings {
  api_key?: string | null
}

export interface PersonaSettings {
  robot_name: string
  robot_pronouns: string
  artist_name: string
  artist_pronouns: string
}

export interface DesignSettings {
  max_repairs: number
  generator_timeout_s: number
  generator_memory_mb: number
  os_sandbox: 'auto' | 'required' | 'off'
  history_messages: number
}

export interface AppConfig {
  file: string
  llm: LLMSettings & { api_key_set: boolean; api_key_from_env: boolean; backend_from_env: boolean }
  persona: PersonaSettings
  design: DesignSettings
  server: { host: string; port: number }
  plotter: Record<string, unknown>
}

export const config = {
  get: () => request<AppConfig>('GET', '/api/config'),
  saveLLM: (llm: LLMInput) => request<AppConfig>('PUT', '/api/config/llm', llm),
  savePersona: (persona: PersonaSettings) => request<AppConfig>('PUT', '/api/config/persona', persona),
  saveDesign: (settings: DesignSettings) => request<AppConfig>('PUT', '/api/config/design', settings),
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return '–'
  const date = new Date(iso)
  return date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

/**
 * Live plotter snapshots via server-sent events; falls back to polling every 2 s while the
 * event stream is down (EventSource keeps retrying on its own). Returns an unsubscribe function.
 */
export function subscribePlotter(
  onSnapshot: (snapshot: PlotterSnapshot) => void,
  onConnection: (live: boolean) => void = () => {},
): () => void {
  let pollTimer: ReturnType<typeof setInterval> | null = null
  const startPolling = () => {
    if (pollTimer) return
    pollTimer = setInterval(() => {
      api.plotter().then(onSnapshot).catch(() => {})
    }, 2000)
  }
  const stopPolling = () => {
    if (pollTimer) clearInterval(pollTimer)
    pollTimer = null
  }

  const source = new EventSource('/api/plotter/events')
  source.onopen = () => {
    stopPolling()
    onConnection(true)
  }
  source.onmessage = (event) => onSnapshot(JSON.parse(event.data) as PlotterSnapshot)
  source.onerror = () => {
    onConnection(false)
    startPolling()
  }
  return () => {
    source.close()
    stopPolling()
  }
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '–'
  const s = Math.max(0, Math.round(seconds))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const ss = String(s % 60).padStart(2, '0')
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`
}

export function formatLength(mm: number | null | undefined): string {
  if (mm === null || mm === undefined || !Number.isFinite(mm)) return '–'
  return mm >= 1000 ? `${(mm / 1000).toFixed(2)} m` : `${mm.toFixed(0)} mm`
}
