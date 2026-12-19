import type { Bilingual, RfqRecord, Language } from './model'
import { reportPlatforms } from './reports/metadata'
import {
  filterByRequestType,
  requestTypeOf,
  requestTypes,
  type SupplierRequestDetails,
} from './request-type'
import { supplierDetailsOf } from './supplier-request'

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

/** Supplier report: the supplier block first, then its register facts. */
export const SUPPLIER_COLUMNS = [
  'Company',
  'Contact person',
  'Email',
  'Phone',
  'WhatsApp',
  'Country',
  'Website',
  'Products / services',
  'Related RFQ',
  'Reference',
  'Status',
  'Deadline',
] as const

/** Combined report: the twelve RFQ columns plus an explicit Request Type column. */
export const COMBINED_COLUMNS = ['Request Type', ...MASTER_COLUMNS] as const

export type ReportKind = 'rfq' | 'supplier' | 'combined'

export const reportKinds: {
  id: ReportKind
  label: Bilingual
  sheet: Bilingual
  filename: string
}[] = [
  {
    id: 'rfq',
    label: { ar: 'تقرير طلبات عروض الأسعار', en: 'RFQ requests' },
    sheet: { ar: 'تقرير الطلبات', en: 'RFQ master' },
    filename: 'RFQ_Master_Report.xlsx',
  },
  {
    id: 'supplier',
    label: { ar: 'تقرير طلبات الموردين', en: 'Supplier requests' },
    sheet: { ar: 'تقرير طلبات الموردين', en: 'Supplier requests' },
    filename: 'Supplier_Requests_Report.xlsx',
  },
  {
    id: 'combined',
    label: { ar: 'تقرير موحّد', en: 'Combined requests' },
    sheet: { ar: 'كل الطلبات', en: 'All requests' },
    filename: 'All_Requests_Report.xlsx',
  },
]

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

/** Supplier report rows: only real fields, `Not provided` where the record is silent. */
export function supplierRows(records: RfqRecord[], lang: Language): string[][] {
  return filterByRequestType(records, 'supplier_request').map((record) => {
    // Resolve nested (UI) and flat (MCP) records through one reader so both export real values.
    const supplier = supplierDetailsOf(record)
    const field = (key: keyof SupplierRequestDetails) => {
      const value = supplier[key]
      return typeof value === 'string' && value.trim()
        ? value.trim()
        : NOT_PROVIDED
    }
    const reference =
      record.reporting?.reference || record.reference || record.id
    return [
      safeCell(
        field('company') === NOT_PROVIDED
          ? record.company?.[lang] || NOT_PROVIDED
          : field('company')
      ),
      safeCell(field('contactPerson')),
      safeCell(field('email')),
      safeCell(field('phone')),
      safeCell(field('whatsapp')),
      safeCell(field('country')),
      safeCell(field('website')),
      safeCell(field('products')),
      safeCell(field('relatedRfq')),
      safeCell(reference),
      safeCell(record.status),
      safeCell(record.reporting?.expiresAt || record.expiry || NOT_PROVIDED),
    ]
  })
}

/** Combined rows: the RFQ columns, preceded by the record's register name. */
export function combinedRows(
  records: RfqRecord[],
  lang: Language,
  links: Record<string, string> = {},
  type: 'all' | 'rfq' | 'supplier_request' = 'all'
): string[][] {
  const selected = records.filter(
    (record) => type === 'all' || requestTypeOf(record) === type
  )
  return selected.map((record) => [
    safeCell(requestTypes[requestTypeOf(record)].short[lang]),
    ...masterRows([record], lang, links)[0],
  ])
}

export function reportColumns(kind: ReportKind): readonly string[] {
  return kind === 'supplier'
    ? SUPPLIER_COLUMNS
    : kind === 'combined'
      ? COMBINED_COLUMNS
      : MASTER_COLUMNS
}

export function reportRows(
  kind: ReportKind,
  records: RfqRecord[],
  lang: Language,
  links: Record<string, string> = {},
  type: 'all' | 'rfq' | 'supplier_request' = 'all'
): string[][] {
  return kind === 'supplier'
    ? supplierRows(records, lang)
    : kind === 'combined'
      ? combinedRows(records, lang, links, type)
      : masterRows(filterByRequestType(records, 'rfq'), lang, links)
}

type SheetOptions = {
  sheetName: string
  columns: readonly string[]
  rows: string[][]
  /** 1-based column that carries a published link, if the report has one. */
  linkColumn?: number
  /** 1-based column that wraps, if the report has a long text column. */
  wrapColumn?: number
  /** 1-based columns holding a deadline; written as Excel date values, never as text. */
  dateColumns?: readonly number[]
  rightToLeft: boolean
}

/** A plain ISO day, the only shape converted to a date cell; anything else stays text. */
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/

/**
 * One writer for every request report: exact column order, header style, filters, frozen
 * header, per-row height and clickable links. The RFQ report is this same code path with
 * `MASTER_COLUMNS`, so it cannot drift from the other two reports.
 */
