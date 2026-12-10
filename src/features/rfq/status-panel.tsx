import { boardActivity } from './board-events'
import type { CentralEntry, CentralEvent } from './central-api'
import type { Language } from './model'

/** Honest operational snapshot: what arrived, what waits, what actually published. */
export function StatusPanel({
  items,
  events,
  lang,
  connected,
}: {
  items: CentralEntry[]
  events: CentralEvent[]
  lang: Language
  connected: boolean
}) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const { stats } = boardActivity(items, events, lang)
  return (
    <section className='rfq-status-panel' data-testid='status-panel'>
      <h3>{t('حالة التشغيل', 'Operational status')}</h3>
      <p>
        <span data-state={connected ? 'ok' : 'off'}>
          {connected
            ? t('خدمة المراجعة متصلة', 'Review service connected')
            : t('خدمة المراجعة غير متصلة', 'Review service offline')}
        </span>
      </p>
      <div className='rfq-status-grid'>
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
      </div>
      <p className='rfq-status-note'>
        {t(
          'الأرقام من السجل الفعلي؛ لا تُحتسب محاولة نشر كنجاح.',
          'Numbers come from the real record; no attempt counts as success.'
        )}
      </p>
    </section>
  )
}
