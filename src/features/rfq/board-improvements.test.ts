import { describe, expect, it, beforeEach } from 'vitest'
import type { CentralEntry, CentralEvent } from './central-api'
import { auditRows, auditHeader } from './central-export'
import { loadPresets, savePreset, removePreset } from './filter-presets'
import { strings } from './i18n'
import { fixtures, type RfqRecord } from './model'
import { queryRegister } from './register-query'
import { publishOutcomes } from './reports/query'
import type { EditorDocument } from './request-document-schema'
import { diffDocuments, diffHtml } from './revision-diff'
import { pushUndo, consumeUndo, clearUndo } from './undo'

const doc = (
  over: Partial<EditorDocument['fields']> = {},
  html = '<p>واحد</p>'
): EditorDocument => ({
  fields: {
    title: 'قديم',
    company: 'شركة',
    phone: '',
    email: '',
    expiry: '2026-12-31',
    reference: 'H104',
    status: '',
    publication: '',
    'delivery-location': '',
    'delivery-terms': '',
    ...over,
  },
  html,
  sectors: [],
})
const entry = (id: string, over: Partial<CentralEntry> = {}): CentralEntry => ({
  id,
  revision: 2,
  status: 'approved',
  record: { ...structuredClone(fixtures[0]), id },
  content_hash: 'a'.repeat(64),
  approved_hash: 'a'.repeat(64),
  targets: ['made-eg', 'made-sa'],
  actor: 'owner',
  updated_at: '2026-12-10T10:00:00Z',
  delivery: [],
  ...over,
})

// The RFQ unit suite runs in a node environment; presets only need a storage shim.
const memory = new Map<string, string>()
Object.defineProperty(globalThis, 'localStorage', {
  configurable: true,
  value: {
    getItem: (key: string) => memory.get(key) ?? null,
    setItem: (key: string, value: string) =>
      void memory.set(key, String(value)),
    removeItem: (key: string) => void memory.delete(key),
    clear: () => memory.clear(),
  },
})

beforeEach(() => {
  localStorage.clear()
  clearUndo()
})

describe('filter presets', () => {
  it('stores, replaces by name and removes presets', () => {
    expect(loadPresets()).toEqual([])
    expect(
      savePreset({ name: 'مصر', filters: { platform: 'made-eg' }, at: 1 })
    ).toBe(true)
    expect(
      savePreset({ name: 'مصر', filters: { platform: 'made-sa' }, at: 2 })
    ).toBe(true)
    expect(loadPresets()).toHaveLength(1)
    expect(loadPresets()[0].filters.platform).toBe('made-sa')
    expect(removePreset('مصر')).toBe(true)
    expect(loadPresets()).toEqual([])
  })
  it('survives corrupt storage without throwing', () => {
    localStorage.setItem('rfq-filter-presets-v1', '{not json')
    expect(loadPresets()).toEqual([])
  })
})

describe('exact reference search', () => {
  const rec = (id: string, reference?: string): RfqRecord => ({
    ...structuredClone(fixtures[0]),
    id,
    reference,
    reporting: reference ? { platformId: 'made-eg', reference } : undefined,
  })
  it('matches only the exact reference', () => {
    const records = [rec('A', 'H104'), rec('B', 'H1040')]
    const now = new Date('2026-12-10T00:00:00Z')
    expect(
      queryRegister(records, { search: 'H104', exactReference: true }, now).map(
        (x) => x.id
      )
    ).toEqual(['A'])
    expect(
      queryRegister(records, { search: 'H104' }, now)
        .map((x) => x.id)
        .sort()
    ).toEqual(['A', 'B'])
  })
})

describe('revision diff', () => {
  it('lists only changed fields', () => {
    expect(diffDocuments(doc(), doc({ title: 'جديد' }))).toEqual([
      { field: 'title', before: 'قديم', after: 'جديد' },
    ])
  })
  it('reports added and removed text blocks', () => {
    const diff = diffHtml('<p>أ</p><p>ب</p>', '<p>أ</p><p>ج</p>')
    expect(diff.removed).toEqual(['ب'])
    expect(diff.added).toEqual(['ج'])
  })
})

describe('audit export rows', () => {
  it('writes one row per decision with the exact targets', () => {
    const events: CentralEvent[] = [
      {
        id: 'A',
        action: 'approve',
        revision: 2,
        actor: 'owner',
        at: '2026-12-10T11:00:00Z',
      },
      {
        id: 'A',
        action: 'submitted',
        revision: 1,
        actor: 'agent',
        at: '2026-12-09T09:00:00Z',
      },
    ]
    const rows = auditRows([entry('A')], events)
    expect(rows).toHaveLength(2)
    expect(rows[0]).toEqual([
      'A',
      '2',
      'approved',
      'made-eg|made-sa',
      'owner',
      '2026-12-10T10:00:00Z',
      'approve',
      '2026-12-10T11:00:00Z',
    ])
    expect(auditHeader).toContain('targets')
  })
})

describe('undo', () => {
  it('is consumable once for the same request only', () => {
    pushUndo({ kind: 'delete', id: 'A' })
    expect(consumeUndo('B')).toBeNull()
    expect(consumeUndo('A')?.kind).toBe('delete')
    expect(consumeUndo('A')).toBeNull()
  })
})

describe('publish outcomes', () => {
  it('never reports published without a successful delivery', () => {
    expect(
      publishOutcomes([{ platformId: 'made-eg', published: false }])
    ).toEqual([{ platformId: 'made-eg', published: 0, blocked: 1 }])
    expect(
      publishOutcomes([
        { platformId: 'made-eg', published: true },
        { platformId: 'made-eg', published: false },
      ])[0]
    ).toEqual({ platformId: 'made-eg', published: 1, blocked: 1 })
  })
})

describe('shared strings', () => {
  it('keeps both languages in sync', () => {
    expect(Object.keys(strings.ar).sort()).toEqual(
      Object.keys(strings.en).sort()
    )
  })
})
