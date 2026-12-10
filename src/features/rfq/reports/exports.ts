import { statusLabels, type Language, type RfqRecord } from '../model'
import { dayKey, temporalLabels, type ReportRow } from './query'

export type ExportContext = {
  lang: Language
  source: string
  asOf: string
  timezone: string
  filters: string
  fontBase64?: string
}
const missing = (lang: Language) =>
  lang === 'ar' ? 'غير متوفر' : 'Not available'
export function plainReportBody(record: RfqRecord, lang: Language) {
  const html =
    record.documents?.[lang]?.html ??
    (record.documents ? undefined : record.html)
  if (!html) return record.description[lang]
  return html
    .replace(/<(script|style)\b[^>]*>[\s\S]*?<\/\1>/gi, '')
    .replace(/<(?:br|\/p|\/div|\/li|\/h[1-6])\b[^>]*>/gi, '\n')
    .replace(/<[^>]*>/g, '')
    .replace(
      /&(nbsp|amp|lt|gt|quot|apos);/g,
      (_, name: string) =>
        ({ nbsp: ' ', amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" })[
          name
        ] ?? ''
    )
    .replace(/&#(?:x([\da-f]+)|(\d+));/gi, (_, hex: string, dec: string) => {
      const value = parseInt(hex || dec, hex ? 16 : 10)
      return value > 0 && value <= 0x10ffff ? String.fromCodePoint(value) : ''
    })
    .trim()
}
export async function makeWorkbook(
  rows: ReportRow[],
  ctx: ExportContext
): Promise<Uint8Array> {
  const { default: ExcelJS } = await import('exceljs')
  const book = new ExcelJS.Workbook()
  book.creator = 'RFQ Desk'
  book.created = new Date(ctx.asOf)
  const ar = ctx.lang === 'ar',
    sheet = book.addWorksheet(ar ? 'الطلبيات' : 'Requests', {
      views: [{ rightToLeft: ar, state: 'frozen', ySplit: 7 }],
    })
  const headers = ar
    ? [
        'معرّف اللوحة',
        'المرجع الأصلي',
        'الطلب',
        'المنصة',
        'الدولة',
        'القطاع',
        'تاريخ النشر',
        'الموعد النهائي',
        'السريان',
        'حالة النشر',
        'المنشأة',
        'ملخص الطلب',
      ]
    : [
        'Record ID',
        'Original reference',
        'Request',
        'Platform',
        'Country',
        'Sector',
        'Published',
        'Deadline',
        'Validity',
        'Publication',
        'Company',
        'Summary',
      ]
  sheet.addRow([ar ? 'تقرير الطلبات — RFQ Desk' : 'Request report — RFQ Desk'])
  sheet.addRow([`${ar ? 'المصدر' : 'Source'}: ${ctx.source}`])
  sheet.addRow([`${ar ? 'وقت اللقطة' : 'As of'}: ${ctx.asOf}`])
  sheet.addRow([`${ar ? 'الفلاتر' : 'Filters'}: ${ctx.filters}`])
  sheet.addRow([
    `${ar ? 'التوقيت' : 'Timezone'}: ${ctx.timezone} | ${ar ? 'عدد النتائج' : 'Results'}: ${rows.length}`,
  ])
  sheet.addRow([])
  sheet.addRow(headers)
  for (const row of rows)
    sheet.addRow([
      row.id,
      row.reference || missing(ctx.lang),
      row.record.title[ctx.lang],
      row.platform?.name[ctx.lang] ?? (ar ? 'غير مربوط' : 'Unmapped'),
      row.platform?.country ?? '',
      row.sectorName[ctx.lang],
      row.published ? dayKey(row.published) : missing(ctx.lang),
      row.expiry ? row.expiry.toISOString() : missing(ctx.lang),
      temporalLabels[row.temporal][ctx.lang],
      statusLabels[row.record.status][ctx.lang],
      row.record.company[ctx.lang],
      plainReportBody(row.record, ctx.lang).slice(0, 20000),
    ])
  sheet.columns.forEach((col, i) => {
    col.width = i === 2 || i === 11 ? 48 : i === 3 ? 30 : 22
  })
  sheet.eachRow((row, index) => {
    row.eachCell((cell) => {
      cell.alignment = {
        vertical: 'top',
        wrapText: true,
        readingOrder: ar ? 'rtl' : 'ltr',
      }
      if (index === 7) {
        cell.font = { bold: true, color: { argb: 'FFFFFFFF' } }
        cell.fill = {
          type: 'pattern',
          pattern: 'solid',
          fgColor: { argb: 'FF133C4B' },
        }
      }
    })
  })
  sheet.autoFilter = {
    from: { row: 7, column: 1 },
    to: { row: Math.max(7, sheet.rowCount), column: headers.length },
  }
  const bytes = await book.xlsx.writeBuffer()
  return new Uint8Array(bytes as ArrayBuffer)
}
async function fontBase64() {
  const response = await fetch('/fonts/amiri/Amiri-Regular.ttf')
  if (!response.ok) throw new Error('Local Arabic font unavailable')
  const bytes = new Uint8Array(await response.arrayBuffer())
  let value = ''
  for (let i = 0; i < bytes.length; i += 32768)
    value += String.fromCharCode(...bytes.subarray(i, i + 32768))
  return btoa(value)
}
export async function makeRequestPdf(
  row: ReportRow,
  ctx: ExportContext
): Promise<Uint8Array> {
  const body = plainReportBody(row.record, ctx.lang)
  if (body.length > 100000)
    throw new Error(
      ctx.lang === 'ar'
        ? 'نص الطلب أكبر من حد PDF المحلي؛ لم نصدر ملفًا ناقصًا.'
        : 'Request exceeds the local PDF text limit; no incomplete file exported.'
    )
  const { jsPDF } = await import('jspdf')
  const doc = new jsPDF({ unit: 'mm', format: 'a4', compress: true })
  doc.addFileToVFS('Amiri-Regular.ttf', ctx.fontBase64 ?? (await fontBase64()))
  doc.addFont('Amiri-Regular.ttf', 'Amiri', 'normal')
  doc.setFont('Amiri')
  const ar = ctx.lang === 'ar'
  doc.setR2L(false)
  doc.setProperties({
    title: `RFQ ${row.reference || row.id}`,
    subject: `${row.id} | ${ctx.source}`,
    author: 'RFQ Desk',
  })
  const BidiEngine = (
    jsPDF as unknown as {
      __bidiEngine__: new (options: Record<string, boolean>) => {
        doBidiReorder(text: string): string
      }
    }
  ).__bidiEngine__
  const bidi = new BidiEngine({
    isInputVisual: false,
    isOutputVisual: true,
    isOutputRtl: false,
    isSymmetricSwapping: true,
  })
  let y = 20
  const line = (text: string, size = 12) => {
    text = text.replace(
      /\b\d{4}-\d{2}-\d{2}(?:T[\d:.]+(?:Z|[+-][\d:]+))?/g,
      '\u200e$&\u200e'
    )
    doc.setFontSize(size)
    const lines = doc.splitTextToSize(text, 172) as string[]
    for (const part of lines) {
      if (y > 275) {
        doc.addPage()
        y = 20
      }
      const visual = bidi
        .doBidiReorder(doc.processArabic(part))
        .replace(/[\u200e\u200f]/g, '')
      doc.text(visual, ar ? 190 : 20, y, {
        align: ar ? 'right' : 'left',
        isInputVisual: true,
        isOutputVisual: true,
        isInputRtl: false,
        isOutputRtl: false,
        isSymmetricSwapping: true,
      })
      y += size > 15 ? 10 : 7
    }
    y += 2
  }
  line(ar ? 'تقرير طلب — RFQ Desk' : 'Request report — RFQ Desk', 20)
  line(`${ar ? 'المصدر' : 'Source'}: ${ctx.source}`)
  line(`${ar ? 'المرجع' : 'Reference'}: ${row.reference || missing(ctx.lang)}`)
  line(`${ar ? 'معرّف اللوحة' : 'Record ID'}: ${row.id}`)
  line(row.record.title[ctx.lang], 16)
  line(
    `${ar ? 'المنصة' : 'Platform'}: ${row.platform?.name[ctx.lang] ?? missing(ctx.lang)}`
  )
  line(`${ar ? 'القطاع' : 'Sector'}: ${row.sectorName[ctx.lang]}`)
  line(`${ar ? 'المنشأة' : 'Company'}: ${row.record.company[ctx.lang]}`)
  line(
    `${ar ? 'النشر' : 'Published'}: ${row.published ? dayKey(row.published) : missing(ctx.lang)}`
  )
  line(
    `${ar ? 'الموعد النهائي' : 'Deadline'}: ${row.expiry?.toISOString() ?? missing(ctx.lang)}`
  )
  line(
    `${ar ? 'السريان' : 'Validity'}: ${temporalLabels[row.temporal][ctx.lang]} | ${statusLabels[row.record.status][ctx.lang]}`
  )
  line(`${ar ? 'تفاصيل الطلب' : 'Request details'}:`, 14)
  line(body || missing(ctx.lang))
  line(`${ar ? 'الفلاتر' : 'Filters'}: ${ctx.filters}`, 10)
  line(`${ctx.asOf} | ${ctx.timezone}`, 10)
  line(
    ar
      ? 'نص فقط؛ لا يشمل المرفقات أو الصور.'
      : 'Text only; attachments and images are not included.',
    10
  )
  return new Uint8Array(doc.output('arraybuffer'))
}
export function downloadReport(bytes: Uint8Array, name: string, type: string) {
  const url = URL.createObjectURL(
    new Blob([bytes.buffer as ArrayBuffer], { type })
  )
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.append(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 5000)
}
