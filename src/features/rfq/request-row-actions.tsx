import { type ReactNode } from 'react'
import { Archive, Eye, Pencil, RotateCcw, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { type Language, type RfqRecord, type Role } from './model'
import { type CollectionAction } from './request-lifecycle'

export type RowActionProps = {
  role: Role
  onPreview: (id: string) => void
  onEdit: (id: string) => void
  onMove: (id: string, action: CollectionAction) => void
}
export function RequestRowActions({
  record,
  lang,
  role,
  onPreview,
  onEdit,
  onMove,
}: RowActionProps & { record: RfqRecord; lang: Language }) {
  const t = (ar: string, en: string) => (lang === 'ar' ? ar : en)
  const collection = record.collection ?? 'active'
  const control = (
    name: string,
    label: string,
    icon: ReactNode,
    run: () => void,
    disabled = false,
    tone = ''
  ) => (
    <Button
      data-testid={`row-${name}-${record.id}`}
      type='button'
      variant='ghost'
      size='icon'
      className={`rfq-row-action ${tone}`}
      title={label}
      aria-label={`${label} ${record.id}`}
      onClick={run}
      disabled={disabled}
    >
      {icon}
    </Button>
  )
  return (
    <div
      className='rfq-row-actions'
      role='group'
      aria-label={t(
        `إجراءات الطلب ${record.id}`,
        `Actions for request ${record.id}`
      )}
    >
      {control('preview', t('معاينة', 'Preview'), <Eye size={17} />, () =>
        onPreview(record.id)
      )}
      {control(
        'edit',
        t('تعديل', 'Edit'),
        <Pencil size={16} />,
        () => onEdit(record.id),
        collection !== 'active'
      )}
      {collection === 'active'
        ? control(
            'archive',
            t('أرشفة', 'Archive'),
            <Archive size={17} />,
            () => onMove(record.id, 'archive'),
            false,
            'rfq-action-archive'
          )
        : control(
            'restore',
            t('استرجاع كمسودة', 'Restore as draft'),
            <RotateCcw size={17} />,
            () => onMove(record.id, 'restore'),
            collection === 'deleted' && role !== 'manager',
            'rfq-action-restore'
          )}
      {collection !== 'deleted' &&
        control(
          'delete',
          t('نقل للمحذوفات', 'Move to recycle bin'),
          <Trash2 size={17} />,
          () => onMove(record.id, 'delete'),
          role !== 'manager',
          'rfq-action-delete'
        )}
    </div>
  )
}
