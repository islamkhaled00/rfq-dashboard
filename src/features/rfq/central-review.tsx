import { useState } from 'react'
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogCancel,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import {
  centralApiFor,
  eventLabel,
  type CentralEntry,
  type CentralEvent,
} from './central-api'
import { auditRows, exportAuditXlsx } from './central-export'
import { useStrings } from './i18n'
import type { Language, RfqRecord } from './model'
import { reportPlatforms } from './reports/metadata'
import type { RequestType } from './request-type'
import { diffDocuments, diffHtml } from './revision-diff'

export function CentralReview({
  items,
  events,
  lang,
  refresh,
  open,
  connected,
  openSnapshot,
  requestType = 'rfq',
}: {
  items: CentralEntry[]
  events: CentralEvent[]
  lang: Language
  refresh: () => Promise<void>
  open: (id: string) => void
  openSnapshot: (record: RfqRecord) => void
  connected: boolean
  /** Which register's review queue this is; the calls go to its own service routes. */
  requestType?: RequestType
}) {
  const t = (a: string, b: string) => (lang === 'ar' ? a : b)
  const strings = useStrings(lang)
  const [ids, setIds] = useState<string[]>([]),
    [targets, setTargets] = useState<string[]>([]),
    [confirm, setConfirm] = useState<{ id: string; revision: number }[] | null>(
      null
    ),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState('')
  const [history, setHistory] = useState<CentralEntry[]>([])
  const [query, setQuery] = useState('')
  const [pendingOnly, setPendingOnly] = useState(false)
  const [visible, setVisible] = useState(60)
  const [compare, setCompare] = useState<number[]>([])
  const [auditMessage, setAuditMessage] = useState('')
  const pending = items.filter(
    (x) =>
      x.status === 'pending_review' &&
      (!x.record.collection || x.record.collection === 'active')
  )
  const approved = items.filter((x) => x.status === 'approved')
  const rejected = items.filter((x) => x.status === 'rejected')
  const fromAgent = pending.filter((x) => x.actor === 'agent')
  const stamps = items
    .map((x) => x.updated_at)
    .filter(Boolean)
    .sort()
  const latest = stamps[stamps.length - 1]
  const term = query.trim().toLocaleLowerCase()
  const shown = items
    .filter((x) => !pendingOnly || x.status === 'pending_review')
    .filter(
      (x) =>
        !term ||
        [x.id, x.record.title[lang], x.record.reporting?.reference ?? '']
          .join(' ')
          .toLocaleLowerCase()
          .includes(term)
    )
  async function approve() {
    if (!confirm || busy) return
    setBusy(true)
    try {
      await centralApiFor(requestType, 'review', {
        items: confirm,
        targets,
        decision: 'approve',
      })
      await refresh()
      setConfirm(null)
      setIds([])
      setMessage(
        t(
          'حُفظ اعتماد النسخة والمنصات على الخادم. لم يُنفّذ نشر خارجي.',
          'Exact versions/targets approved on server. No external publication executed.'
        )
      )
    } catch (e) {
      setMessage(String(e))
    } finally {
      setBusy(false)
    }
  }
  async function dispatch(item: CentralEntry) {
    setBusy(true)
    try {
      const result = await centralApiFor<CentralEntry>(
        requestType,
        'dispatch',
        {
          id: item.id,
          revision: item.revision,
        }
      )
      await refresh()
      setMessage(
        result.delivery.every((x) => !x.published)
          ? t(
              'النشر موقوف: موصلات المنصات وصلاحياتها لم تُربط بعد. لم ننشر شيئًا.',
              'Publication blocked: platform connectors/permissions are not configured. Nothing published.'
            )
          : t('راجع نتائج كل منصة.', 'Review each platform result.')
      )
    } catch (e) {
      setMessage(String(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className='rfq-central-review' data-testid='central-review'>
      <h2>
        {t(
          'اعتماداتك — نسخ محددة ومنصات محددة',
          'Your approvals — exact versions and targets'
        )}
      </h2>
      <p className='rfq-note'>
        {t(
          'الـAI يعدّل المسودات فقط. كل تعديل يلغي الاعتماد السابق ويظهر في سجل الإشعارات. المنشور على المنصات لا يتغير قبل موافقتك.',
          'AI writes drafts only. Every edit revokes previous approval and creates an event. Published copies do not change before your approval.'
        )}
      </p>
      {!connected && (
        <p role='alert'>
          {t(
            'خدمة المراجعة أو جلسة المالك غير متاحة؛ الاعتماد والنشر محظوران. افتح AI/MCP لإعداد الاتصال.',
            'Review service/owner session unavailable; approval and publishing blocked. Configure AI/MCP.'
          )}
        </p>
      )}
      <div className='rfq-central-summary' data-testid='central-summary'>
        <p>
          <b>{pending.length}</b>{' '}
          {t('بانتظار اعتمادك', 'awaiting your approval')} ·{' '}
          <b>{approved.length}</b>{' '}
          {t('معتمد لم يُنشر', 'approved, unpublished')} ·{' '}
          <b>{rejected.length}</b> {t('مرفوض', 'rejected')} ·{' '}
          {t('الإجمالي', 'total')} <b>{items.length}</b>
        </p>
        <p>
          {t('من الذكاء الاصطناعي', 'From AI')} <b>{fromAgent.length}</b> ·{' '}
          {t('آخر وصول', 'Latest arrival')}{' '}
          <bdi>
            {latest
              ? new Date(latest).toLocaleString(
                  lang === 'ar' ? 'ar-EG' : 'en-GB'
                )
              : '—'}
          </bdi>
        </p>
      </div>
      <div className='rfq-central-filter'>
        <input
          data-testid='central-search'
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={t(
            'ابحث بالمرجع أو العنوان',
            'Search reference or title'
          )}
          aria-label={t('بحث المراجعات', 'Search reviews')}
        />
        <label>
          <input
            type='checkbox'
            data-testid='central-pending-only'
            checked={pendingOnly}
            onChange={(e) => setPendingOnly(e.target.checked)}
          />
          {t('المعلّق فقط', 'Pending only')}
        </label>
        <span>
          {t('ظاهر', 'Showing')} {Math.min(shown.length, visible)}/
          {shown.length}
        </span>
      </div>
      <div className='rfq-central-actions'>
        <Button
          variant='outline'
          data-testid='central-select-all'
          disabled={!connected}
          onClick={() => setIds(pending.map((x) => x.id))}
        >
          {t(
            `تحديد كل المعلّق (${pending.length})`,
            `Select all pending (${pending.length})`
          )}
        </Button>
        <Button variant='outline' onClick={() => setIds([])}>
          {t('إلغاء التحديد', 'Clear selection')}
        </Button>
        <Button
          data-testid='central-review-selected'
          disabled={!connected || busy || !ids.length || !targets.length}
          onClick={() =>
            setConfirm(
              pending
                .filter((x) => ids.includes(x.id))
                .map((x) => ({ id: x.id, revision: x.revision }))
            )
          }
        >
          {t('مراجعة واعتماد المحدد', 'Review and approve selected')}
        </Button>
        <Button
          variant='ghost'
          onClick={() => void refresh().catch((e) => setMessage(String(e)))}
        >
          {t('تحديث المراجعات', 'Refresh reviews')}
        </Button>
        <Button
          variant='outline'
          data-testid='central-audit-export'
          onClick={() =>
            void exportAuditXlsx(auditRows(items, events), lang).then((ok) =>
              setAuditMessage(
                ok
                  ? t(
                      'نُزّل سجل الاعتماد بصيغة Excel.',
                      'Audit log exported as Excel.'
                    )
                  : t('تعذر إنشاء ملف السجل.', 'Audit export failed.')
              )
            )
          }
        >
          {strings('auditExport')}
        </Button>
      </div>
      <details className='rfq-targets' open>
        <summary>
          {t(
            'المنصات المستهدفة ضمن الموافقة',
            'Target platforms bound to approval'
          )}{' '}
          ({targets.length})
        </summary>
        <Button
          size='sm'
          variant='ghost'
          disabled={busy}
          onClick={() => setTargets(reportPlatforms.map((x) => x.id))}
        >
          {t('اختيار كل المنصات', 'Select all platforms')}
        </Button>
        <div>
          {reportPlatforms.map((p) => (
            <label key={p.id}>
              <input
                type='checkbox'
                data-testid={`target-${p.id}`}
                disabled={busy}
                checked={targets.includes(p.id)}
                onChange={(e) =>
                  setTargets((v) =>
                    e.target.checked
                      ? [...v, p.id]
                      : v.filter((x) => x !== p.id)
                  )
                }
              />
              {p.name[lang]}
            </label>
          ))}
        </div>
      </details>
      <div className='rfq-central-rows'>
        {shown.slice(0, visible).map((item) => (
          <article key={item.id} data-testid={`central-item-${item.id}`}>
            <input
              type='checkbox'
              aria-label={`Select ${item.id}`}
              data-testid={`central-select-${item.id}`}
              disabled={
                busy ||
                item.status !== 'pending_review' ||
                item.record.collection === 'deleted' ||
                item.record.collection === 'archived'
              }
              checked={ids.includes(item.id)}
              onChange={(e) =>
                setIds((v) =>
                  e.target.checked
                    ? [...v, item.id]
                    : v.filter((x) => x !== item.id)
                )
              }
            />
            <div>
              <strong>{item.record.title[lang]}</strong>
              <small>
                <bdi>
                  {item.record.reporting?.reference ||
                    item.record.reference ||
                    item.id}
                </bdi>{' '}
                · {t('النسخة', 'Version')} {item.revision} ·{' '}
                {item.status === 'approved'
                  ? t('معتمد — لم يُنشر', 'Approved — not published')
                  : item.status === 'rejected'
                    ? t('مرفوض', 'Rejected')
                    : t('ينتظر اعتمادك', 'Pending your approval')}
              </small>
              <small>
                {item.targets
                  .map(
                    (id) =>
                      reportPlatforms.find((x) => x.id === id)?.name[lang] || id
                  )
                  .join('، ')}
              </small>
            </div>
            <Button variant='outline' onClick={() => open(item.id)}>
              {t('المحرر والمعاينة', 'Editor / preview')}
            </Button>
            <Button
              variant='ghost'
              data-testid={`central-history-${item.id}`}
              onClick={() =>
                void centralApiFor<{ items: CentralEntry[] }>(
                  requestType,
                  'history/' + encodeURIComponent(item.id)
                )
                  .then((d) => setHistory(d.items))
                  .catch((e) => setMessage(String(e)))
              }
            >
              {t('سجل النسخ', 'Revision history')}
            </Button>
            {item.status === 'approved' && (
              <Button
                data-testid={`central-dispatch-${item.id}`}
                disabled={busy || !connected}
                onClick={() => void dispatch(item)}
              >
                {t('فحص تنفيذ النشر المعتمد', 'Check approved distribution')}
              </Button>
            )}
          </article>
        ))}
      </div>
      {shown.length > visible && (
        <Button
          variant='outline'
          data-testid='central-show-more'
          onClick={() => setVisible((v) => v + 120)}
        >
          {t(
            `عرض المزيد (${shown.length - visible})`,
            `Show more (${shown.length - visible})`
          )}
        </Button>
      )}
      {!items.length && (
        <p>
          {t(
            'لا توجد مسودات خادمية بعد. احفظ طلبًا بجلسة مالك متصلة أو أرسله للمراجعة من سجل الطلبات.',
            'No server drafts yet. Save/submit a request with an authenticated owner session.'
          )}
        </p>
      )}
      {message && (
        <p role='status' data-testid='central-message'>
          {message}
        </p>
      )}
      {auditMessage && (
        <p role='status' data-testid='central-audit-message'>
          {auditMessage}
        </p>
      )}
      {!!history.length && (
        <section data-testid='central-history'>
          <h3>
            {t(
              'نسخ المحتوى المحفوظة — آخر 50 نسخة',
              'Saved content revisions — latest 50'
            )}
          </h3>
          <p>
            {t(
              'هذه معاينة قراءة فقط للمحتوى وقت الحفظ؛ ملفات الخادم الثنائية ليست مرفقة بهذه اللقطة.',
              'Read-only content snapshots at save time; historical server file binaries are not included.'
            )}
          </p>
          {history.map((x) => (
            <p key={x.revision}>
              <label className='rfq-diff-pick'>
                <input
                  type='checkbox'
                  data-testid={`compare-${x.revision}`}
                  checked={compare.includes(x.revision)}
                  onChange={(e) =>
                    setCompare((v) =>
                      e.target.checked
                        ? [...v, x.revision].slice(-2)
                        : v.filter((r) => r !== x.revision)
                    )
                  }
                />
                {t('قارن', 'Compare')}
              </label>
              <bdi>{x.id}</bdi> · v{x.revision} · {x.actor}{' '}
              <Button
                variant='outline'
                onClick={() =>
                  openSnapshot({
                    ...x.record,
                    id: 'HIST-' + crypto.randomUUID(),
                  })
                }
              >
                {t('معاينة النسخة', 'Preview revision')}
              </Button>
            </p>
          ))}
        </section>
      )}
      {compare.length === 2 && (
        <section className='rfq-diff' data-testid='central-diff'>
          <h3>
            {t('الفرق بين النسختين', 'Difference between revisions')}{' '}
            <bdi>v{Math.min(...compare)}</bdi> →{' '}
            <bdi>v{Math.max(...compare)}</bdi>
          </h3>
          {(() => {
            const older = history.find(
              (x) => x.revision === Math.min(...compare)
            )
            const newer = history.find(
              (x) => x.revision === Math.max(...compare)
            )
            const a = older?.record.documents?.[lang]
            const b = newer?.record.documents?.[lang]
            if (!a || !b)
              return (
                <p>
                  {t(
                    'النسختان لا تحتويان مستندًا محفوظًا بنفس اللغة؛ لم نقارن حقولًا غير موجودة.',
                    'These revisions have no saved document in this language.'
                  )}
                </p>
              )
            const fields = diffDocuments(a, b)
            const html = diffHtml(a.html, b.html)
            return (
              <>
                {!fields.length &&
                  !html.added.length &&
                  !html.removed.length && (
                    <p data-testid='central-diff-empty'>
                      {t('لا فروق نصية بين النسختين.', 'No text differences.')}
                    </p>
                  )}
                {!!fields.length && (
                  <table data-testid='central-diff-fields'>
                    <thead>
                      <tr>
                        <th>{t('الحقل', 'Field')}</th>
                        <th>{t('قبل', 'Before')}</th>
                        <th>{t('بعد', 'After')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {fields.map((f) => (
                        <tr key={f.field}>
                          <td>{f.field}</td>
                          <td>{f.before || '—'}</td>
                          <td>{f.after || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
                {(!!html.added.length || !!html.removed.length) && (
                  <div className='rfq-diff-blocks'>
                    {html.removed.map((line, i) => (
                      <p key={`r${i}`} data-tone='removed'>
                        − {line}
                      </p>
                    ))}
                    {html.added.map((line, i) => (
                      <p key={`a${i}`} data-tone='added'>
                        + {line}
                      </p>
                    ))}
                  </div>
                )}
              </>
            )
          })()}
        </section>
      )}
      <details className='rfq-central-events'>
        <summary>
          {t(
            'سجل التعديلات والإشعارات — آخر 200 حدث',
            'Revision events and notifications — latest 200'
          )}{' '}
          ({events.length})
        </summary>
        {events.map((e, i) => (
          <p key={i}>
            <bdi>{e.id}</bdi> · {eventLabel(e.action, e.actor, t)} ·{' '}
            {t('نسخة', 'Version')} {e.revision} · {e.actor} · <bdi>{e.at}</bdi>
          </p>
        ))}
      </details>
      <AlertDialog
        open={!!confirm}
        onOpenChange={(v) => {
          if (!v && !busy) setConfirm(null)
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t(
                'تأكيد موافقتك على النسخ والمنصات',
                'Confirm exact versions and platforms'
              )}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t(
                'لا يمتلك الـAI هذه الموافقة. أي تعديل لاحق يلغيها. المنصات الخارجية غير مربوطة؛ الاعتماد لا يدّعي نشرًا.',
                'AI cannot grant this approval. Further edits revoke it. External connectors are not configured; approval does not imply publication.'
              )}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <ul
            className='rfq-central-confirm-list'
            data-testid='central-confirm-list'
          >
            {confirm?.map((x) => (
              <li key={x.id}>
                <bdi>{x.id}</bdi> · v{x.revision}
              </li>
            ))}
          </ul>
          <p>
            {targets
              .map(
                (id) =>
                  reportPlatforms.find((p) => p.id === id)?.name[lang] || id
              )
              .join('، ')}
          </p>
          {message && <p role='alert'>{message}</p>}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy} data-testid='central-cancel'>
              {t('إلغاء', 'Cancel')}
            </AlertDialogCancel>
            <Button
              data-testid='central-confirm'
              disabled={busy}
              onClick={() => void approve()}
            >
              {t(
                'أوافق على المحدد والمنصات أعلاه',
                'I approve these versions and targets'
              )}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  )
}
