import { createFileRoute } from '@tanstack/react-router'
import { SupplierRequestsPage } from '@/features/rfq/request-pages'

/**
 * Supplier Requests is the same dashboard and the same components as /rfq, opened on the
 * supplier register.
 */
export const Route = createFileRoute('/supplier-requests')({
  component: SupplierRequestsPage,
})
