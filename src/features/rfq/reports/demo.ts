import type { RfqRecord } from '../model'
import { dayKey, reportPlatforms } from './query'

export function makeReportDemo(now: Date): RfqRecord[] {
  const shift = (days: number) => {
    const d = new Date(now)
    d.setDate(d.getDate() + days)
    return dayKey(d)
  }
  const first = new Date(now.getFullYear(), now.getMonth(), 1)
  return reportPlatforms.flatMap((platform) =>
    Array.from({ length: 4 }, (_, i) => {
      const electrical = i < 2,
        sectorId = electrical ? 'electrical' : i === 2 ? 'construction' : 'food'
      return {
        id: `RPT-${platform.id}-${i}`,
        title: {
          ar: electrical
            ? 'توريد لوحات ومعدات كهربائية — بيانات تجربة'
            : i === 2
              ? 'أعمال إنشاءات — بيانات تجربة'
              : 'توريد مواد غذائية — بيانات تجربة',
          en: electrical
            ? 'Electrical panels and supplies — demo'
            : i === 2
              ? 'Construction works — demo'
              : 'Food supplies — demo',
        },
        company: { ar: 'منشأة تجريبية', en: 'Synthetic company' },
        sector: {
          ar: electrical ? 'الكهرباء' : i === 2 ? 'الإنشاءات' : 'الأغذية',
          en: electrical ? 'Electrical' : i === 2 ? 'Construction' : 'Food',
        },
        description: {
          ar: 'هذه بيانات مصطنعة لاختبار البحث والتقارير والتصدير، وليست طلبًا حقيقيًا من المنصة.',
          en: 'Synthetic data for report/search/export testing, not a real platform request.',
        },
        location: { ar: platform.name.ar, en: platform.name.en },
        platform: 'supply',
        status: i === 2 ? 'closed' : 'published',
        expiry: i === 1 ? shift(-1) : i === 3 ? '' : shift(14),
        offers: [],
        activity: [],
        reporting: {
          platformId: platform.id,
          reference: `${platform.country.toUpperCase()}-${platform.type.toUpperCase()}-${electrical ? 'ELEC' : 'GEN'}-${String(i + 1).padStart(3, '0')}`,
          sectorId,
          publishedAt:
            i === 1 && now.getDate() === 1 ? shift(-1) : dayKey(first),
          expiresAt: i === 1 ? shift(-1) : i === 3 ? '' : shift(14),
        },
      } satisfies RfqRecord
    })
  )
}
