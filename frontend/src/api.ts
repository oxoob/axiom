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
  return fallback
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const response = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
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
  check: (svg: string, name: string) => request<CheckResponse>('POST', '/api/plot/check', { svg, name }),
  start: (svg: string, name: string) => request<PlotterSnapshot>('POST', '/api/plot', { svg, name }),
  pause: () => request<PlotterSnapshot>('POST', '/api/plot/pause'),
  resume: () => request<PlotterSnapshot>('POST', '/api/plot/resume'),
  cancel: () => request<PlotterSnapshot>('POST', '/api/plot/cancel'),
  manual: (command: ManualCommand, distance_mm?: number) =>
    request<ManualResponse>('POST', '/api/plotter/manual', { command, distance_mm }),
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
}

export interface Iteration {
  number: number
  parent: number | null
  created: string
  summary: string
  message: number | null
  status: 'ok' | 'error'
  error: string | null
  check: SvgCheck | null
  estimate: Estimate | null
  has_svg: boolean
  has_preview: boolean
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
}

export interface Message {
  id: number
  time: string
  role: 'artist' | 'robot' | 'system'
  text: string
  iteration: number | null
}

const projectPath = (slug: string) => `/api/projects/${encodeURIComponent(slug)}`

export const projectUrls = {
  iterationSvg: (slug: string, n: number) => `${projectPath(slug)}/iterations/${n}/out.svg`,
  iterationGenerator: (slug: string, n: number) => `${projectPath(slug)}/iterations/${n}/generator.py`,
  iterationPreview: (slug: string, n: number) => `${projectPath(slug)}/iterations/${n}/preview.png`,
  finalSvg: (slug: string) => `${projectPath(slug)}/final.svg`,
  thumbnail: (slug: string) => `${projectPath(slug)}/thumbnail.png`,
}

/** Best available cover image for a project card, or null. */
export function coverUrl(p: ProjectSummary): string | null {
  if (p.has_thumbnail) return projectUrls.thumbnail(p.slug)
  if (p.has_final) return projectUrls.finalSvg(p.slug)
  if (p.latest_svg_iteration != null) return projectUrls.iterationSvg(p.slug, p.latest_svg_iteration)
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
  async iterationSvgText(slug: string, n: number): Promise<string> {
    const response = await fetch(projectUrls.iterationSvg(slug, n))
    if (!response.ok) throw new ApiError(`HTTP ${response.status}`, response.status, null)
    return response.text()
  },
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
