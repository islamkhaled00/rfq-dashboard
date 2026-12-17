import { createFileRoute } from '@tanstack/react-router'
import { RfqRequestsPage } from '@/features/rfq/request-pages'

/** The RFQ register. Supplier Requests is the same page with the other request type. */
export const Route = createFileRoute('/rfq')({
  component: RfqRequestsPage,
})
