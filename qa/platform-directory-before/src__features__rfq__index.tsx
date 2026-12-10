import { useCallback, useEffect, useState } from 'react'
import {
  Archive,
  BarChart3,
  Bot,
  Trash2,
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  Building2,
  CheckCheck,
  ChevronDown,
  ClipboardCheck,
  FilePenLine,
  Files,
  Globe2,
  LayoutDashboard,
  Menu,
  Moon,
  Plus,
  Search,
  Send,
  Settings2,
  ShieldCheck,
  Sun,
  Unplug,
  X,
} from 'lucide-react'
import { useDirection } from '@/context/direction-provider'
import { useTheme } from '@/context/theme-provider'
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
import { Input } from '@/components/ui/input'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from '@/components/ui/sheet'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { AiReview } from './ai-review'
import './editor-focus.css'
import { EmbeddedWorkspace } from './embedded-workspace'
import { RfqIconAction } from './icon-action'
import {
  activeOffers,
  filterRequests,
  fixtures,
  platforms,
  statusLabels,
  summarize,
  transitionRequest,
  type Language,
  type RequestAction,
  type RfqRecord,
  type Role,
  type Status,
} from './model'
import { PlatformReports } from './reports'
import './request-actions.css'
import {
  loadLocalRecords,
  moveRequest,
  RECORDS_STORAGE_KEY,
  type CollectionAction,
} from './request-lifecycle'
import { RequestRowActions, type RowActionProps } from './request-row-actions'
import './rfq.css'
import { serializeSupplierOfferRecords } from './supplier-offer-lifecycle'
import { SupplierOffers } from './supplier-offers'
import { SyncStatus } from './sync-status'

type View =
  | 'overview'
  | 'requests'
  | 'offers'
  | 'reports'
  | 'detail'
  | 'workspace'
  | 'platforms'
  | 'approvals'
  | 'sends'
  | 'settings'
  | 'archive'
  | 'deleted'
  | 'ai'
const navigation = [
  { id: 'overview', ar: 'نظرة عامة', en: 'Overview', icon: LayoutDashboard },
  { id: 'requests', ar: 'طلبات عروض الأسعار', en: 'Requests', icon: Files },
  { id: 'offers', ar: 'عروض الموردين', en: 'Supplier offers', icon: Building2 },
  {
    id: 'reports',
    ar: 'الإحصائيات والتقارير',
    en: 'Statistics & reports',
    icon: BarChart3,
  },
  {
    id: 'workspace',
    ar: 'محرر الطلبات',
    en: 'Request editor',
    icon: FilePenLine,
  },
  { id: 'platforms', ar: 'المنصات', en: 'Platforms', icon: Globe2 },
  { id: 'approvals', ar: 'الاعتمادات', en: 'Approvals', icon: ClipboardCheck },
  { id: 'archive', ar: 'الأرشيف', en: 'Archive', icon: Archive },
  { id: 'deleted', ar: 'المحذوفات', en: 'Recycle bin', icon: Trash2 },
  { id: 'sends', ar: 'سجل الإرسال المحلي', en: 'Local send log', icon: Send },
  { id: 'ai', ar: 'الذكاء الاصطناعي / MCP', en: 'AI / MCP', icon: Bot },
  { id: 'settings', ar: 'الإعدادات', en: 'Settings', icon: Settings2 },
] as const

function StatusBadge({ status, lang }: { status: Status; lang: Language }) {
  return (
    <Badge variant='outline' className={`rfq-status rfq-status-${status}`}>
      <span />
      {statusLabels[status][lang]}
    </Badge>
  )
}

