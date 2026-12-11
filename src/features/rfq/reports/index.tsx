import { useMemo, useRef, useState } from 'react'
import {
  BarChart3,
  Download,
  Eye,
  Pencil,
  FileDown,
  RefreshCw,
  Search,
  Unplug,
  X,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { RfqIconAction } from '../icon-action'
import { statusLabels, type Language, type RfqRecord } from '../model'
import { makeReportDemo } from './demo'
import {
  downloadReport,
  makeRequestPdf,
  makeWorkbook,
  type ExportContext,
} from './exports'
import {
  dayKey,
  publishOutcomes,
  defaultReportFilters,
  queryReports,
  reportCountries,
  reportPlatforms,
  summarizeReports,
  temporalLabels,
  toReportRows,
  type ReportFilters,
  type ReportRow,
} from './query'
import './reports-neumorphic.css'

export function PlatformReports({
  records,
  lang,
  initialPlatform = 'all',
  openDocument,
  outcomes = [],
}: {
  records: RfqRecord[]
  lang: Language
  initialPlatform?: string
  outcomes?: { platformId: string; published: boolean }[]
  openDocument: (
    record: RfqRecord,
    mode: 'editor' | 'preview',
    demo: boolean,
    saveDemo?: (title: string, html: string) => void
  ) => void
}) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const delivery = publishOutcomes(outcomes)
  const [demo, setDemo] = useState(false),
    [now, setNow] = useState(() => new Date()),
    [filters, setFilters] = useState(() => ({
      ...defaultReportFilters(now),
      platform: initialPlatform,
      ...(initialPlatform !== 'all' ? { period: 'all' as const } : {}),
    })),
    [page, setPage] = useState(1),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState('')
  const [demoOverrides, setDemoOverrides] = useState<Record<string, RfqRecord>>(
    {}
  )
  const openRow = (row: ReportRow, mode: 'editor' | 'preview') =>
    openDocument(
      row.record,
      mode,
      demo,
      demo
        ? (title, html) =>
            setDemoOverrides((current) => ({
              ...current,
              [row.id]: {
                ...row.record,
                title: { ar: title, en: title },
                html,
              },
            }))
        : undefined
    )
  const lock = useRef(false)
  const all = useMemo(
    () =>
      toReportRows(
        demo
          ? makeReportDemo(now).map((row) => demoOverrides[row.id] ?? row)
          : records,
        now
      ),
    [demo, now, records, demoOverrides]
  )
  const rows = useMemo(() => queryReports(all, filters), [all, filters]),
    counts = summarizeReports(rows)
  const sectors = Array.from(
      new Map(all.map((r) => [r.sector, r.sectorName])).entries()
    ),
    last = Math.max(1, Math.ceil(rows.length / 10)),
    current = Math.min(page, last),
    visible = rows.slice((current - 1) * 10, current * 10)
  const relevant = queryReports(all, { ...filters, period: 'all' }),
    missingDates = relevant.filter(
      (r) => !(filters.basis === 'published' ? r.published : r.expiry)
    ).length
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone
  const update = (key: keyof ReportFilters, value: string) => {
    setFilters((f) => ({
      ...f,
      [key]: value,
      ...(key === 'country' || key === 'kind' ? { platform: 'all' } : {}),
    }))
    setPage(1)
    setMessage('')
  }
  const reset = () => {
    setFilters(defaultReportFilters(now))
    setPage(1)
    setMessage('')
  }
  const platformOptions = reportPlatforms.filter(
    (p) =>
      (filters.country === 'all' || p.country === filters.country) &&
      (filters.kind === 'all' || p.type === filters.kind)
  )
  const filterText = [
    `${t('الفترة', 'Period')}: ${filters.period === 'all' ? t('كل الفترات', 'All dates') : filters.period === 'month' ? filters.month : `${filters.from || '…'} — ${filters.to || '…'}`}`,
    `${t('أساس التاريخ', 'Date basis')}: ${filters.basis === 'published' ? t('النشر', 'Publication') : t('الانتهاء', 'Expiry')}`,
    `${t('الدولة', 'Country')}: ${reportCountries.find((c) => c.id === filters.country)?.[lang] ?? t('الكل', 'All')}`,
    `${t('النوع', 'Type')}: ${filters.kind === 'all' ? t('الكل', 'All') : filters.kind === 'made' ? t('صنع في', 'Made in') : t('مناقصات', 'Tenders')}`,
    `${t('المنصة', 'Platform')}: ${reportPlatforms.find((p) => p.id === filters.platform)?.name[lang] ?? (filters.platform === 'unmapped' ? t('غير مربوط', 'Unmapped') : t('الكل', 'All'))}`,
    `${t('القطاع', 'Sector')}: ${sectors.find(([id]) => id === filters.sector)?.[1][lang] ?? t('الكل', 'All')}`,
    `${t('السريان', 'Validity')}: ${temporalLabels[filters.temporal as keyof typeof temporalLabels]?.[lang] ?? t('الكل', 'All')}`,
    `${t('النشر', 'Publication')}: ${statusLabels[filters.status as keyof typeof statusLabels]?.[lang] ?? t('الكل', 'All')}`,
    `${t('البحث', 'Search')}: ${filters.search || '—'}`,
  ].join(' | ')
  const context: ExportContext = {
    lang,
    source: demo
      ? 'بيانات تجريبية مصطنعة / Synthetic demo'
      : 'سجلات محلية فقط؛ المنصات غير مربوطة / Local records, platforms not connected',
    asOf: now.toISOString(),
    timezone,
    filters: filterText,
  }
  const exportFile = async (row?: ReportRow) => {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    setMessage('')
    try {
      if (row) {
        const bytes = await makeRequestPdf(row, context)
        downloadReport(
          bytes,
          `RFQ-${row.id.replace(/[^A-Za-z0-9_-]/g, '_')}.pdf`,
          'application/pdf'
        )
      } else {
        const bytes = await makeWorkbook(rows, context)
        downloadReport(
          bytes,
          `RFQ-report-${dayKey(now)}.xlsx`,
          'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
      }
      setMessage(
        t(
          'أُنشئ الملف للتنزيل من البيانات والفلاتر الحالية.',
          'File created for download from the current data and filters.'
        )
      )
    } catch (error) {
      setMessage(
        error instanceof Error
          ? error.message
          : t(
              'تعذر التصدير؛ لم نعلن نجاحًا.',
              'Export failed; no success claimed.'
            )
      )
    } finally {
      lock.current = false
      setBusy(false)
    }
  }
  const select = (
    key: keyof ReportFilters,
    ar: string,
    en: string,
    options: { id: string; label: string }[]
  ) => (
    <label>
      <span>{t(ar, en)}</span>
      <select
        data-testid={`report-${key}`}
        value={filters[key]}
        onChange={(e) => update(key, e.target.value)}
      >
        <option value='all'>{t('الكل', 'All')}</option>
        {options.map((o) => (
          <option key={o.id} value={o.id}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  )
  return (
    <section
      className='rp-workspace'
      data-testid='reports-view'
      aria-label={t(
        'إحصائيات وتقارير الطلبات',
        'Request statistics and reports'
      )}
    >
      <div className='rp-source rp-panel'>
        <div>
          <span className='rp-kicker'>
            <BarChart3 size={17} />
            {t('مرصد الطلبات', 'Request observatory')}
          </span>
          <h2>
            {t(
              'كل منصة. كل قطاع. تقرير واحد.',
              'Every platform. Every sector. One report.'
            )}
          </h2>
          <p>
            {t(
              'التقارير تقرأ البيانات فقط؛ لا تغيّر الطلبات أو اعتمادها.',
              'Reporting is read-only; it never changes requests or approvals.'
            )}
          </p>
        </div>
        <div
          className='rp-modes'
          role='group'
          aria-label={t('مصدر التقرير', 'Report data source')}
        >
          <Button
            data-testid='report-live-mode'
            variant={!demo ? 'default' : 'outline'}
            disabled={busy}
            aria-pressed={!demo}
            onClick={() => {
              setDemo(false)
              reset()
            }}
          >
            {t('السجلات الحالية', 'Current records')}
          </Button>
          <Button
            data-testid='report-demo-mode'
            variant={demo ? 'default' : 'outline'}
            disabled={busy}
            aria-pressed={demo}
            onClick={() => {
              setDemo(true)
              reset()
            }}
          >
            {t('تجربة التقرير', 'Try demo data')}
          </Button>
        </div>
      </div>
      <div className={`rp-disclosure ${demo ? 'demo' : ''}`} role='status'>
        <Unplug size={17} />
        <span>
          {demo
            ? t(
                'وضع تجريبي: أعداد وطلبات مصطنعة للاختبار فقط، ولا تُحفظ في سجلاتك.',
                'Demo mode: synthetic requests and counts for testing only; never saved to your records.'
              )
            : t(
                'المنصات غير مربوطة. السجلات القديمة غير المنسوبة لا تُحتسب لدولة أو منصة حقيقية.',
                'Platforms are not connected. Unmapped legacy records are not attributed to a real country or platform.'
              )}
        </span>
      </div>
      <div className='rp-panel'>
        <fieldset disabled={busy} className='rp-fieldset'>
          <div className='rp-filter-head'>
            <strong>{t('حدد نطاق التقرير', 'Define report scope')}</strong>
            <Button
              data-testid='report-reset'
              size='sm'
              variant='ghost'
              onClick={reset}
            >
              <X size={15} />
              {t('إعادة الضبط', 'Reset')}
            </Button>
          </div>
          <div className='rp-filters'>
            <label className='rp-search'>
              <span>
                {t(
                  'البحث بالمرجع أو العنوان أو القطاع',
                  'Search reference, title or sector'
                )}
              </span>
              <div>
                <Search size={16} />
                <input
                  data-testid='report-search'
                  maxLength={256}
                  value={filters.search}
                  onChange={(e) => update('search', e.target.value)}
                  placeholder={t(
                    'مثال: SA-MADE-ELEC-001 أو كهربائي',
                    'Example: SA-MADE-ELEC-001 or electrical'
                  )}
                />
              </div>
            </label>
            {select(
              'country',
              'الدولة',
              'Country',
              reportCountries.map((c) => ({ id: c.id, label: c[lang] }))
            )}
            {select('kind', 'نوع المنصة', 'Platform type', [
              { id: 'made', label: t('صنع في', 'Made in') },
              { id: 'tenders', label: t('مناقصات', 'Tenders') },
            ])}
            {select('platform', 'المنصة', 'Platform', [
              ...platformOptions.map((p) => ({
                id: p.id,
                label: p.name[lang],
              })),
              { id: 'unmapped', label: t('غير مربوط', 'Unmapped') },
            ])}
            {select(
              'sector',
              'القطاع',
              'Sector',
              sectors.map(([id, name]) => ({ id, label: name[lang] }))
            )}
            {select(
              'temporal',
              'السريان',
              'Validity',
              Object.entries(temporalLabels).map(([id, label]) => ({
                id,
                label: label[lang],
              }))
            )}
            {select(
              'status',
              'حالة النشر',
              'Publication status',
              Object.entries(statusLabels).map(([id, label]) => ({
                id,
                label: label[lang],
              }))
            )}
            <label>
              <span>{t('أساس التقرير', 'Date basis')}</span>
              <select
                data-testid='report-basis'
                value={filters.basis}
                onChange={(e) => update('basis', e.target.value)}
              >
                <option value='published'>
                  {t('تاريخ النشر', 'Publication date')}
                </option>
                <option value='expiry'>
                  {t('تاريخ الانتهاء', 'Expiry date')}
                </option>
              </select>
            </label>
            <label>
              <span>{t('الفترة', 'Period')}</span>
              <select
                data-testid='report-period'
                value={filters.period}
                onChange={(e) => update('period', e.target.value)}
              >
                <option value='month'>{t('تقرير شهري', 'Monthly')}</option>
                <option value='range'>{t('فترة مخصصة', 'Custom range')}</option>
                <option value='all'>{t('كل الفترات', 'All dates')}</option>
              </select>
            </label>
            {filters.period === 'month' && (
              <label>
                <span>{t('الشهر', 'Month')}</span>
                <input
                  data-testid='report-month'
                  type='month'
                  value={filters.month}
                  onChange={(e) => update('month', e.target.value)}
                />
              </label>
            )}
            {filters.period === 'range' && (
              <>
                <label>
                  <span>{t('من', 'From')}</span>
                  <input
                    data-testid='report-from'
                    type='date'
                    value={filters.from}
                    onChange={(e) => update('from', e.target.value)}
                  />
                </label>
                <label>
                  <span>{t('إلى', 'To')}</span>
                  <input
                    data-testid='report-to'
                    type='date'
                    value={filters.to}
                    onChange={(e) => update('to', e.target.value)}
                  />
                </label>
              </>
            )}
          </div>
        </fieldset>
        <div className='rp-snapshot'>
          <span>
            {t('لقطة التقرير', 'Report snapshot')}:{' '}
            <bdi>{now.toLocaleString(lang === 'ar' ? 'ar-EG' : 'en-GB')}</bdi> ·{' '}
            <bdi>{timezone}</bdi>
          </span>
          <RfqIconAction
            label={t('تحديث وقت اللقطة محليًا', 'Refresh local snapshot time')}
            variant='ghost'
            disabled={busy}
            onClick={() => setNow(new Date())}
          >
            <RefreshCw size={16} />
          </RfqIconAction>
        </div>
        {filters.period !== 'all' && missingDates > 0 && (
          <p className='rp-note' data-testid='report-missing-dates'>
            {t(
              'مستبعد بسبب غياب التاريخ المختار',
              'Excluded because selected date is missing'
            )}
            : {missingDates}
          </p>
        )}
      </div>
      <div className='rp-metrics'>
        {(
          [
            { key: 'total', ar: 'نشط في السجل', en: 'Active records' },
            { key: 'current', ar: 'ساري', en: 'Current' },
            { key: 'expired', ar: 'منتهي', en: 'Expired' },
            { key: 'closed', ar: 'مغلق', en: 'Closed' },
            { key: 'unknown', ar: 'موعد غير محدد', en: 'Unknown deadline' },
          ] as const
        ).map((item) => (
          <div className={`rp-metric ${item.key}`} key={item.key}>
            <span>{t(item.ar, item.en)}</span>
            <strong data-testid={`report-count-${item.key}`}>
              {counts[item.key]}
            </strong>
            <small>
              {t('ضمن النتائج المفلترة', 'Within filtered results')}
            </small>
          </div>
        ))}
      </div>
      <div className='rp-panel'>
        <div className='rp-section-head'>
          <div>
            <h3>{t('توزيع المنصات حسب القطاع', 'Platforms by sector')}</h3>
            <p>
              {t(
                'اضغط على العدد لتصفية الطلبات. الأعداد تخص الفلاتر الحالية فقط.',
                'Click a count to drill down. Counts use the current filters only.'
              )}
            </p>
          </div>
          <span className='rp-platform-count'>
            {reportPlatforms.length} {t('منصة معرفة', 'defined platforms')}
          </span>
        </div>
        <div
          className='rp-scroll'
          tabIndex={0}
          aria-label={t('جدول المنصات والقطاعات', 'Platform and sector matrix')}
        >
          <table className='rp-matrix'>
            <thead>
              <tr>
                <th>{t('المنصة / المصدر', 'Platform / source')}</th>
                {sectors.map(([id, label]) => (
                  <th key={id}>{label[lang]}</th>
                ))}
                <th>{t('الإجمالي', 'Total')}</th>
              </tr>
            </thead>
            <tbody>
              {reportPlatforms.map((p) => {
                const mapped = all.some((r) => r.platform?.id === p.id)
                return (
                  <tr key={p.id}>
                    <th>
                      <strong>{p.name[lang]}</strong>
                      <small>
                        {demo
                          ? t('بيانات تجربة', 'Synthetic data')
                          : mapped
                            ? t(
                                'سجلات محلية؛ غير مربوط',
                                'Local records; not connected'
                              )
                            : t(
                                'غير مربوط — لا بيانات مستوردة',
                                'Not connected — no imported data'
                              )}
                      </small>
                    </th>
                    {sectors.map(([sector]) => {
                      const n = rows.filter(
                        (r) => r.platform?.id === p.id && r.sector === sector
                      ).length
                      return (
                        <td key={sector}>
                          {mapped ? (
                            <button
                              disabled={busy || !n}
                              data-testid={`matrix-${p.id}-${sector}`}
                              onClick={() => {
                                setFilters((f) => ({
                                  ...f,
                                  platform: p.id,
                                  country: 'all',
                                  kind: 'all',
                                  sector,
                                }))
                                setPage(1)
                              }}
                            >
                              {n}
                            </button>
                          ) : (
                            <span>—</span>
                          )}
                        </td>
                      )
                    })}
                    <td>
                      {mapped
                        ? rows.filter((r) => r.platform?.id === p.id).length
                        : '—'}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>
      {!!delivery.length && (
        <section className='rp-delivery' data-testid='report-delivery'>
          <h3>
            {t('نتائج النشر لكل منصة', 'Publication results per platform')}
          </h3>
          <p className='rp-note'>
            {t(
              'من محاولات النشر المسجلة فقط. المنصات غير المربوطة تظهر «موقوف» ولا تُحتسب منشورة.',
              'From recorded attempts only. Unconnected platforms show as blocked, never published.'
            )}
          </p>
          <ul>
            {delivery.map((row) => (
              <li
                key={row.platformId}
                data-testid={`delivery-${row.platformId}`}
              >
                <b>
                  {reportPlatforms.find((p) => p.id === row.platformId)?.name[
                    lang
                  ] ?? row.platformId}
                </b>
                <span>
                  {t('نُشر', 'Published')} {row.published} ·{' '}
                  {t('موقوف', 'Blocked')} {row.blocked}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <div className='rp-panel'>
        <div className='rp-section-head'>
          <div>
            <h3>
              {t('الطلبات المطابقة', 'Matching requests')}{' '}
              <span data-testid='report-result-count'>{rows.length}</span>
            </h3>
            <p>
              {t(
                'التصدير يشمل كل النتائج، وليس صفحة الجدول الحالية فقط.',
                'Export includes every filtered match, not only the current table page.'
              )}
            </p>
          </div>
          <Button
            data-testid='report-export-excel'
            disabled={busy || !rows.length}
            onClick={() => void exportFile()}
          >
            <Download size={17} />
            {busy
              ? t('جارٍ إنشاء الملف…', 'Creating file…')
              : t('تصدير Excel', 'Export Excel')}
          </Button>
        </div>
        {message && (
          <p role='status' className='rp-export-message'>
            {message}
          </p>
        )}
        {rows.length ? (
          <>
            <div
              className='rp-scroll'
              tabIndex={0}
              aria-label={t('نتائج التقرير', 'Report results')}
            >
              <table className='rp-results'>
                <thead>
                  <tr>
                    <th>{t('المرجع / الطلب', 'Reference / request')}</th>
                    <th>{t('المنصة والقطاع', 'Platform and sector')}</th>
                    <th>{t('النشر / الانتهاء', 'Published / deadline')}</th>
                    <th>{t('الحالة', 'Status')}</th>
                    <th>{t('إجراءات', 'Actions')}</th>
                  </tr>
                </thead>
                <tbody>
                  {visible.map((row) => (
                    <tr key={row.id} data-testid={`report-row-${row.id}`}>
                      <td>
                        <bdi className='rp-reference'>
                          {row.reference ||
                            t('مرجع غير متوفر', 'Reference unavailable')}
                        </bdi>
                        <strong dir='auto'>{row.record.title[lang]}</strong>
                        <small>
                          <bdi>{row.id}</bdi>
                        </small>
                      </td>
                      <td>
                        {row.platform?.name[lang] ?? t('غير مربوط', 'Unmapped')}
                        <small>{row.sectorName[lang]}</small>
                      </td>
                      <td>
                        <bdi>{row.published ? dayKey(row.published) : '—'}</bdi>
                        <small>
                          <bdi>{row.expiry ? dayKey(row.expiry) : '—'}</bdi>
                        </small>
                      </td>
                      <td>
                        <span className={`rp-state ${row.temporal}`}>
                          {temporalLabels[row.temporal][lang]}
                        </span>
                        <small>{statusLabels[row.record.status][lang]}</small>
                      </td>
                      <td>
                        <div className='rp-row-actions'>
                          <RfqIconAction
                            data-testid={`report-preview-${row.id}`}
                            label={t('معاينة الطلب', 'Preview request')}
                            variant='ghost'
                            disabled={busy}
                            onClick={() => openRow(row, 'preview')}
                          >
                            <Eye size={17} />
                          </RfqIconAction>
                          <RfqIconAction
                            data-testid={`report-edit-${row.id}`}
                            label={t(
                              'تعديل في المحرر الأساسي',
                              'Edit in primary editor'
                            )}
                            variant='ghost'
                            disabled={busy}
                            onClick={() => openRow(row, 'editor')}
                          >
                            <Pencil size={17} />
                          </RfqIconAction>
                          <RfqIconAction
                            data-testid={`report-pdf-${row.id}`}
                            label={t('تنزيل PDF للطلب', 'Download request PDF')}
                            variant='ghost'
                            disabled={busy}
                            onClick={() => void exportFile(row)}
                          >
                            <FileDown size={17} />
                          </RfqIconAction>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className='rp-pagination'>
              <Button
                data-testid='report-prev'
                variant='outline'
                disabled={busy || current <= 1}
                onClick={() => setPage(current - 1)}
              >
                {t('السابق', 'Previous')}
              </Button>
              <span>
                {current} / {last}
              </span>
              <Button
                data-testid='report-next'
                variant='outline'
                disabled={busy || current >= last}
                onClick={() => setPage(current + 1)}
              >
                {t('التالي', 'Next')}
              </Button>
            </div>
          </>
        ) : (
          <div className='rp-empty' data-testid='report-empty'>
            <BarChart3 size={30} />
            <h3>{t('لا توجد طلبات مطابقة', 'No matching requests')}</h3>
            <p>
              {t(
                'راجع الفترة أو الفلاتر، أو جرّب البيانات المصطنعة. عدم الربط لا يعني أن المنصة خالية من الطلبات.',
                'Adjust dates/filters or try synthetic data. A disconnected platform is not evidence that it has no requests.'
              )}
            </p>
          </div>
        )}
      </div>
    </section>
  )
}
