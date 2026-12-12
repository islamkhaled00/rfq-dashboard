import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertTriangle, RefreshCw, ShieldCheck } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Switch } from '@/components/ui/switch'
import type { Language } from '../model'
import {
  CONTROL_GROUPS,
  CONTROL_LABELS,
  adminApi,
  errorText,
  type ControlKey,
  type Controls,
} from './api'

export function ControlCenter({ lang }: { lang: Language }) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [controls, setControls] = useState<Controls | null>(null)
  const [loading, setLoading] = useState(true)
  const [pending, setPending] = useState<ControlKey | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [updatedAt, setUpdatedAt] = useState('')
  const inFlight = useRef(false)

  const load = useCallback(
    async (signal?: AbortSignal) => {
      const data = await adminApi<{ controls: Controls }>('/controls', undefined, signal)
      setControls(data.controls)
      setUpdatedAt(new Date().toLocaleTimeString(lang === 'ar' ? 'ar-EG' : 'en-GB'))
    },
    [lang]
  )

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    load(controller.signal)
      .then(() => setError(''))
      .catch((cause) => {
        if (controller.signal.aborted) return
        setControls(null)
        setError(errorText(cause, lang))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [load, lang])

  async function toggle(key: ControlKey, value: boolean) {
    if (inFlight.current) return
    inFlight.current = true
    setPending(key)
    setError('')
    setNotice('')
    try {
      // The write returns the full map, but the checklist requires a re-read:
      // the GET is the source of truth shown on screen.
      await adminApi<Controls>('/controls', { key, value })
      await load()
      const label = CONTROL_LABELS[key][lang]
      setNotice(
        value
          ? t(`تم تشغيل «${label}» — أُعيدت قراءة الحالة من الخادم.`, `“${label}” is on — state re-read from the server.`)
          : t(`تم إيقاف «${label}» — أُعيدت قراءة الحالة من الخادم.`, `“${label}” is off — state re-read from the server.`)
      )
    } catch (cause) {
      setError(errorText(cause, lang))
      // Never leave a stale switch on screen after a failed write.
      try {
        await load()
      } catch {
        setControls(null)
      }
    } finally {
      inFlight.current = false
      setPending(null)
    }
  }

  const blocked = pending !== null || loading

  return (
    <section data-testid='admin-control-center' className='grid gap-4'>
      <div className='flex flex-wrap items-start justify-between gap-3'>
        <div className='grid gap-1'>
          <h2 className='text-xl font-semibold'>
            {t('مركز التحكم', 'Control center')}
          </h2>
          <p className='text-muted-foreground text-sm'>
            {t(
              'مفاتيح المالك الحقيقية: كل تغيير يُحفظ على الخادم ويُقرأ مرة أخرى قبل عرضه.',
              'Real owner switches: every change is written to the server and read back before it is shown.'
            )}
          </p>
        </div>
        <div className='flex items-center gap-2'>
          <Badge variant='outline' data-testid='control-owner-badge'>
            <ShieldCheck size={13} />
            {t('جلسة المالك', 'Owner session')}
          </Badge>
          <Button
            type='button'
            variant='ghost'
            size='sm'
            data-testid='control-refresh'
            disabled={loading || pending !== null}
            onClick={() => {
              setLoading(true)
              setError('')
              load()
                .catch((cause) => {
                  setControls(null)
                  setError(errorText(cause, lang))
                })
                .finally(() => setLoading(false))
            }}
          >
            <RefreshCw size={15} className={loading ? 'animate-spin' : ''} />
            {t('تحديث', 'Refresh')}
          </Button>
        </div>
      </div>

      {controls?.kill_switch && (
        <div
          role='alert'
          data-testid='control-kill-banner'
          className='border-destructive/60 bg-destructive/10 text-destructive flex items-start gap-2 rounded-lg border p-3 text-sm'
        >
          <AlertTriangle size={16} className='mt-0.5 shrink-0' />
          <span>
            {t(
              'القفل الشامل مفعّل: كل العمليات متوقفة الآن. أوقفه فقط بعد التأكد من السبب.',
              'The kill switch is on: all operations are paused. Turn it off only once the cause is understood.'
            )}
          </span>
        </div>
      )}

      {error && (
        <div
          role='alert'
          data-testid='control-error'
          className='border-destructive/60 bg-destructive/10 text-destructive rounded-lg border p-3 text-sm'
        >
          {error}
        </div>
      )}
      {notice && (
        <div
          role='status'
          data-testid='control-notice'
          className='border-border bg-muted/50 rounded-lg border p-3 text-sm'
        >
          {notice}
        </div>
      )}

      {loading && !controls ? (
        <p role='status' className='text-muted-foreground text-sm'>
          {t('جارٍ قراءة المفاتيح من الخادم…', 'Reading switches from the server…')}
        </p>
      ) : controls ? (
        <div className='grid gap-4 lg:grid-cols-2'>
          {CONTROL_GROUPS.map((group) => (
            <Card key={group.id} data-testid={`control-group-${group.id}`}>
              <CardHeader>
                <CardTitle className='text-base'>{group[lang]}</CardTitle>
                <p className='text-muted-foreground text-xs'>{group.note[lang]}</p>
              </CardHeader>
              <CardContent className='grid gap-1'>
                {group.keys.map((key) => {
                  const value = controls[key]
                  const label = CONTROL_LABELS[key][lang]
                  return (
                    <div
                      key={key}
                      data-testid={`control-row-${key}`}
                      className={`flex items-center justify-between gap-3 rounded-md px-2 py-2 ${
                        key === 'kill_switch' || key === 'enable_gateway'
                          ? 'rfq-control-critical'
                          : ''
                      }`}
                    >
                      <div className='grid gap-0.5'>
                        <span className='text-sm font-medium'>{label}</span>
                        <code className='text-muted-foreground text-[11px]' dir='ltr'>
                          {key}
                        </code>
                      </div>
                      <div className='flex items-center gap-2'>
                        <span
                          data-testid={`control-state-${key}`}
                          className={`w-14 text-end text-xs rfq-control-state ${
                            value ? 'is-on' : 'is-off'
                          }`}
                        >
                          {pending === key
                            ? t('يحفظ…', 'saving…')
                            : value
                              ? t('مفعّل', 'on')
                              : t('موقوف', 'off')}
                        </span>
                        <Switch
                          data-testid={`control-switch-${key}`}
                          aria-label={label}
                          checked={value}
                          disabled={blocked}
                          onCheckedChange={(checked) => void toggle(key, checked)}
                        />
                      </div>
                    </div>
                  )
                })}
              </CardContent>
            </Card>
          ))}
        </div>
      ) : (
        <p className='text-muted-foreground text-sm' data-testid='control-empty'>
          {t(
            'لا توجد بيانات من الخادم. صحّح الخطأ أعلاه ثم اضغط تحديث.',
            'No data from the server. Fix the error above, then refresh.'
          )}
        </p>
      )}

      {updatedAt && (
        <p className='text-muted-foreground text-xs' data-testid='control-updated'>
          {t('آخر قراءة:', 'Last read:')} <span dir='ltr'>{updatedAt}</span>
        </p>
      )}
    </section>
  )
}
