import type { ReactNode } from 'react'

import './kpi-card.css'

type NeumorphicKpiCardProps = {
  /** Short label above the value. Uppercased by the style, not by the caller. */
  label: string
  /** The real number. `null`/`undefined` renders the empty state ("—"), never a zero. */
  value: number | string | null | undefined
  /** One line of context. Optional: a card without a note gets no invented trend. */
  note?: string
  /** 20px icon, usually a lucide icon element. */
  icon?: ReactNode
  /** Turns the card into a real navigation control. Omit for a static card. */
  onClick?: () => void
  /** While the data source is still loading: a skeleton value and aria-busy. */
  loading?: boolean
  /** Shown when `value` is null/undefined and no note was supplied. */
  emptyLabel?: string
  /** Number locale, e.g. 'ar-EG' / 'en-US'. Defaults to the document language. */
  locale?: string
  testId?: string
  className?: string
}

function formatValue(value: number | string, locale?: string) {
  if (typeof value === 'number') {
    return value.toLocaleString(locale ?? document.documentElement.lang ?? 'en-US')
  }
  return value
}

/**
 * One KPI card for the whole product. Every dashboard stat renders through this component so
 * dimensions, type scale, padding, shadow depth and the icon container cannot drift again.
 * It never invents a value: an absent number is an explicit empty state.
 */
export function NeumorphicKpiCard({
  label,
  value,
  note,
  icon,
  onClick,
  loading = false,
  emptyLabel,
  locale,
  testId,
  className = '',
}: NeumorphicKpiCardProps) {
  const empty = !loading && (value === null || value === undefined || value === '')
  const content = (
    <>
      <div className='nm-kpi__head'>
        <span className='nm-kpi__label'>{label}</span>
        {icon ? <span className='nm-kpi__icon'>{icon}</span> : null}
      </div>
      {loading ? (
        <strong className='nm-kpi__value is-loading' aria-hidden='true'>
          <span className='nm-kpi__skeleton' />
        </strong>
      ) : (
        <strong className='nm-kpi__value'>{empty ? '—' : formatValue(value!, locale)}</strong>
      )}
      <small className='nm-kpi__note'>{empty ? emptyLabel ?? '' : note}</small>
    </>
  )

  const rootClass = `nm-kpi${empty ? ' is-empty' : ''}${onClick ? ' is-action' : ''} ${className}`.trim()

  if (onClick) {
    return (
      <button
        type='button'
        className={rootClass}
        onClick={onClick}
        data-testid={testId}
        aria-busy={loading || undefined}
        aria-label={empty ? `${label}: —` : `${label}: ${formatValue(value!, locale)}`}
      >
        {content}
      </button>
    )
  }

  return (
    <div className={rootClass} data-testid={testId} aria-busy={loading || undefined}>
      {content}
    </div>
  )
}
