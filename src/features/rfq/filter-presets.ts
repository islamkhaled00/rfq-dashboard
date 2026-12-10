export type RegisterFilter = {
  search?: string
  platform?: string
  sector?: string
  status?: string
  temporal?: string
  exactReference?: boolean
}
export type Preset = { name: string; filters: RegisterFilter; at: number }
const KEY = 'rfq-filter-presets-v1'

export function loadPresets(): Preset[] {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? '[]')
    if (!Array.isArray(raw)) return []
    return raw
      .filter((p) => p && typeof p.name === 'string' && p.filters)
      .slice(-20)
  } catch {
    return []
  }
}
export function savePreset(preset: Preset): boolean {
  try {
    const next = [
      ...loadPresets().filter((p) => p.name !== preset.name),
      preset,
    ]
    localStorage.setItem(KEY, JSON.stringify(next.slice(-20)))
    return true
  } catch {
    return false
  }
}
export function removePreset(name: string): boolean {
  try {
    localStorage.setItem(
      KEY,
      JSON.stringify(loadPresets().filter((p) => p.name !== name))
    )
    return true
  } catch {
    return false
  }
}
