import { useCallback, useEffect, useState } from 'react'
import { MailPlus, RefreshCw, Send } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Textarea } from '@/components/ui/textarea'
import type { Language } from '../model'
import { adminApi, errorText } from './api'

type EmailEvent = {
  at: string
  event: string
  actor?: string
  error?: string | null
  provider?: string
  provider_id?: string | null
}
type EmailRow = {
  id: string
  rfq_id: string
  state: string
  subject: string
  body: string
  recipients: string[]
  created_at: string
  updated_at: string
  provider: string | null
  provider_id: string | null
  error: string | null
  events: EmailEvent[]
}

// Mirrors mailer.ALLOWED on the server; the server stays the authority and its
// 409 invalid_transition is shown verbatim if the two ever disagree.
const ACTIONS: Record<string, { action: string; ar: string; en: string }[]> = {
  draft: [{ action: 'submit', ar: 'إرسال للاعتماد', en: 'Submit' }],
  pending_approval: [
    { action: 'approve', ar: 'اعتماد', en: 'Approve' },
    { action: 'hold', ar: 'تعليق', en: 'Hold' },
  ],
  approved: [{ action: 'queue', ar: 'في الطابور', en: 'Queue' }],
  queued: [{ action: 'send', ar: 'إرسال الآن', en: 'Send now' }],
  held: [{ action: 'queue', ar: 'إعادة للطابور', en: 'Re-queue' }],
  failed: [{ action: 'queue', ar: 'إعادة المحاولة', en: 'Retry' }],
  sent: [{ action: 'deliver', ar: 'تأكيد التسليم', en: 'Mark delivered' }],
}
const CANCELLABLE = ['draft', 'pending_approval', 'approved', 'queued', 'held', 'failed']

