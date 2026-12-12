import { useEffect, useRef, useState } from 'react'
import { AlertCircle, FilePenLine, ScanEye } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { exportRecord, type Language, type RfqRecord } from './model'
import type { EditorDocument } from './request-document-schema'

type Props = {
  record: RfqRecord
  lang: Language
  fullPage?: boolean
  startMode?: 'editor' | 'preview'
  readOnly?: boolean
  context?: 'request' | 'offer' | 'transient'
  seed?: ReturnType<typeof exportRecord>
  onModeChange?: (mode: 'editor' | 'preview') => void
  onSaved: (
    id: string,
    title: string,
    html: string,
    text?: string,
    document?: EditorDocument
  ) => boolean | void | Promise<boolean | void>
}

export function EmbeddedWorkspace({
  record,
  lang,
  onSaved,
  fullPage = false,
  startMode = 'editor',
  readOnly = false,
  context = 'request',
  seed,
  onModeChange,
}: Props) {
  const [mode, setMode] = useState<'editor' | 'preview'>(
    readOnly ? 'preview' : startMode
  )
  const [audience, setAudience] = useState<'guest' | 'member'>('guest')
  const [seededId, setSeededId] = useState('')
  const [error, setError] = useState(false)
  const frame = useRef<HTMLIFrameElement>(null)
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)

  useEffect(() => {
    let active = true
    // Finish external-store initialization before allowing an iframe mount.
    queueMicrotask(async () => {
      if (!active) return
      try {
        const key = `rfq-prototype-record:${record.id}`
        const item = seed ?? exportRecord(record, lang)
        if (context !== 'offer' && record.reporting?.reference)
          item.fields.reference = record.reporting.reference
        let hostStamp = ''
        if (context === 'request') {
          const { status, publication, hostStatus, ...contentFields } =
            item.fields
          void status
          void publication
          void hostStatus
          const digest = await crypto.subtle.digest(
            'SHA-256',
            new TextEncoder().encode(
              JSON.stringify({
                fields: contentFields,
                html: item.html,
                sectors: item.sectors,
                lang,
              })
            )
          )
          hostStamp = Array.from(new Uint8Array(digest), (value) =>
            value.toString(16).padStart(2, '0')
          ).join('')
        }
        if (!active) return
        localStorage.setItem(
          key,
          JSON.stringify({
            ...item,
            hostStamp,
            hostLanguage: lang,
            hostHasDocument: !!record.documents?.[lang],
          })
        )
        setSeededId(record.id + ':' + lang)
        setError(false)
      } catch {
        if (active) setError(true)
      }
    })
    return () => {
      active = false
    }
  }, [record, context, seed, lang])

  useEffect(() => {
    let active = true
    async function saved(event: MessageEvent) {
      const source = frame.current?.contentWindow
      if (
        !source ||
        event.origin !== window.location.origin ||
        event.source !== source
      )
        return
      const data = event.data
      if (data?.id !== record.id || data.record?.id !== record.id) return
      if (
        ((context === 'offer' && data.type === 'rfq-offer-save') ||
          (context === 'request' && data.type === 'rfq-request-save')) &&
        typeof data.token === 'string' &&
        data.token.length < 100
      ) {
        let ok: boolean
        try {
          const title = data.record?.fields?.title,
            raw = data.record?.html
          if (
            readOnly ||
            typeof title !== 'string' ||
            title.length > 20000 ||
            typeof raw !== 'string' ||
            raw.length > 60000
          )
            throw new Error('Invalid offer save')
          const url = new URL(
            '/rfq-module/assets/safe-markup.js',
            window.location.origin
          ).href
          const sanitizer = (await import(/* @vite-ignore */ url)) as {
            cleanMarkup: (html: string) => HTMLTemplateElement
          }
          const clean = sanitizer.cleanMarkup(raw),
            html = clean.innerHTML
          const plain = clean.content.cloneNode(true) as DocumentFragment
          plain
            .querySelectorAll('p,div,li,h2,h3,h4,br')
            .forEach((node) => node.append(document.createTextNode('\n')))
          if (!active || frame.current?.contentWindow !== source) return
          const attachmentManifest = []
          for (const [slot, file] of (
            data.record.attachments ?? []
          ).entries()) {
            if (!file) continue
            // Size is the server's decision (ticket ceiling + daily quota); the editor uploads
            // the bytes through the secured transfer routes, so there is no client-side cap here.
            if (!(file instanceof File) || slot > 2)
              throw Error('Unverified attachment')
            const bytes = await crypto.subtle.digest(
              'SHA-256',
              await file.arrayBuffer()
            )
            attachmentManifest.push({
              slot,
              name: file.name,
              size: file.size,
              type: file.type,
              sha256: Array.from(new Uint8Array(bytes), (n) =>
                n.toString(16).padStart(2, '0')
              ).join(''),
            })
          }
          ok =
            (await onSaved(
              record.id,
              title,
              html,
              plain.textContent?.trim() ?? '',
              context === 'request'
                ? {
                    fields: data.record.fields,
                    attachmentManifest,
                    html,
                    sectors: data.record.sectors,
                  }
                : undefined
            )) !== false
        } catch {
          ok = false
        }
        if (frame.current?.contentWindow === source)
          source.postMessage(
            {
              type:
                context === 'offer'
                  ? 'rfq-offer-save-result'
                  : 'rfq-request-save-result',
              id: record.id,
              token: data.token,
              ok,
              message:
                lang === 'ar'
                  ? 'لم يتم تأكيد الحفظ بالكامل؛ راجع رسالة اللوحة وحالة الخادم قبل إعادة المحاولة.'
                  : 'Full save was not confirmed; check the dashboard message and server state before retrying.',
            },
            window.location.origin
          )
        return
      }
      if (
        context !== 'transient' ||
        readOnly ||
        data.type !== 'rfq-prototype-saved'
      )
        return
      const title = data.record?.fields?.title,
        html = data.record?.html
      if (typeof title === 'string' && typeof html === 'string')
        onSaved(record.id, title, html)
    }
    window.addEventListener('message', saved)
    return () => {
      active = false
      window.removeEventListener('message', saved)
    }
  }, [record.id, onSaved, context, readOnly, lang])

  useEffect(() => {
    if (context === 'request') return
    const id = record.id
    return () => {
      try {
        localStorage.removeItem(`rfq-prototype-record:${id}`)
      } catch {
        /* Never remove canonical records. */
      }
      if (typeof indexedDB.databases === 'function')
        void indexedDB
          .databases()
          .then((items) => {
            if (
              !items.some(
                (item) => item.name === 'rfq-shadcn-prototype-module-v1'
              )
            )
              return
            const request = indexedDB.open('rfq-shadcn-prototype-module-v1', 1)
            request.onsuccess = () => {
              const db = request.result
              const names = ['drafts', 'entries', 'settings'].filter((name) =>
                db.objectStoreNames.contains(name)
              )
              if (!names.length) {
                db.close()
                return
              }
              const tx = db.transaction(names, 'readwrite')
              if (names.includes('drafts')) tx.objectStore('drafts').delete(id)
              if (names.includes('entries'))
                tx.objectStore('entries').delete(id)
              if (names.includes('settings'))
                tx.objectStore('settings').delete('preview:' + id)
              tx.oncomplete = () => db.close()
              tx.onerror = () => db.close()
            }
          })
          .catch(() => {
            /* Scratch cleanup only; canonical data stays intact. */
          })
    }
  }, [record.id, context])

  const src =
    mode === 'editor'
      ? `/rfq-module/editor.html?record=${encodeURIComponent(record.id)}&lang=${lang}&workspace=${context}`
      : `/rfq-module/preview.html?request=${encodeURIComponent(record.id)}&audience=${audience}&lang=${lang}&workspace=${context}`

  return (
    <section
      data-workspace-kind={context}
      className={`rfq-workspace ${fullPage ? 'rfq-workspace-full' : ''}`}
    >
      <div className='rfq-workspace-tools'>
        <div className='rfq-inline'>
          <Button
            data-testid='workspace-editor'
            disabled={readOnly}
            variant={mode === 'editor' ? 'default' : 'outline'}
            onClick={() => {
              setMode('editor')
              onModeChange?.('editor')
            }}
          >
            <FilePenLine size={16} />
            {t('المحرر الأصلي', 'Original editor')}
          </Button>
          <Button
            data-testid='workspace-preview'
            variant={mode === 'preview' ? 'default' : 'outline'}
            onClick={() => {
              setMode('preview')
              onModeChange?.('preview')
            }}
          >
            <ScanEye size={16} />
            {t('معاينة المستند', 'Document preview')}
          </Button>
        </div>
        {mode === 'preview' && (
          <label className='rfq-inline rfq-small'>
            {t('الجمهور التجريبي', 'Simulated audience')}
            <select
              value={audience}
              onChange={(e) =>
                setAudience(e.target.value as 'guest' | 'member')
              }
            >
              <option data-testid='audience-guest' value='guest'>
                {t('زائر / غير مؤهل', 'Guest / ineligible')}
              </option>
              <option data-testid='audience-member' value='member'>
                {t('مشترك مؤهل', 'Eligible member')}
              </option>
            </select>
          </label>
        )}
      </div>
      <div className='rfq-note'>
        <AlertCircle size={17} />
        <span>
          {fullPage ? (
            t(
              'نموذج محلي — الحفظ والمعاينة تجريبيان؛ لا نشر فعلي أو تحقق اشتراك.',
              'Local prototype — saves and preview are simulated; no live publication or subscription check.'
            )
          ) : (
            <>
              {t(
                'محاكاة عرض الزائر/المشترك، ليس تحقق اشتراك حقيقي',
                'Guest/member display simulation, not real subscription verification'
              )}
              .{' '}
              {t(
                'الحفظ داخل الوحدة محلي فقط. إشعار الحفظ المحلي يعيد الطلب إلى مسودة ويلغي الاعتماد المحاكى.',
                'Module saves are local only. A local-save notification returns the request to draft and revokes simulated approval.'
              )}
            </>
          )}
        </span>
      </div>
      {error ? (
        <div role='alert' className='rfq-empty'>
          {t(
            'تعذر فتح التخزين المحلي. اسمح بالتخزين ثم أعد فتح مساحة العمل.',
            'Local storage is unavailable. Allow storage, then reopen the workspace.'
          )}
        </div>
      ) : seededId === record.id + ':' + lang ? (
        <iframe
          ref={frame}
          key={src}
          src={src}
          title={t(
            `مساحة الطلب ${record.id} — ${mode === 'editor' ? 'المحرر' : 'المعاينة'}`,
            `Request ${record.id} — ${mode}`
          )}
          className='rfq-document-frame'
        />
      ) : (
        <p role='status'>
          {t('تجهيز السجل المحلي…', 'Preparing local record…')}
        </p>
      )}
    </section>
  )
}
