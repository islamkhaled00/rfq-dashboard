import type { ComponentProps, ReactNode } from 'react'
import { Button } from '@/components/ui/button'
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip'

type Props = Omit<ComponentProps<typeof Button>, 'children' | 'size'> & {
  label: string
  children: ReactNode
}

export function RfqIconAction({ label, children, ...props }: Props) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button {...props} size='icon' aria-label={label} title={label}>
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent side='bottom' sideOffset={6}>
        <span dir='auto'>{label}</span>
      </TooltipContent>
    </Tooltip>
  )
}
