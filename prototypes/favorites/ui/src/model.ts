export type Action = 'move' | 'copy' | 'remove'
export interface Choice { video: string; action: Action; target: string | null }
export interface Suggestion extends Choice { reason: string }
export interface Edit extends Suggestion { enabled: boolean }
export type Status = 'pending' | 'applied' | 'rejected' | 'expired' | 'restored' | 'undone' | 'failed' | 'stale'
export interface Plan {
  id: string
  original: string | null
  status: Status
  deadline: number
  changes: Suggestion[]
  applied: Suggestion[]
  library: Record<string, string[]>
}
export interface Snapshot {
  plan: Plan | null
  source: string
  folders: string[]
  videos: Record<string, [string, string, string]>
  receipt: Suggestion[] | null
}
export type Active = Snapshot & {plan: Plan}
export type Apply = (operation: () => Promise<Snapshot>) => void

declare global {
  interface Window {
    pywebview: { api: {
      snapshot(): Promise<Snapshot>
      prepare(choices: Choice[]): Promise<Snapshot>
      back(): Promise<Snapshot>
      reject(): Promise<Snapshot>
      approve(acknowledge: boolean): Promise<Snapshot>
      undo(): Promise<Snapshot>
      done(): void
    } }
  }
}

export const initial = (s: Suggestion): Edit => ({ ...s, enabled: s.action !== 'remove' })
export const labels = {move:'移动', copy:'复制', remove:'移除'}
export function counts(items: Choice[]) {
  const total = {move: 0, copy: 0, remove: 0}
  for (const item of items) total[item.action]++
  return total
}
