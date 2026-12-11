import { useCallback, useEffect, useState } from 'react'
import { Bot, ExternalLink, Plug, RefreshCw } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { BRIDGE } from '../central-api'
import type { Language } from '../model'
import { adminApi, errorText } from './api'

type ClientRow = {
  id: string
  name: string
  kind: string
  enabled: boolean
  revoked: boolean
  scopes: string[]
  platforms: string[]
  last_used: string | null
  rotated_at: string | null
}
type AuditRow = {
  at: string
  client: string
  tool: string
  scope: string
  ok: boolean
  detail: string
  idempotency_key: string | null
}
type OpenApi = {
  info: { title: string; version: string }
  servers: { url: string }[]
  paths: Record<string, { summary: string }>
  'x-mcp-tools': string[]
  'x-scopes': string[]
}

const INTEGRATIONS = [
  {
    kind: 'chatgpt',
    ar: 'ChatGPT',
    en: 'ChatGPT',
    control: 'enable_chatgpt',
    note: {
      ar: 'تطبيق MCP داخل ChatGPT يطلب تفويضًا عبر OAuth. لا يوجد اتصال قبل إصدار رمز حقيقي.',
      en: 'ChatGPT MCP app authorizes through OAuth. Nothing is connected before a real token exists.',
    },
  },
  {
    kind: 'hermes',
    ar: 'Hermes',
    en: 'Hermes',
    control: 'enable_hermes',
    note: {
      ar: 'وكيل Hermes يتصل عبر MCP مع مفتاح عميل من نوع Hermes ونطاق mcp.access.',
      en: 'The Hermes agent connects over MCP with a Hermes-kind client key scoped to mcp.access.',
    },
  },
  {
    kind: 'engineer',
    ar: 'عميل مهندس',
    en: 'Engineer client',
    control: 'enable_mcp',
    note: {
      ar: 'أي عميل برمجي آخر (سكربت، خدمة داخلية) يستخدم نفس نقطة MCP.',
      en: 'Any other programmatic client (script, internal service) using the same MCP endpoint.',
    },
  },
] as const

type State = 'disconnected' | 'authorization_required' | 'connected'