export function Emails({ lang }: { lang: Language }) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [items, setItems] = useState<EmailRow[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [open, setOpen] = useState<EmailRow | null>(null)

  const [rfqId, setRfqId] = useState('')
  const [subject, setSubject] = useState('')
  const [body, setBody] = useState('')
  const [recipients, setRecipients] = useState('')

  const load = useCallback(async (signal?: AbortSignal) => {
    const data = await adminApi<{ items: EmailRow[] }>('/emails', undefined, signal)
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
    const list = recipients
      .split(/[,\s]+/)
      .map((value) => value.trim())
      .filter(Boolean)
    if (!rfqId.trim() || !subject.trim() || !body.trim() || !list.length) {
      setError(t('كل الحقول مطلوبة، ومستلم واحد على الأقل.', 'All fields are required, with at least one recipient.'))
      return
    }
    void run('create', async () => {
      const created = await adminApi<EmailRow>('/emails', {
        rfq_id: rfqId.trim(),
        subject: subject.trim(),
        body: body.trim(),
        recipients: list,
      })
      setSubject('')
      setBody('')
      setRecipients('')
      setOpen(created)
      await load()
      setNotice(t('أُنشئت الرسالة كمسودة.', 'Message created as a draft.'))
    })
  }

  function act(email: EmailRow, action: string) {
    void run(`${email.id}-${action}`, async () => {
      const path = action === 'send' ? `/emails/${email.id}/send` : `/emails/${email.id}/${action}`
      const updated = await adminApi<EmailRow>(path, {})
      setOpen(updated)
      await load()
      setNotice(t(`الحالة الآن: ${updated.state}`, `State is now ${updated.state}`))
    })
  }

  return (
    <section data-testid='admin-emails' className='grid gap-4'>
      <div className='flex flex-wrap items-start justify-between gap-3'>
        <div className='grid gap-1'>
          <h2 className='text-xl font-semibold'>{t('البريد', 'Email')}</h2>
          <p className='text-muted-foreground text-sm'>
            {t(
              'محرك بريد بمسوّدة واعتماد وطابور وإرسال. الحالات والأحداث تعرض كما يخزنها المحرك.',
              'Draft → approval → queue → send. States and events are shown exactly as the engine stores them.'
            )}
          </p>
        </div>
        <Button
          type='button'
          variant='ghost'
          size='sm'
          data-testid='emails-refresh'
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
        <div role='alert' data-testid='emails-error' className='border-destructive/60 bg-destructive/10 text-destructive rounded-lg border p-3 text-sm'>
          {error}
        </div>
      )}
      {notice && (
        <div role='status' data-testid='emails-notice' className='border-border bg-muted/50 rounded-lg border p-3 text-sm'>
          {notice}
        </div>
      )}

      <div className='grid gap-4 xl:grid-cols-[1.4fr_1fr]'>
        <Card data-testid='emails-list'>
          <CardHeader>
            <CardTitle className='text-base'>
              {t('الرسائل', 'Messages')} <span className='text-muted-foreground text-xs'>({items.length})</span>
            </CardTitle>
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t('الطلب', 'RFQ')}</TableHead>
                  <TableHead>{t('الموضوع', 'Subject')}</TableHead>
                  <TableHead>{t('الحالة', 'State')}</TableHead>
                  <TableHead>{t('مستلمون', 'To')}</TableHead>
                  <TableHead />
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((email) => (
                  <TableRow key={email.id} data-testid={`email-row-${email.id}`}>
                    <TableCell className='text-xs' dir='ltr'>
                      {email.rfq_id}
                    </TableCell>
                    <TableCell className='max-w-52 truncate text-sm' title={email.subject}>
                      {email.subject}
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={
                          email.state === 'failed'
                            ? 'destructive'
                            : ['sent', 'delivered'].includes(email.state)
                              ? 'secondary'
                              : 'outline'
                        }
                        data-testid={`email-state-${email.id}`}
                      >
                        {email.state}
                      </Badge>
                    </TableCell>
                    <TableCell className='text-xs'>{email.recipients.length}</TableCell>
                    <TableCell>
                      <div className='flex flex-wrap justify-end gap-1'>
                        {(ACTIONS[email.state] ?? []).map((option) => (
                          <Button
                            key={option.action}
                            type='button'
                            size='sm'
                            variant='ghost'
                            data-testid={`email-${option.action}-${email.id}`}
                            disabled={!!busy}
                            onClick={() => act(email, option.action)}
                          >
                            {option[lang]}
                          </Button>
                        ))}
                        {CANCELLABLE.includes(email.state) && (
                          <Button
                            type='button'
                            size='sm'
                            variant='ghost'
                            disabled={!!busy}
                            onClick={() => act(email, 'cancel')}
                          >
                            {t('إلغاء', 'Cancel')}
                          </Button>
                        )}
                        <Button
                          type='button'
                          size='sm'
                          variant='ghost'
                          onClick={() => setOpen(email)}
                        >
                          {t('تفاصيل', 'Details')}
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
                {!items.length && (
                  <TableRow>
                    <TableCell colSpan={5} className='text-muted-foreground text-sm'>
                      {loading ? t('جارٍ التحميل…', 'Loading…') : t('لا رسائل بعد.', 'No messages yet.')}
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
          </CardContent>
        </Card>

        <div className='grid gap-4'>
          <Card data-testid='emails-create'>
            <CardHeader>
              <CardTitle className='text-base'>{t('رسالة جديدة', 'New message')}</CardTitle>
            </CardHeader>
            <CardContent className='grid gap-3'>
              <div className='grid gap-1.5'>
                <Label htmlFor='email-rfq'>{t('رقم الطلب', 'RFQ id')}</Label>
                <Input id='email-rfq' data-testid='email-rfq' dir='ltr' value={rfqId} onChange={(event) => setRfqId(event.target.value)} />
              </div>
              <div className='grid gap-1.5'>
                <Label htmlFor='email-subject'>{t('الموضوع', 'Subject')}</Label>
                <Input id='email-subject' data-testid='email-subject' value={subject} onChange={(event) => setSubject(event.target.value)} />
              </div>
              <div className='grid gap-1.5'>
                <Label htmlFor='email-body'>{t('النص', 'Body')}</Label>
                <Textarea id='email-body' data-testid='email-body' rows={4} value={body} onChange={(event) => setBody(event.target.value)} />
              </div>
              <div className='grid gap-1.5'>
                <Label htmlFor='email-recipients'>{t('المستلمون (فاصلة)', 'Recipients (comma separated)')}</Label>
                <Input id='email-recipients' data-testid='email-recipients' dir='ltr' value={recipients} onChange={(event) => setRecipients(event.target.value)} placeholder='a@example.com, b@example.com' />
              </div>
              <Button type='button' data-testid='email-create-submit' disabled={busy === 'create'} onClick={create}>
                <MailPlus size={15} />
                {busy === 'create' ? t('جارٍ الإنشاء…', 'Creating…') : t('إنشاء مسودة', 'Create draft')}
              </Button>
            </CardContent>
          </Card>

          {open && (
            <Card data-testid='email-details'>
              <CardHeader>
                <CardTitle className='flex items-center justify-between gap-2 text-base'>
                  <span className='truncate'>{open.subject}</span>
                  <Badge variant='outline' data-testid='email-details-state'>{open.state}</Badge>
                </CardTitle>
              </CardHeader>
              <CardContent className='grid gap-2 text-xs'>
                <span className='text-muted-foreground' dir='ltr'>
                  {open.id} · {open.rfq_id} · {open.recipients.join(', ')}
                </span>
                {open.error && <span className='text-destructive' dir='ltr'>{open.error}</span>}
                <ol className='grid gap-1' data-testid='email-events'>
                  {open.events.map((event, index) => (
                    <li key={`${event.at}-${index}`} className='flex justify-between gap-2'>
                      <span dir='ltr'>
                        {event.event}
                        {event.provider_id ? ` · ${event.provider_id}` : ''}
                      </span>
                      <span className='text-muted-foreground' dir='ltr'>
                        {new Date(event.at).toLocaleTimeString('en-GB')}
                      </span>
                    </li>
                  ))}
                </ol>
                <span className='text-muted-foreground flex items-center gap-1'>
                  <Send size={11} />
                  {open.provider ? `${open.provider} · ${open.provider_id ?? '—'}` : t('لم يُرسل بعد', 'Not sent yet')}
                </span>
              </CardContent>
            </Card>
          )}
        </div>
      </div>
    </section>
  )
}
