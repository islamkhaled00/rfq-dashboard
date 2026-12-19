import { describe, expect, it } from 'vitest'
import { buildRequestWorkbook } from './master-export'
import { fixtures } from './model'

/**
 * The three request reports are downloaded as `.xlsx` from the Export and backup centre. Two
 * properties only show up once the workbook is read back, so they are asserted here rather than
 * against the row arrays:
 *
 * - a deadline the record really carries is a *date value*, so the sheet sorts by time;
 * - a published link is a *hyperlink cell*, so a reader can click it.
 *
 * The browser acceptance run cannot exercise the hyperlink branch: a link only exists when the
 * owner service reports a delivery URL, and the packaged UI served on its own has no owner
 * service. This test is the evidence for that branch.
 */
async function read(kind: 'rfq' | 'supplier' | 'combined', records = fixtures, links = {}) {
  const { default: ExcelJS } = await import('exceljs')
  const book = new ExcelJS.Workbook()
  await book.xlsx.load(await buildRequestWorkbook(kind, records, 'en', links))
  return book.worksheets[0]
}

const supplierRecord = {
  ...structuredClone(fixtures[0]),
  id: 'SR-1',
  request_type: 'supplier_request' as const,
  supplier: {
    company: 'Nile Supply',
    contactPerson: 'Mona Adel',
    email: 'mona@nile.example',
    phone: '+20 100 000 0000',
    whatsapp: '',
    country: 'Egypt',
    website: 'https://nile.example',
    products: 'Industrial pumps',
    relatedRfq: 'RFQ-000123',
  },
}

describe('request report workbooks', () => {
  it('writes a carried deadline as an Excel date value, and keeps "Not provided" as text', async () => {
    const dated = { ...structuredClone(fixtures[0]), expiry: '2026-12-20' }
    const undated = { ...structuredClone(fixtures[1]), expiry: '', documents: undefined }
    const sheet = await read('rfq', [dated, undated])

    const cell = sheet.getRow(2).getCell(4)
    expect(cell.value).toBeInstanceOf(Date)
    expect((cell.value as Date).toISOString().slice(0, 10)).toBe('2026-12-20')
    expect(cell.numFmt).toBe('yyyy-mm-dd')

    expect(sheet.getRow(3).getCell(4).value).toBe('Not provided')
    expect(typeof sheet.getRow(3).getCell(4).value).toBe('string')
  })

  it('exports real values from a flat MCP-created supplier record', async () => {
    const flatRecord = {
      ...structuredClone(fixtures[0]),
      id: 'SR-2',
      request_type: 'supplier_request' as const,
      reference: 'SR-000007',
      company: { ar: 'شركة النيل للتوريد', en: 'Nile Supply' },
      contact: { ar: 'منى عادل', en: 'Mona Adel' },
      location: { ar: 'مصر', en: 'Egypt' },
      products: { ar: 'مضخات صناعية', en: 'Industrial pumps' },
      email: 'mona@nile.example',
      phone: '+20 100 000 0000',
      whatsapp: '+20 100 000 0001',
      website: 'https://nile.example',
      related_rfq: 'RFQ-000123',
      source_platform: 'made-eg',
      received_at: '2026-05-01',
    }
    const sheet = await read('supplier', [flatRecord])
    const row = sheet.getRow(2)
    expect(row.getCell(1).value).toBe('Nile Supply')
    expect(row.getCell(2).value).toBe('Mona Adel')
    expect(row.getCell(3).value).toBe('mona@nile.example')
    expect(row.getCell(4).value).toBe("'+20 100 000 0000")
    expect(row.getCell(5).value).toBe("'+20 100 000 0001")
    expect(row.getCell(6).value).toBe('Egypt')
    expect(row.getCell(7).value).toBe('https://nile.example')
    expect(row.getCell(8).value).toBe('Industrial pumps')
    expect(row.getCell(9).value).toBe('RFQ-000123')
  })

  it('keeps genuinely absent flat fields as "Not provided"', async () => {
    const flatRecord = {
      ...structuredClone(fixtures[0]),
      id: 'SR-3',
      request_type: 'supplier_request' as const,
      reference: 'SR-000008',
      company: { ar: 'شركة', en: 'Bare Supply' },
      contact: { ar: 'شخص', en: 'Bare Person' },
      location: { ar: 'مصر', en: 'Egypt' },
      products: { ar: 'مضخات', en: 'Pumps' },
      email: 'bare@nile.example',
      phone: '+20 100 000 0002',
      whatsapp: '',
      website: '',
      related_rfq: null,
    }
    const sheet = await read('supplier', [flatRecord])
    const row = sheet.getRow(2)
    expect(row.getCell(1).value).toBe('Bare Supply')
    expect(row.getCell(2).value).toBe('Bare Person')
    expect(row.getCell(5).value).toBe('Not provided')
    expect(row.getCell(7).value).toBe('Not provided')
    expect(row.getCell(9).value).toBe('Not provided')
  })

  it('writes the supplier deadline as a date too', async () => {
    const sheet = await read('supplier', [{ ...supplierRecord, expiry: '2027-03-31' }])
    expect(sheet.getRow(2).getCell(12).value).toBeInstanceOf(Date)
    expect((sheet.getRow(2).getCell(12).value as Date).toISOString().slice(0, 10)).toBe('2027-03-31')
  })

  it('does not turn a non-date deadline into a date cell', async () => {
    const sheet = await read('rfq', [{ ...structuredClone(fixtures[0]), expiry: 'end of quarter' }])
    expect(sheet.getRow(2).getCell(4).value).toBe('end of quarter')
  })

  it('writes a real published link as a clickable hyperlink cell', async () => {
    const record = structuredClone(fixtures[0])
    const sheet = await read('rfq', [record], { [record.id]: 'https://example.com/rfq/1' })
    const cell = sheet.getRow(2).getCell(2)
    expect(cell.value).toMatchObject({
      text: 'https://example.com/rfq/1',
      hyperlink: 'https://example.com/rfq/1',
    })
  })

  it('leaves the Link column as plain text when no link exists', async () => {
    const sheet = await read('rfq', [structuredClone(fixtures[0])])
    const cell = sheet.getRow(2).getCell(2)
    expect(cell.value).toBe('Not provided')
    expect(cell.hyperlink).toBeUndefined()
  })
})
