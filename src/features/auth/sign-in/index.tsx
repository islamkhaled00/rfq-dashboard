import { useEffect } from 'react'

import { Link, useSearch } from '@tanstack/react-router'

import { NeumorphicLoginForm } from '@/components/neumorphic/neumorphic-login-form'

import { AuthLayout } from '../auth-layout'
import { UserAuthForm } from './components/user-auth-form'

/** The sign-in page follows the language the rest of Desk is showing, defaulting to Arabic. */
function useLang(): 'ar' | 'en' {
  if (typeof document === 'undefined') return 'ar'
  const requested = new URLSearchParams(window.location.search).get('lang')
  if (requested === 'ar' || requested === 'en') return requested
  const stored = window.localStorage.getItem('rfq-lang')
  const chosen = stored === 'ar' || stored === 'en' ? stored : null
  if (chosen) return chosen
  return document.documentElement.lang === 'en' ? 'en' : 'ar'
}

/** Keep <html lang> and dir in step with the language actually rendered on this page. */
function useDocumentLanguage(lang: 'ar' | 'en') {
  useEffect(() => {
    const root = document.documentElement
    root.lang = lang
    root.dir = lang === 'ar' ? 'rtl' : 'ltr'
  }, [lang])
}

const COPY = {
  ar: {
    frontTitle: 'تسجيل الدخول',
    backTitle: 'استعادة الوصول',
    frontSwitch: 'فقدت الوصول؟',
    backSwitch: 'رجوع إلى تسجيل الدخول',
    issued: 'حسابات RFQ Desk يصدرها المالك. إن فقدت رمز الدخول فاطلب رمزًا جديدًا من المالك.',
    reset: 'إعادة تعيين كلمة المرور',
    noSignup: 'لا يوجد تسجيل عام: التفعيل يتم من المالك فقط.',
    access: 'الوصول يُمنح من المالك — لا يوجد تسجيل عام.',
    email: 'البريد الإلكتروني',
    password: 'كلمة المرور',
    signIn: 'تسجيل الدخول',
    forgot: 'نسيت كلمة المرور؟',
  },
  en: {
    frontTitle: 'Sign in',
    backTitle: 'Recover access',
    frontSwitch: 'Forgot or lost access?',
    backSwitch: 'Back to sign in',
    issued: 'RFQ Desk accounts are issued by the owner. If you lost your access code, ask the owner for a new one.',
    reset: 'Reset password',
    noSignup: 'There is no public sign-up: the owner activates accounts.',
    access: 'Access is granted by the owner — there is no public registration.',
    email: 'Email',
    password: 'Password',
    signIn: 'Sign in',
    forgot: 'Forgot password?',
  },
} as const

export function SignIn() {
  const { redirect } = useSearch({ from: '/(auth)/sign-in' })
  const lang = useLang()
  useDocumentLanguage(lang)
  const copy = COPY[lang]

  return (
    <AuthLayout>
      {/* v19.0.0-beta.1: the Uiverse neumorphic flip card replaces the flat Card chrome. The
          front face still renders the project's real UserAuthForm, so authentication is
          unchanged; the back face is the authorized recovery workflow. */}
      <NeumorphicLoginForm
        frontTitle={copy.frontTitle}
        backTitle={copy.backTitle}
        frontSwitchLabel={copy.frontSwitch}
        backSwitchLabel={copy.backSwitch}
        back={
          <div className='flex flex-col items-center gap-4'>
            <p className='nm-login__note' dir={lang === 'ar' ? 'rtl' : 'ltr'}>
              {copy.issued}
            </p>
            <Link to='/forgot-password' className='nm-submit'>
              {copy.reset}
            </Link>
            <p className='nm-login__note' dir={lang === 'ar' ? 'rtl' : 'ltr'}>
              {copy.noSignup}
            </p>
          </div>
        }
      >
        <UserAuthForm
          redirectTo={redirect}
          labels={{ email: copy.email, password: copy.password, signIn: copy.signIn, forgot: copy.forgot }}
        />
        <span className='nm-login__note' dir={lang === 'ar' ? 'rtl' : 'ltr'}>
          {copy.access}
        </span>
      </NeumorphicLoginForm>
    </AuthLayout>
  )
}