function RequestTable({
  records,
  lang,
  open,
  rowActions,
}: {
  records: RfqRecord[]
  lang: Language
  open: (id: string) => void
  rowActions: RowActionProps
}) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  return records.length ? (
    <Table className='rfq-table'>
      <TableHeader>
        <TableRow>
          <TableHead>
            {t('الطلب / الرقم المرجعي', 'Request / reference')}
          </TableHead>
          <TableHead>{t('المنصة', 'Platform')}</TableHead>
          <TableHead>{t('الحالة', 'Status')}</TableHead>
          <TableHead>{t('آخر موعد • عينة', 'Deadline • sample')}</TableHead>
          <TableHead>{t('العروض', 'Offers')}</TableHead>
          <TableHead>{t('الإجراءات', 'Actions')}</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {records.map((r) => (
          <TableRow key={r.id} data-testid={`request-row-${r.id}`}>
            <TableCell>
              <button className='rfq-request-link' onClick={() => open(r.id)}>
                <span className='rfq-file-icon'>
                  <Files size={18} />
                </span>
                <span>
                  <strong dir='auto'>{r.title[lang]}</strong>
                  <small>
                    <bdi>{r.id}</bdi>
                    <span> / </span>
                    {r.sector[lang]}
                  </small>
                </span>
              </button>
            </TableCell>
            <TableCell className='rfq-platform-cell'>
              {platforms.find((p) => p.id === r.platform)?.name[lang]}
            </TableCell>
            <TableCell>
              <StatusBadge status={r.status} lang={lang} />
            </TableCell>
            <TableCell>
              <bdi>{r.expiry}</bdi>
            </TableCell>
            <TableCell>
              <span className='rfq-offers'>{activeOffers(r).length}</span>
            </TableCell>
            <TableCell>
              <RequestRowActions record={r} lang={lang} {...rowActions} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  ) : (
    <div className='rfq-empty'>
      <Search size={28} />
      <h3>
        {t('لا توجد طلبات تطابق التصفية', 'No requests match these filters')}
      </h3>
      <p>
        {t(
          'جرّب كلمة مختلفة أو امسح عوامل التصفية.',
          'Try a different term or clear the filters.'
        )}
      </p>
    </div>
  )
}

export function RfqDashboard() {
  const [lang, setLang] = useState<Language>('ar')
  const { setDir } = useDirection()
  const { resolvedTheme, setTheme } = useTheme()
  const [view, setView] = useState<View>(() =>
    new URLSearchParams(window.location.search).get('view') === 'ai'
      ? 'ai'
      : 'overview'
  )
  const [initialStore] = useState(loadLocalRecords)
  const [records, setRecords] = useState<RfqRecord[]>(initialStore.records)
  const [persistenceBlocked, setPersistenceBlocked] = useState(
    !initialStore.canPersist
  )
  const [storageError, setStorageError] = useState(initialStore.error)
  const [deleteId, setDeleteId] = useState<string | null>(null)
  const [workspaceMode, setWorkspaceMode] = useState<'editor' | 'preview'>(
    'editor'
  )
  const [workspaceReturn, setWorkspaceReturn] = useState<View>('requests')
  const [selectedId, setSelectedId] = useState('H104')
  const [platform, setPlatform] = useState('all')
  const [status, setStatus] = useState('all')
  const [search, setSearch] = useState('')
  const [role, setRole] = useState<Role>('manager')
  const [collapsed, setCollapsed] = useState(false)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [notice, setNotice] = useState<{ ar: string; en: string } | null>(null)
  const [sendLog, setSendLog] = useState<string[]>([])
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const counts = summarize(records)
  const activeRecords = filterRequests(records, {})
  const selected =
    records.find((r) => r.id === selectedId) ??
    activeRecords[0] ??
    records[0] ??
    fixtures[0]
  const filtered = filterRequests(records, {
    search,
    status,
    platform,
    collection:
      view === 'archive'
        ? 'archived'
        : view === 'deleted'
          ? 'deleted'
          : 'active',
  })
  const selectedReadOnly =
    !!selected.collection && selected.collection !== 'active'
  const BackArrow = lang === 'ar' ? ArrowRight : ArrowLeft

  useEffect(() => {
    setDir(lang === 'ar' ? 'rtl' : 'ltr')
    const previous = document.documentElement.lang
    document.documentElement.lang = lang
    return () => {
      document.documentElement.lang = previous
    }
  }, [lang, setDir])

  useEffect(() => {
    if (persistenceBlocked) return
    let active = true
    let error: { ar: string; en: string } | null = null
    try {
      localStorage.setItem(RECORDS_STORAGE_KEY, JSON.stringify(records))
    } catch {
      error = {
        ar: 'تعذر حفظ التغييرات محليًا؛ قد لا تبقى بعد تحديث الصفحة. تحقق من مساحة المتصفح والسماح بالتخزين.',
        en: 'Changes could not be persisted locally and may be lost on reload. Check browser storage permissions and quota.',
      }
    }
    queueMicrotask(() => {
      if (active) setStorageError(error)
    })
    return () => {
      active = false
    }
  }, [records, persistenceBlocked])
  function applyCollection(id: string, action: CollectionAction) {
    const result = moveRequest(records, id, action, role)
    if (result.ok) setRecords(result.records)
    setNotice(result.message)
  }
  function collectionAction(id: string, action: CollectionAction) {
    if (action === 'delete') {
      setDeleteId(id)
      return
    }
    applyCollection(id, action)
  }
  const rowActions: RowActionProps = {
    role,
    onPreview: (id) => open(id, 'workspace', 'preview'),
    onEdit: (id) => open(id, 'workspace', 'editor'),
    onMove: collectionAction,
  }
  function persistOfferRecords(next: RfqRecord[]) {
    if (persistenceBlocked) return false
    try {
      localStorage.setItem(
        RECORDS_STORAGE_KEY,
        serializeSupplierOfferRecords(next)
      )
    } catch {
      setStorageError({
        ar: 'تعذر حفظ العرض محليًا؛ لم نغيّر البيانات. تحقق من مساحة التخزين.',
        en: 'Offer could not be saved locally; data was not changed. Check browser storage.',
      })
      return false
    }
    setRecords(next)
    setStorageError(null)
    return true
  }
  function reloadLocal() {
    const loaded = loadLocalRecords()
    if (!loaded.canPersist) {
      setPersistenceBlocked(true)
      setStorageError(loaded.error)
      return false
    }
    setRecords(loaded.records)
    setPersistenceBlocked(false)
    setNotice({
      ar: 'أُعيدت قراءة البيانات المحلية فقط. لم تحدث مزامنة مع أي منصة.',
      en: 'Local records reread only. No platform synchronization occurred.',
    })
    return true
  }
  function navigate(next: View) {
    if (next === 'archive' || next === 'deleted') {
      setSearch('')
      setStatus('all')
      setPlatform('all')
    }

    if (next === 'workspace') {
      const candidate =
        activeRecords.find((r) => r.id === selectedId) ?? activeRecords[0]
      if (!candidate) {
        newDraft()
        return
      }
      setSelectedId(candidate.id)
      setWorkspaceMode('editor')
      setWorkspaceReturn(view === 'workspace' ? 'requests' : view)
    }
    setView(next)
    setMobileOpen(false)
    setNotice(null)
  }
  function open(
    id: string,
    target: View = 'detail',
    mode: 'editor' | 'preview' = 'editor'
  ) {
    const record = records.find((r) => r.id === id)
    if (
      record &&
      record.collection &&
      record.collection !== 'active' &&
      target === 'workspace' &&
      mode === 'editor'
    ) {
      setNotice({
        ar: 'استرجع الطلب أولًا لتعديله.',
        en: 'Restore this request before editing.',
      })
      return
    }
    setSelectedId(id)
    if (target === 'workspace') {
      setWorkspaceMode(mode)
      setWorkspaceReturn(view === 'workspace' ? 'requests' : view)
    }
    setView(target)
    setMobileOpen(false)
    setNotice(null)
  }
  function action(record: RfqRecord, kind: RequestAction) {
    const result = transitionRequest(record, kind, role)
    setNotice(result.message)
    if (result.ok)
      setRecords((current) =>
        current.map((r) => (r.id === record.id ? result.record : r))
      )
  }
  const moduleSaved = useCallback((id: string, title: string, html: string) => {
    setRecords((current) =>
      current.map((r) =>
        r.id === id && (!r.collection || r.collection === 'active')
          ? {
              ...r,
              title: { ar: title, en: title },
              html,
              status: 'draft',
              activity: [
                ...r.activity,
                {
                  ar: 'حفظ محلي من المحرر الأصلي؛ أُلغي الاعتماد المحاكى وعاد الطلب إلى مسودة.',
                  en: 'Local save from original editor; simulated approval revoked and request returned to draft.',
                },
              ],
            }
          : r
      )
    )
    setNotice({
      ar: 'حُفظ داخل الوحدة محلياً وأُلغي الاعتماد المحاكى. لم يُنشر شيء على منصة.',
      en: 'Saved locally in the module; simulated approval revoked. Nothing was published to a platform.',
    })
  }, [])
  function newDraft() {
    const id = `LOCAL-${String(records.length + 1).padStart(3, '0')}`
    const draft: RfqRecord = {
      ...fixtures[2],
      id,
      title: { ar: 'طلب تجريبي جديد', en: 'New sample request' },
      platform: platform === 'all' ? 'supply' : platform,
      status: 'draft',
      offers: [],
      activity: [
        {
          ar: 'أُنشئت مسودة محلية في هذه الجلسة؛ ليست طلباً حقيقياً.',
          en: 'Local draft created in this session; not a real request.',
        },
      ],
    }
    setRecords((current) => [draft, ...current])
    open(id, 'workspace')
  }
  function resetFilters() {
    setSearch('')
    setStatus('all')
    setPlatform('all')
  }
  const sidebar = (compact: boolean) => (
    <div className={`rfq-sidebar-inner ${compact ? 'is-compact' : ''}`}>
      <div className='rfq-brand'>
        <span className='rfq-brand-type' dir='ltr'>
          RFQ<span>Desk</span>
        </span>
        {!compact && (
          <span>
            {t('مساحة إدارة طلبات التوريد', 'Procurement operations workspace')}
          </span>
        )}
      </div>
      <div className='rfq-nav-section'>
        {!compact && <p>{t('مساحة العمل', 'Workspace')}</p>}
        <nav aria-label={t('التنقل الرئيسي', 'Main navigation')}>
          {navigation.map((item) => (
            <button
              key={item.id}
              data-testid={`nav-${item.id}`}
              title={item[lang]}
              aria-label={item[lang]}
              aria-current={
                view === item.id ||
                (item.id === 'requests' && view === 'detail')
                  ? 'page'
                  : undefined
              }
              onClick={() => navigate(item.id)}
              className='rfq-nav-item'
            >
              <item.icon size={19} />
              {!compact && (
                <>
                  <span>{item[lang]}</span>
                  {item.id === 'approvals' && counts.pending > 0 && (
                    <b>{counts.pending}</b>
                  )}
                  {item.id === 'archive' && counts.archived > 0 && (
                    <b>{counts.archived}</b>
                  )}
                  {item.id === 'deleted' && counts.deleted > 0 && (
                    <b>{counts.deleted}</b>
                  )}
                </>
              )}
            </button>
          ))}
        </nav>
      </div>
      {!compact && (
        <div className='rfq-nav-section rfq-sidebar-platforms'>
          <p>{t('المنصات التجريبية', 'Demo platforms')}</p>
          {platforms.map((p) => (
            <button
              key={p.id}
              className='rfq-nav-item'
              onClick={() => {
                setPlatform(p.id)
                setStatus('all')
                setSearch('')
                navigate('requests')
              }}
            >
              <span
                className={`rfq-platform-dot ${p.readonly ? 'readonly' : ''}`}
              />
              <span>{p.name[lang]}</span>
              <small>
                {activeRecords.filter((r) => r.platform === p.id).length}
              </small>
            </button>
          ))}
        </div>
      )}
      <div className='rfq-sidebar-bottom'>
        {!compact && (
          <div className='rfq-local-card'>
            <Unplug size={18} />
            <strong>
              {t('بيئة محلية معزولة', 'Isolated local prototype')}
            </strong>
            <p>
              {t(
                'لا اتصالات بالمنصات. لا إرسال فعلي.',
                'No platform connections. No actual sends.'
              )}
            </p>
          </div>
        )}
        <button
          className='rfq-profile'
          title={t('إعداد الدور التجريبي', 'Configure demo role')}
          onClick={() => navigate('settings')}
        >
          <span className='rfq-avatar'>
            <ShieldCheck size={20} />
          </span>
          {!compact && (
            <>
              <span>
                <strong>
                  {t(
                    role === 'manager' ? 'مدير تجريبي' : 'موظف تجريبي',
                    role === 'manager' ? 'Demo manager' : 'Demo staff'
                  )}
                </strong>
                <small>{t('محاكاة الدور فقط', 'Role simulation only')}</small>
              </span>
              <ChevronDown size={15} />
            </>
          )}
        </button>
      </div>
    </div>
  )

  const filters = (
    <div className='rfq-filters'>
      <div className='rfq-search'>
        <Search size={18} />
        <Input
          data-testid='request-search'
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder={t(
            'ابحث بالعنوان أو الرقم أو المنشأة…',
            'Search title, reference or organization…'
          )}
          aria-label={t('البحث في الطلبات', 'Search requests')}
        />
      </div>
      <label>
        <span className='sr-only'>{t('تصفية المنصة', 'Filter platform')}</span>
        <select value={platform} onChange={(e) => setPlatform(e.target.value)}>
          <option value='all'>{t('كل المنصات', 'All platforms')}</option>
          {platforms.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name[lang]}
            </option>
          ))}
        </select>
      </label>
      <label>
        <span className='sr-only'>{t('تصفية الحالة', 'Filter status')}</span>
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value='all'>{t('كل الحالات', 'All statuses')}</option>
          {Object.entries(statusLabels).map(([key, label]) => (
            <option key={key} value={key}>
              {label[lang]}
            </option>
          ))}
        </select>
      </label>
      {(platform !== 'all' || status !== 'all' || search) && (
        <Button variant='ghost' onClick={resetFilters}>
          <X size={14} />
          {t('مسح', 'Clear')}
        </Button>
      )}
    </div>
  )

  const heading =
    view === 'detail' || view === 'workspace'
      ? selected.title[lang]
      : navigation.find((n) => n.id === view)?.[lang]
  return (
    <div
      data-testid='rfq-app'
      className={`rfq-app ${collapsed ? 'rfq-collapsed' : ''} ${view === 'workspace' ? 'rfq-editor-focus' : ''}`}
      data-editor-focus={view === 'workspace' ? 'true' : 'false'}
      dir={lang === 'ar' ? 'rtl' : 'ltr'}
      lang={lang}
    >
      <a className='rfq-skip' href='#rfq-content'>
        {t('تجاوز إلى المحتوى', 'Skip to content')}
      </a>
      <aside className='rfq-sidebar'>{sidebar(collapsed)}</aside>
      <div className='rfq-main'>
        <header className='rfq-topbar'>
          <div className='rfq-inline'>
            <Button
              className='rfq-desktop-menu'
              variant='ghost'
              size='icon'
              aria-expanded={!collapsed}
              aria-label={t(
                'طي أو توسيع القائمة',
                'Collapse or expand sidebar'
              )}
              onClick={() => setCollapsed(!collapsed)}
            >
              <Menu size={20} />
            </Button>
            <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
              <SheetTrigger asChild>
                <Button
                  data-testid='mobile-menu'
                  className='rfq-mobile-menu'
                  variant='ghost'
                  size='icon'
                  aria-label={t('فتح قائمة التنقل', 'Open navigation menu')}
                >
                  <Menu size={20} />
                </Button>
              </SheetTrigger>
              <SheetContent side='left' className='rfq-mobile-sheet'>
                <SheetHeader className='sr-only'>
                  <SheetTitle>
                    {t('قائمة RFQ Desk', 'RFQ Desk navigation')}
                  </SheetTitle>
                  <SheetDescription>
                    {t(
                      'التنقل بين شاشات النموذج المحلي',
                      'Navigate the local prototype'
                    )}
                  </SheetDescription>
                </SheetHeader>
                {sidebar(false)}
              </SheetContent>
            </Sheet>
            <span className='rfq-breadcrumb'>
              RFQ Desk <span>/</span> {heading}
            </span>
          </div>
          <div className='rfq-inline'>
            <SyncStatus lang={lang} reloadLocal={reloadLocal} />
            <span className='rfq-local-indicator'>
              <i />
              {t('محلي فقط', 'Local only')}
            </span>
            <Button
              data-testid='language-toggle'
              variant='ghost'
              size='sm'
              onClick={() => setLang(lang === 'ar' ? 'en' : 'ar')}
              aria-label={t(
                'Switch interface to English',
                'تغيير الواجهة إلى العربية'
              )}
            >
              <Globe2 size={16} />
              {lang === 'ar' ? 'English' : 'العربية'}
            </Button>
            <Button
              data-testid='theme-toggle'
              variant='ghost'
              size='icon'
              onClick={() =>
                setTheme(resolvedTheme === 'dark' ? 'light' : 'dark')
              }
              aria-label={t(
                resolvedTheme === 'dark'
                  ? 'تفعيل المظهر الفاتح'
                  : 'تفعيل المظهر الداكن',
                resolvedTheme === 'dark' ? 'Use light theme' : 'Use dark theme'
              )}
            >
              {resolvedTheme === 'dark' ? (
                <Sun size={18} />
              ) : (
                <Moon size={18} />
              )}
            </Button>
          </div>
        </header>
        <div className='rfq-prototype-banner'>
          <Unplug size={15} />
          <span>
            {view === 'ai'
              ? t(
                  'ربط AI محلي — موافقات خادم، دون نشر للمنصات',
                  'Local AI integration — server review, no platform publishing'
                )
              : t(
                  'نموذج تفاعلي — بيانات تجريبية، غير متصل بالمنصات',
                  'Interactive prototype — synthetic data, not connected to platforms'
                )}
          </span>
          <span className='rfq-banner-end'>
            {t('للمراجعة البصرية فقط', 'For visual review only')}
          </span>
        </div>
        <main id='rfq-content' className='rfq-content' tabIndex={-1}>
          {storageError && (
            <div role='alert' className='rfq-note rfq-storage-warning'>
              {storageError[lang]}
            </div>
          )}
          <div className='rfq-page-heading'>
            <div>
              {(view === 'detail' || view === 'workspace') && (
                <RfqIconAction
                  data-testid='detail-back'
                  className='rfq-back'
                  variant='ghost'
                  label={t(
                    view === 'workspace' ? 'تفاصيل الطلب' : 'رجوع إلى الطلبات',
                    view === 'workspace'
                      ? 'Request details'
                      : 'Back to requests'
                  )}
                  onClick={() =>
                    navigate(view === 'workspace' ? 'detail' : 'requests')
                  }
                >
                  <BackArrow size={15} aria-hidden='true' />
                </RfqIconAction>
              )}
              <h1>
                {view === 'overview'
                  ? t(
                      'كل طلب، في مكانه الصحيح.',
                      'Every request, in the right place.'
                    )
                  : heading}
              </h1>
              <p>
                {view === 'overview'
                  ? t(
                      'نظرة واضحة على دورة الطلب، من المسودة إلى محاكاة النشر.',
                      'A clear view of the request cycle, from draft to publication simulation.'
                    )
                  : view === 'requests'
                    ? t(
                        'ابحث، راجع، وانتقل إلى مساحة الطلب. كل البيانات هنا مصطنعة.',
                        'Search, review and open a request workspace. All records here are synthetic.'
                      )
                    : view === 'workspace'
                      ? t(
                          'المستند الأصلي داخل مساحة العمل، بلا إعادة تصميم أو اتصال خلفي.',
                          'The original document embedded in the workspace, without redesign or backend connections.'
                        )
                      : t(
                          'مساحة محلية للمراجعة والتجربة، وليست نظام تشغيل حقيقياً.',
                          'A local space for review and exploration, not a live operational system.'
                        )}
              </p>
            </div>
            {['overview', 'requests'].includes(view) && (
              <Button className='rfq-primary' onClick={newDraft}>
                <Plus size={17} />
                {t('محاكاة طلب جديد', 'Simulate new request')}
              </Button>
            )}
            {view === 'detail' && (
              <Button
                className='rfq-primary'
                disabled={selectedReadOnly}
                onClick={() => navigate('workspace')}
              >
                <FilePenLine size={16} />
                {t('فتح مساحة الطلب', 'Open workspace')}
              </Button>
            )}
          </div>
          {notice && (
            <div className='rfq-feedback' role='status'>
              <CheckCheck size={18} />
              <span>{notice[lang]}</span>
              <button
                onClick={() => setNotice(null)}
                aria-label={t('إغلاق التنبيه', 'Dismiss notice')}
              >
                <X size={16} />
              </button>
            </div>
          )}
          {view === 'overview' && (
            <>
              <div className='rfq-stat-grid'>
                {[
                  {
                    label: t('إجمالي الطلبات', 'All requests'),
                    value: counts.total,
                    icon: Files,
                    note: t(
                      'ضمن مجموعة البيانات التجريبية',
                      'In the synthetic fixture set'
                    ),
                    go: 'requests' as View,
                  },
                  {
                    label: t('بانتظار الاعتماد', 'Awaiting approval'),
                    value: counts.pending,
                    icon: ClipboardCheck,
                    note: t(
                      'تحتاج مراجعة المدير التجريبي',
                      'Need demo manager review'
                    ),
                    go: 'approvals' as View,
                  },
                  {
                    label: t('محاكاة النشر', 'Publication simulations'),
                    value: counts.published,
                    icon: Globe2,
                    note: t(
                      'لم تُنشر على أي منصة فعلية',
                      'Not published to any actual platform'
                    ),
                    go: 'sends' as View,
                  },
                  {
                    label: t('عروض الموردين', 'Supplier offers'),
                    value: counts.offers,
                    icon: Building2,
                    note: t(
                      'بلا أسعار أو التزامات تجارية',
                      'No prices or commercial commitments'
                    ),
                    go: 'offers' as View,
                  },
                ].map((stat, i) => (
                  <button
                    key={stat.label}
                    className={`rfq-stat rfq-stat-${i}`}
                    onClick={() => {
                      if (stat.go === 'requests') resetFilters()
                      navigate(stat.go)
                    }}
                  >
                    <div>
                      <span>{stat.label}</span>
                      <stat.icon size={19} />
                    </div>
                    <strong>
                      {stat.value.toLocaleString(
                        lang === 'ar' ? 'ar-EG' : 'en-US'
                      )}
                    </strong>
                    <small>{stat.note}</small>
                  </button>
                ))}
              </div>
              <div className='rfq-overview-grid'>
                <Card className='rfq-card' data-testid='overview-requests'>
                  <CardHeader className='rfq-card-heading'>
                    <div>
                      <CardTitle>
                        {t(
                          'طلبات تحتاج إلى خطوة تالية',
                          'Requests ready for the next step'
                        )}
                      </CardTitle>
                      <p>
                        {t(
                          'سجلات مصطنعة مرتبة حسب أولوية المراجعة',
                          'Synthetic records, ordered for review'
                        )}
                      </p>
                    </div>
                    <Button
                      variant='ghost'
                      size='sm'
                      onClick={() => {
                        resetFilters()
                        navigate('requests')
                      }}
                    >
                      {t('كل الطلبات', 'All requests')}
                      <ArrowUpRight size={16} />
                    </Button>
                  </CardHeader>
                  <CardContent className='rfq-table-content'>
                    <RequestTable
                      records={activeRecords.slice(0, 5)}
                      lang={lang}
                      open={open}
                      rowActions={rowActions}
                    />
                  </CardContent>
                  <div className='rfq-card-footer'>
                    {t(
                      `عرض ${Math.min(activeRecords.length, 5)} من ${activeRecords.length} سجلات تجريبية`,
                      `Showing ${Math.min(activeRecords.length, 5)} of ${activeRecords.length} synthetic records`
                    )}
                  </div>
                </Card>
                <Card
                  className='rfq-card rfq-home-approvals'
                  data-testid='overview-approvals'
                >
                  <CardHeader className='rfq-card-heading'>
                    <div>
                      <CardTitle>
                        <ClipboardCheck size={20} aria-hidden='true' />
                        {t(
                          'الاعتمادات — بانتظار مراجعة المدير',
                          'Approvals — awaiting manager review'
                        )}{' '}
                        <span className='rfq-heading-count'>
                          {counts.pending}
                        </span>
                      </CardTitle>
                      <p>
                        {t(
                          'افتح الطلب لمراجعته قبل الاعتماد المحلي. تظهر هنا جميع الطلبات النشطة المعلقة، دون اختصار.',
                          'Open a request to review it before local approval. All active pending requests appear here, without truncation.'
                        )}
                      </p>
                    </div>
                  </CardHeader>
                  <CardContent className='rfq-table-content'>
                    {counts.pending ? (
                      <RequestTable
                        records={activeRecords.filter(
                          (record) => record.status === 'pending'
                        )}
                        lang={lang}
                        open={open}
                        rowActions={rowActions}
                      />
                    ) : (
                      <div
                        className='rfq-empty'
                        data-testid='overview-approvals-empty'
                      >
                        <ClipboardCheck size={28} />
                        <h3>
                          {t(
                            'لا توجد طلبات بانتظار الاعتماد',
                            'No requests awaiting approval'
                          )}
                        </h3>
                      </div>
                    )}
                  </CardContent>
                  <div className='rfq-card-footer'>
                    {t(
                      'اعتمادات النموذج محلية وليست حماية خادم. طلبات AI وموافقاتها المحفوظة بالخادم تظل في صفحة MCP المنفصلة.',
                      'Prototype approvals are local, not server authorization. AI requests and server-persisted reviews remain on the separate MCP page.'
                    )}
                  </div>
                </Card>
              </div>
              <div className='rfq-platform-strip'>
                <div>
                  <Globe2 size={19} />
                  <strong>{t('منصات العمل', 'Workspace platforms')}</strong>
                </div>
                {platforms.map((p) => (
                  <button
                    key={p.id}
                    onClick={() => {
                      setPlatform(p.id)
                      setStatus('all')
                      setSearch('')
                      navigate('requests')
                    }}
                  >
                    <span
                      className={`rfq-platform-dot ${p.readonly ? 'readonly' : ''}`}
                    />
                    {p.name[lang]}
                    <small>
                      {t(
                        p.readonly ? 'قراءة فقط' : 'محاكاة محلية',
                        p.readonly ? 'Read-only' : 'Local simulation'
                      )}
                    </small>
                  </button>
                ))}
              </div>
            </>
          )}
          {view === 'reports' && (
            <PlatformReports records={records} lang={lang} />
          )}
          {view === 'offers' && (
            <Card className='rfq-card' data-testid='offers-view'>
              <CardHeader className='rfq-card-heading'>
                <div>
                  <CardTitle>
                    {t('عروض الموردين', 'Supplier offers')}{' '}
                    <span className='rfq-heading-count'>{counts.offers}</span>
                  </CardTitle>
                  <p>
                    {t(
                      'كل عنصر عرض واحد مرتبط بطلب؛ البيانات تجريبية ولا تتضمن أسعارًا أو التزامات تجارية.',
                      'Each item is one offer linked to a request; these are synthetic records without prices or commercial commitments.'
                    )}
                  </p>
                </div>
              </CardHeader>
              <CardContent>
                <SupplierOffers
                  records={records}
                  lang={lang}
                  role={role}
                  canPersist={!persistenceBlocked}
                  saveRecords={persistOfferRecords}
                  preview={(id) => open(id, 'workspace', 'preview')}
                />
              </CardContent>
            </Card>
          )}
          {(view === 'requests' ||
            view === 'archive' ||
            view === 'deleted') && (
            <Card className='rfq-card'>
              <CardHeader className='rfq-card-heading'>
                <CardTitle>
                  {view === 'archive'
                    ? t('الطلبات المؤرشفة', 'Archived requests')
                    : view === 'deleted'
                      ? t(
                          'المحذوفات القابلة للاسترجاع',
                          'Recoverable recycle bin'
                        )
                      : t('دليل الطلبات', 'Request register')}{' '}
                  <span className='rfq-heading-count'>{filtered.length}</span>
                </CardTitle>
                <span className='rfq-small'>
                  {t(
                    'سجلات محفوظة في هذا المتصفح فقط',
                    'Records stored in this browser only'
                  )}
                </span>
              </CardHeader>
              <CardContent className='rfq-table-content'>
                {view !== 'requests' && (
                  <div className='rfq-note'>
                    {t(
                      'استرجاع الطلب يعيده كمسودة تحتاج اعتمادًا جديدًا. لا يوجد حذف نهائي هنا.',
                      'Restoring returns a draft requiring fresh approval. No permanent deletion is provided here.'
                    )}
                  </div>
                )}
                {filters}
                <RequestTable
                  records={filtered}
                  lang={lang}
                  open={open}
                  rowActions={rowActions}
                />
              </CardContent>
            </Card>
          )}
          {view === 'detail' && (
            <>
              <div className='rfq-detail-top'>
                <span className='rfq-reference' dir='ltr'>
                  {selected.id}
                </span>
                <StatusBadge status={selected.status} lang={lang} />
                <RequestRowActions
                  record={selected}
                  lang={lang}
                  {...rowActions}
                />
                <span className='rfq-small'>
                  {
                    platforms.find((p) => p.id === selected.platform)?.name[
                      lang
                    ]
                  }
                </span>
              </div>
              <div className='rfq-detail-grid'>
                <div>
                  <Card className='rfq-card'>
                    <CardHeader>
                      <CardTitle>{t('موجز الطلب', 'Request brief')}</CardTitle>
                    </CardHeader>
                    <CardContent>
                      <p className='rfq-description' dir='auto'>
                        {selected.description[lang]}
                      </p>
                      <dl className='rfq-meta-grid'>
                        <div>
                          <dt>{t('القطاع', 'Sector')}</dt>
                          <dd>{selected.sector[lang]}</dd>
                        </div>
                        <div>
                          <dt>{t('موقع التسليم', 'Delivery location')}</dt>
                          <dd>{selected.location[lang]}</dd>
                        </div>
                        <div>
                          <dt>
                            {t(
                              'آخر موعد • تاريخ عينة',
                              'Deadline • sample date'
                            )}
                          </dt>
                          <dd dir='ltr'>{selected.expiry}</dd>
                        </div>
                        <div>
                          <dt>{t('مصدر البيانات', 'Data source')}</dt>
                          <dd>
                            {t(
                              'سجل مصطنع للمراجعة',
                              'Synthetic review fixture'
                            )}
                          </dd>
                        </div>
                      </dl>
                    </CardContent>
                  </Card>
                  <Card className='rfq-card rfq-detail-tabs'>
                    <CardContent>
                      <Tabs
                        defaultValue='offers'
                        dir={lang === 'ar' ? 'rtl' : 'ltr'}
                      >
                        <TabsList>
                          <TabsTrigger value='offers'>
                            {t('العروض التجريبية', 'Synthetic offers')} (
                            {activeOffers(selected).length})
                          </TabsTrigger>
                          <TabsTrigger value='activity'>
                            {t('سجل النشاط المحلي', 'Local activity')}
                          </TabsTrigger>
                        </TabsList>
                        <TabsContent value='offers'>
                          {activeOffers(selected).length ? (
                            activeOffers(selected).map((offer) => (
                              <div key={offer.id} className='rfq-offer-row'>
                                <span className='rfq-file-icon'>
                                  <Building2 size={18} />
                                </span>
                                <div>
                                  <strong>{offer.company[lang]}</strong>
                                  <p>{offer.note[lang]}</p>
                                </div>
                                <bdi>{offer.id}</bdi>
                              </div>
                            ))
                          ) : (
                            <div className='rfq-empty'>
                              <Files size={24} />
                              <p>
                                {t(
                                  'لا توجد عروض تجريبية لهذا الطلب.',
                                  'No synthetic offers for this request.'
                                )}
                              </p>
                            </div>
                          )}
                        </TabsContent>
                        <TabsContent value='activity'>
                          <ul className='rfq-timeline'>
                            {selected.activity.map((entry, i) => (
                              <li key={i}>
                                <span />
                                {entry[lang]}
                              </li>
                            ))}
                          </ul>
                        </TabsContent>
                      </Tabs>
                    </CardContent>
                  </Card>
                </div>
                <div>
                  <Card className='rfq-card'>
                    <CardHeader>
                      <CardTitle>{t('الخطوة التالية', 'Next step')}</CardTitle>
                    </CardHeader>
                    <CardContent className='rfq-actions'>
                      <p>
                        {t(
                          'كل الأزرار التالية تغيّر بيانات هذه الجلسة محلياً فقط.',
                          'All actions below change only this local session.'
                        )}
                      </p>
                      {selected.status === 'draft' && (
                        <Button
                          className='rfq-primary'
                          disabled={selectedReadOnly}
                          onClick={() => action(selected, 'submit')}
                        >
                          {t(
                            'محاكاة إرسال للمراجعة',
                            'Simulate review submission'
                          )}
                        </Button>
                      )}
                      {selected.status === 'pending' && (
                        <Button
                          className='rfq-primary'
                          disabled={role !== 'manager'}
                          onClick={() => action(selected, 'approve')}
                        >
                          <ShieldCheck size={16} />
                          {t(
                            'محاكاة اعتماد المدير',
                            'Simulate manager approval'
                          )}
                        </Button>
                      )}
                      {selected.status === 'approved' && (
                        <Button
                          className='rfq-primary'
                          disabled={
                            role !== 'manager' ||
                            platforms.find((p) => p.id === selected.platform)
                              ?.readonly
                          }
                          onClick={() => action(selected, 'publish')}
                        >
                          <Globe2 size={16} />
                          {t('محاكاة نشر محلي', 'Simulate local publication')}
                        </Button>
                      )}
                      {selected.status === 'published' && (
                        <div className='rfq-note'>
                          <CheckCheck size={17} />
                          {t(
                            'نشر محاكى فقط. لا يوجد رابط منشور على منصة.',
                            'Simulated only. There is no live platform publication URL.'
                          )}
                        </div>
                      )}
                      {selected.status === 'closed' && (
                        <p>
                          {t(
                            'هذا السجل مغلق في مجموعة البيانات التجريبية.',
                            'This record is closed in the synthetic fixture set.'
                          )}
                        </p>
                      )}
                      {role !== 'manager' && (
                        <p className='rfq-permission-note'>
                          {t(
                            'يلزم المدير للاعتماد والنشر المحاكى. يمكنك تبديل الدور في الإعدادات.',
                            'Manager role required for approval and simulated publication. Change demo role in settings.'
                          )}
                        </p>
                      )}
                      {platforms.find((p) => p.id === selected.platform)
                        ?.readonly && (
                        <p className='rfq-permission-note'>
                          {t(
                            'هذه المنصة للقراءة فقط؛ محاكاة النشر معطلة.',
                            'This platform is read-only; publication simulation is disabled.'
                          )}
                        </p>
                      )}
                      <Button
                        variant='outline'
                        disabled={selectedReadOnly}
                        onClick={() => navigate('workspace')}
                      >
                        <FilePenLine size={16} />
                        {t(
                          'تحرير ومعاينة المستند الأصلي',
                          'Edit and preview original document'
                        )}
                      </Button>
                    </CardContent>
                  </Card>
                  <div className='rfq-entitlement'>
                    <ShieldCheck size={21} />
                    <strong>
                      {t('تفاصيل مقدم الطلب', 'Requester information')}
                    </strong>
                    <p>
                      {t(
                        'في المنصة الحقيقية: المشترك المؤهل فقط يرى التفاصيل الكاملة. الزائر وغير المؤهل لا يريانها. جرّب الحالتين داخل معاينة المستند؛ التبديل هنا ليس تحقق اشتراك.',
                        'On the real platform, only eligible subscribers see full requester details. Guests and ineligible users do not. Explore both in the document preview; toggling is not subscription verification.'
                      )}
                    </p>
                  </div>
                </div>
              </div>
            </>
          )}
          {view === 'workspace' && (
            <>
              <header className='rfq-focus-toolbar'>
                <RfqIconAction
                  data-testid='editor-back'
                  variant='outline'
                  label={t('رجوع للوحة', 'Back to dashboard')}
                  onClick={() => navigate(workspaceReturn)}
                >
                  <BackArrow size={16} aria-hidden='true' />
                </RfqIconAction>
                <div className='rfq-focus-title'>
                  <span dir='ltr'>RFQ Desk</span>
                  <h1>{selected.title[lang]}</h1>
                </div>
                <label className='rfq-focus-record'>
                  <span className='sr-only'>
                    {t('اختيار الطلب للتحرير', 'Choose request to edit')}
                  </span>
                  <select
                    data-testid='editor-record'
                    value={selected.id}
                    onChange={(e) => setSelectedId(e.target.value)}
                  >
                    {selectedReadOnly && (
                      <option value={selected.id}>
                        {selected.id} — {selected.title[lang]}
                      </option>
                    )}
                    {activeRecords.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.id} — {r.title[lang]}
                      </option>
                    ))}
                  </select>
                </label>
                <Button
                  data-testid='editor-new-draft'
                  size='sm'
                  variant='outline'
                  onClick={newDraft}
                >
                  <Plus size={15} />
                  {t('مسودة جديدة', 'New draft')}
                </Button>
                <Button
                  data-testid='focus-language-toggle'
                  size='sm'
                  variant='ghost'
                  onClick={() => setLang(lang === 'ar' ? 'en' : 'ar')}
                >
                  <Globe2 size={16} />
                  {lang === 'ar' ? 'English' : 'العربية'}
                </Button>
                <Button
                  data-testid='focus-theme-toggle'
                  size='icon'
                  variant='ghost'
                  aria-label={t('تغيير مظهر المحرر', 'Toggle editor theme')}
                  onClick={() =>
                    setTheme(resolvedTheme === 'dark' ? 'light' : 'dark')
                  }
                >
                  {resolvedTheme === 'dark' ? (
                    <Sun size={18} />
                  ) : (
                    <Moon size={18} />
                  )}
                </Button>
              </header>
              <EmbeddedWorkspace
                key={`${selected.id}:${workspaceMode}`}
                record={selected}
                lang={lang}
                onSaved={moduleSaved}
                startMode={workspaceMode}
                readOnly={selectedReadOnly}
                fullPage
              />
            </>
          )}
          {view === 'ai' && <AiReview lang={lang} />}
          {view === 'platforms' && (
            <div className='rfq-platform-grid'>
              {platforms.map((p) => (
                <Card className='rfq-card' key={p.id}>
                  <CardHeader>
                    <Globe2 size={26} className='rfq-emerald' />
                    <CardTitle>{p.name[lang]}</CardTitle>
                    <Badge variant='outline'>
                      {t(
                        p.readonly ? 'قراءة فقط' : 'محاكاة محلية فقط',
                        p.readonly ? 'Read-only' : 'Local simulation only'
                      )}
                    </Badge>
                  </CardHeader>
                  <CardContent>
                    <p className='rfq-description'>
                      {t(
                        'لا توجد مفاتيح API أو جلسات أو اتصالات لهذه المنصة. هذا تعريف تجريبي لعرض حالات الواجهة.',
                        'No API keys, sessions or connections exist for this platform. This demo definition illustrates UI states.'
                      )}
                    </p>
                    <div className='rfq-platform-count'>
                      <strong>
                        {
                          activeRecords.filter((r) => r.platform === p.id)
                            .length
                        }
                      </strong>
                      {t('طلبات مصطنعة', 'synthetic requests')}
                    </div>
                    <Button
                      variant='outline'
                      onClick={() => {
                        setPlatform(p.id)
                        setStatus('all')
                        setSearch('')
                        navigate('requests')
                      }}
                    >
                      {t('عرض طلبات المنصة', 'View platform requests')}
                      <ArrowUpRight size={16} />
                    </Button>
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
          {view === 'approvals' && (
            <>
              <div className='rfq-note'>
                <ShieldCheck size={18} />
                {t('دور الجلسة:', 'Session role:')}{' '}
                <strong>
                  {t(
                    role === 'manager' ? 'مدير تجريبي' : 'موظف تجريبي',
                    role === 'manager' ? 'Demo manager' : 'Demo staff'
                  )}
                </strong>
                .{' '}
                {t(
                  'افتح الطلب لمراجعة التفاصيل قبل محاكاة الاعتماد.',
                  'Open a request to review its details before simulating approval.'
                )}
              </div>
              <Card className='rfq-card'>
                <CardHeader>
                  <CardTitle>
                    {t('بانتظار مراجعة المدير', 'Awaiting manager review')} (
                    {counts.pending})
                  </CardTitle>
                </CardHeader>
                <CardContent className='rfq-table-content'>
                  <RequestTable
                    records={activeRecords.filter(
                      (r) => r.status === 'pending'
                    )}
                    lang={lang}
                    open={open}
                    rowActions={rowActions}
                  />
                </CardContent>
              </Card>
            </>
          )}
          {view === 'sends' && (
            <Card className='rfq-card'>
              <CardHeader>
                <CardTitle>
                  {t('محاكاة سجل الإرسال', 'Send log simulation')}
                </CardTitle>
                <p>
                  {t(
                    'الأزرار تسجل حدثاً محلياً فقط؛ لا بريد، لا مستلمون، ولا اتصال خارجي.',
                    'Buttons record local events only: no email, recipients or external connections.'
                  )}
                </p>
              </CardHeader>
              <CardContent>
                {records
                  .filter((r) => r.status === 'published')
                  .map((r) => (
                    <div className='rfq-send-row' key={r.id}>
                      <div>
                        <strong>{r.title[lang]}</strong>
                        <small>
                          <bdi>{r.id}</bdi> —{' '}
                          {t(
                            'نشر محاكى، ليس إرسالاً فعلياً',
                            'Simulated publication, not an actual send'
                          )}
                        </small>
                      </div>
                      <Button
                        variant='outline'
                        disabled={sendLog.includes(r.id)}
                        onClick={() => {
                          setSendLog((current) => [...current, r.id])
                          setNotice({
                            ar: 'سُجلت محاكاة الإرسال في ذاكرة الجلسة فقط. لم تُرسل أي رسالة.',
                            en: 'Send simulation recorded in session memory only. No message was sent.',
                          })
                        }}
                      >
                        <Send size={15} />
                        {sendLog.includes(r.id)
                          ? t(
                              'محاكاة مسجلة محلياً',
                              'Simulation recorded locally'
                            )
                          : t('محاكاة تسجيل إرسال', 'Simulate send log entry')}
                      </Button>
                    </div>
                  ))}
                <div className='rfq-note'>
                  {t(
                    `أحداث إرسال محاكاة في هذه الجلسة: ${sendLog.length}. لا توجد إيصالات تسليم حقيقية.`,
                    `Simulated send events this session: ${sendLog.length}. No real delivery receipts exist.`
                  )}
                </div>
              </CardContent>
            </Card>
          )}
          {view === 'settings' && (
            <div className='rfq-settings-grid'>
              <Card className='rfq-card'>
                <CardHeader>
                  <CardTitle>{t('الدور التجريبي', 'Simulated role')}</CardTitle>
                  <p>
                    {t(
                      'ليس تسجيل دخول ولا تحقق صلاحيات حقيقي.',
                      'Not a login or real authorization check.'
                    )}
                  </p>
                </CardHeader>
                <CardContent>
                  <label className='rfq-field-label' htmlFor='rfq-role'>
                    {t('دور هذه الجلسة', 'Role for this session')}
                  </label>
                  <select
                    id='rfq-role'
                    value={role}
                    onChange={(e) => {
                      setRole(e.target.value as Role)
                      setNotice({
                        ar: 'تغيّر الدور التجريبي محلياً فقط.',
                        en: 'Demo role changed locally only.',
                      })
                    }}
                  >
                    <option value='manager'>
                      {t(
                        'مدير — اعتماد ونشر محاكى',
                        'Manager — simulated approval and publication'
                      )}
                    </option>
                    <option value='staff'>
                      {t(
                        'موظف — تحرير وإرسال للمراجعة فقط',
                        'Staff — edit and submit for review only'
                      )}
                    </option>
                  </select>
                  <p className='rfq-small'>
                    {t(
                      'تُطبق قيود الدور داخل دالة الانتقال أيضاً، وليست مجرد أزرار معطلة. يلزم تحقق خادم عند التكامل الحقيقي.',
                      'Role constraints also run in the transition function, not just disabled buttons. Real integration requires server authorization.'
                    )}
                  </p>
                </CardContent>
              </Card>
              <Card className='rfq-card'>
                <CardHeader>
                  <CardTitle>
                    {t('اللغة والمظهر', 'Language and appearance')}
                  </CardTitle>
                </CardHeader>
                <CardContent>
                  <label className='rfq-field-label' htmlFor='rfq-language'>
                    {t('لغة الواجهة', 'Interface language')}
                  </label>
                  <select
                    id='rfq-language'
                    value={lang}
                    onChange={(e) => setLang(e.target.value as Language)}
                  >
                    <option value='ar'>العربية — RTL</option>
                    <option value='en'>English — LTR</option>
                  </select>
                  <label className='rfq-field-label' htmlFor='rfq-theme'>
                    {t('المظهر', 'Appearance')}
                  </label>
                  <select
                    id='rfq-theme'
                    value={resolvedTheme}
                    onChange={(e) =>
                      setTheme(e.target.value as 'light' | 'dark')
                    }
                  >
                    <option value='light'>{t('فاتح', 'Light')}</option>
                    <option value='dark'>{t('داكن', 'Dark')}</option>
                  </select>
                </CardContent>
              </Card>
              <Card className='rfq-card rfq-settings-origin'>
                <CardHeader>
                  <CardTitle>
                    {t(
                      'عن هذا النموذج وحدوده',
                      'Prototype origin and limitations'
                    )}
                  </CardTitle>
                </CardHeader>
                <CardContent>
                  <p>
                    {t(
                      'الغلاف مبني على Shadcn Admin من Sat Naing، ترخيص MIT. المستندات الأصلية مضمّنة وليست معاد تصميمها. تراخيص المصدر محفوظة في الحزمة.',
                      'Shell based on Shadcn Admin by Sat Naing, MIT licensed. Original documents are embedded, not redesigned. Source licenses are preserved in the package.'
                    )}
                  </p>
                  <p>
                    {t(
                      'الطلبات وحالات الأرشيف والمحذوفات محفوظة في هذا المتصفح فقط. الدور وسجل الإرسال المحاكى مؤقتان للجلسة. المحرر يحفظ مستنداته محليًا؛ لا يوجد حفظ على خادم أو مزامنة حقيقية.',
                      'Requests, archive and recycle-bin state are stored in this browser only. Role and simulated send logs last for the session. Editor documents remain local; there is no server storage or live synchronization.'
                    )}
                  </p>
                  <Button
                    variant='outline'
                    onClick={() => {
                      setPersistenceBlocked(false)
                      setStorageError(null)
                      setRecords(fixtures)
                      setSendLog([])
                      resetFilters()
                      setNotice({
                        ar: 'أُعيدت بيانات الغلاف التجريبية فقط؛ لم تُحذف مستندات المحرر المحلية.',
                        en: 'Shell fixtures reset only; local editor documents were not deleted.',
                      })
                    }}
                  >
                    {t('إعادة بيانات الغلاف التجريبية', 'Reset shell fixtures')}
                  </Button>
                </CardContent>
              </Card>
            </div>
          )}
          <footer className='rfq-footer'>
            <span>
              RFQ Desk <span> / </span>
              {t('نموذج محلي للمراجعة', 'Local review prototype')}
            </span>
            <span>
              {view === 'ai'
                ? t(
                    'مراجعة محلية عبر MCP والخادم • بلا نشر للمنصات',
                    'Local MCP/server review • no platform publishing'
                  )
                : t(
                    'بيانات مصطنعة • أوقات عينة ثابتة • بلا تكامل PHP/API',
                    'Synthetic records • fixed sample times • no PHP/API integration'
                  )}
            </span>
          </footer>
        </main>
      </div>
      <AlertDialog
        open={deleteId !== null}
        onOpenChange={(value) => {
          if (!value) setDeleteId(null)
        }}
      >
        <AlertDialogContent
          className='rfq-local-dialog'
          dir={lang === 'ar' ? 'rtl' : 'ltr'}
        >
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t('نقل الطلب إلى المحذوفات؟', 'Move request to recycle bin?')}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {deleteId} — {records.find((r) => r.id === deleteId)?.title[lang]}
              <br />
              {t(
                'هذا إجراء محلي قابل للاسترجاع، وليس حذفًا نهائيًا. المستندات والمرفقات المحلية لن تُمسح.',
                'This local action is reversible, not permanent deletion. Local documents and attachments are retained.'
              )}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel data-testid='delete-cancel'>
              {t('إلغاء', 'Cancel')}
            </AlertDialogCancel>
            <AlertDialogAction
              data-testid='delete-confirm'
              onClick={() => {
                if (deleteId) applyCollection(deleteId, 'delete')
                setDeleteId(null)
              }}
            >
              {t('نقل للمحذوفات', 'Move to recycle bin')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}
