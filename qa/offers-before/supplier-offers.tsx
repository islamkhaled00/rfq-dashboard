import { Building2, ScanEye } from 'lucide-react'
import { RfqIconAction } from './icon-action'
import type { Language, RfqRecord } from './model'

type Props = {
  records: RfqRecord[]
  lang: Language
  preview: (id: string) => void
}

export function SupplierOffers({ records, lang, preview }: Props) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const rows = records.flatMap((record) =>
    record.offers.map((offer, index) => ({ record, offer, index }))
  )
  return rows.length ? (
    <div className='rfq-supplier-offers'>
      {rows.map(({ record, offer, index }) => (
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
          <RfqIconAction
            variant='outline'
            data-testid={`offer-preview-${record.id}-${index}`}
            label={t('معاينة الطلب المرتبط', 'Preview related request')}
            onClick={() => preview(record.id)}
          >
            <ScanEye size={17} aria-hidden='true' />
          </RfqIconAction>
        </article>
      ))}
    </div>
  ) : (
    <div className='rfq-empty' data-testid='offers-empty'>
      <Building2 size={28} />
      <h3>{t('لا توجد عروض للموردين بعد', 'No supplier offers yet')}</h3>
      <p>
        {t(
          'تظهر هنا العروض المرتبطة بالطلبات النشطة عند توفرها؛ لا تُنشأ عروض أو أسعار افتراضية.',
          'Offers linked to active requests appear here when available; no offers or prices are invented.'
        )}
      </p>
    </div>
  )
}
