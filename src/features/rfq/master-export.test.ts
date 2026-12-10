import { describe, expect, it } from 'vitest'
import { MASTER_COLUMNS, masterRows, safeCell } from './master-export'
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
