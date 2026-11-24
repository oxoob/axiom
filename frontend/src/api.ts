export interface ServerStatus {
  version: string
  plotting: boolean
  plotter_library: string | null
  axidraw_model: number
}

export async function getStatus(): Promise<ServerStatus> {
  const response = await fetch('/api/status')
  if (!response.ok) throw new Error(`status ${response.status}`)
  return (await response.json()) as ServerStatus
}
