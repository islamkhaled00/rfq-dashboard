import { exportRecord, type RfqRecord, type Language } from './model'
import {
  editorDocumentSchema,
  type EditorDocument,
} from './request-document-schema'

export function updateRequestDocument(
  records: RfqRecord[],
  id: string,
  lang: Language,
  raw: unknown,
  text: string
): RfqRecord[] {
  const doc = editorDocumentSchema.parse(raw),
    record = records.find((r) => r.id === id)
  if (!record || (record.collection && record.collection !== 'active'))
    throw new Error('Request is not editable')
  const previous = exportRecord(record, lang)
  const documents = {
    ar: editorDocumentSchema.parse(exportRecord(record, 'ar')),
    en: editorDocumentSchema.parse(exportRecord(record, 'en')),
    [lang]: doc,
  }
  const other = lang === 'ar' ? 'en' : 'ar'
  documents[other] = {
    ...documents[other],
    ...(doc.attachmentManifest
      ? { attachmentManifest: doc.attachmentManifest }
      : {}),
    fields: {
      ...documents[other].fields,
      phone: doc.fields.phone,
      email: doc.fields.email,
    },
  }
  const expiryChanged = doc.fields.expiry !== previous.fields.expiry
  const sectorChanged = doc.sectors.join('، ') !== record.sector[lang]
  const next: RfqRecord = {
    ...record,
    documents,
    title: { ...record.title, [lang]: doc.fields.title },
    company: { ...record.company, [lang]: doc.fields.company },
    location: { ...record.location, [lang]: doc.fields['delivery-location'] },
    sector: { ...record.sector, [lang]: doc.sectors.join('، ') },
    description: { ...record.description, [lang]: text.slice(0, 20000) },
    expiry: expiryChanged ? doc.fields.expiry : record.expiry,
    reference: doc.fields.reference,
    html: doc.html,
    status: 'draft',
    activity: [
      ...record.activity,
      {
        ar: 'حُفظت مسودة المحرر في سجل اللوحة؛ أُلغي الاعتماد المحاكى ولم يحدث نشر.',
        en: 'Editor draft saved to the dashboard; simulated approval revoked, no publication.',
      },
    ],
    ...(record.reporting
      ? {
          reporting: {
            ...record.reporting,
            reference: doc.fields.reference,
            ...(expiryChanged ? { expiresAt: doc.fields.expiry } : {}),
            ...(sectorChanged ? { sectorId: undefined } : {}),
          },
        }
      : {}),
  }
  return records.map((r) => (r.id === id ? next : r))
}
export type { EditorDocument }
