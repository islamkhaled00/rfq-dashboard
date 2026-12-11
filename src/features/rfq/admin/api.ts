import { BRIDGE } from '../central-api'
import type { Language } from '../model'

/**
 * Owner-only administration API.
 *
 * Every /api/ai route requires the owner session cookie, and every mutating
 * request is rejected unless it carries the owner UI origin plus X-RFQ-Review.
 * The browser sends Origin automatically; the header must be set here.
 */
export class AdminError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'AdminError'
    this.status = status
  }
}

const OWNER_LOCKED =
  'خدمة المالك ترفض الطلب: جلسة المالك غير مفتوحة. افتح ملف owner-access.html من مجلد بيانات المالك ثم أعد المحاولة.'
const OWNER_LOCKED_EN =
  'Owner service refused the request: no owner session. Open owner-access.html from the owner data folder, then retry.'
const OFFLINE =
  'تعذّر الوصول إلى خدمة المالك على 127.0.0.1:8798 — شغّل START-AI-REVIEW.cmd ثم أعد المحاولة.'
const OFFLINE_EN =
  'Could not reach the owner service on 127.0.0.1:8798 — start START-AI-REVIEW.cmd, then retry.'

export function errorText(error: unknown, lang: Language): string {
  if (error instanceof AdminError) {
    if (error.status === 401) return lang === 'ar' ? OWNER_LOCKED : OWNER_LOCKED_EN
    if (error.status === 0) return lang === 'ar' ? OFFLINE : OFFLINE_EN
    return error.message
  }
  return error instanceof Error ? error.message : 'Request failed'
}

export async function adminApi<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal
): Promise<T> {
  const method = body === undefined ? 'GET' : 'POST'
  let response: Response
  try {
    response = await fetch(BRIDGE + '/api/ai' + path, {
      method,
      credentials: 'include',
      signal,
      headers:
        body === undefined
          ? {}
          : { 'Content-Type': 'application/json', 'X-RFQ-Review': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === 'AbortError') throw cause
    throw new AdminError(0, OFFLINE)
  }
  const payload: unknown = await response.json().catch(() => null)
  if (!response.ok) {
    const detail =
      payload &&
      typeof payload === 'object' &&
      'error' in payload &&
      typeof (payload as { error: unknown }).error === 'string'
        ? (payload as { error: string }).error
        : 'Request failed'
    throw new AdminError(response.status, `${response.status}: ${detail}`)
  }
  if (payload === null) {
    throw new AdminError(response.status, 'استجابة غير صالحة من خدمة المالك')
  }
  return payload as T
}

export const CONTROL_GROUPS = [
  {
    id: 'emergency',
    ar: 'الطوارئ',
    en: 'Emergency',
    note: {
      ar: 'القفل الشامل يوقف كل عملية عبر البوابة وMCP والمنصات فورًا.',
      en: 'The kill switch stops every gateway, MCP and platform operation at once.',
    },
    keys: ['kill_switch'],
  },
  {
    id: 'surfaces',
    ar: 'الأسطح المتاحة',
    en: 'Surfaces',
    note: {
      ar: 'كل مفتاح يفتح أو يغلق واجهة تكامل واحدة. الإغلاق يرفض الطلبات القادمة من ذلك السطح.',
      en: 'Each key opens or closes one integration surface. Closing it rejects requests from that surface.',
    },
    keys: [
      'enable_gateway',
      'enable_mcp',
      'enable_crm',
      'enable_chatgpt',
      'enable_hermes',
    ],
  },
  {
    id: 'operations',
    ar: 'العمليات',
    en: 'Operations',
    note: {
      ar: 'تفاصيل دقيقة: القراءة تبقى متاحة، وهذه المفاتيح تتحكم في الكتابة والإرسال والمزامنة فقط.',
      en: 'Fine-grained: reading stays available; these keys govern writing, sending and syncing only.',
    },
    keys: [
      'enable_create',
      'enable_edit',
      'enable_delete',
      'enable_publish',
      'enable_email',
      'enable_sync',
      'enable_platforms',
    ],
  },
] as const

export type ControlKey = (typeof CONTROL_GROUPS)[number]['keys'][number]

export const CONTROL_LABELS: Record<ControlKey, { ar: string; en: string }> = {
  kill_switch: { ar: 'القفل الشامل', en: 'Kill switch' },
  enable_gateway: { ar: 'بوابة المالك (OAuth)', en: 'Owner gateway (OAuth)' },
  enable_mcp: { ar: 'خادم MCP', en: 'MCP server' },
  enable_crm: { ar: 'مساحة CRM', en: 'CRM workspace' },
  enable_chatgpt: { ar: 'عميل ChatGPT', en: 'ChatGPT client' },
  enable_hermes: { ar: 'عميل Hermes', en: 'Hermes client' },
  enable_create: { ar: 'إنشاء طلبات', en: 'Create requests' },
  enable_edit: { ar: 'تعديل طلبات', en: 'Edit requests' },
  enable_delete: { ar: 'حذف (نقل لسلة المحذوفات)', en: 'Delete (soft)' },
  enable_publish: { ar: 'نشر على المنصات', en: 'Publish to platforms' },
  enable_email: { ar: 'إرسال البريد', en: 'Send email' },
  enable_sync: { ar: 'المزامنة', en: 'Sync' },
  enable_platforms: { ar: 'منصات التوريد', en: 'Supply platforms' },
}

export type Controls = Record<ControlKey, boolean>
