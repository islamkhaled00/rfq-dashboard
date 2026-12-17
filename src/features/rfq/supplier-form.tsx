import { useState, type FormEvent } from 'react'
import { ShieldCheck } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { Language, RfqRecord } from './model'
import type { SupplierRequestDetails } from './request-type'
import {
  SUPPLIER_REQUIRED_ERRORS,
  supplierDetailsOf,
  supplierErrorText,
  supplierFieldLabels,
  supplierFieldOrder,
  validateSupplierRequest,
  type SupplierErrors,
  type SupplierField,
} from './supplier-request'

const LTR_FIELDS: SupplierField[] = [
  'email',
  'phone',
  'whatsapp',
  'website',
  'relatedRfq',
]

export type SupplierSaveResult = { ok: boolean; message?: string }

/**
 * Supplier block of a supplier request. It is the same form the RFQ editor carries, plus the
 * supplier fields, and it renders inside the existing request cards without new styling.
 *
 * Validation uses the server's own error names, so the same field is flagged here and by the
 * bridge. When the server refuses anyway, its message is shown exactly as it arrived.
 */
export function SupplierRequestForm({
  record,
  lang,
  readOnly = false,
  onSave,
}: {
  record: RfqRecord
  lang: Language
  readOnly?: boolean
  onSave: (
    id: string,
    details: SupplierRequestDetails
  ) => Promise<SupplierSaveResult>
}) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [details, setDetails] = useState(() => supplierDetailsOf(record))
  const [errors, setErrors] = useState<SupplierErrors>({})
  const [message, setMessage] = useState('')
  const [failed, setFailed] = useState(false)
  const [busy, setBusy] = useState(false)

  const update = (field: SupplierField, value: string) => {
    setDetails((current) => ({ ...current, [field]: value }))
    setErrors((current) => {
      if (!current[field]) return current
      const next = { ...current }
      delete next[field]
      return next
    })
  }

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (readOnly || busy) return
    const validation = validateSupplierRequest(details)
    setErrors(validation.errors)
    if (!validation.ok) {
      setFailed(true)
      const first = supplierFieldOrder.find((field) => validation.errors[field])
      setMessage(
        first
          ? supplierErrorText(validation.errors[first]!, lang)
          : t('تحقق من الحقول المطلوبة.', 'Check the required fields.')
      )
      return
    }
    setBusy(true)
    try {
      const result = await onSave(record.id, details)
      setFailed(!result.ok)
      setMessage(result.message ?? '')
    } catch (error) {
      setFailed(true)
      setMessage(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form
      className='rfq-supplier-form'
      data-testid={`supplier-form-${record.id}`}
      data-request-type={record.request_type ?? 'rfq'}
      dir={lang === 'ar' ? 'rtl' : 'ltr'}
      onSubmit={(event) => void submit(event)}
      noValidate
    >
      <dl className='rfq-meta-grid'>
        {supplierFieldOrder.map((field) => {
          const required = field in SUPPLIER_REQUIRED_ERRORS
          const error = errors[field]
          return (
            <div key={field}>
              <dt>
                <label htmlFor={`supplier-${field}-${record.id}`}>
                  {supplierFieldLabels[field][lang]}
                  {required && <b aria-hidden='true'> *</b>}
                </label>
              </dt>
              <dd>
                <Input
                  id={`supplier-${field}-${record.id}`}
                  data-testid={`supplier-${field}`}
                  value={details[field]}
                  disabled={readOnly || busy}
                  dir={LTR_FIELDS.includes(field) ? 'ltr' : undefined}
                  aria-required={required}
                  aria-invalid={error ? true : undefined}
                  aria-describedby={
                    error ? `supplier-error-${field}-${record.id}` : undefined
                  }
                  onChange={(event) => update(field, event.target.value)}
                />
                {error && (
                  <small
                    role='alert'
                    id={`supplier-error-${field}-${record.id}`}
                    data-testid={`supplier-error-${field}`}
                    className='rfq-permission-note'
                  >
                    {supplierErrorText(error, lang)}
                  </small>
                )}
              </dd>
            </div>
          )
        })}
      </dl>
      <div className='rfq-inline' style={{ marginTop: 22 }}>
        <Button
          type='submit'
          className='rfq-primary'
          data-testid='supplier-save'
          disabled={readOnly || busy}
        >
          <ShieldCheck size={16} />
          {t('حفظ بيانات المورد', 'Save supplier details')}
        </Button>
        <small className='rfq-small'>
          {t(
            'التحقق يطابق أسماء أخطاء الخادم؛ ونص أي رفض من الخادم يُعرض كما وصل.',
            'Validation uses the server’s error names; any server refusal is shown as it arrived.'
          )}
        </small>
      </div>
      {message && (
        <p
          role={failed ? 'alert' : 'status'}
          data-testid='supplier-message'
          className={failed ? 'rfq-permission-note' : 'rfq-note'}
        >
          {message}
        </p>
      )}
    </form>
  )
}
