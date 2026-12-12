/**
 * IndexedDB -> server attachment migration (Beta.2).
 *
 * Rules the owner set, and which this module enforces literally:
 *   - a local attachment is never deleted here; the original stays until a *later*, explicit
 *     purge call confirms the server holds the same bytes;
 *   - an upload counts as migrated only when the server returned the SHA-256 we computed locally;
 *   - an attachment the server already stores with that digest is skipped, not re-uploaded;
 *   - a failure is reported per attachment and retried independently next run.
 *
 * The IndexedDB adapter is deliberately thin: the migration logic below is what is tested, and it
 * only needs a source that lists {rfqId, language, slot, name, file, sha256}.
 */
import type { UploadResult } from './transfer'
import { sha256Hex } from './transfer'

export interface LocalAttachment {
  rfqId: string
  language: 'ar' | 'en'
  slot: number
  name: string
  file: Blob
  /** Digest of the stored bytes, computed by the source if it already knows them. */
  sha256?: string
}

export interface MigrationOutcome {
  rfqId: string
  language: 'ar' | 'en'
  slot: number
  name: string
  sha256: string
  status: 'migrated' | 'skipped' | 'failed'
  reason?: string
}

export interface MigrationOptions {
  /** Uploads one attachment; must be the real transfer client. */
  upload: (item: LocalAttachment, file: Blob) => Promise<UploadResult>
  /** Digests the server already stores for a record (defaults to none, so nothing is skipped). */
  storedDigests?: (rfqId: string, language: 'ar' | 'en', slot: number) => Promise<string[]>
  onOutcome?: (outcome: MigrationOutcome) => void
  /** Asked before each upload; abort by returning false (e.g. unauthorized record). */
  allowed?: (item: LocalAttachment) => boolean | Promise<boolean>
}

export interface MigrationReport {
  migrated: number
  skipped: number
  failed: number
  outcomes: MigrationOutcome[]
}

/** Run the migration. Never throws for a single bad attachment; reports it instead. */
export async function runMigration(
  source: LocalAttachment[] | (() => Promise<LocalAttachment[]>),
  options: MigrationOptions
): Promise<MigrationReport> {
  const items = typeof source === 'function' ? await source() : source
  const outcomes: MigrationOutcome[] = []
  let migrated = 0
  let skipped = 0
  let failed = 0

  for (const item of items) {
    const base = { rfqId: item.rfqId, language: item.language, slot: item.slot, name: item.name }
    let digest = item.sha256 ?? ''
    try {
      if (options.allowed && !(await options.allowed(item))) {
        const outcome: MigrationOutcome = {
          ...base, sha256: digest, status: 'failed', reason: 'not_authorized',
        }
        failed += 1
        outcomes.push(outcome)
        options.onOutcome?.(outcome)
        continue
      }
      if (!digest) digest = await sha256Hex(item.file)
      const known = options.storedDigests
        ? await options.storedDigests(item.rfqId, item.language, item.slot)
        : []
      if (known.includes(digest)) {
        const outcome: MigrationOutcome = { ...base, sha256: digest, status: 'skipped', reason: 'already_stored' }
        skipped += 1
        outcomes.push(outcome)
        options.onOutcome?.(outcome)
        continue
      }
      const result = await options.upload(item, item.file)
      if (result.sha256 !== digest) {
        throw new Error(`server digest ${result.sha256} != local ${digest}`)
      }
      const outcome: MigrationOutcome = { ...base, sha256: digest, status: 'migrated' }
      migrated += 1
      outcomes.push(outcome)
      options.onOutcome?.(outcome)
    } catch (error) {
      const outcome: MigrationOutcome = {
        ...base,
        sha256: digest,
        status: 'failed',
        reason: error instanceof Error ? error.message : 'unknown_error',
      }
      failed += 1
      outcomes.push(outcome)
      options.onOutcome?.(outcome)
    }
  }
  return { migrated, skipped, failed, outcomes }
}

const DB_NAME = 'rfq-shadcn-prototype-module-v1'
const STORES = ['entries', 'drafts'] as const

interface LocalRecord {
  id?: string
  language?: string
  attachments?: unknown[]
  fields?: Record<string, unknown>
}

function openDatabase(): Promise<IDBDatabase | null> {
  return new Promise((resolve) => {
    if (typeof indexedDB === 'undefined') {
      resolve(null)
      return
    }
    const request = indexedDB.open(DB_NAME, 1)
    request.onupgradeneeded = () => {
      // The module owns this schema; creating stores here would shadow its data.
      request.transaction?.abort()
      resolve(null)
    }
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => resolve(null)
    request.onblocked = () => resolve(null)
  })
}

/** Wrap a File/Blob entry; anything else in the array is ignored rather than guessed at. */
function asBlob(value: unknown): Blob | null {
  if (typeof Blob !== 'undefined' && value instanceof Blob) return value
  return null
}

/**
 * Read the local module's records and yield their attachment blobs.
 *
 * Only rows that carry an `id` are considered: an unattached draft has no server record to bind
 * to, and guessing one would upload a file to the wrong RFQ.
 */
export async function readLocalAttachments(): Promise<LocalAttachment[]> {
  const db = await openDatabase()
  if (!db) return []
  const found: LocalAttachment[] = []
  try {
    for (const store of STORES) {
      if (!db.objectStoreNames.contains(store)) continue
      const rows = await new Promise<LocalRecord[]>((resolve) => {
        const request = db.transaction(store, 'readonly').objectStore(store).getAll()
        request.onsuccess = () => resolve((request.result ?? []) as LocalRecord[])
        request.onerror = () => resolve([])
      })
      for (const row of rows) {
        if (!row || typeof row.id !== 'string' || !row.id) continue
        const language = row.language === 'en' ? 'en' : 'ar'
        ;(row.attachments ?? []).forEach((value, slot) => {
          const file = asBlob(value)
          if (!file || slot > 2) return
          const name = typeof File !== 'undefined' && value instanceof File && value.name
            ? value.name
            : `${row.id}-${language}-${slot}.bin`
          found.push({ rfqId: row.id as string, language, slot, name, file })
        })
      }
    }
  } finally {
    db.close()
  }
  return found
}
