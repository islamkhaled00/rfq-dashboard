import { useCallback, useEffect, useState } from 'react'
import { Check, Copy, KeyRound, RefreshCw, ShieldOff } from 'lucide-react'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import type { Language } from '../model'
import { adminApi, errorText } from './api'

type ClientRow = {
  id: string
  name: string
  scopes: string[]
  platforms: string[]
  created_at: string
  expires_at: number | null
  revoked: boolean
  last_used: string | null
  rotated_at: string | null
  kind: string
  enabled: boolean
  rate_limit: number
  platform_mode: 'none' | 'selected' | 'all'
}
type UsageRow = { client: string; requests: number; ok: number; failed: number }

const KIND_LABELS: Record<string, { ar: string; en: string }> = {
  owner: { ar: 'المالك', en: 'Owner' },
  engineer: { ar: 'مهندس', en: 'Engineer' },
  chatgpt: { ar: 'ChatGPT', en: 'ChatGPT' },
  hermes: { ar: 'Hermes', en: 'Hermes' },
  employee: { ar: 'موظف', en: 'Employee' },
  reporting: { ar: 'تقارير', en: 'Reporting' },
  platform: { ar: 'منصة', en: 'Platform' },
}

function when(value: string | null, lang: Language) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString(lang === 'ar' ? 'ar-EG' : 'en-GB', {
    dateStyle: 'short',
    timeStyle: 'short',
  })
}

