import { Link, useSearch } from '@tanstack/react-router'

import { NeumorphicLoginForm } from '@/components/neumorphic/neumorphic-login-form'

import { AuthLayout } from '../auth-layout'
import { UserAuthForm } from './components/user-auth-form'

export function SignIn() {
  const { redirect } = useSearch({ from: '/(auth)/sign-in' })

  return (
    <AuthLayout>
      {/* v19.0.0-beta.1: the Uiverse neumorphic flip card replaces the flat Card chrome. The
          front face still renders the project's real UserAuthForm, so authentication is
          unchanged; the back face is the authorized recovery workflow. */}
      <NeumorphicLoginForm
        frontTitle='Sign in'
        backTitle='Recover access'
        frontSwitchLabel='Forgot or lost access?'
        backSwitchLabel='Back to sign in'
        back={
          <div className='flex flex-col items-center gap-4'>
            <p className='nm-login__note'>
              RFQ Desk accounts are issued by the owner. If you lost your access
              code, open the owner bootstrap page on this machine, or ask the
              owner to issue a new one.
            </p>
            <Link to='/forgot-password' className='nm-submit'>
              Reset password
            </Link>
            <p className='nm-login__note'>
              لا يوجد تسجيل عام: التفعيل يتم من المالك فقط.
            </p>
          </div>
        }
      >
        <UserAuthForm redirectTo={redirect} />
        <span className='nm-login__note'>
          الوصول يُمنح من المالك — لا يوجد تسجيل عام.
        </span>
      </NeumorphicLoginForm>
    </AuthLayout>
  )
}
