import { useState } from 'react'
import {
  Archive,
  Building2,
  Eye,
  Pencil,
  RotateCcw,
  Trash2,
} from 'lucide-react'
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
import { Button } from '@/components/ui/button'
import { RfqIconAction } from './icon-action'
import type { Language, RfqRecord, Role } from './model'
import {
  findSupplierOffer,
  moveSupplierOffer,
  type OfferTarget,
} from './supplier-offer-lifecycle'

type Collection = 'active' | 'archived' | 'deleted'
type Props = {
  records: RfqRecord[]
  lang: Language
  role: Role
  canPersist: boolean
  saveRecords: (next: RfqRecord[]) => boolean
  openDocument: (target: OfferTarget, mode: 'editor' | 'preview') => void
}
export function SupplierOffers({
  records,
  lang,
  role,
  canPersist,
  saveRecords,
  openDocument,
}: Props) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const [collection, setCollection] = useState<Collection>('active')
  const [selection, setSelection] = useState<{
    target: OfferTarget
    mode: 'preview' | 'edit' | 'delete'
  } | null>(null)
  const [message, setMessage] = useState('')
  const allRows = records
    .filter((r) => !r.collection || r.collection === 'active')
    .flatMap((record) =>
      record.offers.map((offer, index) => ({
        record,
        offer,
        index,
        target: { requestId: record.id, offerId: offer.id, index },
      }))
    )
  const rows = allRows.filter(
    (row) => (row.offer.collection ?? 'active') === collection
  )
  const selected = selection
    ? findSupplierOffer(records, selection.target)
    : null
  const open = (target: OfferTarget, mode: 'preview' | 'edit' | 'delete') => {
    const found = findSupplierOffer(records, target)
    if (!found) return
    if (mode !== 'delete') {
      openDocument(target, mode === 'edit' ? 'editor' : 'preview')
      return
    }
    setMessage('')
    setSelection({ target, mode })
  }
  const move = (
    target: OfferTarget,
    action: 'archive' | 'delete' | 'restore'
  ) => {
    if (!canPersist) {
      setMessage(
        t(
          'التخزين غير متاح؛ لم نغيّر العرض.',
          'Storage is unavailable; offer unchanged.'
        )
      )
      return
    }
    const result = moveSupplierOffer(records, target, action, role)
    if (!result.ok) {
      setMessage(result.message[lang])
      return
    }
    if (!saveRecords(result.records)) {
      setMessage(
        t(
          'تعذر حفظ العرض؛ لم نغيّر البيانات.',
          'Could not save the offer; data unchanged.'
        )
      )
      return
    }
    setMessage(result.message[lang])
    setSelection(null)
  }
  const label = (value: Collection) =>
    value === 'active'
      ? t('العروض النشطة', 'Active offers')
      : value === 'archived'
        ? t('أرشيف العروض', 'Archived offers')
        : t('العروض المحذوفة', 'Deleted offers')
  return (
    <div className='rfq-supplier-workspace'>
      <div
        className='rfq-offer-collections'
        role='group'
        aria-label={t('مجموعات عروض الموردين', 'Supplier offer collections')}
      >
        {(['active', 'archived', 'deleted'] as const).map((value) => (
          <Button
            key={value}
            data-testid={`offers-collection-${value}`}
            variant={collection === value ? 'default' : 'outline'}
            aria-pressed={collection === value}
            onClick={() => {
              setCollection(value)
              setMessage('')
            }}
          >
            {label(value)}{' '}
            <span>
              (
              {
                allRows.filter(
                  (row) => (row.offer.collection ?? 'active') === value
                ).length
              }
              )
            </span>
          </Button>
        ))}
      </div>
      <p className='rfq-small'>
        {t(
          'إجراءات محلية على العرض فقط، ولا تغيّر الطلب أو اعتماده. الحذف قابل للاسترجاع ويتطلب دور المدير التجريبي؛ ليس مصادقة خادم.',
          'Local offer-only actions do not change the request or its approval. Recoverable deletion requires the demo manager role; this is not server authorization.'
        )}
      </p>
      {message && (
        <p role='status' className='rfq-offer-feedback'>
          {message}
        </p>
      )}
      {rows.length ? (
        <div className='rfq-supplier-offers'>
          {rows.map(({ record, offer, index, target }) => (
            <article
              className='rfq-supplier-offer'
              key={`${record.id}-${offer.id}-${index}`}
              data-testid={`supplier-offer-${record.id}-${index}`}
            >
              <div>
                <span className='rfq-offer-label'>
                  {t('المورد / العرض', 'Supplier / offer')}
                </span>
                <h3>
                  <Building2 size={17} aria-hidden='true' />
                  <span dir='auto'>{offer.company[lang]}</span>
                </h3>
                <small>
                  <bdi>{offer.id}</bdi>
                </small>
              </div>
              <div>
                <span className='rfq-offer-label'>
                  {t('الطلب المرتبط', 'Related request')}
                </span>
                <strong dir='auto'>{record.title[lang]}</strong>
                <small>
                  <bdi>{record.id}</bdi>
                </small>
              </div>
              <div className='rfq-supplier-note'>
                <span className='rfq-offer-label'>
                  {t('تفاصيل العرض', 'Offer details')}
                </span>
                <p dir='auto'>{offer.note[lang]}</p>
              </div>
              <div
                className='rfq-offer-actions'
                data-offer-actions
                role='group'
                aria-label={t('إجراءات العرض', 'Offer actions')}
              >
                <RfqIconAction
                  variant='ghost'
                  data-testid={`offer-preview-${record.id}-${index}`}
                  label={t('معاينة العرض', 'Preview offer')}
                  onClick={() => open(target, 'preview')}
                >
                  <Eye size={17} />
                </RfqIconAction>
                <RfqIconAction
                  variant='ghost'
                  data-testid={`offer-edit-${record.id}-${index}`}
                  label={t('تعديل العرض', 'Edit offer')}
                  disabled={!canPersist || collection !== 'active'}
                  onClick={() => open(target, 'edit')}
                >
                  <Pencil size={17} />
                </RfqIconAction>
                {collection === 'active' ? (
                  <RfqIconAction
                    variant='ghost'
                    className='rfq-action-archive'
                    data-testid={`offer-archive-${record.id}-${index}`}
                    label={t('أرشفة العرض', 'Archive offer')}
                    disabled={!canPersist}
                    onClick={() => move(target, 'archive')}
                  >
                    <Archive size={17} />
                  </RfqIconAction>
                ) : (
                  <RfqIconAction
                    variant='ghost'
                    className='rfq-action-restore'
                    data-testid={`offer-restore-${record.id}-${index}`}
                    label={t('استرجاع العرض', 'Restore offer')}
                    disabled={
                      !canPersist ||
                      (collection === 'deleted' && role !== 'manager')
                    }
                    onClick={() => move(target, 'restore')}
                  >
                    <RotateCcw size={17} />
                  </RfqIconAction>
                )}
                {collection !== 'deleted' && (
                  <RfqIconAction
                    variant='ghost'
                    className='rfq-action-delete'
                    data-testid={`offer-delete-${record.id}-${index}`}
                    label={t('نقل العرض للمحذوفات', 'Move offer to bin')}
                    disabled={!canPersist || role !== 'manager'}
                    onClick={() => open(target, 'delete')}
                  >
                    <Trash2 size={17} />
                  </RfqIconAction>
                )}
              </div>
            </article>
          ))}
        </div>
      ) : (
        <div className='rfq-empty' data-testid='offers-empty'>
          <Building2 size={28} />
          <h3>
            {t('لا توجد عروض في هذه المجموعة', 'No offers in this collection')}
          </h3>
          <p>
            {t(
              'يمكنك التنقل بين العروض النشطة والأرشيف والمحذوفات. لا ننشئ عروضًا أو أسعارًا افتراضية.',
              'Switch between active offers, archive and bin. No offers or prices are invented.'
            )}
          </p>
        </div>
      )}
      <AlertDialog
        open={selection?.mode === 'delete' && !!selected}
        onOpenChange={(value) => {
          if (!value) setSelection(null)
        }}
      >
        <AlertDialogContent dir={lang === 'ar' ? 'rtl' : 'ltr'}>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t('نقل العرض إلى المحذوفات؟', 'Move this offer to the bin?')}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t(
                'سيختفي العرض من العروض النشطة ويمكن للمدير استرجاعه. لن يُحذف الطلب أو أي عرض آخر.',
                'The offer leaves the active list and the manager can restore it. Its request and other offers are retained.'
              )}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel data-testid='offer-delete-cancel'>
              {t('إلغاء', 'Cancel')}
            </AlertDialogCancel>
            <AlertDialogAction
              data-testid='offer-delete-confirm'
              disabled={!canPersist || role !== 'manager'}
              onClick={() => {
                if (selection) move(selection.target, 'delete')
              }}
            >
              {t('نقل للمحذوفات', 'Move to bin')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}
