import type { EditorDocument } from './request-document-schema'

export type FieldDiff = { field: string; before: string; after: string }
const FIELDS = [
  'title',
  'company',
  'phone',
  'email',
  'expiry',
  'reference',
  'status',
  'publication',
  'delivery-location',
  'delivery-terms',
] as const

export function diffDocuments(
  a: EditorDocument,
  b: EditorDocument
): FieldDiff[] {
  const out: FieldDiff[] = []
  for (const field of FIELDS) {
    const before = a.fields?.[field] ?? ''
    const after = b.fields?.[field] ?? ''
    if (before !== after) out.push({ field, before, after })
  }
  return out
}

const blocks = (html: string) =>
  html
    .replace(/<[^>]+>/g, '\n')
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)

export function diffHtml(
  a: string,
  b: string
): { added: string[]; removed: string[] } {
  const before = blocks(a)
  const after = blocks(b)
  const count = (list: string[]) =>
    list.reduce<Record<string, number>>((map, item) => {
      map[item] = (map[item] ?? 0) + 1
      return map
    }, {})
  const beforeCounts = count(before)
  const afterCounts = count(after)
  const removed = before.filter((line) => {
    if ((afterCounts[line] ?? 0) > 0) {
      afterCounts[line] -= 1
      return false
    }
    return true
  })
  const added = after.filter((line) => {
    if ((beforeCounts[line] ?? 0) > 0) {
      beforeCounts[line] -= 1
      return false
    }
    return true
  })
  return { added, removed }
}
