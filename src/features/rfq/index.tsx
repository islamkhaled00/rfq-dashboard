import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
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
  ChevronUp,
  ChevronsUpDown,
  ClipboardCheck,
  Columns3,
  ExternalLink,
  Paperclip,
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
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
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
import { NeumorphicKpiCard } from '@/components/neumorphic/kpi-card'
import { AdminConsole } from './admin'
import { AiReview } from './ai-review'
import {
  BRIDGE,
  centralApiFor,
  controlledRecord,
  mergeAcknowledgedRecord,
  isolateCentralEntries,
  listCentralFor,
  saveCentralFor,
  type CentralEntry,
  type CentralEvent,
} from './central-api'
import { CentralReview } from './central-review'
import './central-shell.css'
import { persistCollectionMove } from './collection-store'
import './editor-focus.css'
import { EmbeddedWorkspace } from './embedded-workspace'
import { ExportCenter } from './export-center'
import { loadPresets, removePreset, savePreset } from './filter-presets'
import { RfqIconAction } from './icon-action'
import {
  activeOffers,
  exportRecord,
  filterRequests,
  fixtures,
  platforms,
  statusLabels,
  summarize,
  type Language,
  type RequestAction,
  type RfqRecord,
  type Role,
  type Status,
} from './model'
import { Notifications } from './notifications'
import {
  offerWorkspaceDocument,
  saveSanitizedOfferDocument,
} from './offer-workspace'
import { PlatformDirectory } from './platform-directory'
import { localPlatformSnapshot } from './platform-directory-data'
import {
  queryRegister,
  registerSectorKey,
  registerPlatformName,
  deadlineState,
  deadlineLabels,
} from './register-query'
import { PlatformReports } from './reports'
import { reportPlatforms } from './reports/metadata'
import './request-actions.css'
import { updateRequestDocument, type EditorDocument } from './request-document'
import {
  loadLocalRecords,
  moveRequest,
  recordsStorageKey,
  type CollectionAction,
} from './request-lifecycle'
import { RequestRowActions, type RowActionProps } from './request-row-actions'
import { makeLocalDraft, persistRequestRecords } from './request-store'
import {
  emptyRequestRecord,
  requestTypes,
  type RequestType,
  type SupplierRequestDetails,
} from './request-type'
import './rfq.css'
import { StatusPanel } from './status-panel'
import { SupplierRequestForm } from './supplier-form'
import {
  serializeSupplierOfferRecords,
  type OfferTarget,
} from './supplier-offer-lifecycle'
import { SupplierOffers } from './supplier-offers'
import { SyncStatus } from './sync-status'
import { pushUndo, consumeUndo } from './undo'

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
  | 'admin'
