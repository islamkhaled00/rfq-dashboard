import { useCallback, useEffect, useState } from 'react'
import {
  Building2,
  Globe2,
  KeyRound,
  Mail,
  Plug,
  RefreshCw,
  ShieldAlert,
  SlidersHorizontal,
  Table2,
} from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import type { Language } from '../model'
import { adminApi, errorText } from './api'
import { ApiKeys } from './api-keys'
import { ControlCenter } from './control-center'
import { Emails } from './emails'
import { Integrations } from './integrations'
import { Platforms } from './platforms'
import { Quotations } from './quotations'
import { Suppliers } from './suppliers'

const SCREENS = [
  {
    id: 'control-center',
    ar: 'مركز التحكم',
    en: 'Control center',
    icon: SlidersHorizontal,
  },
  { id: 'api-keys', ar: 'مفاتيح الوصول', en: 'API keys', icon: KeyRound },
  { id: 'integrations', ar: 'التكاملات', en: 'Integrations', icon: Plug },
  { id: 'platforms', ar: 'المنصات', en: 'Platforms', icon: Globe2 },
  { id: 'emails', ar: 'البريد', en: 'Email', icon: Mail },
  { id: 'suppliers', ar: 'الموردون', en: 'Suppliers', icon: Building2 },
  { id: 'quotations', ar: 'عروض الأسعار', en: 'Quotations', icon: Table2 },
] as const

type ScreenId = (typeof SCREENS)[number]['id']

function initialScreen(): ScreenId {
  const requested = new URLSearchParams(window.location.search).get('screen')
  return SCREENS.some((screen) => screen.id === requested)
    ? (requested as ScreenId)
    : 'control-center'
}

export function AdminConsole({ lang }: { lang: Language }) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [screen, setScreen] = useState<ScreenId>(initialScreen)
  const [session, setSession] = useState<'checking' | 'owner' | 'locked' | 'offline'>(
    'checking'
  )
  const [error, setError] = useState('')

  const check = useCallback(async (signal?: AbortSignal) => {
    const status = await adminApi<{ service: string; authenticated: boolean }>(
      '/status',
      undefined,
      signal
    )
    if (status.service !== 'rfq-ai-bridge') throw new Error('Unexpected service')
    setSession(status.authenticated ? 'owner' : 'locked')
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setSession('checking')
    check(controller.signal)
      .then(() => setError(''))
      .catch((cause) => {
        if (controller.signal.aborted) return
        setSession('offline')
        setError(errorText(cause, lang))
      })
    return () => controller.abort()
  }, [check, lang])

  if (session !== 'owner') {
    return (
      <section
        data-testid='admin-gate'
        data-state={session}
        className='mx-auto grid max-w-xl gap-3 rounded-lg border p-6'
      >
        <div className='flex items-center gap-2'>
          <ShieldAlert size={18} />
          <h2 className='text-lg font-semibold'>
            {t('شاشات الإدارة تحت جلسة المالك', 'Administration requires an owner session')}
          </h2>
        </div>
        {session === 'checking' ? (
          <p role='status' className='text-sm'>
            {t('جارٍ التحقق من الجلسة…', 'Checking the session…')}
          </p>
        ) : (
          <>
            <p className='text-muted-foreground text-sm'>
              {t(
                'الخادم لا يقبل أي قراءة أو كتابة إدارية بدون جلسة مالك حقيقية؛ لا يوجد وضع تجريبي.',
                'The server accepts no administrative read or write without a real owner session; there is no demo mode.'
              )}
            </p>
            <ol className='text-muted-foreground list-decimal gap-1 ps-5 text-sm'>
              <li>{t('شغّل START-AI-REVIEW.cmd وأبقِ START-PREVIEW.cmd يعمل.', 'Start START-AI-REVIEW.cmd and keep START-PREVIEW.cmd running.')}</li>
              <li>
                {t(
                  'افتح ملف owner-access.html من مجلد بيانات المالك الخاص على جهازك، ثم ارجع هنا.',
                  'Open owner-access.html from your private owner data folder, then come back here.'
                )}
              </li>
            </ol>
          </>
        )}
        {error && (
          <p role='alert' data-testid='admin-gate-error' className='text-destructive text-sm'>
            {error}
          </p>
        )}
        <Button
          type='button'
          size='sm'
          variant='outline'
          data-testid='admin-gate-retry'
          onClick={() => {
            setSession('checking')
            setError('')
            check()
              .catch((cause) => {
                setSession('offline')
                setError(errorText(cause, lang))
              })
          }}
        >
          <RefreshCw size={14} />
          {t('إعادة المحاولة', 'Retry')}
        </Button>
      </section>
    )
  }

  return (
    <section data-testid='admin-console' className='grid min-w-0 gap-4'>
      <div className='flex min-w-0 flex-wrap items-center justify-between gap-3'>
        <div className='rfq-admin-tabs flex min-w-0 flex-wrap items-center gap-1'>
          {SCREENS.map((item) => (
            <Button
              key={item.id}
              type='button'
              size='sm'
              variant={screen === item.id ? 'secondary' : 'ghost'}
              data-testid={`admin-tab-${item.id}`}
              aria-pressed={screen === item.id}
              onClick={() => setScreen(item.id)}
            >
              <item.icon size={15} />
              {item[lang]}
            </Button>
          ))}
        </div>
        <Badge variant='outline' data-testid='admin-session-badge'>
          {t('جلسة مالك مؤكدة', 'Owner session verified')}
        </Badge>
      </div>

      {screen === 'control-center' && <ControlCenter lang={lang} />}
      {screen === 'api-keys' && <ApiKeys lang={lang} />}
      {screen === 'integrations' && <Integrations lang={lang} />}
      {screen === 'platforms' && <Platforms lang={lang} />}
      {screen === 'emails' && <Emails lang={lang} />}
      {screen === 'suppliers' && <Suppliers lang={lang} />}
      {screen === 'quotations' && <Quotations lang={lang} />}
    </section>
  )
}