export function Integrations({ lang }: { lang: Language }) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [clients, setClients] = useState<ClientRow[]>([])
  const [audit, setAudit] = useState<AuditRow[]>([])
  const [spec, setSpec] = useState<OpenApi | null>(null)
  const [controls, setControls] = useState<Record<string, boolean>>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async (signal?: AbortSignal) => {
    const [clientList, auditList, openapi, controlMap] = await Promise.all([
      adminApi<{ items: ClientRow[] }>('/clients', undefined, signal),
      adminApi<{ items: AuditRow[] }>('/audit?limit=50', undefined, signal),
      adminApi<OpenApi>('/openapi', undefined, signal),
      adminApi<{ controls: Record<string, boolean> }>('/controls', undefined, signal),
    ])
    setClients(clientList.items)
    setAudit(auditList.items)
    setSpec(openapi)
    setControls(controlMap.controls)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    load(controller.signal)
      .then(() => setError(''))
      .catch((cause) => {
        if (!controller.signal.aborted) setError(errorText(cause, lang))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [load, lang])

  const stateOf = (kind: string): { state: State; evidence: string } => {
    const group = clients.filter((client) => client.kind === kind)
    const live = group.filter((client) => !client.revoked && client.enabled)
    if (!group.length) return { state: 'disconnected', evidence: '' }
    if (!live.length) return { state: 'disconnected', evidence: '' }
    const evidence = audit.find((row) => row.ok && live.some((c) => c.id === row.client))
    if (evidence) return { state: 'connected', evidence: evidence.at }
    return { state: 'authorization_required', evidence: '' }
  }

  const stateLabel: Record<State, { ar: string; en: string }> = {
    disconnected: { ar: 'غير متصل', en: 'Disconnected' },
    authorization_required: { ar: 'بانتظار تفويض', en: 'Authorization required' },
    connected: { ar: 'متصل (بدليل طلب ناجح)', en: 'Connected (successful request evidence)' },
  }

  return (
    <section data-testid='admin-integrations' className='grid gap-4'>
      <div className='flex flex-wrap items-start justify-between gap-3'>
        <div className='grid gap-1'>
          <h2 className='text-xl font-semibold'>{t('التكاملات', 'Integrations')}</h2>
          <p className='text-muted-foreground text-sm'>
            {t(
              'الحالة مشتقة من بيانات حقيقية فقط: وجود عميل، تمكينه، ثم طلب ناجح في سجل التدقيق. لا يوجد «متصل» بالتخمين.',
              'State is derived from real evidence only: a client exists, it is enabled, then a successful audit row. Nothing is marked connected by assumption.'
            )}
          </p>
        </div>
        <Button
          type='button'
          variant='ghost'
          size='sm'
          data-testid='integrations-refresh'
          disabled={loading}
          onClick={() => {
            setLoading(true)
            load()
              .catch((cause) => setError(errorText(cause, lang)))
              .finally(() => setLoading(false))
          }}
        >
          <RefreshCw size={15} className={loading ? 'animate-spin' : ''} />
          {t('تحديث', 'Refresh')}
        </Button>
      </div>

      {error && (
        <div
          role='alert'
          data-testid='integrations-error'
          className='border-destructive/60 bg-destructive/10 text-destructive rounded-lg border p-3 text-sm'
        >
          {error}
        </div>
      )}

      <div className='grid gap-4 lg:grid-cols-3'>
        {INTEGRATIONS.map((integration) => {
          const { state, evidence } = stateOf(integration.kind)
          const controlOff = controls[integration.control] === false
          return (
            <Card key={integration.kind} data-testid={`integration-card-${integration.kind}`}>
              <CardHeader>
                <CardTitle className='flex items-center justify-between gap-2 text-base'>
                  <span className='flex items-center gap-2'>
                    <Bot size={16} />
                    {integration[lang]}
                  </span>
                  <Badge
                    variant={
                      state === 'connected'
                        ? 'secondary'
                        : state === 'disconnected'
                          ? 'outline'
                          : 'default'
                    }
                    data-testid={`integration-state-${integration.kind}`}
                  >
                    {stateLabel[state][lang]}
                  </Badge>
                </CardTitle>
                <p className='text-muted-foreground text-xs'>{integration.note[lang]}</p>
              </CardHeader>
              <CardContent className='grid gap-2 text-xs'>
                <div className='flex items-center justify-between'>
                  <span className='text-muted-foreground'>{t('عملاء مسجلون', 'Registered clients')}</span>
                  <span data-testid={`integration-clients-${integration.kind}`}>
                    {clients.filter((client) => client.kind === integration.kind).length}
                  </span>
                </div>
                <div className='flex items-center justify-between'>
                  <span className='text-muted-foreground'>{t('مفتاح المالك', 'Owner switch')}</span>
                  <Badge variant={controlOff ? 'outline' : 'secondary'} dir='ltr'>
                    {integration.control}={controlOff ? 'off' : 'on'}
                  </Badge>
                </div>
                {evidence && (
                  <div className='flex items-center justify-between'>
                    <span className='text-muted-foreground'>{t('آخر دليل', 'Last evidence')}</span>
                    <span dir='ltr'>{new Date(evidence).toLocaleString('en-GB')}</span>
                  </div>
                )}
                <div className='flex flex-wrap gap-2 pt-1'>
                  <a
                    className='text-primary inline-flex items-center gap-1 underline-offset-2 hover:underline'
                    href={`${BRIDGE}/.well-known/oauth-authorization-server`}
                    target='_blank'
                    rel='noreferrer'
                  >
                    {t('بيانات OAuth', 'OAuth metadata')}
                    <ExternalLink size={11} />
                  </a>
                  <a
                    className='text-primary inline-flex items-center gap-1 underline-offset-2 hover:underline'
                    href={`${BRIDGE}/.well-known/oauth-protected-resource`}
                    target='_blank'
                    rel='noreferrer'
                  >
                    {t('المورد المحمي', 'Protected resource')}
                    <ExternalLink size={11} />
                  </a>
                </div>
              </CardContent>
            </Card>
          )
        })}
      </div>

      <div className='grid gap-4 lg:grid-cols-[1.1fr_1fr]'>
        <Card data-testid='integrations-tools'>
          <CardHeader>
            <CardTitle className='flex items-center gap-2 text-base'>
              <Plug size={16} />
              {t('سجل الأدوات', 'Tool registry')}
              <span className='text-muted-foreground text-xs'>
                ({spec?.['x-mcp-tools']?.length ?? 0})
              </span>
            </CardTitle>
          </CardHeader>
          <CardContent className='grid gap-2'>
            <div className='flex flex-wrap gap-1' dir='ltr'>
              {(spec?.['x-mcp-tools'] ?? []).map((tool) => (
                <Badge key={tool} variant='outline' className='text-[10px]' data-testid='integration-tool'>
                  {tool}
                </Badge>
              ))}
            </div>
            <div className='text-muted-foreground grid gap-1 text-xs'>
              <span dir='ltr'>
                {spec?.info.title ?? '—'} · v{spec?.info.version ?? '—'}
              </span>
              <span dir='ltr'>{spec?.servers?.[0]?.url ?? BRIDGE}</span>
              <span>
                {t('مسارات REST المعلنة:', 'Declared REST paths:')}{' '}
                {Object.keys(spec?.paths ?? {}).length}
              </span>
            </div>
          </CardContent>
        </Card>

        <Card data-testid='integrations-audit'>
          <CardHeader>
            <CardTitle className='text-base'>
              {t('آخر الطلبات', 'Last requests')}{' '}
              <span className='text-muted-foreground text-xs'>({audit.length})</span>
            </CardTitle>
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t('الوقت', 'Time')}</TableHead>
                  <TableHead>{t('العميل', 'Client')}</TableHead>
                  <TableHead>{t('الأداة', 'Tool')}</TableHead>
                  <TableHead>{t('النتيجة', 'Result')}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {audit.slice(0, 12).map((row, index) => (
                  <TableRow key={`${row.at}-${row.tool}-${index}`}>
                    <TableCell className='text-xs' dir='ltr'>
                      {new Date(row.at).toLocaleTimeString('en-GB')}
                    </TableCell>
                    <TableCell className='text-xs' dir='ltr'>
                      {row.client}
                    </TableCell>
                    <TableCell className='text-xs' dir='ltr'>
                      {row.tool}
                    </TableCell>
                    <TableCell>
                      <Badge variant={row.ok ? 'secondary' : 'destructive'}>
                        {row.ok ? 'ok' : 'fail'}
                      </Badge>
                    </TableCell>
                  </TableRow>
                ))}
                {!audit.length && (
                  <TableRow>
                    <TableCell colSpan={4} className='text-muted-foreground text-sm'>
                      {t(
                        'لا طلبات مسجلة بعد — «بانتظار تفويض» هو الوصف الصحيح لحالة كل تكامل جديد.',
                        'No requests yet — “authorization required” is the correct state for every new integration.'
                      )}
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </div>
    </section>
  )
}
