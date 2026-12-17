import { describe, expect, it } from 'vitest'
import {
  buildMasterWorkbook,
  buildRequestWorkbook,
  COMBINED_COLUMNS,
  MASTER_COLUMNS,
  masterRows,
  reportColumns,
  reportRows,
  safeCell,
  SUPPLIER_COLUMNS,
} from './master-export'
import { fixtures } from './model'
import { buildZip, crc32 } from './zip'

describe('master export', () => {
  it('keeps the exact twelve columns in order', () => {
    expect(MASTER_COLUMNS).toEqual([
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
    ])
  })

  it('never invents a link, deadline, email status or supplier count', () => {
    const row = masterRows(
      [
        {
          ...structuredClone(fixtures[0]),
          expiry: '',
          documents: undefined,
          offers: [],
        },
      ],
      'en',
      {}
    )
    expect(row[0][1]).toBe('Not provided')
    expect(row[0][3]).toBe('Not provided')
    expect(row[0][8]).toBe('Not provided')
    expect(row[0][9]).toBe('Not provided')
    expect(row[0][10]).toBe('0')
  })

  it('uses a real published link when one exists', () => {
    const base = structuredClone(fixtures[0])
    const row = masterRows([base], 'en', {
      [base.id]: 'https://example.com/rfq/1',
    })
    expect(row[0][1]).toBe('https://example.com/rfq/1')
  })

  it('neutralises formula injection', () => {
    expect(safeCell('=HYPERLINK("x")')).toBe('\'=HYPERLINK("x")')
    expect(safeCell('+1')).toBe("'+1")
    expect(safeCell('-1')).toBe("'-1")
    expect(safeCell('@cmd')).toBe("'@cmd")
    expect(safeCell('عادي')).toBe('عادي')
  })

  it('carries attachment names and quotation counts', () => {
    const base = structuredClone(fixtures[0])
    const withDoc = {
      ...base,
      offers: [
        { id: 'q1', company: { ar: '', en: '' }, note: { ar: '', en: '' } },
      ],
      documents: {
        en: {
          fields: {},
          html: '<p>x</p>',
          sectors: [],
          attachmentManifest: [
            {
              slot: 1,
              name: 'slot2.zip',
              size: 3,
              type: 'application/zip',
              sha256: 'a'.repeat(64),
            },
          ],
        },
      },
    }
    const row = masterRows(
      [withDoc as unknown as (typeof fixtures)[number]],
      'en'
    )
    expect(row[0][10]).toBe('1')
    expect(row[0][11]).toBe('slot2.zip')
  })
})

describe('supplier and combined reports', () => {
  const supplier = {
    ...structuredClone(fixtures[0]),
    id: 'SR-1',
    request_type: 'supplier_request' as const,
    reference: 'SR-000123',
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

  it('keeps the RFQ report to its twelve unchanged columns', () => {
    expect(reportColumns('rfq')).toEqual(MASTER_COLUMNS)
    expect(reportColumns('rfq')).toHaveLength(12)
    expect(reportColumns('supplier')).toEqual(SUPPLIER_COLUMNS)
    expect(reportColumns('supplier')).toHaveLength(12)
    expect(reportColumns('combined')).toEqual([
      'Request Type',
      ...MASTER_COLUMNS,
    ])
    expect(reportColumns('combined')).toHaveLength(13)
  })

  it('renders the same RFQ rows through the shared report path', () => {
    expect(reportRows('rfq', fixtures, 'en')).toEqual(
      masterRows(fixtures, 'en')
    )
    // A supplier row can never leak into the RFQ report.
    expect(reportRows('rfq', [...fixtures, supplier], 'en')).toEqual(
      masterRows(fixtures, 'en')
    )
  })

  it('writes supplier rows in the supplier column order', () => {
    const rows = reportRows('supplier', [supplier], 'en')
    expect(rows).toHaveLength(1)
    expect(rows[0]).toEqual([
      'Nile Supply',
      'Mona Adel',
      'mona@nile.example',
      "'+20 100 000 0000",
      'Not provided',
      'Egypt',
      'https://nile.example',
      'Industrial pumps',
      'RFQ-000123',
      'SR-000123',
      supplier.status,
      supplier.expiry,
    ])
  })

  it('labels each combined row with its register and honours the Request Type filter', () => {
    const all = reportRows('combined', [...fixtures, supplier], 'en')
    expect(all).toHaveLength(fixtures.length + 1)
    const last = all[all.length - 1]
    expect(last[0]).toBe('Supplier request')
    expect(all[0][0]).toBe('RFQ')
    expect(last).toHaveLength(13)
    expect(
      reportRows(
        'combined',
        [...fixtures, supplier],
        'en',
        {},
        'supplier_request'
      )
    ).toEqual([last])
    expect(
      reportRows('combined', [...fixtures, supplier], 'en', {}, 'rfq')
    ).toHaveLength(fixtures.length)
  })

  it('builds every report through the one workbook builder', async () => {
    const { default: ExcelJS } = await import('exceljs')
    const read = async (kind: 'rfq' | 'supplier' | 'combined') => {
      const buffer = await buildRequestWorkbook(
        kind,
        [...fixtures, supplier],
        'en'
      )
      const book = new ExcelJS.Workbook()
      await book.xlsx.load(buffer)
      const sheet = book.worksheets[0]
      return { sheet, book }
    }
    const rfq = await read('rfq')
    expect(rfq.sheet.name).toBe('RFQ master')
    expect(rfq.sheet.getRow(1).values).toEqual([undefined, ...MASTER_COLUMNS])
    expect(rfq.sheet.columnCount).toBe(12)
    expect(rfq.sheet.rowCount).toBe(fixtures.length + 1)

    const supplierSheet = await read('supplier')
    expect(supplierSheet.sheet.name).toBe('Supplier requests')
    expect(supplierSheet.sheet.getRow(1).values).toEqual([
      undefined,
      ...SUPPLIER_COLUMNS,
    ])

    const combined = await read('combined')
    expect(combined.sheet.name).toBe('All requests')
    expect(combined.sheet.getRow(1).values).toEqual([
      undefined,
      ...COMBINED_COLUMNS,
    ])
    expect(combined.sheet.rowCount).toBe(fixtures.length + 2)
  })

  it('keeps the master workbook entry point on the same twelve columns', async () => {
    const { default: ExcelJS } = await import('exceljs')
    const book = new ExcelJS.Workbook()
    await book.xlsx.load(await buildMasterWorkbook(fixtures, 'en'))
    expect(book.worksheets[0].getRow(1).values).toEqual([
      undefined,
      ...MASTER_COLUMNS,
    ])
  })
})

describe('zip bundle', () => {
  it('writes a valid archive with the expected signatures and CRC', () => {
    const bytes = buildZip([
      { path: 'a.txt', bytes: new TextEncoder().encode('hello') },
    ])
    const view = new DataView(bytes.buffer)
    expect(view.getUint32(0, true)).toBe(0x04034b50)
    expect(new TextDecoder().decode(bytes.slice(30, 35))).toBe('a.txt')
    expect(crc32(new TextEncoder().encode('hello'))).toBe(0x3610a686)
    const end = bytes.length - 22
    expect(view.getUint32(end, true)).toBe(0x06054b50)
    expect(view.getUint16(end + 10, true)).toBe(1)
  })
})
