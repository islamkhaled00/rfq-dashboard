import ExcelJS from 'exceljs'
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs'
import { describe, it, expect } from 'vitest'
import { fixtures } from '../model'
import { makeWorkbook, makeRequestPdf } from './exports'
import { toReportRows } from './query'

const record = {
  ...structuredClone(fixtures[0]),
  id: 'PDF-QA',
  status: 'published' as const,
  title: { ar: '=SUM(1,2)', en: '=SUM(1,2)' },
  reporting: {
    platformId: 'made-sa',
    reference: 'SA-ELEC-42',
    publishedAt: '2026-12-01',
    expiresAt: '2026-12-20',
    sectorId: 'electrical',
  },
}
const row = toReportRows([record], new Date('2026-12-07T10:00:00Z'))[0]
const context = {
  lang: 'ar' as const,
  source: 'تجريبي / Synthetic',
  asOf: '2026-12-07T10:00:00Z',
  timezone: 'UTC',
  filters: 'كل النتائج / All results',
  fontBase64: readFileSync('public/fonts/amiri/Amiri-Regular.ttf').toString(
    'base64'
  ),
}
describe('real report files', () => {
  it('reopens XLSX, exports all matches and keeps formula-like text literal', async () => {
    const bytes = await makeWorkbook(
      Array.from({ length: 23 }, (_, index) => ({
        ...row,
        id: `ROW-${index}`,
      })),
      context
    )
    const workbook = new ExcelJS.Workbook()
    await workbook.xlsx.load(bytes as never)
    const sheet = workbook.worksheets[0]
    expect(sheet.rowCount).toBe(30)
    expect(sheet.getCell('C8').value).toBe('=SUM(1,2)')
    expect(sheet.getCell('A30').value).toBe('ROW-22')
    expect(sheet.views[0].rightToLeft).toBe(true)
    expect(sheet.getCell('A2').value).toContain('Synthetic')
  })
  it('produces a real PDF with embedded font and correct selected identity', async () => {
    const bytes = await makeRequestPdf(row, context)
    mkdirSync('qa/report-exports', { recursive: true })
    writeFileSync('qa/report-exports/unit-ar.pdf', bytes)
    const raw = Buffer.from(bytes).toString('latin1')
    expect(raw.startsWith('%PDF-')).toBe(true)
    expect(raw).toContain('/FontFile2')
    expect(raw).toContain('SA-ELEC-42')
    expect(bytes.length).toBeGreaterThan(1000)
  })
})
