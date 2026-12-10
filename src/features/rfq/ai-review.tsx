import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Check,
  Copy,
  KeyRound,
  RefreshCw,
  ScanEye,
  ShieldCheck,
  X,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import './ai-review.css'
import { BRIDGE } from './central-api'
import { platforms, type Bilingual, type Language } from './model'

type Submission = {
  external_id: string
  source_label: string
  title: Bilingual
  company: Bilingual
  sector: Bilingual
  location: Bilingual
  description: Bilingual
  expiry: string
  platform: 'supply' | 'build' | 'industry'
  phone?: string
  email?: string
}
type Proposal = {
  id: string
  revision: number
  status: 'pending_review' | 'approved' | 'rejected'
  data: Submission
  html: string
  created_at: string
  updated_at: string
  reviewed_at?: string | null
  review_note?: string | null
  activity: { action: string; at: string; actor: string }[]
}
type BridgeStatus = {
  service: string
  enabled: boolean
  authenticated: boolean
  endpoint: string
  publish_connected: boolean
}
type Config = {
  enabled: boolean
  endpoint: string
  agent_key_configured: boolean
  tools: string[]
  private_owner_file: string
}
async function api<T>(
  path: string,
  method = 'GET',
  data?: unknown,
  signal?: AbortSignal
): Promise<T> {
  const response = await fetch(BRIDGE + '/api/ai' + path, {
    method,
    credentials: 'include',
    signal,
    headers:
      method === 'GET'
        ? {}
        : { 'Content-Type': 'application/json', 'X-RFQ-Review': '1' },
    body: data === undefined ? undefined : JSON.stringify(data),
  })
  const body = await response.json().catch(() => null)
  if (!response.ok)
    throw new Error(
      `${response.status}: ${typeof body?.error === 'string' ? body.error : 'Request failed'}`
    )
  return body as T
}

function ProposalPreview({
  proposal,
  lang,
}: {
  proposal: Proposal
  lang: Language
}) {
  const [ready, setReady] = useState('')
  const [error, setError] = useState(false)
  const id = `AI-${proposal.id}-${proposal.revision}-${lang}`
  useEffect(() => {
    const key = `rfq-prototype-record:${id}`
    let active = true
    try {
      const d = proposal.data
      localStorage.setItem(
        key,
        JSON.stringify({
          id,
          fields: {
            title: d.title[lang] || d.title.ar || d.title.en,
            company: d.company[lang] || d.company.ar || d.company.en,
            phone: d.phone || '',
            email: d.email || '',
            expiry: d.expiry,
            reference: d.external_id,
            status: 'active',
            publication: 'pending',
            'delivery-location':
              d.location[lang] || d.location.ar || d.location.en,
          },
          html: proposal.html,
          sectors: [d.sector[lang] || d.sector.ar || d.sector.en],
          attachments: [],
        })
      )
      queueMicrotask(() => {
        if (active) {
          setReady(id)
          setError(false)
        }
      })
    } catch {
      queueMicrotask(() => {
        if (active) setError(true)
      })
    }
    return () => {
      active = false
      localStorage.removeItem(key)
    }
  }, [id, proposal, lang])
  if (error)
    return (
      <p role='alert'>
        {lang === 'ar'
          ? 'تعذر تجهيز المعاينة المحلية؛ تحقق من التخزين.'
          : 'Local preview storage is unavailable.'}
      </p>
    )
  return ready === id ? (
    <iframe
      data-testid='ai-preview-frame'
      className='rfq-ai-preview'
      title={
        lang === 'ar'
          ? 'معاينة طلب AI — لم يُنشر'
          : 'AI request preview — not published'
      }
      src={`/rfq-module/preview.html?request=${encodeURIComponent(id)}&audience=member&review=1&lang=${lang}`}
    />
  ) : (
    <p role='status'>…</p>
  )
}

