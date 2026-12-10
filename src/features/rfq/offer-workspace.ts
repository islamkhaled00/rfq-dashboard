import { exportRecord, type Language, type RfqRecord, type Role } from './model'
import {
  editSupplierOffer,
  findSupplierOffer,
  type OfferTarget,
} from './supplier-offer-lifecycle'

const escape = (text: string) =>
  text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
const paragraph = (text: string) =>
  `<p dir="auto">${escape(text).replace(/\n/g, '<br>')}</p>`
export function offerWorkspaceDocument(
  records: RfqRecord[],
  target: OfferTarget,
  lang: Language,
  session: string
) {
  const found = findSupplierOffer(records, target)
  if (!found) return null
  const { offer, request } = found
  const name = offer.company[lang],
    note = offer.note[lang]
  const record: RfqRecord = {
    id: `OFFER-${session}-${lang}`,
    title: { ar: name, en: name },
    company: { ar: '', en: '' },
    description: { ar: note, en: note },
    sector: { ar: 'عرض مورد', en: 'Supplier offer' },
    location: { ar: '', en: '' },
    platform: 'supply',
    status: 'draft',
    expiry: '',
    offers: [],
    activity: [],
    html: offer.html?.[lang] ?? paragraph(note),
  }
  const seed = exportRecord(record)
  seed.fields = {
    ...seed.fields,
    company: '',
    phone: '',
    email: '',
    expiry: '',
    reference: offer.id,
    publication: 'pending',
    'delivery-location': '',
    'delivery-terms': '',
  }
  return {
    record,
    seed,
    readOnly:
      (!!request.collection && request.collection !== 'active') ||
      (!!offer.collection && offer.collection !== 'active'),
  }
}
export function saveSanitizedOfferDocument(
  records: RfqRecord[],
  target: OfferTarget,
  lang: Language,
  title: string,
  html: string,
  text: string,
  role: Role
) {
  const found = findSupplierOffer(records, target)
  if (
    !found ||
    typeof html !== 'string' ||
    html.length > 60000 ||
    typeof text !== 'string'
  )
    return {
      ok: false,
      records,
      message: {
        ar: 'تعذر حفظ العرض أو تجاوز الحجم المسموح.',
        en: 'Offer unavailable or content exceeds its limit.',
      },
    }
  const result = editSupplierOffer(
    records,
    target,
    {
      company: { ...found.offer.company, [lang]: title },
      note: { ...found.offer.note, [lang]: text },
    },
    role
  )
  if (!result.ok) return result
  const rich = {
    ar: found.offer.html?.ar ?? paragraph(found.offer.note.ar),
    en: found.offer.html?.en ?? paragraph(found.offer.note.en),
    [lang]: html,
  }
  return {
    ...result,
    records: result.records.map((record) =>
      record.id === target.requestId
        ? {
            ...record,
            offers: record.offers.map((offer, index) =>
              index === target.index ? { ...offer, html: rich } : offer
            ),
          }
        : record
    ),
  }
}
