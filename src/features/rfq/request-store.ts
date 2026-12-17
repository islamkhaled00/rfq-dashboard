import { fixtures, platforms, type RfqRecord } from './model'
import { reportPlatforms } from './reports/metadata'
import { parseStoredRecords, recordsStorageKey } from './request-lifecycle'
import type { RequestType } from './request-type'
import { supplierRequestDraft } from './supplier-request'

export function persistRequestRecords(
  records: RfqRecord[],
  canPersist: boolean,
  getStorage: () => Pick<Storage, 'setItem'>,
  type: RequestType = 'rfq'
) {
  if (!canPersist) return false
  try {
    const raw = JSON.stringify(records)
    parseStoredRecords(raw, type)
    getStorage().setItem(recordsStorageKey(type), raw)
    return true
  } catch {
    return false
  }
}
export function makeLocalDraft(
  records: RfqRecord[],
  filter: string,
  type: RequestType = 'rfq'
): RfqRecord {
  let serial = records.length + 1
  const identity = () => `LOCAL-${String(serial).padStart(3, '0')}`
  while (records.some((r) => r.id === identity())) serial++
  const mapped = reportPlatforms.find((p) => p.id === filter)
  const platform = platforms.some((p) => p.id === filter) ? filter : 'supply'
  const reporting = mapped ? { reporting: { platformId: mapped.id } } : {}
  if (type === 'supplier_request')
    return { ...supplierRequestDraft(identity(), platform, type), ...reporting }
  return {
    ...fixtures[2],
    id: identity(),
    platform,
    ...reporting,
    title: { ar: 'طلب جديد', en: 'New RFQ' },
    company: { ar: '', en: '' },
    description: { ar: '', en: '' },
    sector: { ar: '', en: '' },
    location: { ar: '', en: '' },
    expiry: '',
    html: '',
    status: 'draft',
    offers: [],
    activity: [
      {
        ar: 'أُنشئت مسودة محلية في هذه الجلسة؛ ليست طلبًا حقيقيًا.',
        en: 'A local sample draft was created; not a real order.',
      },
    ],
  }
}
