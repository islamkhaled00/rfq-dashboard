import type { CentralEntry, CentralEvent } from './central-api'

export type AuditRow = [
  string,
  string,
  string,
  string,
  string,
  string,
  string,
  string,
]

/** One row per recorded decision, joined to the draft it belongs to. */
export function auditRows(
  items: CentralEntry[],
  events: CentralEvent[]
): AuditRow[] {
  const byId = new Map(items.map((item) => [item.id, item]))
  return events
    .filter((event) =>
      ['submitted', 'edited_approval_revoked', 'approve', 'reject'].includes(
        event.action
      )
    )
    .map((event) => {
      const item = byId.get(event.id)
      return [
        event.id,
        String(event.revision),
        item?.status ?? '',
        (item?.targets ?? []).join('|'),
        event.actor,
        item?.updated_at ?? '',
        event.action,
        event.at,
      ] as AuditRow
    })
}

export const auditHeader = [
  'request',
  'revision',
  'status',
  'targets',
  'actor',
  'updated_at',
  'action',
  'action_at',
] as const

export async function exportAuditXlsx(
  rows: AuditRow[],
  lang: 'ar' | 'en'
): Promise<boolean> {
  try {
    const { default: ExcelJS } = await import('exceljs')
    const book = new ExcelJS.Workbook()
    const sheet = book.addWorksheet(
      lang === 'ar' ? 'سجل الاعتماد' : 'Audit log'
    )
    sheet.views = [{ rightToLeft: lang === 'ar' }]
    sheet.addRow([...auditHeader])
    for (const row of rows) sheet.addRow([...row])
    sheet.getRow(1).font = { bold: true }
    const buffer = await book.xlsx.writeBuffer()
    const url = URL.createObjectURL(
      new Blob([buffer], {
        type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      })
    )
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `rfq-audit-${new Date().toISOString().slice(0, 10)}.xlsx`
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(url), 4000)
    return true
  } catch {
    return false
  }
}
