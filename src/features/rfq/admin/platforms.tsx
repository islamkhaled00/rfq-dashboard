import { useCallback, useEffect, useState } from 'react'
import { FlaskConical, Plus, RefreshCw } from 'lucide-react'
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

type Platform = {
  id: string
  name: string
  site_url: string | null
  api_base: string
  auth_method: string
  capabilities: string[]
  enabled: boolean
  status: string
  last_sync: string | null
  last_error: string | null
  created_at: string
}
type OpRow = { at: string; platform: string; op: string; ok: boolean; detail: string }

const CAPABILITIES = [
  'list',
  'read',
  'create',
  'update',
  'approve',
  'publish',
  'unpublish',
  'soft_delete',
  'restore',
  'sectors',
  'attachments',
  'suppliers',
  'customers',
  'quotations',
  'email',
  'sync',
  'export',
]
const AUTH_METHODS = ['oauth2', 'api_key', 'hmac', 'mtls']

export function Platforms({ lang }: { lang: Language }) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [items, setItems] = useState<Platform[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [tested, setTested] = useState<{ id: string; tested: boolean; status: string; detail: string } | null>(null)
  const [ops, setOps] = useState<{ id: string; rows: OpRow[] } | null>(null)

  const [id, setId] = useState('')
  const [name, setName] = useState('')
  const [apiBase, setApiBase] = useState('')
  const [siteUrl, setSiteUrl] = useState('')
  const [authMethod, setAuthMethod] = useState('oauth2')
  const [caps, setCaps] = useState<string[]>(['list', 'read'])

  const load = useCallback(async (signal?: AbortSignal) => {
    const data = await adminApi<{ items: Platform[] }>('/platforms', undefined, signal)
    setItems(data.items)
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

  async function run(key: string, fn: () => Promise<void>) {
    if (busy) return
    setBusy(key)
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

  function create() {
    if (!/^[a-z0-9-]{2,40}$/.test(id.trim())) {
      setError(t('المعرّف حروف لاتينية صغيرة وأرقام وشرطات (2–40).', 'Id must be a 2–40 char lowercase slug.'))
      return
    }
    if (!name.trim()) {
      setError(t('اسم المنصة مطلوب.', 'Platform name is required.'))
      return
    }
    if (!caps.length) {
      setError(t('اختر قدرة واحدة على الأقل.', 'Pick at least one capability.'))
      return
    }
    void run('create', async () => {
      await adminApi<Platform>('/platforms', {
        id: id.trim(),
        name: name.trim(),
        api_base: apiBase.trim(),
        auth_method: authMethod,
        capabilities: caps,
        site_url: siteUrl.trim() || null,
      })
      setName('')
      setId('')
      setApiBase('')
      setSiteUrl('')
      setCaps(['list', 'read'])
      await load()
      setNotice(t('أُضيفت المنصة بحالة never_tested.', 'Platform added with status never_tested.'))
    })
  }

  return (
    <section data-testid='admin-platforms' className='grid gap-4'>
      <div className='flex flex-wrap items-start justify-between gap-3'>
        <div className='grid gap-1'>
          <h2 className='text-xl font-semibold'>{t('المنصات', 'Platforms')}</h2>
          <p className='text-muted-foreground text-sm'>
            {t(
              'سجل الموصلات. «اختبار» لا يدّعي اتصالًا: لا يوجد موصل مثبت في هذه النسخة، والنتيجة تُعرض كما أعادها الخادم.',
              'Connector registry. “Test” never claims a connection: no connector ships in this build, and the result is shown exactly as returned.'
            )}
          </p>
        </div>
        <Button
          type='button'
          variant='ghost'
          size='sm'
          data-testid='platforms-refresh'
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

      {error && (
        <div
          role='alert'
          data-testid='platforms-error'
          className='border-destructive/60 bg-destructive/10 text-destructive rounded-lg border p-3 text-sm'
        >
          {error}
        </div>
      )}
      {notice && (
        <div role='status' data-testid='platforms-notice' className='border-border bg-muted/50 rounded-lg border p-3 text-sm'>
          {notice}
        </div>
      )}

      <div className='grid gap-4 xl:grid-cols-[1.4fr_1fr]'>
        <Card data-testid='platforms-list'>
          <CardHeader>
            <CardTitle className='text-base'>
              {t('المنصات المسجلة', 'Registered platforms')}{' '}
              <span className='text-muted-foreground text-xs'>({items.length})</span>
            </CardTitle>
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t('المنصة', 'Platform')}</TableHead>
                  <TableHead>{t('العنوان', 'API base')}</TableHead>
                  <TableHead>{t('القدرات', 'Capabilities')}</TableHead>
                  <TableHead>{t('الحالة', 'Status')}</TableHead>
                  <TableHead />
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((platform) => (
                  <TableRow key={platform.id} data-testid={`platform-row-${platform.id}`}>
                    <TableCell>
                      <div className='grid'>
                        <span className='text-sm'>{platform.name}</span>
                        <code className='text-muted-foreground text-[11px]' dir='ltr'>
                          {platform.id}
                        </code>
                        <span className='text-muted-foreground text-[11px]' dir='ltr'>
                          {platform.auth_method}
                        </span>
                      </div>
                    </TableCell>
                    <TableCell className='text-[11px]' dir='ltr'>
                      {platform.api_base}
                    </TableCell>
                    <TableCell>
                      <div className='flex max-w-40 flex-wrap gap-1' dir='ltr'>
                        {platform.capabilities.slice(0, 4).map((cap) => (
                          <Badge key={cap} variant='outline' className='text-[10px]'>
                            {cap}
                          </Badge>
                        ))}
                        {platform.capabilities.length > 4 && (
                          <span className='text-muted-foreground text-[10px]'>
                            +{platform.capabilities.length - 4}
                          </span>
                        )}
                      </div>
                    </TableCell>
                    <TableCell>
                      <div className='grid gap-1'>
                        <Badge
                          variant={
                            platform.status === 'never_tested'
                              ? 'outline'
                              : platform.status === 'connected'
                                ? 'secondary'
                                : 'destructive'
                          }
                          data-testid={`platform-status-${platform.id}`}
                        >
                          {platform.status === 'never_tested'
                            ? t('لم تُختبر', 'never tested')
                            : platform.status}
                        </Badge>
                        {!platform.enabled && (
                          <span className='text-muted-foreground text-[10px]'>
                            {t('موقوفة', 'disabled')}
                          </span>
                        )}
                      </div>
                    </TableCell>
                    <TableCell>
                      <div className='flex flex-wrap justify-end gap-1'>
                        <Button
                          type='button'
                          size='sm'
                          variant='ghost'
                          data-testid={`platform-enable-${platform.id}`}
                          disabled={!!busy}
                          onClick={() =>
                            void run(`enable-${platform.id}`, async () => {
                              await adminApi(`/platforms/${platform.id}/enable`, {
                                enabled: !platform.enabled,
                              })
                              await load()
                            })
                          }
                        >
                          {platform.enabled ? t('إيقاف', 'Disable') : t('تمكين', 'Enable')}
                        </Button>
                        <Button
                          type='button'
                          size='sm'
                          variant='ghost'
                          data-testid={`platform-test-${platform.id}`}
                          disabled={!!busy || !platform.enabled}
                          onClick={() =>
                            void run(`test-${platform.id}`, async () => {
                              const result = await adminApi<{
                                id: string
                                tested: boolean
                                status: string
                                detail: string
                              }>(`/platforms/${platform.id}/test`, {})
                              setTested(result)
                              await load()
                            })
                          }
                        >
                          <FlaskConical size={13} />
                          {t('اختبار', 'Test')}
                        </Button>
                        <Button
                          type='button'
                          size='sm'
                          variant='ghost'
                          data-testid={`platform-history-${platform.id}`}
                          disabled={!!busy}
                          onClick={() =>
                            void run(`history-${platform.id}`, async () => {
                              const data = await adminApi<{ items: OpRow[] }>(
                                `/connectors/${platform.id}`
                              )
                              setOps({ id: platform.id, rows: data.items })
                            })
                          }
                        >
                          {t('السجل', 'History')}
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
                {!items.length && (
                  <TableRow>
                    <TableCell colSpan={5} className='text-muted-foreground text-sm'>
                      {loading
                        ? t('جارٍ التحميل…', 'Loading…')
                        : t('لا منصات مسجلة.', 'No platforms registered.')}
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>

            {tested && (
              <div
                data-testid='platform-test-result'
                className='border-border bg-muted/40 mt-3 grid gap-1 rounded-lg border p-3 text-xs'
              >
                <span className='font-medium' dir='ltr'>
                  {tested.id} → tested: {String(tested.tested)}
                </span>
                <span className='text-muted-foreground'>
                  {tested.tested
                    ? t('أُجري اتصال فعلي.', 'A real connection was made.')
                    : t(
                        'لم يُجرَ أي اتصال — لا يوجد موصل مثبت. الحالة ليست «متصل».',
                        'No connection was attempted — no connector is installed. This is not “connected”.'
                      )}
                </span>
                <span className='text-muted-foreground' dir='ltr'>
                  {tested.detail}
                </span>
              </div>
            )}

            {ops && (
              <div data-testid='platform-history' className='mt-3 grid gap-2'>
                <h3 className='text-sm font-medium'>
                  {t('سجل المحاولات', 'Attempt history')} — <code dir='ltr'>{ops.id}</code>
                </h3>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>{t('الوقت', 'Time')}</TableHead>
                      <TableHead>{t('العملية', 'Op')}</TableHead>
                      <TableHead>{t('النتيجة', 'Result')}</TableHead>
                      <TableHead>{t('التفصيل', 'Detail')}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {ops.rows.map((row, index) => (
                      <TableRow key={`${row.at}-${row.op}-${index}`}>
                        <TableCell className='text-[11px]' dir='ltr'>
                          {new Date(row.at).toLocaleString('en-GB')}
                        </TableCell>
                        <TableCell className='text-[11px]' dir='ltr'>
                          {row.op}
                        </TableCell>
                        <TableCell>
                          <Badge variant={row.ok ? 'secondary' : 'destructive'}>
                            {row.ok ? 'ok' : 'fail'}
                          </Badge>
                        </TableCell>
                        <TableCell className='text-[11px]' dir='ltr'>
                          {row.detail}
                        </TableCell>
                      </TableRow>
                    ))}
                    {!ops.rows.length && (
                      <TableRow>
                        <TableCell colSpan={4} className='text-muted-foreground text-sm'>
                          {t('لا محاولات مسجلة لهذه المنصة.', 'No attempts recorded for this platform.')}
                        </TableCell>
                      </TableRow>
                    )}
                  </TableBody>
                </Table>
              </div>
            )}
          </CardContent>
        </Card>

        <Card data-testid='platforms-create'>
          <CardHeader>
            <CardTitle className='text-base'>{t('منصة جديدة', 'New platform')}</CardTitle>
          </CardHeader>
          <CardContent className='grid gap-3'>
            <div className='grid gap-1.5'>
              <Label htmlFor='platform-id'>{t('المعرّف (slug)', 'Id (slug)')}</Label>
              <Input
                id='platform-id'
                data-testid='platform-id'
                dir='ltr'
                value={id}
                onChange={(event) => setId(event.target.value)}
                placeholder='supply-platform'
              />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='platform-name'>{t('الاسم', 'Name')}</Label>
              <Input
                id='platform-name'
                data-testid='platform-name'
                value={name}
                onChange={(event) => setName(event.target.value)}
                maxLength={80}
              />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='platform-api'>{t('عنوان الـAPI (https فقط)', 'API base (HTTPS only)')}</Label>
              <Input
                id='platform-api'
                data-testid='platform-api'
                dir='ltr'
                value={apiBase}
                onChange={(event) => setApiBase(event.target.value)}
                placeholder='https://api.example.com'
              />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='platform-site'>{t('موقع المنصة (اختياري)', 'Site URL (optional)')}</Label>
              <Input
                id='platform-site'
                data-testid='platform-site'
                dir='ltr'
                value={siteUrl}
                onChange={(event) => setSiteUrl(event.target.value)}
                placeholder='https://example.com'
              />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='platform-auth'>{t('طريقة المصادقة', 'Auth method')}</Label>
              <Select value={authMethod} onValueChange={setAuthMethod}>
                <SelectTrigger id='platform-auth' data-testid='platform-auth'>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {AUTH_METHODS.map((method) => (
                    <SelectItem key={method} value={method}>
                      {method}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <fieldset className='grid gap-1.5'>
              <legend className='text-sm font-medium'>{t('القدرات', 'Capabilities')}</legend>
              <div className='grid max-h-40 gap-1 overflow-y-auto rounded-md border p-2 sm:grid-cols-2'>
                {CAPABILITIES.map((capability) => (
                  <label key={capability} className='flex items-center gap-2 text-xs' dir='ltr'>
                    <Checkbox
                      data-testid={`platform-cap-${capability}`}
                      checked={caps.includes(capability)}
                      onCheckedChange={(checked) =>
                        setCaps((current) =>
                          checked === true
                            ? [...new Set([...current, capability])]
                            : current.filter((item) => item !== capability)
                        )
                      }
                    />
                    <span>{capability}</span>
                  </label>
                ))}
              </div>
            </fieldset>
            <Button
              type='button'
              data-testid='platform-create-submit'
              disabled={busy === 'create'}
              onClick={create}
            >
              <Plus size={15} />
              {busy === 'create' ? t('جارٍ الإضافة…', 'Adding…') : t('إضافة منصة', 'Add platform')}
            </Button>
            <p className='text-muted-foreground text-xs'>
              {t(
                'الخادم يرفض أي عنوان غير HTTPS أو مضيف خاص أو منفذ غير 443/8443.',
                'The server rejects non-HTTPS, private hosts and ports other than 443/8443.'
              )}
            </p>
          </CardContent>
        </Card>
      </div>
    </section>
  )
}
