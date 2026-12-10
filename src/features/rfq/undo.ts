export type UndoAction = {
  kind: 'delete' | 'archive'
  id: string
  at: number
}
let last: UndoAction | null = null

/** Timestamping lives here so React components never read the clock during render. */
export function pushUndo(action: { kind: UndoAction['kind']; id: string }) {
  last = { ...action, at: Date.now() }
}
export function peekUndo(): UndoAction | null {
  return last
}
export function consumeUndo(id: string): UndoAction | null {
  if (last && last.id === id) {
    const action = last
    last = null
    return action
  }
  return null
}
export function clearUndo() {
  last = null
}
