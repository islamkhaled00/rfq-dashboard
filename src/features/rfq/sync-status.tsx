import { useState } from 'react'
import { RefreshCw, Unplug } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { RfqIconAction } from './icon-action'
import { platforms, type Language } from './model'

export function SyncStatus({
  lang,
  reloadLocal,
}: {
  lang: Language
  reloadLocal: () => boolean
}) {
  const [open, setOpen] = useState(false)
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  return (
    <>
      <RfqIconAction
        data-testid='sync-button'
        variant='outline'
        label={t('المزامنة', 'Synchronization')}
        onClick={() => setOpen(true)}
      >
        <RefreshCw size={16} aria-hidden='true' />
      </RfqIconAction>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent
          className='rfq-local-dialog'
          dir={lang === 'ar' ? 'rtl' : 'ltr'}
        >
          <DialogHeader>
            <DialogTitle>
              {t('حالة المزامنة', 'Synchronization status')}
            </DialogTitle>
            <DialogDescription>
              {t(
                'لم يُربط هذا النموذج بخادم المنصات. لا يمكن تنفيذ مزامنة حقيقية أو عرض آخر مزامنة ناجحة.',
                'This prototype is not connected to platform servers. Live synchronization and a successful last-sync time are unavailable.'
              )}
            </DialogDescription>
          </DialogHeader>
          <ul className='rfq-sync-platforms'>
            {platforms.map((platform) => (
              <li key={platform.id}>
                <span>{platform.name[lang]}</span>
                <span>
                  <Unplug size={14} />
                  {t('API غير مربوط', 'API not connected')}
                </span>
              </li>
            ))}
          </ul>
          <p className='rfq-small'>
            {t(
              'التحديث المحلي يعيد قراءة سجلات هذا المتصفح فقط، بما فيها الأرشيف والمحذوفات؛ لا يرسل أو يجلب طلبات من أي منصة.',
              'Local refresh rereads this browser’s records, including archive and recycle bin. It does not send to or fetch from any platform.'
            )}
          </p>
          <DialogFooter>
            <Button variant='outline' onClick={() => setOpen(false)}>
              {t('إغلاق', 'Close')}
            </Button>
            <Button
              data-testid='sync-local-refresh'
              onClick={() => {
                if (reloadLocal()) setOpen(false)
              }}
            >
              {t('تحديث البيانات المحلية فقط', 'Refresh local data only')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
