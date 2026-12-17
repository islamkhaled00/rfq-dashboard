import type { RfqRecord } from './model'
import { parseStoredRecords } from './request-lifecycle'
import { centralPath, type RequestType } from './request-type'

/**
 * Base URL of the AI bridge.
 *
 * Production serves the UI and the bridge from one origin through a reverse proxy, so the
 * default is empty (same-origin `/api/ai/...`) and no localhost address can leak into a
 * production bundle. Development sets VITE_BRIDGE_URL in `.env.development.local`.
 */
export const BRIDGE = (import.meta.env.VITE_BRIDGE_URL ?? '').replace(/\/$/, '')
export type CentralEntry = {
  id: string
  revision: number
  status: 'pending_review' | 'approved' | 'rejected'
  record: RfqRecord
  content_hash: string
  targets: string[]
  approved_hash: string | null
  actor: string
  updated_at: string
  delivery: {
    platformId: string
    status: string
    published: boolean
    error?: string
    url?: string
  }[]
}
export type CentralEvent = {
  id: string
  action: string
  revision: number
  actor: string
  at: string
}
export async function centralApi<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(BRIDGE + '/api/ai/central/' + path, {
    credentials: 'include',
    method: body === undefined ? 'GET' : 'POST',
    headers:
      body === undefined
        ? {}
        : { 'Content-Type': 'application/json', 'X-RFQ-Review': '1' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const data = await response.json()
  if (!response.ok)
    throw Error(`${response.status}: ${data.error || 'Request failed'}`)
  return data as T
}

/**
 * Register-aware central call.
 *
 * The RFQ register keeps the existing `/api/ai/central/...` paths untouched. Supplier
 * requests mirror them under `/api/ai/central/supplier/...`, and the bridge delegates those
 * service routes to the `supplier_request_*` tools (create/update/list/search) the same way
 * the RFQ routes delegate to `create_rfq`/`update_rfq`/`list_rfqs`/`search_rfqs`.
 */
export function centralApiFor<T>(
  type: RequestType,
  path: string,
  body?: unknown
): Promise<T> {
  return centralApi<T>(centralPath(type, path), body)
}

/** The register's request list, exactly as the owner service returns it. */
export function listCentralFor(
  type: RequestType
): Promise<{ items: CentralEntry[] }> {
  return centralApiFor<{ items: CentralEntry[] }>(type, 'requests')
}

export function controlledRecord(item: CentralEntry): RfqRecord {
  return parseStoredRecords(
    JSON.stringify([
      {
        ...item.record,
        status:
          item.status === 'approved'
            ? 'approved'
            : item.status === 'pending_review'
              ? 'pending'
              : 'draft',
        control: {
          revision: item.revision,
          status: item.status,
          targets: item.targets,
          hash: item.content_hash,
        },
      },
    ])
  )[0]
}
export async function saveCentral(record: RfqRecord) {
  return saveCentralFor('rfq', record)
}

/**
 * Save a record in its own register: revision 0 creates, anything else updates. The
 * optimistic-concurrency check is the same one the RFQ register uses.
 */
export async function saveCentralFor(type: RequestType, record: RfqRecord) {
  const current = await listCentralFor(type)
  const old = current.items.find((x) => x.id === record.id)
  const base = record.control?.revision ?? 0
  if (old && old.revision !== base)
    throw Error('409: Server version changed. Reload and review before saving.')
  return centralApiFor<CentralEntry>(type, 'draft', { record, revision: base })
}

export function mergeAcknowledgedRecord(
  latest: RfqRecord[],
  captured: RfqRecord,
  acknowledged: RfqRecord
): RfqRecord[] {
  const current = latest.find((r) => r.id === captured.id)
  if (!current)
    throw Error(
      'Local request disappeared while server save was pending; reload and review'
    )
  if (
    JSON.stringify(current) !== JSON.stringify(captured) &&
    JSON.stringify(current) !== JSON.stringify(acknowledged)
  )
    throw Error(
      'Local request changed while server save was pending; reload and review'
    )
  return latest.map((r) => (r.id === captured.id ? acknowledged : r))
}
export function isolateCentralEntries(items: CentralEntry[]) {
  const valid: { entry: CentralEntry; record: RfqRecord }[] = [],
    rejected: string[] = []
  for (const item of items) {
    try {
      valid.push({ entry: item, record: controlledRecord(item) })
    } catch {
      rejected.push(typeof item?.id === 'string' ? item.id : 'unknown')
    }
  }
  return { valid, rejected }
}

export function eventLabel(
  action: string,
  actor: string,
  t: (ar: string, en: string) => string
) {
  if (action === 'submitted')
    return actor === 'agent'
      ? t('وصل طلب جديد من الذكاء الاصطناعي', 'New AI-submitted draft')
      : t('حفظ المالك نسخة جديدة', 'Owner saved a revision')
  if (action === 'edited_approval_revoked')
    return t(
      'تعديل جديد — أُلغي الاعتماد السابق',
      'New edit — previous approval revoked'
    )
  if (action === 'approve')
    return t('اعتمادك للنسخة والمنصات', 'You approved version and targets')
  if (action === 'reject') return t('رفضك للنسخة', 'You rejected the revision')
  if (action === 'distribution_blocked_unconnected')
    return t(
      'محاولة نشر موقوفة — لا موصل مربوط',
      'Distribution blocked — no connector'
    )
  return action
}
