import { createFileRoute } from '@tanstack/react-router'
import { RfqDashboard } from '@/features/rfq'

export const Route = createFileRoute('/rfq')({
  component: RfqDashboard,
})
