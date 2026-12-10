import type { RfqRecord, Language } from './model'
import { reportPlatforms } from './reports/metadata'

export const MASTER_COLUMNS = [
  'Name',
  'Link',
  'RFQ-number',
  'RFQ last date',
  'Country',
  'Sector',
  'Description',
  'Received Date',
  'Email Status',
  'Suppliers Count',
  'Quotations Count',
  'Attachments',
] as const

export type MasterRow = { record: RfqRecord; link?: string }
const NOT_PROVIDED = 'Not provided'

/** Excel/RFC4180 cell safety: text that looks like a formula is forced to text. */
export function safeCell(value: unknown): string {
  const text = value === null || value === undefined ? '' : String(value)
  return /^[=+\-@\t\r]/.test(text) ? `'${text}` : text
}

/** Optional fields a connector may add later; absent means “not provided”, never a guess. */
const extra = (
  record: RfqRecord,
  key: 'emailStatus' | 'suppliersCount'
): string => {
  const value = (record as unknown as Record<string, unknown>)[key]
  return typeof value === 'string' || typeof value === 'number'
    ? String(value)
    : NOT_PROVIDED
}
const stripHtml = (html: string) =>
  html
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<\/(p|div|li|h[1-6])>/gi, '\n')
    .replace(/<[^>]+>/g, '')
    .replace(/&nbsp;/g, ' ')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .trim()

const countryOf = (record: RfqRecord, lang: Language) => {
  const id = record.reporting?.platformId
  if (!id) return NOT_PROVIDED
  const platform = reportPlatforms.find((p) => p.id === id)
  if (!platform) return NOT_PROVIDED
  const country = platform.name[lang].split(' ').slice(-1)[0]
  return country || NOT_PROVIDED
}

export function masterRows(
  records: RfqRecord[],
  lang: Language,
  links: Record<string, string> = {}
): string[][] {
  return records.map((record) => {
    const doc = record.documents?.[lang]
    const description = doc?.html
      ? stripHtml(doc.html)
      : (record.description?.[lang] ?? '')
    const reference =
      record.reporting?.reference || record.reference || record.id
    const attachments = (doc?.attachmentManifest ?? [])
      .map((a) => a.name)
      .filter(Boolean)
    const quotations = record.offers?.length ?? 0
    return [
      safeCell(record.title?.[lang] || NOT_PROVIDED),
      safeCell(links[record.id] ?? NOT_PROVIDED),
      safeCell(reference),
      safeCell(record.reporting?.expiresAt || record.expiry || NOT_PROVIDED),
      safeCell(countryOf(record, lang)),
      safeCell(record.sector?.[lang] || NOT_PROVIDED),
      safeCell(description || NOT_PROVIDED),
      safeCell(record.reporting?.publishedAt || NOT_PROVIDED),
      safeCell(extra(record, 'emailStatus')),
      safeCell(extra(record, 'suppliersCount')),
      safeCell(String(quotations)),
      safeCell(attachments.length ? attachments.join(' | ') : NOT_PROVIDED),
    ]
  })
}

/** Build the master workbook: exact column order, clickable links, filters, frozen header. */
export async function buildMasterWorkbook(
  records: RfqRecord[],
  lang: Language,
  links: Record<string, string> = {}
): Promise<ArrayBuffer> {
  const { default: ExcelJS } = await import('exceljs')
  const book = new ExcelJS.Workbook()
  book.creator = 'RFQ Desk'
  const sheet = book.addWorksheet(
    lang === 'ar' ? 'تقرير الطلبات' : 'RFQ master',
    {
      views: [{ rightToLeft: lang === 'ar', state: 'frozen', ySplit: 1 }],
    }
  )
  sheet.addRow([...MASTER_COLUMNS])
  sheet.getRow(1).font = { bold: true, color: { argb: 'FFFFFFFF' } }
  sheet.getRow(1).fill = {
    type: 'pattern',
    pattern: 'solid',
    fgColor: { argb: 'FF0F766E' },
  }
  sheet.getRow(1).alignment = { vertical: 'middle' }

  for (const row of masterRows(records, lang, links)) {
    const added = sheet.addRow(row)
    const linkCell = added.getCell(2)
    if (row[1] !== NOT_PROVIDED) {
      linkCell.value = { text: row[1], hyperlink: row[1] }
      linkCell.font = { color: { argb: 'FF0B5394' }, underline: true }
    }
    added.getCell(7).alignment = { wrapText: true, vertical: 'top' }
    const description = String(row[6] ?? '')
    added.height = Math.min(
      120,
      Math.max(18, Math.ceil(description.length / 90) * 15)
    )
  }

  sheet.columns?.forEach((column, index) => {
    const widest = Math.min(
      60,
      Math.max(
        12,
        ...masterRows(records, lang, links).map(
          (r) => String(r[index] ?? '').length + 2
        )
      )
    )
    column.width = widest
  })
  sheet.autoFilter = {
    from: { row: 1, column: 1 },
    to: { row: sheet.rowCount, column: MASTER_COLUMNS.length },
  }
  sheet.views = [{ state: 'frozen', ySplit: 1, rightToLeft: lang === 'ar' }]
  return (await book.xlsx.writeBuffer()) as ArrayBuffer
}

export async function downloadMasterWorkbook(
  records: RfqRecord[],
  lang: Language,
  links: Record<string, string> = {},
  filename = 'RFQ_Master_Report.xlsx'
): Promise<boolean> {
  try {
    const buffer = await buildMasterWorkbook(records, lang, links)
    const url = URL.createObjectURL(
      new Blob([buffer], {
        type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      })
    )
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = filename
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(url), 5000)
    return true
  } catch {
    return false
  }
}
