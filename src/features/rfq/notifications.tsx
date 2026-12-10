import { useEffect, useState } from 'react'
import { Bell, CheckCheck, ClipboardCheck, Globe2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { boardActivity, type BoardEvent } from './board-events'
import { eventLabel, type CentralEntry, type CentralEvent } from './central-api'
import { useStrings } from './i18n'
import type { Language } from './model'
import { reportPlatforms } from './reports/metadata'

const SEEN_KEY = 'rfq-notifications-seen-v1'

export function Notifications({
  items,
  events,
  lang,
  connected,
  openApprovals,
  openRequest,
}: {
  items: CentralEntry[]
  events: CentralEvent[]
  lang: Language
  connected: boolean
  openApprovals: () => void
  openRequest: (id: string) => void
}) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const s = useStrings(lang)
  const [open, setOpen] = useState(false)
  const [filter, setFilter] = useState<
    'all' | 'arrivals' | 'review' | 'publish'
  >('all')
  const [seen, setSeen] = useState(() => {
    try {
      return localStorage.getItem(SEEN_KEY) ?? ''
    } catch {
      return ''
    }
  })
  useEffect(() => {
    if (!open) return
    try {
      localStorage.setItem(SEEN_KEY, new Date().toISOString())
    } catch {
      /* seen state is a convenience only; storage failure must not break review */
    }
  }, [open])
  const { events: board, stats } = boardActivity(items, events, lang)
  // Outstanding work: decisions awaiting the owner, or blocked publications.
  const badge = stats.pending || stats.blocked
  const platformName = (id: string) =>
    id === 'unassigned'
      ? t('غير منسوب لمنصة', 'No platform')
      : (reportPlatforms.find((p) => p.id === id)?.name[lang] ?? id)
  const kindText = (e: BoardEvent) =>
    e.kind === 'arrival' || e.kind === 'edit'
      ? eventLabel(
          e.kind === 'arrival' ? 'submitted' : 'edited_approval_revoked',
          e.actor ?? 'owner',
          t
        )
      : e.kind === 'approval'
        ? s('approve')
        : e.kind === 'rejection'
          ? s('reject')
          : e.kind === 'published'
            ? s('published')
            : e.kind === 'blocked'
              ? s('blocked')
              : e.kind === 'deleted'
                ? s('deleted')
                : s('restored')
  const shown = board.filter((e) =>
    filter === 'all'
      ? true
      : filter === 'arrivals'
        ? e.kind === 'arrival'
        : filter === 'review'
          ? e.kind === 'approval' || e.kind === 'rejection' || e.kind === 'edit'
          : e.kind === 'published' || e.kind === 'blocked'
  )
  const stamp = (value: string) => {
    const date = new Date(value)
    return Number.isNaN(date.getTime())
      ? value
      : date.toLocaleString(lang === 'ar' ? 'ar-EG' : 'en-GB')
  }
  return (
    <>
      <Button
        data-testid='notifications-button'
        variant='ghost'
        size='icon'
        className='rfq-notify-trigger'
        onClick={() => setOpen(true)}
        aria-label={t(`الإشعارات (${badge})`, `Notifications (${badge})`)}
      >
        <Bell size={18} aria-hidden='true' />
        {badge > 0 && (
          <b className='rfq-notify-badge' data-testid='notifications-badge'>
            {badge > 999 ? '999+' : badge}
          </b>
        )}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent
          className='rfq-notify-dialog'
          dir={lang === 'ar' ? 'rtl' : 'ltr'}
        >
          <DialogHeader>
            <DialogTitle>
              {t('إشعارات اللوحة', 'Board notifications')}
            </DialogTitle>
            <DialogDescription>
              {connected
                ? t(
                    `${stats.pending} طلب بانتظار اعتمادك، ووصل ${stats.arrivals} طلب، ونُشر ${stats.published} بنجاح.`,
                    `${stats.pending} awaiting your approval, ${stats.arrivals} received, ${stats.published} published successfully.`
                  )
                : t(
                    'خدمة المراجعة أو جلسة المالك غير متاحة؛ لا إشعارات خادمية حقيقية الآن. لا ندّعي وصولًا أو نشرًا لم يحدث.',
                    'Review service or owner session unavailable; no real server notifications now.'
                  )}
            </DialogDescription>
          </DialogHeader>
          <div className='rfq-notify-stats' data-testid='notifications-stats'>
            <span>
              {t('وارد', 'Received')} <b>{stats.arrivals}</b>
            </span>
            <span>
              {t('معلّق', 'Pending')} <b>{stats.pending}</b>
            </span>
            <span data-kind='published'>
              {t('نُشر بنجاح', 'Published')} <b>{stats.published}</b>
            </span>
            <span data-kind='blocked'>
              {t('موقوف', 'Blocked')} <b>{stats.blocked}</b>
            </span>
            <span>
              {t('محذوفات', 'In bin')} <b>{stats.deleted}</b>
            </span>
          </div>
          <p className='rfq-notify-platforms'>
            <Globe2 size={14} aria-hidden='true' />{' '}
            {t('من المنصات:', 'From platforms:')}{' '}
            {stats.platforms.length
              ? stats.platforms
                  .slice(0, 4)
                  .map((p) => `${platformName(p.id)} ${p.count}`)
                  .join(' · ')
              : t('لا وارد بعد', 'Nothing yet')}
          </p>
          <p className='rfq-notify-hint'>
            {t(
              'أرقام النشر من محاولات النشر المسجلة فقط؛ وبما أن الموصلات غير مربوطة فالمنشور ٠ والموقوف يحسب المحاولات.',
              'Publication numbers come only from recorded attempts; with no connector wired, published stays 0.'
            )}
          </p>
          <div className='rfq-notify-tabs'>
            {(
              [
                ['all', t('الكل', 'All')],
                ['arrivals', t('الوارد', 'Arrivals')],
                ['review', t('الاعتماد', 'Review')],
                ['publish', t('النشر', 'Publishing')],
              ] as const
            ).map(([id, label]) => (
              <button
                key={id}
                type='button'
                data-testid={`notifications-filter-${id}`}
                aria-pressed={filter === id}
                onClick={() => setFilter(id)}
              >
                {label}
              </button>
            ))}
          </div>
          {connected && !shown.length && (
            <p data-testid='notifications-empty'>
              {t('لا إشعارات في هذا التصنيف.', 'Nothing in this view.')}
            </p>
          )}
          <ol className='rfq-notify-list' data-testid='notifications-list'>
            {shown.slice(0, 100).map((e) => (
              <li key={e.key}>
                <span
                  className='rfq-notify-dot'
                  data-action={e.kind}
                  aria-hidden='true'
                />
                <div>
                  <strong>
                    {kindText(e)}
                    {(!seen || e.at > seen) && (
                      <i className='rfq-notify-new'>{t('جديد', 'new')}</i>
                    )}
                  </strong>
                  <small>
                    <bdi>{e.id}</bdi>
                    {e.revision ? (
                      <>
                        {' '}
                        · {t('نسخة', 'Version')} {e.revision}
                      </>
                    ) : null}
                    {e.platform ? <> · {platformName(e.platform)}</> : null} ·{' '}
                    <bdi>{stamp(e.at)}</bdi>
                  </small>
                  <button
                    type='button'
                    className='rfq-notify-open'
                    data-testid={`notifications-open-${e.id}`}
                    onClick={() => {
                      setOpen(false)
                      openRequest(e.id)
                    }}
                  >
                    {s('openRequest')}
                  </button>
                </div>
              </li>
            ))}
          </ol>
          <DialogFooter>
            <Button
              variant='ghost'
              data-testid='notifications-mark-read'
              onClick={() => {
                const now = new Date().toISOString()
                try {
                  localStorage.setItem(SEEN_KEY, now)
                } catch {
                  /* badge only clears for this session if storage is blocked */
                }
                setSeen(now)
              }}
            >
              <CheckCheck size={16} /> {t('تعليم الكل كمقروء', 'Mark all read')}
            </Button>
            <Button
              data-testid='notifications-open-approvals'
              onClick={() => {
                setOpen(false)
                openApprovals()
              }}
            >
              <ClipboardCheck size={16} />{' '}
              {t('فتح الاعتمادات', 'Open approvals')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
