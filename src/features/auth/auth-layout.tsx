import { Logo } from '@/assets/logo'

type AuthLayoutProps = {
  children: React.ReactNode
}

export function AuthLayout({ children }: AuthLayoutProps) {
  return (
    <main className='container grid h-svh max-w-none place-items-center'>
      <div className='mx-auto flex w-full max-w-lg flex-col justify-center space-y-2 py-8 sm:p-8'>
        <div className='mb-4 flex flex-col items-center justify-center gap-1'>
          <div className='flex items-center'>
            <Logo className='me-2' />
            <h1 className='text-xl font-semibold tracking-tight'>RFQ Desk</h1>
          </div>
          <p className='text-muted-foreground text-xs'>
            منصة إدارة طلبات عروض الأسعار
          </p>
        </div>
        {children}
      </div>
    </main>
  )
}
