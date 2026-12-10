import { z } from 'zod'

export const reportCountries = [
  { id: 'eg', ar: 'مصر', en: 'Egypt' },
  { id: 'sa', ar: 'السعودية', en: 'Saudi Arabia' },
  { id: 'ae', ar: 'الإمارات', en: 'UAE' },
  { id: 'qa', ar: 'قطر', en: 'Qatar' },
  { id: 'bh', ar: 'البحرين', en: 'Bahrain' },
  { id: 'kw', ar: 'الكويت', en: 'Kuwait' },
  { id: 'om', ar: 'عُمان', en: 'Oman' },
] as const
export const reportPlatforms = (['made', 'tenders'] as const).flatMap((type) =>
  reportCountries.map((country) => ({
    id: `${type}-${country.id}`,
    type,
    country: country.id,
    name: {
      ar: `${type === 'made' ? 'صنع في' : 'مناقصات'} ${country.ar}`,
      en: type === 'made' ? `Made in ${country.en}` : `${country.en} tenders`,
    },
  }))
)
export const reportingMetadataSchema = z.object({
  platformId: z
    .string()
    .refine(
      (id) => reportPlatforms.some((p) => p.id === id),
      'Unknown report platform'
    ),
  reference: z.string().max(256).optional(),
  publishedAt: z.string().max(64).optional(),
  expiresAt: z.string().max(64).optional(),
  sectorId: z.string().max(128).optional(),
})
export type ReportingMetadata = z.infer<typeof reportingMetadataSchema>