async function writeRequestSheet(
  book: import('exceljs').Workbook,
  options: SheetOptions
) {
  const { sheetName, columns, rows, linkColumn, wrapColumn, rightToLeft } =
    options
  const sheet = book.addWorksheet(sheetName, {
    views: [{ rightToLeft, state: 'frozen', ySplit: 1 }],
  })
  sheet.addRow([...columns])
  sheet.getRow(1).font = { bold: true, color: { argb: 'FFFFFFFF' } }
  sheet.getRow(1).fill = {
    type: 'pattern',
    pattern: 'solid',
    fgColor: { argb: 'FF0F766E' },
  }
  sheet.getRow(1).alignment = { vertical: 'middle' }

  for (const row of rows) {
    const added = sheet.addRow(row)
    if (linkColumn) {
      const linkCell = added.getCell(linkColumn)
      const value = row[linkColumn - 1]
      if (value !== NOT_PROVIDED) {
        linkCell.value = { text: value, hyperlink: value }
        linkCell.font = { color: { argb: 'FF0B5394' }, underline: true }
      }
    }
    // A deadline the record really carries is written as a date value, not as text, so the
    // sheet sorts and filters by time instead of alphabetically. `Not provided` stays text;
    // the rows themselves keep their strings so CSV and JSON exports stay byte-stable.
    for (const column of options.dateColumns ?? []) {
      const cell = added.getCell(column)
      const value = row[column - 1]
      if (typeof value === 'string' && ISO_DATE.test(value)) {
        cell.value = new Date(`${value}T00:00:00.000Z`)
        cell.numFmt = 'yyyy-mm-dd'
      }
    }
    if (wrapColumn) {
      added.getCell(wrapColumn).alignment = {
        wrapText: true,
        vertical: 'top',
      }
      const text = String(row[wrapColumn - 1] ?? '')
      added.height = Math.min(
        120,
        Math.max(18, Math.ceil(text.length / 90) * 15)
      )
    }
  }

  sheet.columns?.forEach((column, index) => {
    const widest = Math.min(
      60,
      Math.max(12, ...rows.map((row) => String(row[index] ?? '').length + 2))
    )
    column.width = widest
  })
  sheet.autoFilter = {
    from: { row: 1, column: 1 },
    to: { row: sheet.rowCount, column: columns.length },
  }
  sheet.views = [{ state: 'frozen', ySplit: 1, rightToLeft }]
}

/** Build one of the three request workbooks through the shared writer. */
export async function buildRequestWorkbook(
  kind: ReportKind,
  records: RfqRecord[],
  lang: Language,
  links: Record<string, string> = {},
  type: 'all' | 'rfq' | 'supplier_request' = 'all'
): Promise<ArrayBuffer> {
  const { default: ExcelJS } = await import('exceljs')
  const book = new ExcelJS.Workbook()
  book.creator = 'RFQ Desk'
  const meta = reportKinds.find((entry) => entry.id === kind)!
  await writeRequestSheet(book, {
    sheetName: meta.sheet[lang],
    columns: reportColumns(kind),
    rows: reportRows(kind, records, lang, links, type),
    linkColumn: kind === 'rfq' ? 2 : kind === 'combined' ? 3 : undefined,
    wrapColumn: kind === 'supplier' ? 8 : kind === 'combined' ? 8 : 7,
    dateColumns: kind === 'supplier' ? [12] : kind === 'combined' ? [5] : [4],
    rightToLeft: lang === 'ar',
  })
  return (await book.xlsx.writeBuffer()) as ArrayBuffer
}

/** Build the RFQ master workbook: exact column order, clickable links, filters, frozen header. */
export async function buildMasterWorkbook(
  records: RfqRecord[],
  lang: Language,
  links: Record<string, string> = {}
): Promise<ArrayBuffer> {
  return buildRequestWorkbook('rfq', records, lang, links)
}

async function saveWorkbook(
  buffer: ArrayBuffer,
  filename: string
): Promise<boolean> {
  try {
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

export async function downloadMasterWorkbook(
  records: RfqRecord[],
  lang: Language,
  links: Record<string, string> = {},
  filename = 'RFQ_Master_Report.xlsx'
): Promise<boolean> {
  try {
    return await saveWorkbook(
      await buildMasterWorkbook(records, lang, links),
      filename
    )
  } catch {
    return false
  }
}

/** Download any of the request reports; the RFQ path keeps its original name. */
export async function downloadRequestWorkbook(
  kind: ReportKind,
  records: RfqRecord[],
  lang: Language,
  links: Record<string, string> = {},
  type: 'all' | 'rfq' | 'supplier_request' = 'all'
): Promise<boolean> {
  const meta = reportKinds.find((entry) => entry.id === kind)!
  try {
    const buffer = await buildRequestWorkbook(kind, records, lang, links, type)
    return await saveWorkbook(buffer, meta.filename)
  } catch {
    return false
  }
}
