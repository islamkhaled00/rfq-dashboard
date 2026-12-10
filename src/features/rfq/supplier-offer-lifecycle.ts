import type { Bilingual, RfqRecord, Role, SupplierOffer } from './model'
import { parseStoredRecords } from './request-lifecycle'

export function serializeSupplierOfferRecords(records: RfqRecord[]): string {
  const raw = JSON.stringify(records)
  parseStoredRecords(raw)
  return raw
}

export type OfferTarget = { requestId: string; offerId: string; index: number }
export type OfferEdit = Pick<SupplierOffer, 'company' | 'note'>
type Result = { ok: boolean; records: RfqRecord[]; message: Bilingual }
const fail = (records: RfqRecord[], ar: string, en: string): Result => ({
  ok: false,
  records,
  message: { ar, en },
})
function locate(records: RfqRecord[], target: OfferTarget) {
  const request = records.find((r) => r.id === target.requestId)
  const offer =
    Number.isInteger(target.index) && target.index >= 0
      ? request?.offers[target.index]
      : undefined
  return request && offer && offer.id === target.offerId
    ? { request, offer }
    : null
}
export function findSupplierOffer(records: RfqRecord[], target: OfferTarget) {
  return locate(records, target)
}
function replace(
  records: RfqRecord[],
  target: OfferTarget,
  offer: SupplierOffer
) {
  return records.map((r) =>
    r.id === target.requestId
      ? {
          ...r,
          offers: r.offers.map((value, index) =>
            index === target.index ? offer : value
          ),
        }
      : r
  )
}
function permitted(records: RfqRecord[], target: OfferTarget, role: Role) {
  const found = locate(records, target)
  return found &&
    (!found.request.collection || found.request.collection === 'active') &&
    (role === 'manager' || role === 'staff')
    ? found
    : null
}
function validPair(value: unknown): value is Bilingual {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const pair = value as Record<string, unknown>
  return (
    Object.keys(pair).length === 2 &&
    ['ar', 'en'].every(
      (k) => typeof pair[k] === 'string' && (pair[k] as string).length <= 20000
    )
  )
}
export function editSupplierOffer(
  records: RfqRecord[],
  target: OfferTarget,
  data: OfferEdit,
  role: Role
): Result {
  const found = permitted(records, target, role)
  if (!found || (found.offer.collection ?? 'active') !== 'active')
    return fail(
      records,
      'استرجع العرض وطلبه أولًا قبل التعديل.',
      'Restore the offer and its request before editing.'
    )
  if (
    !data ||
    Object.keys(data).some((k) => k !== 'company' && k !== 'note') ||
    !validPair(data.company) ||
    !validPair(data.note) ||
    !(data.company.ar.trim() || data.company.en.trim())
  )
    return fail(
      records,
      'أدخل اسم المورد وحقول نصية صحيحة؛ المعرف لا يتغير.',
      'Provide a supplier name and valid text fields; identifiers cannot change.'
    )
  return {
    ok: true,
    records: replace(records, target, {
      ...found.offer,
      company: { ...data.company },
      note: { ...data.note },
    }),
    message: {
      ar: 'حُفظ تعديل العرض محليًا دون تغيير الطلب.',
      en: 'Offer edit saved locally without changing the request.',
    },
  }
}
export function moveSupplierOffer(
  records: RfqRecord[],
  target: OfferTarget,
  action: 'archive' | 'delete' | 'restore',
  role: Role
): Result {
  const found = permitted(records, target, role)
  if (!found)
    return fail(
      records,
      'العرض غير متاح أو طلبه غير نشط.',
      'Offer unavailable or its request is inactive.'
    )
  const state = found.offer.collection ?? 'active'
  if (
    (action === 'delete' || (action === 'restore' && state === 'deleted')) &&
    role !== 'manager'
  )
    return fail(
      records,
      'حذف العرض واسترجاع المحذوف يتطلب دور المدير المحلي.',
      'Deleting or restoring a deleted offer requires the local manager role.'
    )
  if (
    !['archive', 'delete', 'restore'].includes(action) ||
    (action === 'archive' && state !== 'active') ||
    (action === 'delete' && state === 'deleted') ||
    (action === 'restore' && state === 'active')
  )
    return fail(
      records,
      'الإجراء غير متاح لحالة العرض.',
      'Action unavailable for this offer state.'
    )
  const collection =
    action === 'archive'
      ? 'archived'
      : action === 'delete'
        ? 'deleted'
        : 'active'
  return {
    ok: true,
    records: replace(records, target, { ...found.offer, collection }),
    message: {
      ar:
        action === 'archive'
          ? 'أُرشف العرض محليًا؛ الطلب لم يتغير.'
          : action === 'delete'
            ? 'نُقل العرض للمحذوفات المحلية ويمكن استرجاعه.'
            : 'استُرجع العرض إلى العروض النشطة.',
      en:
        action === 'archive'
          ? 'Offer archived locally; request unchanged.'
          : action === 'delete'
            ? 'Offer moved to the recoverable local bin.'
            : 'Offer restored to active offers.',
    },
  }
}
