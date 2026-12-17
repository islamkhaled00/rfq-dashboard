import { useNavigate } from '@tanstack/react-router'
import { RfqDashboard } from './index'
import type { RequestType } from './request-type'

/**
 * The two register pages. They are the same dashboard component with a different request
 * type, and they only add the cross-link that switches registers.
 */
export function RequestRegisterPage({
  requestType,
}: {
  requestType: RequestType
}) {
  const navigate = useNavigate()
  return (
    <RfqDashboard
      requestType={requestType}
      onSwitchRequestType={(type: RequestType) =>
        void navigate({ to: type === 'rfq' ? '/rfq' : '/supplier-requests' })
      }
    />
  )
}

export function RfqRequestsPage() {
  return <RequestRegisterPage requestType='rfq' />
}

export function SupplierRequestsPage() {
  return <RequestRegisterPage requestType='supplier_request' />
}
