import { createFileRoute, redirect } from '@tanstack/react-router'
import { AuthenticatedLayout } from '@/components/layout/authenticated-layout'

export const Route = createFileRoute('/_authenticated')({
  // The server decides. A client-side store can be edited by anyone, so the layout is only
  // rendered once the bridge confirms an owner cookie or an active account session.
  beforeLoad: async ({ location }) => {
    const owner = await fetch('/api/ai/status', { credentials: 'include' })
      .then((response) => (response.ok ? response.json() : null))
      .then((body) => Boolean(body?.authenticated))
      .catch(() => false)
    if (owner) return
    const session = await fetch('/api/ai/auth/session', { credentials: 'include' }).catch(
      () => null
    )
    if (session?.ok) return
    throw redirect({ to: '/sign-in', search: { redirect: location.href } })
  },
  component: AuthenticatedLayout,
})
