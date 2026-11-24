/**
 * Minimal hash router: `#/<area>/<part>/<part>` → { area, parts }.
 * Examples: `#/plot`, `#/projects`, `#/projects/new`, `#/projects/rose-curves/edit`.
 */
export interface Route {
  area: string
  parts: string[]
}

function parse(): Route {
  const segments = location.hash
    .replace(/^#\/?/, '')
    .split('/')
    .filter(Boolean)
    .map((s) => decodeURIComponent(s))
  return { area: segments[0] ?? 'plot', parts: segments.slice(1) }
}

export const route = $state<Route>(parse())

window.addEventListener('hashchange', () => {
  const next = parse()
  route.area = next.area
  route.parts = next.parts
})

export function go(path: string): void {
  location.hash = '#/' + path.split('/').map(encodeURIComponent).join('/')
}
