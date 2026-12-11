import { useCallback, useEffect, useState } from 'react'
import { Building2, Plus, RefreshCw, Send } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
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
import type { Language } from '../model'
import { adminApi, errorText } from './api'

type Supplier = {
  id: string
  name: string
  country: string | null
  sectors: string[]
  categories: string[]
  created_at: string
}
type Contact = { id: string; supplier_id: string; email: string; name: string | null; phone: string | null }
type Counts = { rfq_id: string; suppliers_count: number; quotations_count: number }

const split = (value: string) =>
  value
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean)

export function Suppliers({ lang }: { lang: Language }) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [items, setItems] = useState<Supplier[]>([])
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [contacts, setContacts] = useState<Record<string, Contact[]>>({})
  const [contactFor, setContactFor] = useState('')
  const [contact, setContact] = useState({ email: '', name: '', phone: '' })
  const [selected, setSelected] = useState<string[]>([])
  const [dispatchRfq, setDispatchRfq] = useState('')
  const [counts, setCounts] = useState<Counts | null>(null)

  const [id, setId] = useState('')
  const [name, setName] = useState('')
  const [country, setCountry] = useState('')
  const [sectors, setSectors] = useState('')
  const [categories, setCategories] = useState('')

  const load = useCallback(async (term: string, signal?: AbortSignal) => {
    const data = await adminApi<{ items: Supplier[] }>(
      '/suppliers' + (term ? `?q=${encodeURIComponent(term)}` : ''),
      undefined,
      signal
    )
    setItems(data.items)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    load(query, controller.signal)
      .then(() => setError(''))
      .catch((cause) => {
        if (!controller.signal.aborted) setError(errorText(cause, lang))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [load, query, lang])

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

  return (
    <section data-testid='admin-suppliers' className='grid gap-4'>
      <div className='flex flex-wrap items-start justify-between gap-3'>
        <div className='grid gap-1'>
          <h2 className='text-xl font-semibold'>{t('دليل الموردين', 'Supplier directory')}</h2>
          <p className='text-muted-foreground text-sm'>
            {t(
              'سجل الموردين وجهات الاتصال وإرسال الطلبات إليهم. لا إرسال بريد فعلي من هذه الشاشة.',
              'Supplier and contact registry plus dispatch. This screen sends no real email.'
            )}
          </p>
        </div>
        <div className='flex items-center gap-2'>
          <Input
            data-testid='suppliers-search'
            aria-label={t('بحث بالاسم', 'Search by name')}
            placeholder={t('بحث…', 'Search…')}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            className='h-8 w-40'
          />
          <Button
            type='button'
            variant='ghost'
            size='sm'
            data-testid='suppliers-refresh'
            disabled={loading || !!busy}
            onClick={() => {
              setLoading(true)
              load(query)
                .catch((cause) => setError(errorText(cause, lang)))
                .finally(() => setLoading(false))
            }}
          >
            <RefreshCw size={15} className={loading ? 'animate-spin' : ''} />
            {t('تحديث', 'Refresh')}
          </Button>
        </div>
      </div>

      {error && (
        <div role='alert' data-testid='suppliers-error' className='border-destructive/60 bg-destructive/10 text-destructive rounded-lg border p-3 text-sm'>
          {error}
        </div>
      )}
      {notice && (
        <div role='status' data-testid='suppliers-notice' className='border-border bg-muted/50 rounded-lg border p-3 text-sm'>
          {notice}
        </div>
      )}

      <div className='grid gap-4 xl:grid-cols-[1.5fr_1fr]'>
        <Card data-testid='suppliers-list'>
          <CardHeader>
            <CardTitle className='text-base'>
              {t('الموردون', 'Suppliers')} <span className='text-muted-foreground text-xs'>({items.length})</span>
            </CardTitle>
          </CardHeader>
          <CardContent className='grid gap-3'>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead />
                  <TableHead>{t('المورد', 'Supplier')}</TableHead>
                  <TableHead>{t('الدولة', 'Country')}</TableHead>
                  <TableHead>{t('القطاعات', 'Sectors')}</TableHead>
                  <TableHead />
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((supplier) => (
                  <TableRow key={supplier.id} data-testid={`supplier-row-${supplier.id}`}>
                    <TableCell>
                      <Checkbox
                        aria-label={supplier.name}
                        data-testid={`supplier-pick-${supplier.id}`}
                        checked={selected.includes(supplier.id)}
                        onCheckedChange={(checked) =>
                          setSelected((current) =>
                            checked === true
                              ? [...new Set([...current, supplier.id])]
                              : current.filter((value) => value !== supplier.id)
                          )
                        }
                      />
                    </TableCell>
                    <TableCell>
                      <div className='grid'>
                        <span className='text-sm'>{supplier.name}</span>
                        <code className='text-muted-foreground text-[11px]' dir='ltr'>
                          {supplier.id}
                        </code>
                        {(contacts[supplier.id] ?? []).map((item) => (
                          <span key={item.id} className='text-muted-foreground text-[11px]' dir='ltr'>
                            {item.email}
                          </span>
                        ))}
                      </div>
                    </TableCell>
                    <TableCell className='text-xs'>{supplier.country ?? '—'}</TableCell>
                    <TableCell>
                      <div className='flex flex-wrap gap-1'>
                        {supplier.sectors.map((sector) => (
                          <Badge key={sector} variant='outline' className='text-[10px]'>
                            {sector}
                          </Badge>
                        ))}
                      </div>
                    </TableCell>
                    <TableCell>
                      <Button
                        type='button'
                        size='sm'
                        variant='ghost'
                        data-testid={`supplier-contact-${supplier.id}`}
                        onClick={() => setContactFor(contactFor === supplier.id ? '' : supplier.id)}
                      >
                        {t('جهة اتصال', 'Add contact')}
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
                {!items.length && (
                  <TableRow>
                    <TableCell colSpan={5} className='text-muted-foreground text-sm'>
                      {loading ? t('جارٍ التحميل…', 'Loading…') : t('لا موردين.', 'No suppliers.')}
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>

            {contactFor && (
              <div data-testid='supplier-contact-form' className='grid gap-2 rounded-lg border p-3'>
                <span className='text-sm font-medium'>
                  {t('جهة اتصال لـ', 'Contact for')} <code dir='ltr'>{contactFor}</code>
                </span>
                <div className='grid gap-2 sm:grid-cols-3'>
                  <Input
                    data-testid='contact-email'
                    dir='ltr'
                    placeholder='name@example.com'
                    value={contact.email}
                    onChange={(event) => setContact({ ...contact, email: event.target.value })}
                  />
                  <Input
                    data-testid='contact-name'
                    placeholder={t('الاسم', 'Name')}
                    value={contact.name}
                    onChange={(event) => setContact({ ...contact, name: event.target.value })}
                  />
                  <Input
                    data-testid='contact-phone'
                    dir='ltr'
                    placeholder={t('هاتف', 'Phone')}
                    value={contact.phone}
                    onChange={(event) => setContact({ ...contact, phone: event.target.value })}
                  />
                </div>
                <Button
                  type='button'
                  size='sm'
                  data-testid='contact-submit'
                  disabled={!!busy}
                  onClick={() =>
                    void run('contact', async () => {
                      const created = await adminApi<Contact>(
                        `/suppliers/${contactFor}/contacts`,
                        {
                          email: contact.email.trim(),
                          name: contact.name.trim() || null,
                          phone: contact.phone.trim() || null,
                        }
                      )
                      setContacts((current) => ({
                        ...current,
                        [created.supplier_id]: [...(current[created.supplier_id] ?? []), created],
                      }))
                      setContact({ email: '', name: '', phone: '' })
                      setContactFor('')
                      setNotice(t('أُضيفت جهة الاتصال.', 'Contact added.'))
                    })
                  }
                >
                  <Plus size={14} />
                  {t('إضافة', 'Add')}
                </Button>
              </div>
            )}

            <div data-testid='suppliers-dispatch' className='grid gap-2 rounded-lg border p-3'>
              <span className='text-sm font-medium'>{t('إرسال طلب إلى المحددين', 'Dispatch to selected')}</span>
              <div className='flex flex-wrap items-center gap-2'>
                <Input
                  data-testid='dispatch-rfq'
                  dir='ltr'
                  placeholder={t('رقم الطلب', 'RFQ id')}
                  value={dispatchRfq}
                  onChange={(event) => setDispatchRfq(event.target.value)}
                  className='h-8 w-40'
                />
                <Button
                  type='button'
                  size='sm'
                  data-testid='dispatch-submit'
                  disabled={!!busy || !selected.length}
                  onClick={() =>
                    void run('dispatch', async () => {
                      const result = await adminApi<{ recipients: string[]; created: string[] }>(
                        '/dispatches',
                        { rfq_id: dispatchRfq.trim(), supplier_ids: selected }
                      )
                      setCounts(null)
                      setNotice(
                        t(
                          `تم الإرسال إلى ${result.recipients.length} مورد (أُضيف ${result.created.length} جديد).`,
                          `Dispatched to ${result.recipients.length} suppliers (${result.created.length} new).`
                        )
                      )
                      const next = await adminApi<Counts>(
                        `/counts?rfq=${encodeURIComponent(dispatchRfq.trim())}`
                      )
                      setCounts(next)
                      setSelected([])
                    })
                  }
                >
                  <Send size={14} />
                  {t('إرسال', 'Dispatch')}
                </Button>
                <Badge variant='outline'>
                  {t('محدد', 'Selected')}: {selected.length}
                </Badge>
              </div>
              {counts && (
                <div data-testid='suppliers-counts' className='text-muted-foreground text-xs' dir='ltr'>
                  {counts.rfq_id}: suppliers={counts.suppliers_count} quotations={counts.quotations_count}
                </div>
              )}
            </div>
          </CardContent>
        </Card>

        <Card data-testid='suppliers-create'>
          <CardHeader>
            <CardTitle className='flex items-center gap-2 text-base'>
              <Building2 size={16} />
              {t('مورد جديد', 'New supplier')}
            </CardTitle>
          </CardHeader>
          <CardContent className='grid gap-3'>
            <div className='grid gap-1.5'>
              <Label htmlFor='supplier-id'>{t('المعرّف', 'Id')}</Label>
              <Input id='supplier-id' data-testid='supplier-id' dir='ltr' value={id} onChange={(event) => setId(event.target.value)} />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='supplier-name'>{t('الاسم', 'Name')}</Label>
              <Input id='supplier-name' data-testid='supplier-name' value={name} onChange={(event) => setName(event.target.value)} />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='supplier-country'>{t('الدولة', 'Country')}</Label>
              <Input id='supplier-country' data-testid='supplier-country' value={country} onChange={(event) => setCountry(event.target.value)} />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='supplier-sectors'>{t('القطاعات (فاصلة)', 'Sectors (comma)')}</Label>
              <Input id='supplier-sectors' data-testid='supplier-sectors' value={sectors} onChange={(event) => setSectors(event.target.value)} />
            </div>
            <div className='grid gap-1.5'>
              <Label htmlFor='supplier-categories'>{t('الفئات (فاصلة)', 'Categories (comma)')}</Label>
              <Input id='supplier-categories' data-testid='supplier-categories' value={categories} onChange={(event) => setCategories(event.target.value)} />
            </div>
            <Button
              type='button'
              data-testid='supplier-create-submit'
              disabled={busy === 'create'}
              onClick={() =>
                void run('create', async () => {
                  if (!id.trim() || !name.trim()) {
                    setError(t('المعرّف والاسم مطلوبان.', 'Id and name are required.'))
                    return
                  }
                  await adminApi<Supplier>('/suppliers', {
                    id: id.trim(),
                    name: name.trim(),
                    country: country.trim() || null,
                    sectors: split(sectors),
                    categories: split(categories),
                  })
                  setId('')
                  setName('')
                  setCountry('')
                  setSectors('')
                  setCategories('')
                  await load(query)
                  setNotice(t('أُضيف المورد.', 'Supplier added.'))
                })
              }
            >
              <Plus size={15} />
              {t('إضافة مورد', 'Add supplier')}
            </Button>
          </CardContent>
        </Card>
      </div>
    </section>
  )
}