const navigationItems = [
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
  {
    id: 'admin',
    ar: 'الإدارة',
    en: 'Administration',
    icon: ShieldCheck,
  },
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

type RequestColumn =
  | 'platform'
  | 'status'
  | 'deadline'
  | 'sector'
  | 'suppliers'
  | 'quotations'
  | 'attachments'
  | 'link'

type RequestSortKey =
  | 'title'
  | 'platform'
  | 'status'
  | 'deadline'
  | 'sector'
  | 'suppliers'
  | 'quotations'

const REQUEST_COLUMNS: { id: RequestColumn; ar: string; en: string }[] = [
  { id: 'platform', ar: 'المنصة', en: 'Platform' },
  { id: 'status', ar: 'الحالة', en: 'Status' },
  { id: 'deadline', ar: 'آخر موعد • عينة', en: 'Deadline • sample' },
  { id: 'sector', ar: 'القطاع', en: 'Sector' },
  { id: 'suppliers', ar: 'الموردون', en: 'Suppliers' },
  { id: 'quotations', ar: 'عروض الأسعار', en: 'Quotations' },
  { id: 'attachments', ar: 'المرفقات', en: 'Attachments' },
  { id: 'link', ar: 'رابط النشر', en: 'Published link' },
]

/**
 * The same table renders both registers: the reference, platform, status, deadline, sector,
 * supplier/offer counts and row actions all read the record, not the register.
 */
export function RequestTable({
  records,
  lang,
  open,
  rowActions,
  now = new Date(),
  selection,
  publishedLinks,
  emailStates,
  emailUnavailable = false,
}: {
  records: RfqRecord[]
  lang: Language
  open: (id: string) => void
  rowActions: RowActionProps
  now?: Date
  selection?: {
    ids: string[]
    toggle: (id: string) => void
    toggleAll: (ids: string[]) => void
  }
  /** Real published URLs, keyed by RFQ id. Nothing is rendered when a record has no URL. */
  publishedLinks?: Record<string, string>
  /** Real email states from the central engine (draft/pending_approval/sent/...), keyed by id. */
  emailStates?: Record<string, string>
  /** True when no owner session is available, so the email column must say so explicitly. */
  emailUnavailable?: boolean
}) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [sort, setSort] = useState<{
    key: RequestSortKey
    dir: 'asc' | 'desc'
  } | null>(null)
  // Sector and deadline are already printed inside the request and status cells; they start
  // hidden so the nine-column table fits a 1440px desktop, and the Columns menu turns them on.
  const [hidden, setHidden] = useState<RequestColumn[]>(['sector', 'deadline'])
  const [pageSize, setPageSize] = useState(10)
  const [page, setPage] = useState(1)

  const shows = (column: RequestColumn) => !hidden.includes(column)
  const toggleColumn = (column: RequestColumn) =>
    setHidden((current) =>
      current.includes(column)
        ? current.filter((value) => value !== column)
        : [...current, column]
    )

  const suppliersOf = (record: RfqRecord) =>
    new Set(activeOffers(record).map((offer) => offer.company[lang])).size
  const quotationsOf = (record: RfqRecord) => activeOffers(record).length
  const attachmentsOf = (record: RfqRecord) =>
    record.documents?.[lang]?.attachmentManifest?.length ?? 0
  const deadlineOf = (record: RfqRecord) => {
    const raw = record.reporting?.expiresAt ?? record.expiry
    const time = Date.parse(raw)
    return Number.isFinite(time) ? time : Number.POSITIVE_INFINITY
  }

  const sorted = useMemo(() => {
    if (!sort) return records
    const collator = new Intl.Collator(lang === 'ar' ? 'ar' : 'en', {
      numeric: true,
      sensitivity: 'base',
    })
    const value = (record: RfqRecord): string | number => {
      switch (sort.key) {
        case 'title':
          return record.title[lang]
        case 'platform':
          return registerPlatformName(record, lang)
        case 'status':
          return record.status
        case 'deadline':
          return deadlineOf(record)
        case 'sector':
          return record.sector[lang]
        case 'suppliers':
          return suppliersOf(record)
        case 'quotations':
          return quotationsOf(record)
      }
    }
    return [...records].sort((a, b) => {
      const left = value(a)
      const right = value(b)
      const order =
        typeof left === 'number' && typeof right === 'number'
          ? left - right
          : collator.compare(String(left), String(right))
      return sort.dir === 'asc' ? order : -order
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [records, sort, lang])

  const pageCount = Math.max(1, Math.ceil(sorted.length / pageSize))
  const safePage = Math.min(page, pageCount)
  const start = (safePage - 1) * pageSize
  const rows = sorted.slice(start, start + pageSize)

  useEffect(() => {
    setPage(1)
  }, [records, pageSize])

  const toggleSort = (key: RequestSortKey) =>
    setSort((current) =>
      current?.key !== key
        ? { key, dir: 'asc' }
        : current.dir === 'asc'
          ? { key, dir: 'desc' }
          : null
    )

  const sortHead = (key: RequestSortKey, label: string) => (
    <TableHead
      aria-sort={
        sort?.key === key
          ? sort.dir === 'asc'
            ? 'ascending'
            : 'descending'
          : 'none'
      }
    >
      <button
        type='button'
        className='rfq-sort'
        data-testid={`sort-${key}`}
        onClick={() => toggleSort(key)}
      >
        {label}
        {sort?.key === key ? (
          sort.dir === 'asc' ? (
            <ChevronUp size={13} />
          ) : (
            <ChevronDown size={13} />
          )
        ) : (
          <ChevronsUpDown size={13} className='rfq-sort-idle' />
        )}
      </button>
    </TableHead>
  )

  return records.length ? (
    <>
      <div className='rfq-table-tools'>
        <span className='rfq-small' data-testid='table-range'>
          {sorted.length
            ? `${start + 1}–${Math.min(start + pageSize, sorted.length)} / ${sorted.length}`
            : '0'}
        </span>
        <div className='rfq-table-tools-end'>
          {sorted.length > 10 && (
            <label className='rfq-small rfq-page-size'>
              <span>{t('لكل صفحة', 'Per page')}</span>
              <select
                value={pageSize}
                data-testid='page-size'
                aria-label={t('عدد الصفوف في الصفحة', 'Rows per page')}
                onChange={(event) => setPageSize(Number(event.target.value))}
              >
                {[10, 25, 50].map((size) => (
                  <option key={size} value={size}>
                    {size}
                  </option>
                ))}
              </select>
            </label>
          )}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                size='sm'
                variant='outline'
                data-testid='column-menu'
                className='rfq-columns-trigger'
              >
                <Columns3 size={14} />
                {t('الأعمدة', 'Columns')}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align='end' className='w-52'>
              <DropdownMenuLabel>
                {t('أعمدة الجدول', 'Table columns')}
              </DropdownMenuLabel>
              <DropdownMenuSeparator />
              {REQUEST_COLUMNS.map((column) => (
                <DropdownMenuCheckboxItem
                  key={column.id}
                  checked={shows(column.id)}
                  data-testid={`column-${column.id}`}
                  onCheckedChange={() => toggleColumn(column.id)}
                >
                  {column[lang]}
                </DropdownMenuCheckboxItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>
      <Table className='rfq-table'>
        <TableHeader>
          <TableRow>
            {selection && (
              <TableHead>
                <input
                  type='checkbox'
                  aria-label={t('تحديد كل المعروض', 'Select all shown')}
                  data-testid='select-all-visible'
                  checked={
                    records.length > 0 &&
                    records.every((r) => selection.ids.includes(r.id))
                  }
                  onChange={(e) =>
                    selection.toggleAll(
                      e.target.checked ? records.map((r) => r.id) : []
                    )
                  }
                />
              </TableHead>
            )}
            {sortHead(
              'title',
              t('الطلب / الرقم المرجعي', 'Request / reference')
            )}
            {shows('platform') && sortHead('platform', t('المنصة', 'Platform'))}
            {shows('status') && sortHead('status', t('الحالة', 'Status'))}
            {shows('deadline') &&
              sortHead('deadline', t('آخر موعد • عينة', 'Deadline • sample'))}
            {shows('sector') && sortHead('sector', t('القطاع', 'Sector'))}
            {shows('suppliers') &&
              sortHead('suppliers', t('الموردون', 'Suppliers'))}
            {shows('quotations') &&
              sortHead('quotations', t('عروض الأسعار', 'Quotations'))}
            {shows('attachments') && (
              <TableHead>{t('المرفقات', 'Attachments')}</TableHead>
            )}
            {shows('link') && (
              <TableHead>{t('رابط النشر', 'Published link')}</TableHead>
            )}
            <TableHead>{t('البريد', 'Email')}</TableHead>
            <TableHead>{t('الإجراءات', 'Actions')}</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((r) => {
            const url = publishedLinks?.[r.id]
            const email = emailStates?.[r.id]
            return (
              <TableRow key={r.id} data-testid={`request-row-${r.id}`}>
                {selection && (
                  <TableCell>
                    <input
                      type='checkbox'
                      aria-label={`${t('تحديد الطلب', 'Select request')} ${r.id}`}
                      data-testid={`row-select-${r.id}`}
                      checked={selection.ids.includes(r.id)}
                      onChange={() => selection.toggle(r.id)}
                    />
                  </TableCell>
                )}
                <TableCell>
                  <button
                    className='rfq-request-link'
                    onClick={() => open(r.id)}
                  >
                    <span className='rfq-file-icon'>
                      <Files size={18} />
                    </span>
                    <span>
                      <strong dir='auto'>{r.title[lang]}</strong>
                      <small>
                        <bdi>
                          {r.reporting?.reference || r.reference || r.id}
                        </bdi>
                        <span> / </span>
                        {r.sector[lang]}
                      </small>
                    </span>
                  </button>
                </TableCell>
                {shows('platform') && (
                  <TableCell className='rfq-platform-cell'>
                    {registerPlatformName(r, lang)}
                  </TableCell>
                )}
                {shows('status') && (
                  <TableCell>
                    <StatusBadge status={r.status} lang={lang} />
                    <small data-testid={`deadline-${r.id}`}>
                      {t('الموعد: ', 'Deadline: ')}
                      {deadlineLabels[deadlineState(r, now)][lang]}
                    </small>
                  </TableCell>
                )}
                {shows('deadline') && (
                  <TableCell>
                    <bdi>
                      {deadlineState(r, now) === 'unknown'
                        ? '—'
                        : (r.reporting?.expiresAt ?? r.expiry)}
                    </bdi>
                  </TableCell>
                )}
                {shows('sector') && (
                  <TableCell>
                    <span className='rfq-small'>{r.sector[lang]}</span>
                  </TableCell>
                )}
                {shows('suppliers') && (
                  <TableCell data-testid={`suppliers-${r.id}`}>
                    {suppliersOf(r)}
                  </TableCell>
                )}
                {shows('quotations') && (
                  <TableCell data-testid={`quotations-${r.id}`}>
                    {quotationsOf(r)}
                  </TableCell>
                )}
                {shows('attachments') && (
                  <TableCell>
                    <span
                      className='rfq-attachment-count'
                      data-testid={`attachments-${r.id}`}
                    >
                      <Paperclip size={13} />
                      {attachmentsOf(r)}
                    </span>
                  </TableCell>
                )}
                {shows('link') && (
                  <TableCell>
                    {url ? (
                      <a
                        href={url}
                        target='_blank'
                        rel='noreferrer'
                        className='rfq-published-link'
                        data-testid={`published-link-${r.id}`}
                      >
                        <ExternalLink size={13} />
                        {t('فتح', 'Open')}
                      </a>
                    ) : (
                      <span className='rfq-small'>—</span>
                    )}
                  </TableCell>
                )}
                <TableCell>
                  {emailUnavailable ? (
                    <span
                      className='rfq-small rfq-email-unavailable'
                      title={t(
                        'حالة البريد متاحة فقط في جلسة المالك',
                        'Email status is available only in an owner session'
                      )}
                    >
                      {t('غير متاح', 'Unavailable')}
                    </span>
                  ) : (
                    <span className='rfq-small' dir='ltr'>
                      {email ?? t('بلا بريد', 'No email')}
                    </span>
                  )}
                </TableCell>
                <TableCell>
                  <RequestRowActions record={r} lang={lang} {...rowActions} />
                </TableCell>
              </TableRow>
            )
          })}
        </TableBody>
      </Table>
      {pageCount > 1 && (
        <nav
          className='rfq-pagination'
          aria-label={t('ترقيم الصفحات', 'Pagination')}
        >
          <Button
            size='sm'
            variant='outline'
            data-testid='page-prev'
            disabled={safePage === 1}
            onClick={() => setPage((value) => Math.max(1, value - 1))}
          >
            <ArrowLeft size={14} />
            {t('السابق', 'Previous')}
          </Button>
          <span className='rfq-small' data-testid='page-position'>
            {safePage} / {pageCount}
          </span>
          <Button
            size='sm'
            variant='outline'
            data-testid='page-next'
            disabled={safePage === pageCount}
            onClick={() => setPage((value) => Math.min(pageCount, value + 1))}
          >
            {t('التالي', 'Next')}
            <ArrowRight size={14} />
          </Button>
        </nav>
      )}
    </>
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

export function RfqDashboard({
  requestType = 'rfq',
  onSwitchRequestType,
}: {
  /** Which register this page renders. The components are shared, only the data differs. */
  requestType?: RequestType
  /** Optional cross-link to the other register, supplied by the route. */
  onSwitchRequestType?: (type: RequestType) => void
} = {}) {
  const meta = requestTypes[requestType]
  const isSupplierRegister = requestType === 'supplier_request'
  const navigation = useMemo(
    () =>
      navigationItems.map((item) =>
        item.id === 'requests'
          ? { ...item, ar: meta.label.ar, en: meta.label.en }
          : item
      ),
    [meta]
  )
  // the language choice survives reloads and admin navigation; a fresh browser stays Arabic
  const [lang, setLangState] = useState<Language>(() => {
    try {
      return localStorage.getItem('rfq-language') === 'en' ? 'en' : 'ar'
    } catch {
      return 'ar'
    }
  })
  const setLang = (next: Language) => {
    setLangState(next)
    try {
      localStorage.setItem('rfq-language', next)
    } catch {
      /* storage can be unavailable; the session keeps the state anyway */
    }
  }
  const { setDir } = useDirection()
  const { resolvedTheme, setTheme } = useTheme()
  useEffect(() => {
    let active = true
    fetch(BRIDGE + '/api/ai/emails', { credentials: 'include' })
      .then(async (response) => {
        if (!response.ok) throw new Error(String(response.status))
        const data = (await response.json()) as {
          items?: { rfq_id?: string; state?: string }[]
        }
        const map: Record<string, string> = {}
        for (const row of data.items ?? []) {
          if (row.rfq_id && row.state) map[row.rfq_id] = row.state
        }
        if (active) setEmailStates(map)
      })
      .catch(() => {
        if (active) setEmailStates(null)
      })
    return () => {
      active = false
    }
  }, [])

  const [view, setView] = useState<View>(() => {
    const requested = new URLSearchParams(window.location.search).get('view')
    return requested === 'ai' || requested === 'admin' ? requested : 'requests'
  })
  const [initialStore] = useState(() => loadLocalRecords(requestType))
  const [records, setRecordsState] = useState<RfqRecord[]>(initialStore.records)
  const [persistenceBlocked, setPersistenceBlocked] = useState(
    !initialStore.canPersist
  )
  const [storageError, setStorageError] = useState(initialStore.error)
  const [deleteId, setDeleteId] = useState<string | null>(null)
  const [workspaceMode, setWorkspaceMode] = useState<'editor' | 'preview'>(
    'editor'
  )
  const [workspaceReturn, setWorkspaceReturn] = useState<View>('requests')
  const [workspaceContext, setWorkspaceContext] = useState<
    | { kind: 'offer'; target: OfferTarget; session: string }
    | {
        kind: 'transient'
        record: RfqRecord
        saveDemo?: (title: string, html: string) => void
      }
    | null
  >(null)
  const [selectedId, setSelectedId] = useState(() =>
    requestType === 'rfq' ? 'H104' : ''
  )
  const [platform, setPlatform] = useState('all')
  const [reportPlatform, setReportPlatform] = useState('all')
  const [status, setStatus] = useState('all')
  const [temporal, setTemporal] = useState('all')
  const [sector, setSector] = useState('all')
  const [registerNow, setRegisterNow] = useState(() => new Date())
  useEffect(() => {
    const timer = window.setInterval(() => setRegisterNow(new Date()), 60000)
    return () => window.clearInterval(timer)
  }, [])
  const [search, setSearch] = useState('')
  const [exactReference, setExactReference] = useState(false)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [presets, setPresets] = useState(loadPresets)
  const [presetName, setPresetName] = useState('')
  const [undoBar, setUndoBar] = useState<{
    ids: string[]
    kind: 'delete' | 'archive'
  } | null>(null)
  const [role, setRole] = useState<Role>('manager')
  const [collapsed, setCollapsed] = useState(false)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [notice, setNotice] = useState<{ ar: string; en: string } | null>(null)
  const [sendLog, setSendLog] = useState<string[]>([])
  const [centralItems, setCentralItems] = useState<CentralEntry[]>([])
  // Email states come from the owner service; without a session the table must say "unavailable"
  // instead of inventing a delivery status. null = not available, {} = session with no rows.
  const [emailStates, setEmailStates] = useState<Record<string, string> | null>(
    null
  )
  const [centralEvents, setCentralEvents] = useState<CentralEvent[]>([])
  const [centralConnected, setCentralConnected] = useState(false)
  // Export centre only: the other register's records, fetched when the reports view opens.
  // An empty or failed read stays empty — the export never invents rows.
  const [otherRegisterRecords, setOtherRegisterRecords] = useState<RfqRecord[]>(
    []
  )
  const recordsRef = useRef(records)
  const setRecords = useCallback((next: RfqRecord[]) => {
    recordsRef.current = next
    setRecordsState(next)
  }, [])
  const editingRef = useRef<string | null>(null)
  useEffect(() => {
    editingRef.current =
      view === 'workspace' && workspaceMode === 'editor' ? selectedId : null
  }, [view, workspaceMode, selectedId])
  const refreshCentral = useCallback(async () => {
    try {
      const [data, events] = await Promise.all([
        listCentralFor(requestType),
        centralApiFor<{ items: CentralEvent[] }>(requestType, 'events'),
      ])
      setCentralConnected(true)
      const parsed = isolateCentralEntries(data.items)
      setCentralItems(parsed.valid.map((x) => x.entry))
      if (parsed.rejected.length)
        setNotice({
          ar: `الخادم متصل؛ تعذّر استيراد الطلبات غير المتوافقة: ${parsed.rejected.join(', ')}. لم تُحذف من الخادم.`,
          en: `Server connected; incompatible requests were not imported: ${parsed.rejected.join(', ')}. Server data retained.`,
        })
      setCentralEvents(events.items)
      const previous = recordsRef.current
      let changed = false
      const next = [...previous]
      for (const { entry: item, record: imported } of parsed.valid) {
        const i = next.findIndex((r) => r.id === item.id)
        if (i < 0) {
          next.push(imported)
          changed = true
        } else if (
          !next[i].control ||
          item.revision > next[i].control!.revision ||
          item.status !== next[i].control!.status
        ) {
          if (
            editingRef.current === item.id &&
            next[i].control &&
            item.revision > next[i].control!.revision
          )
            continue
          next[i] = imported
          changed = true
        }
      }
      if (
        changed &&
        persistRequestRecords(next, true, () => localStorage, requestType)
      ) {
        recordsRef.current = next
        setRecords(next)
      }
    } catch {
      setCentralConnected(false)
    }
  }, [setRecords, requestType])
  useEffect(() => {
    const boot = window.setTimeout(() => void refreshCentral(), 0)
    const timer = window.setInterval(() => void refreshCentral(), 3000)
    return () => {
      window.clearInterval(timer)
      window.clearTimeout(boot)
    }
  }, [refreshCentral])
  useEffect(() => {
    if (view !== 'reports') return
    const other: RequestType =
      requestType === 'rfq' ? 'supplier_request' : 'rfq'
    let active = true
    void listCentralFor(other)
      .then((data) => {
        if (!active) return
        setOtherRegisterRecords(
          isolateCentralEntries(data.items).valid.map((entry) => entry.record)
        )
      })
      .catch(() => {
        if (active) setOtherRegisterRecords([])
      })
    return () => {
      active = false
    }
  }, [view, requestType])
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const counts = summarize(records)
  // Only real published URLs from the owner service reach the table; a record without one shows
  // an em dash rather than a fabricated link.
  const publishedLinks: Record<string, string> = {}
  for (const item of centralItems) {
    const url = item.delivery.find((entry) => entry.published && entry.url)?.url
    if (url) publishedLinks[item.id] = url
  }
  const activeRecords = filterRequests(records, {})
  const selected =
    records.find((r) => r.id === selectedId) ??
    activeRecords[0] ??
    records[0] ??
    (isSupplierRegister ? emptyRequestRecord(requestType) : fixtures[0])
  const filtered = queryRegister(
    records,
    {
      search,
      status,
      platform,
      temporal,
      sector,
      exactReference,
      collection:
        view === 'archive'
          ? 'archived'
          : view === 'deleted'
            ? 'deleted'
            : 'active',
    },
    registerNow
  )
  const selectedReadOnly =
    !!selected.collection && selected.collection !== 'active'
  const offerDocument =
    workspaceContext?.kind === 'offer'
      ? offerWorkspaceDocument(
          records,
          workspaceContext.target,
          lang,
          workspaceContext.session
        )
      : null
  const workspaceRecord =
    workspaceContext?.kind === 'offer'
      ? offerDocument?.record
      : workspaceContext?.kind === 'transient'
        ? workspaceContext.record
        : selected
  const workspaceReadOnly =
    persistenceBlocked ||
    (workspaceContext?.kind === 'transient' && !workspaceContext.saveDemo) ||
    (workspaceContext?.kind === 'offer'
      ? !offerDocument || offerDocument.readOnly
      : selectedReadOnly)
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
      localStorage.setItem(
        recordsStorageKey(requestType),
        JSON.stringify(records)
      )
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
  }, [records, persistenceBlocked, requestType])
  async function applyCollection(id: string, action: CollectionAction) {
    const current = recordsRef.current.find((r) => r.id === id)
    if (current?.control) {
      try {
        const result = moveRequest(recordsRef.current, id, action, role)
        if (!result.ok) throw Error(result.message[lang])
        const remote = await saveCentralFor(
          requestType,
          result.records.find((r) => r.id === id)!
        )
        const next = mergeAcknowledgedRecord(
          recordsRef.current,
          current,
          controlledRecord(remote)
        )
        if (
          !persistRequestRecords(
            next,
            !persistenceBlocked,
            () => localStorage,
            requestType
          )
        )
          throw Error('Local persistence refused; server draft retained')
        recordsRef.current = next
        setRecords(next)
        setNotice(result.message)
        await refreshCentral()
      } catch (e) {
        setNotice({ ar: String(e), en: String(e) })
      }
      return
    }

    const result = persistCollectionMove(
      records,
      id,
      action,
      role,
      !persistenceBlocked,
      localStorage,
      requestType
    )
    if (result.ok) {
      setRecords(result.records)
      setStorageError(null)
    } else setStorageError(result.message)
    setNotice(result.message)
  }
  async function moveWithUndo(id: string, action: 'delete' | 'archive') {
    await applyCollection(id, action)
    const moved = recordsRef.current.find((r) => r.id === id)?.collection
    if (moved === (action === 'delete' ? 'deleted' : 'archived')) {
      pushUndo({ kind: action, id })
      setUndoBar({ ids: [id], kind: action })
      window.setTimeout(
        () => setUndoBar((v) => (v?.ids.includes(id) ? null : v)),
        10000
      )
    }
  }
  async function bulkApply(action: 'archive' | 'restore') {
    const ids = [...selectedIds]
    for (const id of ids) await applyCollection(id, action)
    if (action === 'archive' && ids.length) {
      ids.forEach((id) => pushUndo({ kind: 'archive', id }))
      setUndoBar({ ids, kind: 'archive' })
      window.setTimeout(() => setUndoBar(null), 10000)
    }
    setSelectedIds([])
    setNotice({
      ar: `تم تنفيذ الإجراء على ${ids.length} طلبًا.`,
      en: `Applied to ${ids.length} request(s).`,
    })
  }
  function collectionAction(id: string, action: CollectionAction) {
    if (action === 'delete') {
      setDeleteId(id)
      return
    }
    if (action === 'archive') {
      void moveWithUndo(id, 'archive')
      return
    }
    void applyCollection(id, action)
  }
  const rowActions: RowActionProps = {
    role,
    onPreview: (id) => open(id, 'workspace', 'preview'),
    onEdit: (id) => open(id, 'workspace', 'editor'),
    onMove: collectionAction,
  }
  /** One supplier form instance, rendered by the detail and the editor views. */
  const supplierCard = (record: RfqRecord, readOnly: boolean) => (
    <Card className='rfq-card' data-testid='supplier-details'>
      <CardHeader className='rfq-card-heading'>
        <div>
          <CardTitle>
            {t('بيانات المورد', 'Supplier information')}{' '}
            <span className='rfq-heading-count'>
              {record.reporting?.reference ||
                record.reference ||
                record.id ||
                '—'}
            </span>
          </CardTitle>
          <p>
            {t(
              'نفس حقول طلب عرض السعر مع حقول المورد: الشركة، مسؤول التواصل، البريد، الهاتف، واتساب، الدولة، الموقع، المنتجات/الخدمات، ومرجع طلب العرض المرتبط.',
              'The RFQ form plus the supplier fields: company, contact person, email, phone, WhatsApp, country, website, products/services and the related RFQ reference.'
            )}
          </p>
        </div>
      </CardHeader>
      <CardContent>
        <SupplierRequestForm
          key={`${record.id}:${record.control?.revision ?? 0}`}
          record={record}
          lang={lang}
          readOnly={readOnly}
          onSave={supplierSaved}
        />
      </CardContent>
    </Card>
  )
  function persistOfferRecords(next: RfqRecord[]) {
    if (persistenceBlocked) return false
    try {
      localStorage.setItem(
        recordsStorageKey(requestType),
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
    const loaded = loadLocalRecords(requestType)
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
    if (next === 'reports') setReportPlatform('all')
    if (next === 'archive' || next === 'deleted') {
      setSearch('')
      setStatus('all')
      setPlatform('all')
      setTemporal('all')
      setSector('all')
    }

    if (next === 'workspace') {
      setWorkspaceContext(null)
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
  function openPlatformReport(id: string) {
    navigate('reports')
    setReportPlatform(id)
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
    setWorkspaceContext(null)
    setSelectedId(id)
    if (target === 'workspace') {
      setWorkspaceMode(mode)
      setWorkspaceReturn(view === 'workspace' ? workspaceReturn : view)
    }
    setView(target)
    setMobileOpen(false)
    setNotice(null)
  }
  function openOfferDocument(target: OfferTarget, mode: 'editor' | 'preview') {
    const document = offerWorkspaceDocument(records, target, lang, 'probe')
    if (
      !document ||
      (mode === 'editor' && (document.readOnly || persistenceBlocked))
    )
      return
    setWorkspaceContext({ kind: 'offer', target, session: crypto.randomUUID() })
    setWorkspaceMode(mode)
    setWorkspaceReturn(view === 'workspace' ? workspaceReturn : view)
    setView('workspace')
    setMobileOpen(false)
    setNotice(null)
  }
  function openReportDocument(
    record: RfqRecord,
    mode: 'editor' | 'preview',
    demo: boolean,
    saveDemo?: (title: string, html: string) => void
  ) {
    if (!demo) {
      open(record.id, 'workspace', mode)
      return
    }
    if (mode === 'editor' && !saveDemo) return
    setWorkspaceContext({
      kind: 'transient',
      saveDemo,
      record: { ...record, id: 'VIEW-' + crypto.randomUUID() },
    })
    setWorkspaceMode(mode)
    setWorkspaceReturn('reports')
    setView('workspace')
    setNotice(null)
  }
  function demoDocumentSaved(_id: string, title: string, html: string) {
    if (
      workspaceContext?.kind !== 'transient' ||
      !workspaceContext.saveDemo ||
      workspaceReadOnly
    )
      return false
    workspaceContext.saveDemo(title, html)
    setWorkspaceContext({
      ...workspaceContext,
      record: {
        ...workspaceContext.record,
        title: { ar: title, en: title },
        html,
      },
    })
    return true
  }
  function offerDocumentSaved(
    _id: string,
    title: string,
    html: string,
    text = ''
  ) {
    if (workspaceContext?.kind !== 'offer' || workspaceReadOnly) return false
    const result = saveSanitizedOfferDocument(
      records,
      workspaceContext.target,
      lang,
      title,
      html,
      text,
      role
    )
    if (!result.ok) {
      setNotice(result.message)
      return false
    }
    if (!persistOfferRecords(result.records)) return false
    setNotice(result.message)
    return true
  }
  async function action(record: RfqRecord, kind: RequestAction) {
    try {
      if (kind === 'publish') {
        if (!record.control)
          throw Error('Owner approval on the server is required')
        await centralApiFor(requestType, 'dispatch', {
          id: record.id,
          revision: record.control.revision,
        })
        setNotice({
          ar: 'النشر موقوف: لم تُربط موصلات المنصات وصلاحياتها. لم يُنشر شيء.',
          en: 'Blocked: platform connectors and permissions are not configured. Nothing published.',
        })
      } else {
        if (!record.control || record.control.status !== 'pending_review') {
          const remote = await saveCentralFor(requestType, record)
          const next = mergeAcknowledgedRecord(
            recordsRef.current,
            record,
            controlledRecord(remote)
          )
          if (
            !persistRequestRecords(
              next,
              !persistenceBlocked,
              () => localStorage
            )
          )
            throw Error('Local storage refused; server draft retained')
          recordsRef.current = next
          setRecords(next)
        }
        navigate('approvals')
      }
      await refreshCentral()
    } catch (e) {
      setNotice({ ar: String(e), en: String(e) })
    }
  }
  const moduleSaved = useCallback(
    async (
      id: string,
      title: string,
      html: string,
      text = '',
      document?: EditorDocument
    ) => {
      let committed: CentralEntry | undefined
      try {
        const current = recordsRef.current.find((r) => r.id === id)
        if (!current) throw Error('Missing request')
        const seed = exportRecord(current, lang)
        let acknowledged = updateRequestDocument(
          [current],
          id,
          lang,
          document ?? { ...seed, fields: { ...seed.fields, title }, html },
          text
        )[0]
        if (current.control || centralConnected) {
          committed = await saveCentralFor(requestType, acknowledged)
          acknowledged = controlledRecord(committed)
          setCentralItems((items) => [
            committed!,
            ...items.filter((x) => x.id !== id),
          ])
        }
        const next = mergeAcknowledgedRecord(
          recordsRef.current,
          current,
          acknowledged
        )
        if (
          !persistRequestRecords(
            next,
            !persistenceBlocked,
            () => localStorage,
            requestType
          )
        )
          throw Error('Local request persistence refused')
        setRecords(next)
        setStorageError(null)
        setNotice({
          ar: 'حُفظت المسودة وأُلغي اعتمادها السابق. النسخة معلّقة للمراجعة؛ لم يُنشر شيء. دون خدمة المالك تظل مسودة محلية.',
          en: 'Draft saved and previous approval revoked; awaiting review. Nothing published. Without owner service this remains local.',
        })
        if (committed) await refreshCentral()
        return true
      } catch {
        setStorageError(
          committed
            ? {
                ar: `حفظ الخادم النسخة ${committed.revision} وألغى الاعتماد السابق، لكن تعذّر تأكيد النسخة المحلية. لم نفقد نسخة الخادم؛ عالج التخزين ثم أعد قراءة البيانات قبل المحاولة.`,
                en: `Server saved revision ${committed.revision} and revoked prior approval, but the local mirror could not be confirmed. Server copy retained; fix storage and reload before retrying.`,
              }
            : {
                ar: 'لم يتم تأكيد الحفظ؛ راجع حالة الخادم والتخزين المحلي قبل إعادة المحاولة.',
                en: 'Save was not confirmed; check server and local storage state before retrying.',
              }
        )
        return false
      }
    },
    [
      lang,
      persistenceBlocked,
      centralConnected,
      refreshCentral,
      setRecords,
      requestType,
    ]
  )
  /**
   * Save the supplier block of a supplier request through the supplier-request tools. When
   * the bridge refuses, its message is returned unchanged so the form can show it verbatim.
   */
  async function supplierSaved(
    id: string,
    details: SupplierRequestDetails
  ): Promise<{ ok: boolean; message?: string }> {
    const current = recordsRef.current.find((r) => r.id === id)
    if (!current)
      return {
        ok: false,
        message: t('الطلب غير موجود.', 'Request not found.'),
      }
    const updated: RfqRecord = {
      ...current,
      request_type: 'supplier_request',
      supplier: details,
      company: details.company
        ? { ar: details.company, en: details.company }
        : current.company,
      title: current.title[lang]?.trim()
        ? current.title
        : {
            ar: details.company || 'طلب مورد',
            en: details.company || 'Supplier request',
          },
      activity: [
        ...current.activity,
        {
          ar: 'حُدثت بيانات المورد وحُفظت في سجل طلبات الموردين.',
          en: 'Supplier details updated in the supplier-request register.',
        },
      ],
    }
    try {
      let acknowledged: RfqRecord = updated
      if (current.control || centralConnected) {
        const remote = await saveCentralFor('supplier_request', updated)
        acknowledged = controlledRecord(remote)
        setCentralItems((items) => [
          remote,
          ...items.filter((x) => x.id !== id),
        ])
      }
      const next = mergeAcknowledgedRecord(
        recordsRef.current,
        current,
        acknowledged
      )
      if (
        !persistRequestRecords(
          next,
          !persistenceBlocked,
          () => localStorage,
          requestType
        )
      )
        throw Error('Local persistence refused; server draft retained')
      setRecords(next)
      setStorageError(null)
      return {
        ok: true,
        message: t('حُفظت بيانات المورد.', 'Supplier details saved.'),
      }
    } catch (error) {
      return {
        ok: false,
        message: error instanceof Error ? error.message : String(error),
      }
    }
  }
  function newDraft() {
    const draft = makeLocalDraft(records, platform, requestType)
    const next = [draft, ...records]
    if (
      !persistRequestRecords(
        next,
        !persistenceBlocked,
        () => localStorage,
        requestType
      )
    ) {
      setNotice({
        ar: 'تعذر إنشاء الطلب: التخزين غير متاح أو تجاوزنا حدود السجل المحلي. لم نغير البيانات.',
        en: 'Could not create request: storage unavailable or local limits exceeded. Existing data unchanged.',
      })
      return
    }
    setRecords(next)
    open(draft.id, 'workspace')
  }
  function resetFilters() {
    setSearch('')
    setStatus('all')
    setPlatform('all')
    setTemporal('all')
    setSector('all')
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
          {(
            [
              'overview',
              'requests',
              'archive',
              'approvals',
              'deleted',
              'ai',
              'admin',
              'platforms',
              'reports',
            ] as const
          )
            .map((id) => navigation.find((n) => n.id === id)!)
            .map((item) => (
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
        {onSwitchRequestType && !compact && (
          <button
            className='rfq-nav-item'
            data-testid='nav-switch-register'
            title={
              isSupplierRegister
                ? t('طلبات عروض الأسعار', 'RFQ Requests')
                : t('طلبات الموردين', 'Supplier Requests')
            }
            onClick={() =>
              onSwitchRequestType(
                isSupplierRegister ? 'rfq' : 'supplier_request'
              )
            }
          >
            <Files size={18} />
            <span>
              {isSupplierRegister
                ? t('طلبات عروض الأسعار', 'RFQ Requests')
                : t('طلبات الموردين', 'Supplier Requests')}
            </span>
          </button>
        )}
        <button
          className='rfq-nav-item rfq-secondary-settings'
          data-testid='nav-settings'
          onClick={() => navigate('settings')}
        >
          <Settings2 size={18} />
          {!compact && t('الإعدادات', 'Settings')}
        </button>
      </div>
      {!compact && (
        <div className='rfq-nav-section rfq-sidebar-platforms'>
          <p>{t('المنصات — غير مربوطة', 'Platforms — not connected')}</p>
          {(['made', 'tenders'] as const).map((type) => (
            <div key={type}>
              <p className='rfq-directory-subheading'>
                {type === 'made'
                  ? t('صنع في', 'Made in')
                  : t('مناقصات', 'Tenders')}
              </p>
              {reportPlatforms
                .filter((item) => item.type === type)
                .map((item) => {
                  const count = localPlatformSnapshot(records, item.id)
                  return (
                    <button
                      key={item.id}
                      data-platform-link={item.id}
                      data-testid={`sidebar-platform-${item.id}`}
                      className='rfq-nav-item'
                      onClick={() => openPlatformReport(item.id)}
                    >
                      <span className='rfq-platform-dot' />
                      <span>{item.name[lang]}</span>
                      <small>{count.known ? count.active : '—'}</small>
                    </button>
                  )
                })}
            </div>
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
      <label className='rfq-exact'>
        <input
          type='checkbox'
          data-testid='request-exact'
          checked={exactReference}
          onChange={(e) => setExactReference(e.target.checked)}
        />
        {t('مرجع مطابق فقط', 'Exact reference')}
      </label>
      <label>
        <span className='sr-only'>{t('تصفية المنصة', 'Filter platform')}</span>
        <select
          data-testid='request-platform'
          value={platform}
          onChange={(e) => setPlatform(e.target.value)}
        >
          <option value='all'>{t('كل المنصات', 'All platforms')}</option>
          {(['made', 'tenders'] as const).map((type) => (
            <optgroup
              key={type}
              label={
                type === 'made'
                  ? t('صنع في', 'Made in')
                  : t('مناقصات', 'Tenders')
              }
            >
              {reportPlatforms
                .filter((p) => p.type === type)
                .map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name[lang]}
                  </option>
                ))}
            </optgroup>
          ))}
          <option value='unmapped'>
            {t('غير مرتبط بمنصة من الـ14', 'Not mapped to the 14 platforms')}
          </option>
          <optgroup label={t('بوابات التجربة القديمة', 'Legacy demo portals')}>
            {platforms.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name[lang]}
              </option>
            ))}
          </optgroup>
        </select>
      </label>
      <label>
        <span className='sr-only'>{t('القطاع', 'Sector')}</span>
        <select
          data-testid='request-sector'
          value={sector}
          onChange={(e) => setSector(e.target.value)}
        >
          <option value='all'>{t('كل القطاعات', 'All sectors')}</option>
          {Array.from(
            new Map(
              records.map((r) => [registerSectorKey(r), r.sector[lang]])
            ).entries()
          ).map(([id, name]) => (
            <option key={id} value={id}>
              {name || t('غير محدد', 'Unspecified')}
            </option>
          ))}
        </select>
      </label>
      <details className='rfq-advanced-filters' open>
        <summary data-testid='request-advanced'>
          {t('فلاتر إضافية', 'More filters')}
        </summary>
        <div>
          {' '}
          <label>
            <span className='sr-only'>
              {t('تصفية الحالة', 'Filter status')}
            </span>
            <select
              data-testid='request-status'
              value={status}
              onChange={(e) => setStatus(e.target.value)}
            >
              <option value='all'>{t('كل الحالات', 'All statuses')}</option>
              {Object.entries(statusLabels).map(([key, label]) => (
                <option key={key} value={key}>
                  {label[lang]}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className='sr-only'>
              {t(
                'سريان الموعد، مستقل عن الاعتماد والنشر',
                'Deadline validity, independent of approval and publication'
              )}
            </span>
            <select
              data-testid='request-temporal'
              value={temporal}
              onChange={(e) => setTemporal(e.target.value)}
            >
              <option value='all'>{t('كل المواعيد', 'All deadlines')}</option>
              {Object.entries(deadlineLabels).map(([key, label]) => (
                <option key={key} value={key}>
                  {label[lang]}
                </option>
              ))}
            </select>
          </label>
        </div>
      </details>
      {(platform !== 'all' ||
        status !== 'all' ||
        temporal !== 'all' ||
        sector !== 'all' ||
        search) && (
        <Button
          data-testid='request-clear'
          variant='ghost'
          onClick={resetFilters}
        >
          <X size={14} />
          {t('مسح', 'Clear')}
        </Button>
      )}
    </div>
  )

  const heading =
    view === 'detail' || view === 'workspace'
      ? view === 'workspace'
        ? workspaceRecord?.title[lang]
        : selected.title[lang]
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
            <Notifications
              items={centralItems}
              events={centralEvents}
              lang={lang}
              connected={centralConnected}
              openApprovals={() => navigate('approvals')}
              openRequest={(id) => open(id, 'workspace', 'editor')}
            />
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
              : view === 'admin'
                ? t(
                    'شاشات المالك — قراءة وكتابة حقيقية على الخدمة المحلية',
                    'Owner screens — real reads and writes against the local service'
                  )
                : t(
                    'نموذج تفاعلي — بيانات تجريبية، غير متصل بالمنصات',
                    'Interactive prototype — synthetic data, not connected to platforms'
                  )}
          </span>
          <span className='rfq-banner-end'>
            {view === 'admin'
              ? t('جلسة مالك مطلوبة', 'Owner session required')
              : t('للمراجعة البصرية فقط', 'For visual review only')}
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
                      : view === 'admin'
                        ? t(
                            'إدارة حقيقية على خدمة المالك المحلية: كل أمر يُنفَّذ فعليًا على الخادم ثم يُقرأ مرة أخرى.',
                            'Real administration on the local owner service: every write runs on the server and is read back.'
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
                {meta.create[lang]}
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
          {view !== 'workspace' && (
            <div
              className='rfq-central-notification'
              data-testid='central-notifications'
            >
              <span>
                {t(
                  'المراجعة بيدك: كل حفظ يُعلّق النسخة، ولا نشر قبل اعتمادك.',
                  'You control approval: saved changes remain pending; no publication without your approval.'
                )}
              </span>
              <Button
                variant='ghost'
                data-testid='open-review-notifications'
                onClick={() => navigate('approvals')}
              >
                {t(
                  `الإشعارات والمراجعات (${centralItems.filter((x) => x.status === 'pending_review').length})`,
                  `Notifications and review (${centralItems.filter((x) => x.status === 'pending_review').length})`
                )}
              </Button>
              <small>
                {centralConnected
                  ? t('خدمة المالك متصلة', 'Owner service connected')
                  : t(
                      'المراجعة الخادمية غير متصلة — لا نشر',
                      'Owner service disconnected — no publication'
                    )}
              </small>
            </div>
          )}
          {view === 'overview' && (
            <>
              <div className='nm-kpi-grid rfq-stat-grid'>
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
                    label: t('عينات نشر سابقة', 'Legacy publication samples'),
                    value: counts.published,
                    icon: Globe2,
                    note: t(
                      'لم تُنشر على أي منصة فعلية',
                      'Not published to any actual platform'
                    ),
                    go: 'platforms' as View,
                  },
                  {
                    label: t('جاهزة للمراجعة', 'Review queue'),
                    value: records.filter(
                      (r) => !r.collection && r.status === 'draft'
                    ).length,
                    icon: Building2,
                    note: t(
                      'بلا أسعار أو التزامات تجارية',
                      'No prices or commercial commitments'
                    ),
                    go: 'approvals' as View,
                  },
                ].map((stat, i) => (
                  <NeumorphicKpiCard
                    key={stat.label}
                    className={`rfq-stat rfq-stat-${i}`}
                    label={stat.label}
                    value={stat.value}
                    note={stat.note}
                    locale={lang === 'ar' ? 'ar-EG' : 'en-US'}
                    icon={<stat.icon />}
                    onClick={() => {
                      if (stat.go === 'requests') resetFilters()
                      navigate(stat.go)
                    }}
                  />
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
                      now={registerNow}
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
                <StatusPanel
                  items={centralItems}
                  events={centralEvents}
                  lang={lang}
                  connected={centralConnected}
                />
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
                        now={registerNow}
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
          {(view === 'reports' ||
            (view === 'workspace' && workspaceReturn === 'reports')) && (
            <div hidden={view !== 'reports'}>
              <ExportCenter
                records={records}
                otherRecords={otherRegisterRecords}
                lang={lang}
                links={Object.fromEntries(
                  centralItems.flatMap((item) =>
                    (item.delivery ?? [])
                      .filter((d) => d.published && d.url)
                      .map((d) => [item.id, d.url as string])
                  )
                )}
              />
              <PlatformReports
                key={reportPlatform}
                outcomes={centralItems.flatMap((item) =>
                  (item.delivery ?? []).map((d) => ({
                    platformId: d.platformId,
                    published: d.published,
                  }))
                )}
                records={records}
                lang={lang}
                initialPlatform={reportPlatform}
                openDocument={openReportDocument}
              />
            </div>
          )}
          {(view === 'offers' ||
            (view === 'workspace' && workspaceReturn === 'offers')) && (
            <div hidden={view !== 'offers'}>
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
                    openDocument={openOfferDocument}
                  />
                </CardContent>
              </Card>
            </div>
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
                      : isSupplierRegister
                        ? t('سجل طلبات الموردين', 'Supplier request register')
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
                <div className='rfq-presets' data-testid='preset-bar'>
                  <Input
                    value={presetName}
                    data-testid='preset-name'
                    onChange={(e) => setPresetName(e.target.value)}
                    placeholder={t('اسم للفلتر الحالي', 'Name this filter')}
                    aria-label={t('اسم الفلتر', 'Filter name')}
                  />
                  <Button
                    size='sm'
                    variant='outline'
                    data-testid='preset-save'
                    disabled={!presetName.trim()}
                    onClick={() => {
                      const ok = savePreset({
                        name: presetName.trim(),
                        filters: {
                          search,
                          platform,
                          sector,
                          status,
                          temporal,
                          exactReference,
                        },
                        at: Date.now(),
                      })
                      setPresetName('')
                      if (ok) setPresets(loadPresets())
                    }}
                  >
                    {t('حفظ الفلتر', 'Save filter')}
                  </Button>
                  {presets.map((preset) => (
                    <span
                      key={preset.name}
                      className='rfq-preset-chip'
                      data-testid={`preset-${preset.name}`}
                    >
                      <button
                        type='button'
                        onClick={() => {
                          setSearch(preset.filters.search ?? '')
                          setPlatform(preset.filters.platform ?? 'all')
                          setSector(preset.filters.sector ?? 'all')
                          setStatus(preset.filters.status ?? 'all')
                          setTemporal(preset.filters.temporal ?? 'all')
                          setExactReference(!!preset.filters.exactReference)
                        }}
                      >
                        {preset.name}
                      </button>
                      <button
                        type='button'
                        aria-label={`${t('حذف الفلتر', 'Remove filter')} ${preset.name}`}
                        data-testid={`preset-remove-${preset.name}`}
                        onClick={() => {
                          removePreset(preset.name)
                          setPresets(loadPresets())
                        }}
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
                <div className='rfq-bulk' data-testid='bulk-toolbar'>
                  <span>
                    {selectedIds.length} {t('محدد', 'selected')}
                  </span>
                  {view === 'requests' ? (
                    <Button
                      size='sm'
                      variant='outline'
                      data-testid='bulk-archive'
                      disabled={!selectedIds.length}
                      onClick={() => void bulkApply('archive')}
                    >
                      {t('أرشفة المحدد', 'Archive selected')}
                    </Button>
                  ) : (
                    <Button
                      size='sm'
                      variant='outline'
                      data-testid='bulk-restore'
                      disabled={!selectedIds.length}
                      onClick={() => void bulkApply('restore')}
                    >
                      {t('استرجاع المحدد', 'Restore selected')}
                    </Button>
                  )}
                  <Button
                    size='sm'
                    variant='ghost'
                    onClick={() => setSelectedIds([])}
                  >
                    {t('إلغاء التحديد', 'Clear selection')}
                  </Button>
                </div>
                <RequestTable
                  now={registerNow}
                  records={filtered}
                  lang={lang}
                  open={open}
                  rowActions={rowActions}
                  publishedLinks={publishedLinks}
                  emailStates={emailStates ?? undefined}
                  emailUnavailable={emailStates === null}
                  selection={{
                    ids: selectedIds,
                    toggle: (id) =>
                      setSelectedIds((v) =>
                        v.includes(id) ? v.filter((x) => x !== id) : [...v, id]
                      ),
                    toggleAll: (ids) => setSelectedIds(ids),
                  }}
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
                  {registerPlatformName(selected, lang)}
                </span>
              </div>
              <div className='rfq-detail-grid'>
                <div>
                  {isSupplierRegister &&
                    supplierCard(selected, selectedReadOnly)}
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
                          {t(
                            'تنفيذ النشر المعتمد',
                            'Execute approved distribution'
                          )}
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
                  onClick={() => {
                    setView(workspaceReturn)
                    setNotice(null)
                  }}
                >
                  <BackArrow size={16} aria-hidden='true' />
                </RfqIconAction>
                <div className='rfq-focus-title'>
                  <span dir='ltr'>RFQ Desk</span>
                  <h1>
                    {workspaceRecord?.title[lang] ??
                      t('العنصر غير متاح', 'Item unavailable')}
                  </h1>
                </div>
                <label
                  className='rfq-focus-record'
                  style={workspaceContext ? { display: 'none' } : undefined}
                >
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
                  style={workspaceContext ? { display: 'none' } : undefined}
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
              {workspaceContext && (
                <div
                  className='rfq-note'
                  data-testid='workspace-context-note'
                  style={{ flexWrap: 'wrap' }}
                >
                  {workspaceContext.kind === 'offer'
                    ? t(
                        'عرض مورد — الحفظ يخص العرض فقط، ولا يغيّر الطلب المرتبط أو اعتماده. لغة المحتوى: ' +
                          (lang === 'ar' ? 'العربية' : 'الإنجليزية'),
                        'Supplier offer — saves affect this offer only, not its parent or approval. Content language: ' +
                          lang
                      )
                    : t(
                        'بيانات تقرير تجريبية — التعديل لهذه الجلسة فقط؛ لا تُضاف إلى الطلبات.',
                        'Synthetic report data — edits last for this session only; never added to requests.'
                      )}
                  {workspaceContext.kind === 'offer' && (
                    <Button
                      data-testid='workspace-related-request'
                      variant='outline'
                      size='sm'
                      onClick={() =>
                        open(
                          workspaceContext.target.requestId,
                          'workspace',
                          'preview'
                        )
                      }
                    >
                      {t('معاينة الطلب المرتبط', 'Preview related request')}
                    </Button>
                  )}
                </div>
              )}
              {isSupplierRegister &&
                workspaceRecord &&
                !workspaceContext &&
                supplierCard(workspaceRecord, workspaceReadOnly)}
              {workspaceRecord ? (
                <EmbeddedWorkspace
                  key={`${workspaceRecord.id}:${workspaceMode}`}
                  record={workspaceRecord}
                  seed={offerDocument?.seed}
                  context={workspaceContext?.kind ?? 'request'}
                  lang={lang}
                  onSaved={
                    workspaceContext?.kind === 'offer'
                      ? offerDocumentSaved
                      : workspaceContext?.kind === 'transient'
                        ? demoDocumentSaved
                        : moduleSaved
                  }
                  onModeChange={setWorkspaceMode}
                  startMode={workspaceMode}
                  readOnly={workspaceReadOnly}
                  fullPage
                />
              ) : (
                <div role='alert'>
                  {t(
                    'العرض لم يعد متاحًا. ارجع للقائمة.',
                    'Offer no longer available. Return to the list.'
                  )}
                </div>
              )}
            </>
          )}
          {view === 'ai' && <AiReview lang={lang} />}
          {view === 'admin' && <AdminConsole lang={lang} />}
          {view === 'platforms' && (
            <PlatformDirectory
              records={records}
              lang={lang}
              openReport={openPlatformReport}
            />
          )}
          {(view === 'approvals' ||
            (view === 'workspace' && workspaceReturn === 'approvals')) && (
            <div hidden={view !== 'approvals'}>
              <CentralReview
                items={centralItems}
                events={centralEvents}
                lang={lang}
                requestType={requestType}
                refresh={refreshCentral}
                connected={centralConnected}
                openSnapshot={(record) => {
                  setWorkspaceReturn('approvals')
                  setWorkspaceContext({ kind: 'transient', record })
                  setWorkspaceMode('preview')
                  setView('workspace')
                }}
                open={(id) => open(id, 'workspace', 'editor')}
              />
            </div>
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
                      if (
                        !window.confirm(
                          t(
                            'سيستبدل هذا الإجراء سجلات الطلبات والأرشيف والمحذوفات ببيانات التجربة. هل تريد المتابعة؟',
                            'This replaces request, archive and recycle-bin records with sample fixtures. Continue?'
                          )
                        )
                      )
                        return
                      // The RFQ register resets to its fixtures; the supplier register
                      // resets to an empty register, never to sample supplier rows.
                      const resetRecords = isSupplierRegister ? [] : fixtures
                      if (
                        !persistRequestRecords(
                          resetRecords,
                          true,
                          () => localStorage,
                          requestType
                        )
                      ) {
                        setNotice({
                          ar: 'تعذرت إعادة البيانات؛ لم نغيّر السجل.',
                          en: 'Reset failed; the register was not changed.',
                        })
                        return
                      }
                      setPersistenceBlocked(false)
                      setStorageError(null)
                      setRecords(resetRecords)
                      setSendLog([])
                      resetFilters()
                      setNotice({
                        ar: 'أُعيدت بيانات الغلاف التجريبية فقط؛ لم تُحذف مستندات المحرر المحلية.',
                        en: 'Shell fixtures reset only; local editor documents were not deleted.',
                      })
                    }}
                  >
                    {isSupplierRegister
                      ? t('إفراغ سجل طلبات الموردين', 'Clear supplier register')
                      : t(
                          'إعادة بيانات الغلاف التجريبية',
                          'Reset shell fixtures'
                        )}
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
      {undoBar && (
        <div className='rfq-undo' role='status' data-testid='undo-bar'>
          <span>
            {undoBar.kind === 'delete'
              ? t('نُقل الطلب إلى المحذوفات.', 'Request moved to the bin.')
              : t('أُرشف الطلب.', 'Request archived.')}
          </span>
          <Button
            size='sm'
            data-testid='undo-action'
            onClick={() => {
              undoBar.ids.forEach((id) => {
                consumeUndo(id)
                void applyCollection(id, 'restore')
              })
              setUndoBar(null)
            }}
          >
            {t('رجّع الطلب', 'Undo')}
          </Button>
        </div>
      )}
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
                if (deleteId) void moveWithUndo(deleteId, 'delete')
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
