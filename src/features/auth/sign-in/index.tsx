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
              RFQ Desk accounts are created by the owner. If you lost your
              access code, open the owner bootstrap page or ask the owner to
              issue a new one.
            </p>
            <Link to='/forgot-password' className='nm-submit'>
              Reset password
            </Link>
            <Link to='/sign-up' className='nm-login__switch'>
              <b>First-time activation</b>
            </Link>
          </div>
        }
      >
        <UserAuthForm redirectTo={redirect} />
        <span className='nm-login__note'>
          No account yet?{' '}
          <Link to='/sign-up' className='underline underline-offset-4'>
            <b>Activate one</b>
          </Link>
        </span>
      </NeumorphicLoginForm>
    </AuthLayout>
  )
}
