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
    return detail.map((d) => (d && typeof d === 'object' && 'msg' in d ? String(d.msg) : String(d))).join('; ')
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
