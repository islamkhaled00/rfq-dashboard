import { type ReactNode } from 'react'
import { Archive, Eye, MoreHorizontal, Pencil, RotateCcw, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { type Language, type RfqRecord, type Role } from './model'
import { type CollectionAction } from './request-lifecycle'

export type RowActionProps = {
  role: Role
  onPreview: (id: string) => void
  onEdit: (id: string) => void
  onMove: (id: string, action: CollectionAction) => void
}

/**
 * Row actions (beta.1.1): the frequent action stays a visible icon, everything else moves into
 * one accessible menu so a row no longer carries four competing buttons. Test ids are unchanged,
 * they simply live on the menu items; every operation is the same authorized call as before.
 */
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
  const item = (
    name: string,
    label: string,
    icon: ReactNode,
    run: () => void,
    disabled = false,
    tone = ''
  ) => (
    <DropdownMenuItem
      key={name}
      data-testid={`row-${name}-${record.id}`}
      variant={tone === 'destructive' ? 'destructive' : 'default'}
      disabled={disabled}
      onSelect={() => run()}
    >
      {icon}
      {label}
    </DropdownMenuItem>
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
      <Button
        data-testid={`row-preview-${record.id}`}
        type='button'
        variant='ghost'
        size='icon'
        className='rfq-row-action'
        title={t('معاينة', 'Preview')}
        aria-label={`${t('معاينة', 'Preview')} ${record.id}`}
        onClick={() => onPreview(record.id)}
      >
        <Eye size={17} />
      </Button>

      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            data-testid={`row-menu-${record.id}`}
            type='button'
            variant='ghost'
            size='icon'
            className='rfq-row-action'
            title={t('إجراءات أخرى', 'More actions')}
            aria-label={t(
              `إجراءات أخرى للطلب ${record.id}`,
              `More actions for request ${record.id}`
            )}
          >
            <MoreHorizontal size={17} />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align='end' className='w-48'>
          {item(
            'edit',
            t('تعديل', 'Edit'),
            <Pencil size={15} />,
            () => onEdit(record.id),
            collection !== 'active'
          )}
          <DropdownMenuSeparator />
          {collection === 'active'
            ? item(
                'archive',
                t('أرشفة', 'Archive'),
                <Archive size={15} />,
                () => onMove(record.id, 'archive'),
                false
              )
            : item(
                'restore',
                t('استرجاع كمسودة', 'Restore as draft'),
                <RotateCcw size={15} />,
                () => onMove(record.id, 'restore'),
                collection === 'deleted' && role !== 'manager'
              )}
          {collection !== 'deleted' &&
            item(
              'delete',
              t('نقل للمحذوفات', 'Move to recycle bin'),
              <Trash2 size={15} />,
              () => onMove(record.id, 'delete'),
              role !== 'manager',
              'destructive'
            )}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}
