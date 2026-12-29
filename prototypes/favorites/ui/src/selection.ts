export type PickMode = 'all' | 'clear' | 'invert'

// IDs, not row positions, survive filtering and moves between folders.
export function change(base: Set<string>, visible: string[], mode: PickMode) {
  const next = new Set(base)
  for (const id of visible) {
    if (mode === 'clear' || (mode === 'invert' && base.has(id))) next.delete(id)
    else next.add(id)
  }
  return next
}

export function range(visible: string[], anchor: string, end: string) {
  const start = visible.indexOf(anchor)
  const last = visible.indexOf(end)
  if (start < 0 || last < 0) return [end]
  return visible.slice(Math.min(start, last), Math.max(start, last) + 1)
}

export function paint(base: Set<string>, visible: string[], anchor: string, end: string) {
  return change(base, range(visible, anchor, end), base.has(anchor) ? 'clear' : 'all')
}

export interface RowBounds { id: string; top: number; bottom: number }

export function intersect(rows: RowBounds[], a: number, b: number) {
  return rows.filter(row => row.bottom > Math.min(a,b) && row.top < Math.max(a,b))
    .map(row => row.id)
}
