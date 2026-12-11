import { useState } from 'react'
import { Download, FileArchive, FileJson, FileSpreadsheet } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  downloadMasterWorkbook,
  masterRows,
  MASTER_COLUMNS,
} from './master-export'
import type { Language, RfqRecord } from './model'
import { reportPlatforms } from './reports/metadata'
import { buildZip, sha256Hex, type ZipEntry } from './zip'
import './export-center.css'

/**
 * Owner export centre: XLSX master report, CSV, JSON and a checksummed ZIP bundle.
 * Exports never mutate records and never invent a publication link or deadline.
 */
export function ExportCenter({
  records,
  links = {},
  lang,
}: {
  records: RfqRecord[]
  links?: Record<string, string>
  lang: Language
}) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [platform, setPlatform] = useState('all')
  const [sector, setSector] = useState('all')
  const [status, setStatus] = useState('all')
  const [message, setMessage] = useState('')

  const sectors = [
    ...new Set(
      records
        .map((r) => r.sector?.[lang])
        .filter((name): name is string => !!name)
    ),
  ]
  const filtered = records.filter(
    (r) =>
      (platform === 'all' || r.reporting?.platformId === platform) &&
      (sector === 'all' || r.sector?.[lang] === sector) &&
      (status === 'all' || r.status === status)
  )

  const save = (blob: Blob, name: string) => {
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = name
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(url), 4000)
  }

  const exportCsv = () => {
    const rows = masterRows(filtered, lang, links)
    const quote = (value: string) => `"${value.replace(/"/g, '""')}"`
    const header = MASTER_COLUMNS.map(quote).join(',')
    const csv = [header, ...rows.map((row) => row.map(quote).join(','))].join(
      '\n'
    )
    save(
      new Blob(['\uFEFF' + csv], { type: 'text/csv;charset=utf-8' }),
      'RFQ_Master_Report.csv'
    )
    setMessage(
      t(
        'نُزّل CSV بعدد ' + filtered.length + ' طلبًا.',
        `CSV exported for ${filtered.length} request(s).`
      )
    )
  }

  const exportJson = () => {
    const payload = {
      exported_at: new Date().toISOString(),
      count: filtered.length,
      links_included: Object.keys(links).length,
      records: filtered.map((record) => ({
        id: record.id,
        reference: record.reporting?.reference ?? record.reference ?? '',
        platform: record.reporting?.platformId ?? null,
        title: record.title,
        sector: record.sector,
        expiry: record.expiry || null,
        published_url: links[record.id] ?? null,
        attachments: (record.documents?.[lang]?.attachmentManifest ?? []).map(
          (a) => a.name
        ),
      })),
    }
    save(
      new Blob([JSON.stringify(payload, null, 2)], {
        type: 'application/json',
      }),
      'RFQ_Backup.json'
    )
    setMessage(t('نُزّل JSON.', 'JSON exported.'))
  }

  const exportZip = async () => {
    const encoder = new TextEncoder()
    const entries: ZipEntry[] = []
    const json = JSON.stringify({
      count: filtered.length,
      records: filtered.map((r) => r.id),
    })
    entries.push({ path: 'records.json', bytes: encoder.encode(json) })
    entries.push({
      path: 'links.csv',
      bytes: encoder.encode(
        'id,url\n' +
          filtered.map((r) => `${r.id},${links[r.id] ?? ''}`).join('\n')
      ),
    })
    const manifest: { path: string; bytes: number; sha256: string }[] = []
    for (const entry of entries) {
      manifest.push({
        path: entry.path,
        bytes: entry.bytes.length,
        sha256: await sha256Hex(entry.bytes),
      })
    }
    const manifestBytes = encoder.encode(
      JSON.stringify(
        { created_at: new Date().toISOString(), files: manifest },
        null,
        2
      )
    )
    entries.push({ path: 'manifest.json', bytes: manifestBytes })
    entries.push({
      path: 'manifest.sha256',
      bytes: encoder.encode(await sha256Hex(manifestBytes)),
    })
    const archive = buildZip(entries)
    save(
      new Blob([archive.buffer as ArrayBuffer], { type: 'application/zip' }),
      'RFQ_Backup.zip'
    )
    setMessage(
      t(
        'نُزّل ZIP مع بيان وبصمات.',
        'ZIP exported with manifest and checksums.'
      )
    )
  }

  return (
    <section className='rfq-export-center' data-testid='export-center'>
      <div className='rfq-export-head'>
        <h3>
          <Download size={18} aria-hidden='true' />{' '}
          {t('مركز التصدير والنسخ الاحتياطي', 'Export and backup centre')}
        </h3>
        <p>
          {t(
            'يصدّر ما هو مسجّل فقط. الروابط والمواعيد الناقصة تُكتب «Not provided» ولا تُخترع.',
            'Exports what is recorded. Missing links and deadlines are written as “Not provided”.'
          )}
        </p>
      </div>
      <div className='rfq-export-filters'>
        <label>
          {t('المنصة', 'Platform')}
          <select
            data-testid='export-platform'
            value={platform}
            onChange={(e) => setPlatform(e.target.value)}
          >
            <option value='all'>{t('كل المنصات', 'All platforms')}</option>
            {reportPlatforms.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name[lang]}
              </option>
            ))}
          </select>
        </label>
        <label>
          {t('القطاع', 'Sector')}
          <select
            data-testid='export-sector'
            value={sector}
            onChange={(e) => setSector(e.target.value)}
          >
            <option value='all'>{t('كل القطاعات', 'All sectors')}</option>
            {sectors.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label>
          {t('الحالة', 'Status')}
          <select
            data-testid='export-status'
            value={status}
            onChange={(e) => setStatus(e.target.value)}
          >
            {['all', 'draft', 'pending', 'approved', 'published', 'closed'].map(
              (value) => (
                <option key={value} value={value}>
                  {value === 'all' ? t('الكل', 'All') : value}
                </option>
              )
            )}
          </select>
        </label>
        <span className='rfq-export-count' data-testid='export-count'>
          {filtered.length} {t('طلبًا', 'request(s)')}
        </span>
      </div>
      <div className='rfq-export-actions'>
        <Button
          data-testid='export-xlsx'
          onClick={() =>
            void downloadMasterWorkbook(filtered, lang, links).then((ok) =>
              setMessage(
                ok
                  ? t(
                      'نُزّل RFQ_Master_Report.xlsx.',
                      'RFQ_Master_Report.xlsx downloaded.'
                    )
                  : t('تعذر إنشاء الملف.', 'Export failed.')
              )
            )
          }
        >
          <FileSpreadsheet size={16} /> {t('Excel رئيسي', 'Master Excel')}
        </Button>
        <Button variant='outline' data-testid='export-csv' onClick={exportCsv}>
          <FileJson size={16} /> CSV
        </Button>
        <Button
          variant='outline'
          data-testid='export-json'
          onClick={exportJson}
        >
          <FileJson size={16} /> JSON
        </Button>
        <Button
          variant='outline'
          data-testid='export-zip'
          onClick={() => void exportZip()}
        >
          <FileArchive size={16} /> ZIP
        </Button>
      </div>
      {message && (
        <p role='status' data-testid='export-message'>
          {message}
        </p>
      )}
    </section>
  )
}
