import { useEffect, useRef, useState } from 'react'
import { AlertCircle, FilePenLine, ScanEye } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { exportRecord, type Language, type RfqRecord } from './model'

type Props = {
  record: RfqRecord
  lang: Language
  fullPage?: boolean
  startMode?: 'editor' | 'preview'
  readOnly?: boolean
  onSaved: (id: string, title: string, html: string) => void
}

export function EmbeddedWorkspace({
  record,
  lang,
  onSaved,
  fullPage = false,
  startMode = 'editor',
  readOnly = false,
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
    queueMicrotask(() => {
      if (!active) return
      try {
        const key = `rfq-prototype-record:${record.id}`
        if (!localStorage.getItem(key))
          localStorage.setItem(key, JSON.stringify(exportRecord(record)))
        setSeededId(record.id)
        setError(false)
      } catch {
        setError(true)
      }
    })
    return () => {
      active = false
    }
  }, [record])

  useEffect(() => {
    function saved(event: MessageEvent) {
      if (
        event.origin !== window.location.origin ||
        event.source !== frame.current?.contentWindow
      )
        return
      const data = event.data
      if (
        data?.type !== 'rfq-prototype-saved' ||
        data.id !== record.id ||
        data.record?.id !== record.id
      )
        return
      const title = data.record?.fields?.title
      const html = data.record?.html
      if (typeof title !== 'string' || typeof html !== 'string') return
      onSaved(record.id, title, html)
    }
    window.addEventListener('message', saved)
    return () => window.removeEventListener('message', saved)
  }, [record.id, onSaved])

  const src =
    mode === 'editor'
      ? `/rfq-module/editor.html?record=${encodeURIComponent(record.id)}&lang=${lang}`
      : `/rfq-module/preview.html?request=${encodeURIComponent(record.id)}&audience=${audience}&lang=${lang}`

  return (
    <section
      className={`rfq-workspace ${fullPage ? 'rfq-workspace-full' : ''}`}
    >
      <div className='rfq-workspace-tools'>
        <div className='rfq-inline'>
          <Button
            data-testid='workspace-editor'
            disabled={readOnly}
            variant={mode === 'editor' ? 'default' : 'outline'}
            onClick={() => setMode('editor')}
          >
            <FilePenLine size={16} />
            {t('المحرر الأصلي', 'Original editor')}
          </Button>
          <Button
            data-testid='workspace-preview'
            variant={mode === 'preview' ? 'default' : 'outline'}
            onClick={() => setMode('preview')}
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
      ) : seededId === record.id ? (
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
