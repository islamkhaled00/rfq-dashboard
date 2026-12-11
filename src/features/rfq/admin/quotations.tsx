import { useCallback, useEffect, useState } from 'react'
import { BarChart3, Plus, RefreshCw } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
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

type Quotation = {
  id: string
  rfq_id: string
  supplier_id: string
  status: string
  amount: number | null
  currency: string | null
  received_at: string
  attachments: string[]
}
type Counts = { rfq_id: string; suppliers_count: number; quotations_count: number }

const STATUSES = ['received', 'reviewing', 'shortlisted', 'rejected', 'awarded']

export function Quotations({ lang }: { lang: Language }) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [rfq, setRfq] = useState('')
  const [items, setItems] = useState<Quotation[]>([])
  const [counts, setCounts] = useState<Counts | null>(null)
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const [id, setId] = useState('')
  const [supplier, setSupplier] = useState('')
  const [status, setStatus] = useState('received')
  const [amount, setAmount] = useState('')
  const [currency, setCurrency] = useState('EGP')
  const [attachments, setAttachments] = useState('')

  const load = useCallback(async (term: string, signal?: AbortSignal) => {
    if (!term.trim()) {
      setItems([])
      setCounts(null)
      return
    }
    const [list, count] = await Promise.all([
      adminApi<{ items: Quotation[] }>(`/quotations?rfq=${encodeURIComponent(term.trim())}`, undefined, signal),
      adminApi<Counts>(`/counts?rfq=${encodeURIComponent(term.trim())}`, undefined, signal),
    ])
    setItems(list.items)
    setCounts(count)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    load(rfq, controller.signal)
      .then(() => setError(''))
      .catch((cause) => {
        if (!controller.signal.aborted) setError(errorText(cause, lang))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [load, rfq, lang])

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

  const amountOf = (item: Quotation) => {
    const value = Number(item.amount)
    return Number.isFinite(value) ? value : null
  }
  const priced = items.filter((item) => amountOf(item) !== null)
  const lowest = priced.length
    ? priced.reduce((best, item) => (amountOf(item)! < amountOf(best)! ? item : best), priced[0])
    : null
  const highest = priced.length
    ? priced.reduce((worst, item) => (amountOf(item)! > amountOf(worst)! ? item : worst), priced[0])
    : null
  const spread =
    lowest && highest ? (amountOf(highest) ?? 0) - (amountOf(lowest) ?? 0) : 0

  return (
    <section data-testid='admin-quotations' className='grid gap-4'>
      <div className='flex flex-wrap items-start justify-between gap-3'>
        <div className='grid gap-1'>
          <h2 className='text-xl font-semibold'>{t('عروض الأسعار', 'Quotations')}</h2>
          <p className='text-muted-foreground text-sm'>
            {t(
              'العروض مرتبطة برقم طلب. الخادم لا يوفّر قائمة «كل العروض»، لذلك نطلب رقم الطلب صراحةً بدل عرض قائمة فارغة مضللة.',
              'Quotations are per RFQ. The server offers no “all quotations” list, so an RFQ id is required instead of showing a misleading empty list.'
            )}
          </p>
        </div>
        <Button
          type='button'
          variant='ghost'
          size='sm'
          data-testid='quotations-refresh'
          disabled={loading || !!busy}
          onClick={() => {
            setLoading(true)
            load(rfq)
              .catch((cause) => setError(errorText(cause, lang)))
              .finally(() => setLoading(false))
          }}
        >
          <RefreshCw size={15} className={loading ? 'animate-spin' : ''} />
          {t('تحديث', 'Refresh')}
        </Button>
      </div>

      <div className='flex flex-wrap items-end gap-2'>
        <div className='grid gap-1.5'>
          <Label htmlFor='quotation-rfq'>{t('رقم الطلب', 'RFQ id')}</Label>
          <Input
            id='quotation-rfq'
            data-testid='quotations-rfq'
            dir='ltr'
            value={rfq}
            onChange={(event) => setRfq(event.target.value)}
            className='h-8 w-44'
          />
        </div>
        {counts && (
          <Badge variant='outline' data-testid='quotations-counts' dir='ltr'>
            suppliers={counts.suppliers_count} quotations={counts.quotations_count}
          </Badge>
        )}
      </div>

      {error && (
        <div role='alert' data-testid='quotations-error' className='border-destructive/60 bg-destructive/10 text-destructive rounded-lg border p-3 text-sm'>
          {error}
        </div>
      )}
      {notice && (
        <div role='status' data-testid='quotations-notice' className='border-border bg-muted/50 rounded-lg border p-3 text-sm'>
          {notice}
        </div>
      )}

      <div className='grid gap-4 xl:grid-cols-[1.5fr_1fr]'>
        <Card data-testid='quotations-list'>
          <CardHeader>
            <CardTitle className='flex items-center gap-2 text-base'>
              <BarChart3 size={16} />
              {t('العروض المسجلة', 'Recorded quotations')}
              <span className='text-muted-foreground text-xs'>({items.length})</span>
            </CardTitle>
          </CardHeader>
          <CardContent className='grid gap-3'>
            {!rfq.trim() ? (
              <p className='text-muted-foreground text-sm' data-testid='quotations-empty'>
                {t('أدخل رقم الطلب لعرض العروض والمقارنة.', 'Enter an RFQ id to list and compare quotations.')}
              </p>
            ) : (
              <>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>{t('العرض', 'Quotation')}</TableHead>
                      <TableHead>{t('المورد', 'Supplier')}</TableHead>
                      <TableHead>{t('المبلغ', 'Amount')}</TableHead>
                      <TableHead>{t('الحالة', 'Status')}</TableHead>
                      <TableHead>{t('استُلم', 'Received')}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {items.map((item) => (
                      <TableRow key={item.id} data-testid={`quotation-row-${item.id}`}>
                        <TableCell>
                          <code className='text-[11px]' dir='ltr'>
                            {item.id}
                          </code>
                        </TableCell>
                        <TableCell className='text-xs' dir='ltr'>
                          {item.supplier_id}
                        </TableCell>
                        <TableCell className='text-xs' dir='ltr'>
                          {amountOf(item) === null
                            ? '—'
                            : `${amountOf(item)!.toLocaleString('en-GB')} ${item.currency ?? ''}`}
                          {lowest?.id === item.id && (
                            <Badge variant='secondary' className='ms-1 text-[10px]'>
                              {t('الأقل', 'lowest')}
                            </Badge>
                          )}
                        </TableCell>
                        <TableCell>
                          <Badge variant='outline'>{item.status}</Badge>
                        </TableCell>
                        <TableCell className='text-[11px]' dir='ltr'>
                          {new Date(item.received_at).toLocaleDateString('en-GB')}
                        </TableCell>
                      </TableRow>
                    ))}
                    {!items.length && (
                      <TableRow>
                        <TableCell colSpan={5} className='text-muted-foreground text-sm'>
                          {loading ? t('جارٍ التحميل…', 'Loading…') : t('لا عروض لهذا الطلب.', 'No quotations for this RFQ.')}
                        </TableCell>
                      </TableRow>
                    )}
                  </TableBody>
                </Table>
                {priced.length > 1 && lowest && highest && (
                  <div data-testid='quotations-comparison' className='border-border bg-muted/40 grid gap-1 rounded-lg border p-3 text-xs'>
                    <span className='font-medium'>{t('المقارنة', 'Comparison')}</span>
                    <span dir='ltr'>
                      {lowest.supplier_id} @ {amountOf(lowest)} {lowest.currency ?? ''}
                    </span>
                    <span className='text-muted-foreground' dir='ltr'>
                      spread = {spread.toLocaleString('en-GB')} {lowest.currency ?? ''} ({priced.length} priced)
                    </span>
                  </div>
                )}
              </>
            )}
          </CardContent>
        </Card>

        <Card data-testid='quotations-create'>
          <CardHeader>
            <CardTitle className='text-base'>{t('عرض جديد', 'New quotation')}</CardTitle>
          </CardHeader>
          <CardContent className='grid gap-3'>
            <div className='grid gap-1.5'>
              <Label htmlFor='quotation-id'>{t('معرّف العرض', 'Quotation id')}</Label>
              <Input id='quotation-id' data-testid='quotation-id' dir='ltr' value={id} onChange={(event) => setId(event.target.value)} />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='quotation-supplier'>{t('معرّف المورد', 'Supplier id')}</Label>
              <Input
                id='quotation-supplier'
                data-testid='quotation-supplier'
                dir='ltr'
                value={supplier}
                onChange={(event) => setSupplier(event.target.value)}
              />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='quotation-status'>{t('الحالة', 'Status')}</Label>
              <Select value={status} onValueChange={setStatus}>
                <SelectTrigger id='quotation-status' data-testid='quotation-status'>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {STATUSES.map((option) => (
                    <SelectItem key={option} value={option}>
                      {option}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className='grid grid-cols-2 gap-3'>
              <div className='grid gap-1.5'>
                <Label htmlFor='quotation-amount'>{t('المبلغ', 'Amount')}</Label>
                <Input
                  id='quotation-amount'
                  data-testid='quotation-amount'
                  dir='ltr'
                  inputMode='decimal'
                  value={amount}
                  onChange={(event) => setAmount(event.target.value)}
                />
              </div>
              <div className='grid gap-1.5'>
                <Label htmlFor='quotation-currency'>{t('العملة', 'Currency')}</Label>
                <Input
                  id='quotation-currency'
                  data-testid='quotation-currency'
                  dir='ltr'
                  value={currency}
                  onChange={(event) => setCurrency(event.target.value)}
                />
              </div>
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='quotation-attachments'>{t('مرفقات (روابط، فاصلة)', 'Attachments (URLs, comma)')}</Label>
              <Input
                id='quotation-attachments'
                data-testid='quotation-attachments'
                dir='ltr'
                value={attachments}
                onChange={(event) => setAttachments(event.target.value)}
              />
            </div>
            <Button
              type='button'
              data-testid='quotation-create-submit'
              disabled={busy === 'create'}
              onClick={() =>
                void run('create', async () => {
                  if (!id.trim() || !rfq.trim() || !supplier.trim()) {
                    setError(t('المعرّف ورقم الطلب والمورد مطلوبة.', 'Id, RFQ and supplier are required.'))
                    return
                  }
                  const numeric = amount.trim() === '' ? null : Number(amount)
                  if (numeric !== null && !Number.isFinite(numeric)) {
                    setError(t('المبلغ رقم غير صالح.', 'Amount must be numeric.'))
                    return
                  }
                  await adminApi<Quotation>('/quotations', {
                    id: id.trim(),
                    rfq_id: rfq.trim(),
                    supplier_id: supplier.trim(),
                    status,
                    amount: numeric,
                    currency: currency.trim() || null,
                    attachments: attachments
                      .split(',')
                      .map((value) => value.trim())
                      .filter(Boolean),
                  })
                  setId('')
                  setSupplier('')
                  setAmount('')
                  setAttachments('')
                  await load(rfq)
                  setNotice(t('أُضيف العرض.', 'Quotation added.'))
                })
              }
            >
              <Plus size={15} />
              {t('إضافة عرض', 'Add quotation')}
            </Button>
          </CardContent>
        </Card>
      </div>
    </section>
  )
}