export function ApiKeys({ lang }: { lang: Language }) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [clients, setClients] = useState<ClientRow[]>([])
  const [scopes, setScopes] = useState<string[]>([])
  const [usage, setUsage] = useState<UsageRow[]>([])
  const [targets, setTargets] = useState<string[]>([])
  const [authority, setAuthority] = useState<{
    mode: string
    owner_console_url?: string
  }>({ mode: '' })
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [secret, setSecret] = useState<{ name: string; token: string } | null>(
    null
  )
  const [copied, setCopied] = useState(false)
  const [revokeId, setRevokeId] = useState<string | null>(null)

  const [name, setName] = useState('')
  const [kind, setKind] = useState('engineer')
  const [picked, setPicked] = useState<string[]>(['mcp.access', 'rfq.read'])
  const [pickedPlatforms, setPickedPlatforms] = useState<string[]>([])
  const [mode, setMode] = useState<'none' | 'selected' | 'all'>('none')
  const [expires, setExpires] = useState('')
  const [rateLimit, setRateLimit] = useState('120')
  const [grantId, setGrantId] = useState<string | null>(null)
  const [grantMode, setGrantMode] = useState<'none' | 'selected' | 'all'>('none')
  const [grantTargets, setGrantTargets] = useState<string[]>([])

  const load = useCallback(async (signal?: AbortSignal) => {
    const [clientList, usageList, openapi, status] = await Promise.all([
      adminApi<{ items: ClientRow[]; scopes: string[] }>('/clients', undefined, signal),
      adminApi<{ items: UsageRow[] }>('/usage', undefined, signal),
      adminApi<{ 'x-platform-targets'?: string[]; 'x-owner-console-url'?: string }>(
        '/openapi',
        undefined,
        signal
      ),
      adminApi<{ authorization?: { mode?: string } }>('/status', undefined, signal),
    ])
    setAuthority({
      mode: status.authorization?.mode ?? 'local_development',
      owner_console_url: openapi['x-owner-console-url'] as string | undefined,
    })
    setClients(clientList.items)
    setScopes(clientList.scopes)
    setUsage(usageList.items)
    // Grants are expressed in the server's publication-target namespace, never in
    // whatever an operator typed into the connector registry.
    setTargets(openapi['x-platform-targets'] ?? [])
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

  async function run(id: string, fn: () => Promise<void>) {
    if (busy) return
    setBusy(id)
    setError('')
    setNotice('')
    try {
      await fn()
    } catch (cause) {
      setError(errorText(cause, lang))
    } finally {
      setBusy('')
    }
  }

  function toggle(list: string[], value: string, checked: boolean) {
    return checked ? [...new Set([...list, value])] : list.filter((x) => x !== value)
  }

  function create() {
    const clean = name.trim()
    if (!clean) {
      setError(t('اسم العميل مطلوب.', 'Client name is required.'))
      return
    }
    if (!picked.length) {
      setError(t('اختر نطاقًا واحدًا على الأقل.', 'Pick at least one scope.'))
      return
    }
    if (!picked.includes('mcp.access')) {
      setError(
        t(
          'نطاق mcp.access إلزامي لأي عميل MCP.',
          'The mcp.access scope is required for any MCP client.'
        )
      )
      return
    }
    if (mode === 'selected' && !pickedPlatforms.length) {
      setError(
        t(
          'وضع selected يحتاج منصة واحدة على الأقل. الوضع الافتراضي هو none.',
          'Selected mode needs at least one platform. The default is none.'
        )
      )
      return
    }
    const limit = Number(rateLimit)
    if (!Number.isInteger(limit) || limit < 1 || limit > 100000) {
      setError(t('حد الطلبات يجب أن يكون 1–100000.', 'Rate limit must be 1–100000.'))
      return
    }
    const hours = expires.trim() === '' ? null : Number(expires)
    if (hours !== null && (!Number.isFinite(hours) || hours < 1 || hours > 8760)) {
      setError(
        t('الصلاحية بالساعات بين 1 و8760.', 'Expiry in hours must be between 1 and 8760.')
      )
      return
    }
    void run('create', async () => {
      const created = await adminApi<{ id: string; name: string; token: string }>(
        '/clients',
        {
          name: clean,
          scopes: picked,
          platforms: mode === 'selected' ? pickedPlatforms : [],
          platform_mode: mode,
          expires_in_hours: hours,
          kind,
          rate_limit: limit,
        }
      )
      setSecret({ name: created.name, token: created.token })
      setCopied(false)
      setName('')
      setPicked(['mcp.access', 'rfq.read'])
      setPickedPlatforms([])
      setMode('none')
      setExpires('')
      await load()
      setNotice(
        t(
          'أُنشئ العميل. المفتاح يظهر مرة واحدة فقط — انسخه الآن.',
          'Client created. The secret is shown once — copy it now.'
        )
      )
    })
  }

  function saveGrant(id: string) {
    if (grantMode === 'selected' && !grantTargets.length) {
      setError(
        t(
          'وضع selected يحتاج منصة واحدة على الأقل.',
          'Selected mode needs at least one platform.'
        )
      )
      return
    }
    void run(id, async () => {
      await adminApi(`/clients/${id}/platforms`, {
        platform_mode: grantMode,
        platforms: grantMode === 'selected' ? grantTargets : [],
      })
      setGrantId(null)
      await load()
      setNotice(t('حُدّثت صلاحية المنصات.', 'Platform access updated.'))
    })
  }

  function rotate(id: string) {
    void run(id, async () => {
      const rotated = await adminApi<{ id: string; token: string }>(
        `/clients/${id}/rotate`,
        {}
      )
      setSecret({ name: clients.find((c) => c.id === id)?.name ?? id, token: rotated.token })
      setCopied(false)
      await load()
      setNotice(
        t(
          'أُصدر مفتاح جديد وأُبطل القديم فورًا.',
          'A new secret was issued and the old one is invalid immediately.'
        )
      )
    })
  }

  function revoke(id: string) {
    setRevokeId(null)
    void run(id, async () => {
      await adminApi(`/clients/${id}/revoke`, {})
      await load()
      setNotice(t('أُبطل العميل نهائيًا.', 'Client revoked permanently.'))
    })
  }

  function setEnabled(id: string, enabled: boolean) {
    void run(id, async () => {
      await adminApi(`/clients/${id}/enable`, { enabled })
      await load()
      setNotice(
        enabled
          ? t('أُعيد تمكين العميل.', 'Client enabled.')
          : t('أُوقف العميل مؤقتًا (يمكن إعادة تمكينه).', 'Client disabled (can be re-enabled).')
      )
    })
  }

  if (authority.mode === 'authoritative') {
    // In authoritative mode the Worker is the only source of clients and credentials. The
    // Owner Master is entered on the independent gateway origin, never in this page, so this
    // screen hands the owner over instead of inventing a second, local truth.
    return (
      <section data-testid='admin-api-keys' className='grid gap-4'>
        <div className='grid gap-1'>
          <h2 className='text-xl font-semibold'>{t('مفاتيح الوصول', 'API keys')}</h2>
          <p className='text-muted-foreground text-sm'>
            {t(
              'المصدر المرجعي لهذا النشر هو بوابة المالك المستقلة، وليس قاعدة البيانات المحلية.',
              'The authoritative source for this deployment is the independent owner gateway, not the local database.'
            )}
          </p>
        </div>
        <Card data-testid='keys-authoritative'>
          <CardHeader>
            <CardTitle className='text-base'>
              {t('إدارة الاعتمادات في بوابة المالك', 'Manage credentials at the owner gateway')}
            </CardTitle>
          </CardHeader>
          <CardContent className='grid gap-3'>
            <p className='text-sm'>
              {t(
                'إصدار المفاتيح وتدويرها وإلغاؤها وتغيير النطاقات ومنح المنصات كلها تتم عند أصل بوابة المالك، لأن بيانات المالك لا تُدخل في صفحة يقدّمها هذا التطبيق.',
                'Issuing, rotating and revoking credentials, scopes and platform grants all happen at the owner gateway origin — the Owner Master credential is never entered on a page this application serves.'
              )}
            </p>
            <p className='text-sm'>
              {t(
                'الاعتمادات المحفوظة محليًا لا تُقبل في هذا الوضع ولا تُعرض كمفاتيح صالحة.',
                'Locally stored credentials are not accepted in this mode and are not shown as usable keys.'
              )}
            </p>
            {authority.owner_console_url ? (
              <a
                href={`${authority.owner_console_url}/owner`}
                target='_blank'
                rel='noreferrer noopener'
                className='text-primary text-sm font-medium underline underline-offset-4'
                data-testid='keys-owner-console'
              >
                {t('فتح بوابة المالك', 'Open the owner gateway')}
              </a>
            ) : (
              <span className='text-muted-foreground text-xs'>
                {t('لم يُضبط عنوان البوابة في هذا التشغيل.', 'The gateway URL is not configured in this run.')}
              </span>
            )}
          </CardContent>
        </Card>
      </section>
    )
  }

  return (
    <section data-testid='admin-api-keys' className='grid gap-4'>
      <div className='flex flex-wrap items-start justify-between gap-3'>
        <div className='grid gap-1'>
          <h2 className='text-xl font-semibold'>{t('مفاتيح الوصول', 'API keys')}</h2>
          <p className='text-muted-foreground text-sm'>
            {t(
              'عملاء البوابة ونطاقاتهم وحدودهم. السر يُعرض مرة واحدة ولا يمكن استرجاعه.',
              'Gateway clients, scopes and limits. The secret is shown once and cannot be retrieved.'
            )}
          </p>
        </div>
        <Button
          type='button'
          variant='ghost'
          size='sm'
          data-testid='keys-refresh'
          disabled={loading || !!busy}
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

      <div
        role='status'
        data-testid='keys-local-banner'
        className='rounded-lg border border-amber-500/50 bg-amber-500/10 p-3 text-sm'
      >
        <strong>LOCAL DEVELOPMENT — NOT PRODUCTION CREDENTIALS</strong>
        <span className='block text-xs opacity-80'>
          {t(
            'هذه الاعتمادات محلية للتطوير فقط، ولا يقبلها الـWorker المرجعي.',
            'These credentials are local development only and are not accepted by the authoritative Worker.'
          )}
        </span>
      </div>
      {error && (
        <div
          role='alert'
          data-testid='keys-error'
          className='border-destructive/60 bg-destructive/10 text-destructive rounded-lg border p-3 text-sm'
        >
          {error}
        </div>
      )}
      {notice && (
        <div
          role='status'
          data-testid='keys-notice'
          className='border-border bg-muted/50 rounded-lg border p-3 text-sm'
        >
          {notice}
        </div>
      )}

      {secret && (
        <Card data-testid='keys-secret' className='border-primary/50'>
          <CardHeader>
            <CardTitle className='flex items-center gap-2 text-base'>
              <KeyRound size={16} />
              {t('المفتاح الجديد لـ', 'New secret for')} {secret.name}
            </CardTitle>
          </CardHeader>
          <CardContent className='grid gap-2'>
            <code
              dir='ltr'
              className='bg-muted block overflow-x-auto rounded-md p-2 text-xs'
              data-testid='keys-secret-value'
            >
              {secret.token}
            </code>
            <div className='flex items-center gap-2'>
              <Button
                type='button'
                size='sm'
                variant='outline'
                onClick={() => {
                  void navigator.clipboard
                    .writeText(secret.token)
                    .then(() => setCopied(true))
                    .catch(() =>
                      setError(t('تعذر النسخ التلقائي — انسخ النص يدويًا.', 'Clipboard blocked — copy the text manually.'))
                    )
                }}
              >
                {copied ? <Check size={14} /> : <Copy size={14} />}
                {copied ? t('تم النسخ', 'Copied') : t('نسخ', 'Copy')}
              </Button>
              <Button type='button' size='sm' variant='ghost' onClick={() => setSecret(null)}>
                {t('إخفاء', 'Hide')}
              </Button>
            </div>
            <p className='text-muted-foreground text-xs'>
              {t(
                'لن يظهر هذا السر مرة أخرى. خزّنه في مدير أسرار قبل إغلاق هذه البطاقة.',
                'This secret will not be shown again. Store it in a secret manager before closing this card.'
              )}
            </p>
          </CardContent>
        </Card>
      )}

      <div className='grid gap-4 xl:grid-cols-[1fr_1.2fr]'>
        <Card data-testid='keys-create'>
          <CardHeader>
            <CardTitle className='text-base'>{t('عميل جديد', 'New client')}</CardTitle>
          </CardHeader>
          <CardContent className='grid gap-3'>
            <div className='grid gap-1.5'>
              <Label htmlFor='key-name'>{t('الاسم', 'Name')}</Label>
              <Input
                id='key-name'
                data-testid='keys-name'
                value={name}
                maxLength={80}
                onChange={(event) => setName(event.target.value)}
                placeholder={t('مثال: Hermes — سطح المكتب', 'e.g. Hermes — desktop')}
              />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='key-kind'>{t('النوع', 'Kind')}</Label>
              <Select value={kind} onValueChange={setKind}>
                <SelectTrigger id='key-kind' data-testid='keys-kind'>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {Object.entries(KIND_LABELS).map(([value, label]) => (
                    <SelectItem key={value} value={value}>
                      {label[lang]} ({value})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <fieldset className='grid gap-1.5'>
              <legend className='text-sm font-medium'>{t('النطاقات', 'Scopes')}</legend>
              <div className='grid max-h-44 gap-1 overflow-y-auto rounded-md border p-2 sm:grid-cols-2'>
                {Object.entries(
                  scopes.reduce<Record<string, string[]>>((groups, scope) => {
                    const prefix = scope.split(/[._:]/)[0] || 'other'
                    ;(groups[prefix] ??= []).push(scope)
                    return groups
                  }, {})
                ).map(([prefix, group]) => (
                  <div key={prefix} className='grid gap-1'>
                    <p
                      className='text-muted-foreground text-[11px] font-semibold tracking-wide uppercase'
                      dir='ltr'
                    >
                      {prefix}
                    </p>
                    {group.map((scope) => (
                      <label
                        key={scope}
                        className='flex items-center gap-2 text-xs'
                        dir='ltr'
                      >
                        <Checkbox
                          data-testid={`keys-scope-${scope}`}
                          checked={picked.includes(scope)}
                          onCheckedChange={(checked) =>
                            setPicked((current) =>
                              toggle(current, scope, checked === true)
                            )
                          }
                        />
                        <span>{scope}</span>
                      </label>
                    ))}
                  </div>
                ))}
                {!scopes.length && (
                  <span className='text-muted-foreground text-xs'>
                    {t('لم تُقرأ النطاقات بعد.', 'Scopes not loaded yet.')}
                  </span>
                )}
              </div>
            </fieldset>
            <fieldset className='grid gap-1.5'>
              <legend className='text-sm font-medium'>
                {t('صلاحية المنصات', 'Platform access')}
              </legend>
              <div className='grid gap-1 rounded-md border p-2' data-testid='keys-platform-mode'>
                {(
                  [
                    ['none', t('بلا وصول (الافتراضي)', 'No access (default)')],
                    ['selected', t('منصات محددة', 'Selected platforms')],
                    ['all', t('كل المنصات (منح صريح)', 'All platforms (explicit grant)')],
                  ] as const
                ).map(([value, label]) => (
                  <label key={value} className='flex items-center gap-2 text-xs'>
                    <input
                      type='radio'
                      name='platform-mode'
                      value={value}
                      checked={mode === value}
                      data-testid={`keys-mode-${value}`}
                      onChange={() => setMode(value)}
                    />
                    <span>{label}</span>
                  </label>
                ))}
                {mode === 'selected' && (
                  <div className='mt-1 grid max-h-40 gap-1 overflow-y-auto border-t pt-1'>
                    {targets.map((target) => (
                      <label key={target} className='flex items-center gap-2 text-xs'>
                        <Checkbox
                          checked={pickedPlatforms.includes(target)}
                          data-testid={`keys-platform-${target}`}
                          onCheckedChange={(checked) =>
                            setPickedPlatforms((current) =>
                              toggle(current, target, checked === true)
                            )
                          }
                        />
                        <code dir='ltr'>{target}</code>
                      </label>
                    ))}
                    {!targets.length && (
                      <span className='text-muted-foreground text-xs'>
                        {t('لم تُقرأ المناطق بعد.', 'Targets not loaded yet.')}
                      </span>
                    )}
                  </div>
                )}
                <span className='text-muted-foreground text-[11px]'>
                  {t(
                    'الوصول للمنصات مستقل عن النطاقات: عميل «كل المنصات» يبقى مقيّدًا بنطاقاته.',
                    'Platform access is independent of scopes: an all-platform client is still limited by its scopes.'
                  )}
                </span>
              </div>
            </fieldset>
            <div className='grid gap-3 sm:grid-cols-2'>
              <div className='grid gap-1.5'>
                <Label htmlFor='key-expiry'>
                  {t('الصلاحية (ساعات، فارغ = دائم)', 'Expiry (hours, empty = never)')}
                </Label>
                <Input
                  id='key-expiry'
                  data-testid='keys-expiry'
                  inputMode='numeric'
                  dir='ltr'
                  value={expires}
                  onChange={(event) => setExpires(event.target.value)}
                  placeholder='168'
                />
              </div>
              <div className='grid gap-1.5'>
                <Label htmlFor='key-rate'>{t('حد الطلبات/دقيقة', 'Requests per minute')}</Label>
                <Input
                  id='key-rate'
                  data-testid='keys-rate'
                  inputMode='numeric'
                  dir='ltr'
                  value={rateLimit}
                  onChange={(event) => setRateLimit(event.target.value)}
                />
              </div>
            </div>
            <Button
              type='button'
              data-testid='keys-create-submit'
              disabled={busy === 'create'}
              onClick={create}
            >
              <KeyRound size={15} />
              {busy === 'create' ? t('جارٍ الإنشاء…', 'Creating…') : t('إنشاء مفتاح', 'Create key')}
            </Button>
          </CardContent>
        </Card>

        <div className='grid gap-4'>
          <Card data-testid='keys-list'>
            <CardHeader>
              <CardTitle className='text-base'>
                {t('العملاء الحاليون', 'Current clients')}{' '}
                <span className='text-muted-foreground text-xs'>({clients.length})</span>
              </CardTitle>
            </CardHeader>
            <CardContent>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t('العميل', 'Client')}</TableHead>
                    <TableHead>{t('النطاقات', 'Scopes')}</TableHead>
                    <TableHead>{t('الصلاحية', 'Expiry')}</TableHead>
                    <TableHead>{t('آخر استخدام', 'Last used')}</TableHead>
                    <TableHead>{t('الحالة', 'State')}</TableHead>
                    <TableHead />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {clients.map((client) => {
                    return (
                      <TableRow key={client.id} data-testid={`keys-row-${client.id}`}>
                        <TableCell>
                          <div className='grid'>
                            <span className='text-sm'>{client.name}</span>
                            <code className='text-muted-foreground text-[11px]' dir='ltr'>
                              {client.id}
                            </code>
                            <Badge
                              variant='outline'
                              className='mt-0.5 w-fit text-[10px]'
                              dir='ltr'
                            >
                              {KIND_LABELS[client.kind]?.[lang] ?? client.kind}
                            </Badge>
                            <Badge
                              variant={client.platform_mode === 'all' ? 'secondary' : 'outline'}
                              className='mt-0.5 w-fit text-[10px]'
                              dir='ltr'
                              data-testid={`keys-mode-badge-${client.id}`}
                            >
                              platforms: {client.platform_mode}
                            </Badge>
                            {client.platform_mode === 'selected' && client.platforms.length > 0 && (
                              <span className='text-muted-foreground text-[11px]' dir='ltr'>
                                {client.platforms.join(', ')}
                              </span>
                            )}
                          </div>
                        </TableCell>
                        <TableCell>
                          <div className='flex max-w-40 flex-wrap gap-1'>
                            {client.scopes.slice(0, 3).map((scope) => (
                              <Badge key={scope} variant='outline' className='text-[10px]' dir='ltr'>
                                {scope}
                              </Badge>
                            ))}
                            {client.scopes.length > 3 && (
                              <span className='text-muted-foreground text-[10px]'>
                                +{client.scopes.length - 3}
                              </span>
                            )}
                          </div>
                        </TableCell>
                        <TableCell className='text-xs' dir='ltr'>
                          {client.expires_at
                            ? new Date(client.expires_at * 1000).toLocaleDateString('en-GB')
                            : t('دائم', 'never')}
                        </TableCell>
                        <TableCell className='text-xs' dir='ltr'>
                          {when(client.last_used, lang)}
                        </TableCell>
                        <TableCell>
                          {client.revoked ? (
                            <Badge variant='destructive'>{t('مُبطل', 'revoked')}</Badge>
                          ) : (
                            <Badge variant={client.enabled ? 'secondary' : 'outline'}>
                              {client.enabled ? t('ممكن', 'enabled') : t('موقوف', 'disabled')}
                            </Badge>
                          )}
                        </TableCell>
                        <TableCell>
                          <div className='flex flex-wrap justify-end gap-1'>
                            <Button
                              type='button'
                              size='sm'
                              variant='ghost'
                              data-testid={`keys-rotate-${client.id}`}
                              disabled={!!busy || client.revoked}
                              onClick={() => rotate(client.id)}
                            >
                              <RefreshCw size={13} />
                              {t('تدوير', 'Rotate')}
                            </Button>
                            <Button
                              type='button'
                              size='sm'
                              variant='ghost'
                              disabled={!!busy || client.revoked}
                              onClick={() => setEnabled(client.id, !client.enabled)}
                            >
                              {client.enabled ? t('إيقاف', 'Disable') : t('تمكين', 'Enable')}
                            </Button>
                            <Button
                              type='button'
                              size='sm'
                              variant='ghost'
                              data-testid={`keys-grant-${client.id}`}
                              disabled={!!busy || client.revoked}
                              onClick={() => {
                                setGrantId(grantId === client.id ? null : client.id)
                                setGrantMode(client.platform_mode)
                                setGrantTargets(client.platforms)
                              }}
                            >
                              <KeyRound size={13} />
                              {t('صلاحية المنصات', 'Platform access')}
                            </Button>
                            <Button
                              type='button'
                              size='sm'
                              variant='ghost'
                              data-testid={`keys-revoke-${client.id}`}
                              disabled={!!busy || client.revoked}
                              onClick={() => setRevokeId(client.id)}
                            >
                              <ShieldOff size={13} />
                              {t('إبطال', 'Revoke')}
                            </Button>
                          </div>
                          {grantId === client.id && (
                            <div
                              className='border-border mt-2 grid gap-2 rounded-md border p-2 text-start'
                              data-testid={`keys-grant-editor-${client.id}`}
                            >
                              {(
                                [
                                  ['none', t('بلا وصول', 'No access')],
                                  ['selected', t('منصات محددة', 'Selected')],
                                  ['all', t('كل المنصات', 'All platforms')],
                                ] as const
                              ).map(([value, label]) => (
                                <label key={value} className='flex items-center gap-2 text-[11px]'>
                                  <input
                                    type='radio'
                                    name={`grant-mode-${client.id}`}
                                    value={value}
                                    checked={grantMode === value}
                                    data-testid={`keys-grant-mode-${value}-${client.id}`}
                                    onChange={() => setGrantMode(value)}
                                  />
                                  <span dir='ltr'>{label}</span>
                                </label>
                              ))}
                              {grantMode === 'selected' && (
                                <div className='grid max-h-32 gap-1 overflow-y-auto border-t pt-1'>
                                  {targets.map((target) => (
                                    <label key={target} className='flex items-center gap-2 text-[11px]'>
                                      <Checkbox
                                        checked={grantTargets.includes(target)}
                                        onCheckedChange={(checked) =>
                                          setGrantTargets((current) =>
                                            toggle(current, target, checked === true)
                                          )
                                        }
                                      />
                                      <code dir='ltr'>{target}</code>
                                    </label>
                                  ))}
                                </div>
                              )}
                              <div className='flex justify-end gap-1'>
                                <Button
                                  type='button'
                                  size='sm'
                                  variant='ghost'
                                  onClick={() => setGrantId(null)}
                                >
                                  {t('إلغاء', 'Cancel')}
                                </Button>
                                <Button
                                  type='button'
                                  size='sm'
                                  data-testid={`keys-grant-save-${client.id}`}
                                  disabled={!!busy}
                                  onClick={() => saveGrant(client.id)}
                                >
                                  {t('حفظ', 'Save')}
                                </Button>
                              </div>
                            </div>
                          )}
                        </TableCell>
                      </TableRow>
                    )
                  })}
                  {!clients.length && (
                    <TableRow>
                      <TableCell colSpan={6} className='text-muted-foreground text-sm'>
                        {loading
                          ? t('جارٍ التحميل…', 'Loading…')
                          : t('لا عملاء مسجلين بعد.', 'No clients registered yet.')}
                      </TableCell>
                    </TableRow>
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>

          <Card data-testid='keys-usage'>
            <CardHeader>
              <CardTitle className='text-base'>{t('الاستخدام', 'Usage')}</CardTitle>
            </CardHeader>
            <CardContent>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t('العميل', 'Client')}</TableHead>
                    <TableHead>{t('طلبات', 'Requests')}</TableHead>
                    <TableHead>{t('ناجحة', 'OK')}</TableHead>
                    <TableHead>{t('فاشلة', 'Failed')}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {usage.map((row) => (
                    <TableRow key={row.client}>
                      <TableCell className='text-xs' dir='ltr'>
                        {row.client}
                      </TableCell>
                      <TableCell className='text-xs'>{row.requests}</TableCell>
                      <TableCell className='text-xs'>{row.ok}</TableCell>
                      <TableCell className='text-xs'>{row.failed}</TableCell>
                    </TableRow>
                  ))}
                  {!usage.length && (
                    <TableRow>
                      <TableCell colSpan={4} className='text-muted-foreground text-sm'>
                        {t('لا استخدام مسجل.', 'No usage recorded.')}
                      </TableCell>
                    </TableRow>
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </div>
      </div>

      <AlertDialog open={revokeId !== null} onOpenChange={(open) => !open && setRevokeId(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t('إبطال العميل نهائيًا؟', 'Revoke this client for good?')}</AlertDialogTitle>
            <AlertDialogDescription>
              {t(
                'كل طلب يستخدم هذا المفتاح سيُرفض بعد الإبطال، ولا يمكن التراجع.',
                'Every request using this key will be rejected after revocation, and it cannot be undone.'
              )}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('إلغاء', 'Cancel')}</AlertDialogCancel>
            <AlertDialogAction
              data-testid='keys-revoke-confirm'
              onClick={() => revokeId && revoke(revokeId)}
            >
              {t('إبطال', 'Revoke')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  )
}