export function AiReview({ lang }: { lang: Language }) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [status, setStatus] = useState<BridgeStatus | null>(null)
  const [config, setConfig] = useState<Config | null>(null)
  const [items, setItems] = useState<Proposal[]>([])
  const [selected, setSelected] = useState<Proposal | null>(null)
  const [draft, setDraft] = useState<Submission | null>(null)
  const [reason, setReason] = useState('')
  const [preview, setPreview] = useState(false)
  const [busy, setBusy] = useState(false)
  const inFlight = useRef(false)
  const [error, setError] = useState('')
  const [connectionError, setConnectionError] = useState('')
  const [notice, setNotice] = useState('')
  const [token, setToken] = useState('')
  const [reveal, setReveal] = useState(false)
  const [filter, setFilter] = useState('all')
  const dirty =
    selected && draft && JSON.stringify(selected.data) !== JSON.stringify(draft)

  const refresh = useCallback(async (signal?: AbortSignal) => {
    const s = await api<BridgeStatus>('/status', 'GET', undefined, signal)
    if (s.service !== 'rfq-ai-bridge') throw new Error('Unexpected service')
    setStatus(s)
    if (s.authenticated) {
      const [c, list] = await Promise.all([
        api<Config>('/config', 'GET', undefined, signal),
        api<{ items: Proposal[] }>('/proposals', 'GET', undefined, signal),
      ])
      setConfig(c)
      setItems(list.items)
    } else {
      setConfig(null)
      setItems([])
      setSelected(null)
      setDraft(null)
      setToken('')
    }
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    let running = false
    const poll = async () => {
      if (running) return
      running = true
      try {
        await refresh(controller.signal)
        if (!controller.signal.aborted) setConnectionError('')
      } catch (e) {
        if (!controller.signal.aborted) {
          setConnectionError(
            e instanceof Error ? e.message : 'Connection failed'
          )
          setStatus(null)
        }
      } finally {
        running = false
      }
    }
    void poll()
    const timer = setInterval(() => void poll(), 3000)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
  }, [refresh])
  const run = async (fn: () => Promise<void>) => {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await fn()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Request failed')
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }
  const select = (p: Proposal) => {
    if (inFlight.current) return
    applySelection(p)
  }
  const applySelection = (p: Proposal) => {
    if (
      dirty &&
      !window.confirm(
        t('لديك تعديلات غير محفوظة. هل تريد تركها؟', 'Discard unsaved changes?')
      )
    )
      return
    setSelected(p)
    setDraft(structuredClone(p.data))
    setReason('')
    setPreview(false)
    setNotice('')
  }
  const save = () =>
    run(async () => {
      if (!selected || !draft) return
      const p = await api<Proposal>(
        `/proposals/${encodeURIComponent(selected.id)}`,
        'PATCH',
        { revision: selected.revision, data: draft }
      )
      setSelected(p)
      setDraft(structuredClone(p.data))
      setPreview(false)
      setNotice(
        t(
          'حُفظ التعديل على الخادم وأُعيد الطلب للمراجعة.',
          'Server edit saved; request returned to review.'
        )
      )
      await refresh()
    })
  const review = (decision: 'approve' | 'reject') =>
    run(async () => {
      if (!selected || dirty) return
      const p = await api<Proposal>(
        `/proposals/${encodeURIComponent(selected.id)}/review`,
        'POST',
        { revision: selected.revision, decision, reason }
      )
      setSelected(p)
      setDraft(structuredClone(p.data))
      setReason('')
      setNotice(
        t(
          'حُفظ قرارك على الخادم. لم يُنشر الطلب على أي منصة.',
          'Your decision is saved on the server. Nothing was published.'
        )
      )
      await refresh()
    })
  const label = (value: Proposal['status']) =>
    value === 'pending_review'
      ? t('بانتظار مراجعتك', 'Awaiting your review')
      : value === 'approved'
        ? t('وافقت عليه — لم يُنشر', 'Approved — not published')
        : t('مرفوض', 'Rejected')
  const editPair = (
    key: 'title' | 'company' | 'sector' | 'location' | 'description',
    value: string,
    language: Language
  ) => {
    if (inFlight.current) return
    setDraft((d) => (d ? { ...d, [key]: { ...d[key], [language]: value } } : d))
  }
  const editDraft = (changes: Partial<Submission>) => {
    if (inFlight.current) return
    setDraft((d) => (d ? { ...d, ...changes } : d))
  }
  const copy = (value: string) =>
    run(async () => {
      await navigator.clipboard.writeText(value)
      setNotice(
        t(
          'نُسخ الإعداد. لا تشارك مفتاح العميل علنًا.',
          'Configuration copied. Keep the client key private.'
        )
      )
    })
  const example = JSON.stringify(
    {
      mcpServers: {
        rfq_desk: {
          url: config?.endpoint || `${BRIDGE}/mcp`,
          headers: { Authorization: `Bearer ${token || 'PASTE_AGENT_KEY'}` },
        },
      },
    },
    null,
    2
  )

  return (
    <section className='rfq-ai' data-testid='ai-review'>
      <div className='rfq-note'>
        <ShieldCheck size={20} />
        <span>
          {t(
            'الـAI يرسل طلبات للمراجعة فقط. قرار الموافقة أو الرفض محفوظ على الخادم؛ النشر للمنصات غير مربوط.',
            'AI submits for review only. Your decision is server-persisted; platform publishing is not connected.'
          )}
        </span>
      </div>
      {connectionError && (
        <div role='alert' className='rfq-ai-error'>
          {t(
            'خدمة MCP المحلية غير متاحة. شغّل START-V16.cmd ثم افحص الاتصال.',
            'Local MCP service unavailable. Run START-V16.cmd, then check the connection.'
          )}
        </div>
      )}
      {error && (
        <div role='alert' className='rfq-ai-error'>
          {t(
            'تعذر إتمام العملية أو الاتصال بالخدمة المحلية: ',
            'Local service or operation failed: '
          )}
          <bdi>{error}</bdi>
        </div>
      )}
      {notice && <p role='status'>{notice}</p>}
      <Card>
        <CardHeader>
          <CardTitle>
            {t('إعدادات ربط MCP', 'MCP connection settings')}
          </CardTitle>
        </CardHeader>
        <CardContent className='rfq-ai-stack'>
          <div className='rfq-inline'>
            <span data-testid='ai-service-status'>
              {status
                ? t('الخدمة المحلية تستجيب', 'Local service responds')
                : t('الخدمة غير متصلة بعد', 'Service not connected yet')}
            </span>
            <Button
              variant='outline'
              disabled={busy}
              onClick={() => void run(() => refresh())}
            >
              <RefreshCw size={16} />
              {t('فحص الاتصال', 'Check connection')}
            </Button>
          </div>
          <label>
            {t('رابط MCP المحلي', 'Local MCP endpoint')}
            <Input
              dir='ltr'
              value={config?.endpoint || `${BRIDGE}/mcp`}
              readOnly
            />
          </label>
          {!status?.authenticated ? (
            <div data-testid='ai-owner-setup' className='rfq-note'>
              <span>
                {t(
                  'شغّل START-V16.cmd ثم افتح ملف دخول المالك الخاص على جهازك: private-v16\\owner-access.html داخل مجلد المشروع. هذه الصفحة لا تمنحك موافقة خادم بمجرد اختيار دور المدير التجريبي.',
                  'Run START-V16.cmd, then open your private owner-access.html file inside the project folder private-v16. The demo manager role does not grant server approval rights.'
                )}
              </span>
            </div>
          ) : (
            <>
              <div className='rfq-ai-controls'>
                <strong data-testid='ai-authenticated'>
                  {t(
                    'جلسة مالك مُتحقق منها بالخادم',
                    'Server-authenticated owner session'
                  )}
                </strong>
                <Button
                  data-testid='ai-intake-toggle'
                  disabled={busy}
                  variant={config?.enabled ? 'default' : 'outline'}
                  onClick={() =>
                    void run(async () => {
                      await api('/config', 'POST', {
                        enabled: !config?.enabled,
                      })
                      await refresh()
                    })
                  }
                >
                  {config?.enabled
                    ? t('إيقاف استقبال AI', 'Disable AI intake')
                    : t('تفعيل استقبال AI', 'Enable AI intake')}
                </Button>
                <span>
                  {config?.enabled
                    ? t('الاستقبال مفعّل', 'Intake enabled')
                    : t('الاستقبال متوقف', 'Intake disabled')}
                </span>
              </div>
              <div className='rfq-ai-controls'>
                <Button
                  data-testid='ai-key-rotate'
                  variant='outline'
                  disabled={busy}
                  onClick={() => {
                    if (
                      window.confirm(
                        t(
                          'إنشاء مفتاح جديد يُبطل المفتاح السابق فورًا. هل توافق؟',
                          'Create a key and revoke the previous one immediately?'
                        )
                      )
                    )
                      void run(async () => {
                        const key = await api<{
                          token: string
                          endpoint: string
                        }>('/agent-key', 'POST', {})
                        setToken(key.token)
                        setReveal(false)
                        await refresh()
                      })
                  }}
                >
                  <KeyRound size={16} />
                  {config?.agent_key_configured
                    ? t('تدوير مفتاح العميل', 'Rotate client key')
                    : t('إنشاء مفتاح العميل', 'Create client key')}
                </Button>
                <span>
                  {t(
                    'المفتاح يظهر مرة واحدة ولا يُحفظ في المتصفح.',
                    'The key is shown once and never saved in browser storage.'
                  )}
                </span>
              </div>
              {token && (
                <div className='rfq-ai-key'>
                  <Input
                    aria-label={t('مفتاح عميل AI الجديد', 'New AI client key')}
                    type={reveal ? 'text' : 'password'}
                    value={token}
                    readOnly
                    dir='ltr'
                  />
                  <Button
                    variant='outline'
                    onClick={() => setReveal((v) => !v)}
                  >
                    {reveal ? t('إخفاء', 'Hide') : t('إظهار', 'Reveal')}
                  </Button>
                  <Button variant='outline' onClick={() => setToken('')}>
                    {t('مسح من الشاشة', 'Clear from screen')}
                  </Button>
                </div>
              )}
              <div className='rfq-ai-controls'>
                <Button
                  variant='outline'
                  disabled={busy}
                  onClick={() => void copy(example)}
                >
                  <Copy size={16} />
                  {t(
                    'نسخ مثال إعداد العميل',
                    'Copy client configuration example'
                  )}
                </Button>
                <Button
                  variant='outline'
                  onClick={() => void copy(config?.endpoint || `${BRIDGE}/mcp`)}
                >
                  {t('نسخ الرابط', 'Copy endpoint')}
                </Button>
              </div>
              <p className='rfq-small'>
                {t(
                  'المثال العام يستخدم url وheaders مع Authorization: Bearer. عدّله حسب عميلك. ChatGPT غير موصول في هذه المرحلة؛ الربط الخارجي عبر HTTPS أو Secure MCP Tunnel يحتاج إعدادًا منفصلًا.',
                  'The generic example uses url and headers with Authorization: Bearer. Adapt it for your client. ChatGPT is not connected in this phase; HTTPS or Secure MCP Tunnel needs separate setup.'
                )}
              </p>
              <details>
                <summary>
                  {t('الأدوات المتاحة وحدودها', 'Available tools and limits')}
                </summary>
                <ul>
                  {config?.tools.map((tool) => (
                    <li key={tool}>
                      <code>{tool}</code>
                    </li>
                  ))}
                </ul>
                <p>
                  {t(
                    'لا توجد أدوات للموافقة أو النشر أو الحذف. إعداد الربط لا يغير حسابات Hermes أو ChatGPT تلقائيًا.',
                    'No approval, publication or deletion tools. These settings do not automatically modify any Hermes or ChatGPT account.'
                  )}
                </p>
              </details>
            </>
          )}
        </CardContent>
      </Card>
      <div className='rfq-note'>
        {t(
          'أدوات اللوحة الأساسية: rfq_list_drafts وrfq_get_draft وrfq_update_draft. تظهر الطلبات في السجل الرئيسي، والاعتماد في قسم الاعتمادات.',
          'Primary board tools: rfq_list_drafts, rfq_get_draft, rfq_update_draft. Drafts appear in the main register; owner decisions are in Approvals.'
        )}
      </div>
      <details>
        <summary>
          {t(
            'توافق API القديم — مقترحات منفصلة وليست سجل اللوحة',
            'Legacy API compatibility — separate proposals, not the main register'
          )}
        </summary>
        {status?.authenticated && (
          <Card>
            <CardHeader>
              <CardTitle>
                {t('طلبات AI للمراجعة', 'AI review inbox')} ({items.length})
              </CardTitle>
            </CardHeader>
            <CardContent className='rfq-ai-stack'>
              <label>
                {t('الحالة', 'Status')}
                <select
                  data-testid='ai-filter'
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                >
                  <option value='all'>{t('الكل', 'All')}</option>
                  {(['pending_review', 'approved', 'rejected'] as const).map(
                    (s) => (
                      <option key={s} value={s}>
                        {label(s)}
                      </option>
                    )
                  )}
                </select>
              </label>
              <p className='rfq-small'>
                {t(
                  'تُحدّث القائمة تلقائيًا كل ٣ ثوانٍ. أسماء المصادر مُصرّح بها من المرسل وليست إثباتًا لهويته.',
                  'The inbox refreshes every 3 seconds. Source labels are caller-declared, not verified provider identities.'
                )}
              </p>
              <div className='rfq-ai-list'>
                {items
                  .filter((p) => filter === 'all' || p.status === filter)
                  .map((p) => (
                    <button
                      data-testid={`ai-proposal-${p.id}`}
                      className='rfq-ai-row'
                      key={p.id}
                      disabled={busy}
                      onClick={() => select(p)}
                    >
                      <strong dir='auto'>
                        {p.data.title[lang] ||
                          p.data.title.ar ||
                          p.data.title.en}
                      </strong>
                      <span>{label(p.status)}</span>
                      <small>
                        <bdi>{p.data.external_id}</bdi> ·{' '}
                        <bdi>{p.data.source_label}</bdi> ·{' '}
                        <time dateTime={p.created_at}>
                          {new Date(p.created_at).toLocaleString(
                            lang === 'ar' ? 'ar-EG' : 'en-US'
                          )}
                        </time>
                      </small>
                    </button>
                  ))}
              </div>
              {!items.length && (
                <p data-testid='ai-empty'>
                  {t(
                    'لا توجد طلبات مستلمة. فعّل الاستقبال واربط عميل MCP ثم أرسل طلبًا للمراجعة.',
                    'No requests received. Enable intake, connect an MCP client and submit for review.'
                  )}
                </p>
              )}
            </CardContent>
          </Card>
        )}
        {selected && draft && status?.authenticated && (
          <Card data-testid='ai-detail'>
            <CardHeader>
              <CardTitle>
                {t('مراجعة الطلب', 'Review request')} —{' '}
                <bdi>{selected.data.external_id}</bdi>
              </CardTitle>
            </CardHeader>
            <CardContent className='rfq-ai-stack'>
              <div className='rfq-ai-controls'>
                <strong data-testid='ai-detail-status'>
                  {label(selected.status)}
                </strong>
                <span>
                  {t('النسخة', 'Revision')} {selected.revision}
                </span>
                <Button
                  variant='outline'
                  disabled={busy}
                  onClick={() =>
                    void run(async () =>
                      applySelection(
                        await api<Proposal>(
                          `/proposals/${encodeURIComponent(selected.id)}`
                        )
                      )
                    )
                  }
                >
                  {t('إعادة تحميل المحفوظ', 'Reload saved version')}
                </Button>
              </div>
              <fieldset disabled={busy} className='rfq-ai-stack'>
                <div className='rfq-ai-fields'>
                  {(
                    [
                      'title',
                      'company',
                      'sector',
                      'location',
                      'description',
                    ] as const
                  ).map((field) => (
                    <div className='rfq-ai-pair' key={field}>
                      {(['ar', 'en'] as const).map((language) => (
                        <label key={language}>
                          {
                            {
                              title: t('العنوان', 'Title'),
                              company: t('الشركة', 'Company'),
                              sector: t('القطاع', 'Sector'),
                              location: t('مكان التسليم', 'Delivery location'),
                              description: t('التفاصيل', 'Description'),
                            }[field]
                          }{' '}
                          — {language === 'ar' ? 'العربية' : 'English'}
                          {field === 'description' ? (
                            <textarea
                              data-testid={`ai-edit-${field}-${language}`}
                              dir={language === 'ar' ? 'rtl' : 'ltr'}
                              maxLength={20000}
                              value={draft[field][language]}
                              onChange={(e) =>
                                editPair(field, e.target.value, language)
                              }
                            />
                          ) : (
                            <Input
                              data-testid={`ai-edit-${field}-${language}`}
                              dir='auto'
                              maxLength={300}
                              value={draft[field][language]}
                              onChange={(e) =>
                                editPair(field, e.target.value, language)
                              }
                            />
                          )}
                        </label>
                      ))}
                    </div>
                  ))}
                </div>
                <div className='rfq-ai-pair'>
                  <label>
                    {t('آخر موعد', 'Deadline')}
                    <Input
                      type='date'
                      value={draft.expiry}
                      onChange={(e) => editDraft({ expiry: e.target.value })}
                    />
                  </label>
                  <label>
                    {t('المنصة التجريبية المستهدفة', 'Target demo platform')}
                    <select
                      value={draft.platform}
                      onChange={(e) =>
                        editDraft({
                          platform: e.target.value as Submission['platform'],
                        })
                      }
                    >
                      {platforms.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name[lang]}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    {t('الهاتف إن توفر', 'Phone if provided')}
                    <Input
                      value={draft.phone || ''}
                      dir='ltr'
                      onChange={(e) => editDraft({ phone: e.target.value })}
                    />
                  </label>
                  <label>
                    {t('البريد إن توفر', 'Email if provided')}
                    <Input
                      value={draft.email || ''}
                      dir='ltr'
                      onChange={(e) => editDraft({ email: e.target.value })}
                    />
                  </label>
                </div>
                <div className='rfq-ai-controls'>
                  <Button
                    data-testid='ai-save-edit'
                    disabled={busy || !dirty}
                    onClick={() => void save()}
                  >
                    {t(
                      'حفظ التعديل وإعادة المراجعة',
                      'Save edit and require review'
                    )}
                  </Button>
                  <Button
                    data-testid='ai-preview'
                    variant='outline'
                    disabled={!!dirty}
                    onClick={() => setPreview((v) => !v)}
                  >
                    <ScanEye size={16} />
                    {preview
                      ? t('إغلاق المعاينة', 'Close preview')
                      : t('معاينة المحفوظ', 'Preview saved content')}
                  </Button>
                  {dirty && (
                    <span>
                      {t(
                        'احفظ التعديلات قبل المعاينة أو اتخاذ القرار.',
                        'Save edits before previewing or reviewing.'
                      )}
                    </span>
                  )}
                </div>
                {preview && (
                  <ProposalPreview
                    key={`${selected.id}-${selected.revision}-${lang}`}
                    proposal={selected}
                    lang={lang}
                  />
                )}
                <label>
                  {t(
                    'ملاحظة القرار — سبب الرفض إلزامي',
                    'Decision note — a rejection reason is required'
                  )}
                  <Input
                    data-testid='ai-review-reason'
                    value={reason}
                    maxLength={1000}
                    onChange={(e) => {
                      if (!inFlight.current) setReason(e.target.value)
                    }}
                  />
                </label>
                <div className='rfq-ai-controls'>
                  <Button
                    data-testid='ai-approve'
                    disabled={
                      busy || !!dirty || selected.status !== 'pending_review'
                    }
                    onClick={() => void review('approve')}
                  >
                    <Check size={16} />
                    {t(
                      'أوافق على المحتوى — دون نشر',
                      'Approve content — do not publish'
                    )}
                  </Button>
                  <Button
                    data-testid='ai-reject'
                    variant='destructive'
                    disabled={
                      busy ||
                      !!dirty ||
                      !reason.trim() ||
                      selected.status !== 'pending_review'
                    }
                    onClick={() => void review('reject')}
                  >
                    <X size={16} />
                    {t('رفض الطلب', 'Reject request')}
                  </Button>
                </div>
              </fieldset>
              <p>{selected.review_note}</p>
              <details>
                <summary>
                  {t('سجل القرار والتعديلات', 'Decision and edit history')}
                </summary>
                <ul>
                  {selected.activity?.map((event, i) => (
                    <li key={i}>
                      <bdi>{event.at}</bdi> — <bdi>{event.action}</bdi> —{' '}
                      <bdi>{event.actor}</bdi>
                    </li>
                  ))}
                </ul>
              </details>
            </CardContent>
          </Card>
        )}
      </details>
    </section>
  )
}
