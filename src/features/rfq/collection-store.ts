import { type RfqRecord, type Role } from './model'
import {
  moveRequest,
  parseStoredRecords,
  RECORDS_STORAGE_KEY,
  type CollectionAction,
} from './request-lifecycle'

// Persist the whole validated candidate before changing visible collection state.
export function persistCollectionMove(
  records: RfqRecord[],
  id: string,
  action: CollectionAction,
  role: Role,
  canPersist: boolean,
  storage: Pick<Storage, 'setItem'>
) {
  const failed = {
    ok: false,
    records,
    message: {
      ar: 'تعذر نقل الطلب أو حفظه محليًا؛ لم نغير السجل. تحقق من التخزين ثم أعد المحاولة.',
      en: 'Could not move or persist this request. The register was not changed. Check storage and retry.',
    },
  }
  if (!canPersist) return failed
  const result = moveRequest(records, id, action, role)
  if (!result.ok) return result
  try {
    const raw = JSON.stringify(result.records)
    parseStoredRecords(raw)
    storage.setItem(RECORDS_STORAGE_KEY, raw)
  } catch {
    return failed
  }
  return result
}
