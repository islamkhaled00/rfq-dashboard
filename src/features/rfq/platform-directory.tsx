import { ArrowUpRight, Globe2, Unplug } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import type { Language, RfqRecord } from './model'
import { localPlatformSnapshot } from './platform-directory-data'
import './platform-directory.css'
import { reportPlatforms } from './reports/metadata'

export function PlatformDirectory({
  records,
  lang,
  openReport,
}: {
  records: RfqRecord[]
  lang: Language
  openReport: (id: string) => void
}) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  return (
    <div className='rfq-platform-directory' data-testid='platforms-directory'>
      <div className='rfq-note'>
        <Unplug size={18} />
        <span>
          {t(
            'تعريفات المنصات فقط — لا توجد اتصالات فعلية. الأعداد تخص السجلات المحلية المصنفة، وليست إجمالي طلبات المنصات.',
            'Platform definitions only — no live connections. Counts refer to mapped local records, not platform-wide totals.'
          )}
        </span>
      </div>
      {(['made', 'tenders'] as const).map((type) => (
        <section
          key={type}
          data-testid={`platform-group-${type}`}
          className='rfq-directory-group'
        >
          <div className='rfq-directory-heading'>
            <div>
              <h2>
                {type === 'made'
                  ? t('منصات صنع في', 'Made in platforms')
                  : t('منصات المناقصات', 'Tender platforms')}
              </h2>
              <p>
                {t(
                  'مصر · السعودية · الإمارات · قطر · البحرين · الكويت · عُمان',
                  'Egypt · Saudi Arabia · UAE · Qatar · Bahrain · Kuwait · Oman'
                )}
              </p>
            </div>
            <Badge variant='outline'>
              {reportPlatforms.filter((p) => p.type === type).length}{' '}
              {t('منصات', 'platforms')}
            </Badge>
          </div>
          <div className='rfq-platform-grid'>
            {reportPlatforms
              .filter((p) => p.type === type)
              .map((platform) => {
                const count = localPlatformSnapshot(records, platform.id)
                return (
                  <Card
                    className='rfq-card'
                    key={platform.id}
                    data-platform-id={platform.id}
                    data-testid={`platform-card-${platform.id}`}
                  >
                    <CardHeader>
                      <Globe2 size={24} className='rfq-emerald' />
                      <CardTitle>{platform.name[lang]}</CardTitle>
                      <Badge variant='outline'>
                        {t('غير مربوط', 'Not connected')}
                      </Badge>
                    </CardHeader>
                    <CardContent>
                      <p className='rfq-directory-description'>
                        {t(
                          'لا يوجد ربط API لهذه المنصة. يمكنك مراجعة تقرير السجلات المحلية المتاحة لها.',
                          'No API connection for this platform. Review the available mapped local records in its report.'
                        )}
                      </p>
                      <div className='rfq-directory-count'>
                        <strong data-testid={`platform-count-${platform.id}`}>
                          {count.known ? count.active : '—'}
                        </strong>
                        <span>
                          {count.known
                            ? t(
                                'طلبات محلية نشطة في السجل',
                                'active local records'
                              )
                            : t(
                                'لا توجد بيانات مستوردة مصنفة',
                                'No mapped imported data'
                              )}
                        </span>
                      </div>
                      <Button
                        data-testid={`platform-report-${platform.id}`}
                        variant='outline'
                        onClick={() => openReport(platform.id)}
                      >
                        {t('عرض تقرير المنصة', 'View platform report')}
                        <ArrowUpRight size={16} />
                      </Button>
                    </CardContent>
                  </Card>
                )
              })}
          </div>
        </section>
      ))}
    </div>
  )
}
