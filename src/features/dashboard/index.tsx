import { useState } from 'react'
import { Link } from '@tanstack/react-router'
import { ArrowUpRight, FileText, ShieldCheck } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { ConfigDrawer } from '@/components/config-drawer'
import { Header } from '@/components/layout/header'
import { Main } from '@/components/layout/main'
import { ProfileDropdown } from '@/components/profile-dropdown'
import { Search } from '@/components/search'
import { ThemeSwitch } from '@/components/theme-switch'
import { NeumorphicKpiCard } from '@/components/neumorphic/kpi-card'
import { type Language, type RfqRecord, statusLabels, summarize } from '@/features/rfq/model'
import { loadLocalRecords } from '@/features/rfq/request-lifecycle'

/**
 * RFQ Desk landing (beta.1.1).
 *
 * The template dashboard's fabricated revenue/subscription cards are gone: this page reads the
 * same synthetic local RFQ records the workspace uses, labels them as such, and sends the user
 * into the real procurement surfaces. No owner-only telemetry is exposed here.
 */
export function Dashboard() {
  const lang: Language = 'ar'
  const [{ records }] = useState(() => loadLocalRecords())
  const counts = summarize(records)
  const recent = records.slice(0, 5)
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)

  return (
    <>
      <Header>
        <Search className='me-auto' />
        <ThemeSwitch />
        <ConfigDrawer />
        <ProfileDropdown />
      </Header>

      <Main>
        <div className='mb-6 flex flex-wrap items-end justify-between gap-3'>
          <div>
            <h1 className='text-2xl font-bold tracking-tight'>RFQ Desk</h1>
            <p className='text-muted-foreground text-sm'>
              {t(
                'مركز طلبات عروض الأسعار — بيانات محلية اصطناعية، لا اتصال بأي منصة.',
                'Procurement request desk — synthetic local data, no platform connection.'
              )}
            </p>
          </div>
          <Button asChild>
            <Link to='/rfq'>
              <FileText />
              {t('فتح مساحة الطلبات', 'Open the request workspace')}
              <ArrowUpRight />
            </Link>
          </Button>
        </div>

        <div className='nm-kpi-grid'>
          <NeumorphicKpiCard
            label={t('إجمالي الطلبات', 'All requests')}
            value={counts.total}
            note={t('ضمن مجموعة البيانات التجريبية', 'In the synthetic fixture set')}
            icon={<FileText />}
            locale={lang === 'ar' ? 'ar-EG' : 'en-US'}
          />
          <NeumorphicKpiCard
            label={t('بانتظار الاعتماد', 'Awaiting approval')}
            value={counts.pending}
            note={t('تحتاج مراجعة المدير', 'Need manager review')}
            icon={<ShieldCheck />}
            locale={lang === 'ar' ? 'ar-EG' : 'en-US'}
          />
          <NeumorphicKpiCard
            label={t('عينات نشر سابقة', 'Legacy publication samples')}
            value={counts.published}
            note={t('لم تُنشر على أي منصة فعلية', 'Not published to an actual platform')}
            icon={<ArrowUpRight />}
            locale={lang === 'ar' ? 'ar-EG' : 'en-US'}
          />
          <NeumorphicKpiCard
            label={t('جاهزة للمراجعة', 'Review queue')}
            value={records.filter((record: RfqRecord) => !record.collection && record.status === 'draft').length}
            note={t('بلا أسعار أو التزامات تجارية', 'No prices or commercial commitments')}
            icon={<FileText />}
            locale={lang === 'ar' ? 'ar-EG' : 'en-US'}
          />
        </div>

        <Card className='mt-6'>
          <CardHeader className='flex flex-wrap items-start justify-between gap-2'>
            <div>
              <CardTitle>{t('أحدث الطلبات', 'Latest requests')}</CardTitle>
              <CardDescription>
                {t(
                  'سجلات محفوظة في هذا المتصفح فقط.',
                  'Records stored in this browser only.'
                )}
              </CardDescription>
            </div>
            <Button variant='outline' size='sm' asChild>
              <Link to='/rfq'>{t('عرض الكل', 'View all')}</Link>
            </Button>
          </CardHeader>
          <CardContent className='grid gap-2'>
            {recent.map((record: RfqRecord) => (
              <div
                key={record.id}
                className='flex flex-wrap items-center justify-between gap-2 rounded-[var(--nm-r-sm)] px-2 py-2'
              >
                <div className='min-w-0'>
                  <p className='truncate text-sm font-medium' dir='auto'>
                    {record.title[lang]}
                  </p>
                  <p className='text-muted-foreground text-xs'>
                    {record.sector[lang]} • <bdi>{record.id}</bdi>
                  </p>
                </div>
                <Badge variant='outline'>{statusLabels[record.status][lang]}</Badge>
              </div>
            ))}
          </CardContent>
        </Card>
      </Main>
    </>
  )
}
