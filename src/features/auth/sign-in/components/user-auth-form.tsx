import { useState } from 'react'
import { z } from 'zod'
import { useForm } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { Link, useNavigate } from '@tanstack/react-router'
import { Loader2, LogIn } from 'lucide-react'
import { toast } from 'sonner'
import { useAuthStore } from '@/stores/auth-store'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from '@/components/ui/form'
import { Input } from '@/components/ui/input'
import { PasswordInput } from '@/components/password-input'

const formSchema = z.object({
  email: z.email({
    error: (iss) => (iss.input === '' ? 'Please enter your email.' : undefined),
  }),
  // Length is a server rule (12 characters, server-side). The form only requires a value,
  // so an existing password can never be rejected for looking "too short" here.
  password: z.string().min(1, 'Please enter your password.'),
})

const API_HEADERS = { 'Content-Type': 'application/json', 'X-RFQ-Review': '1' }

export interface SignInLabels {
  email: string
  password: string
  signIn: string
  forgot: string
}

const DEFAULT_LABELS: SignInLabels = {
  email: 'Email',
  password: 'Password',
  signIn: 'Sign in',
  forgot: 'Forgot password?',
}

interface UserAuthFormProps extends React.HTMLAttributes<HTMLFormElement> {
  redirectTo?: string
  /** Localised labels; the sign-in page passes Arabic or English to match the rest of Desk. */
  labels?: SignInLabels
}

export function UserAuthForm({
  className,
  redirectTo,
  labels = DEFAULT_LABELS,
  ...props
}: UserAuthFormProps) {
  const [isLoading, setIsLoading] = useState(false)
  const navigate = useNavigate()
  const { auth } = useAuthStore()

  const form = useForm<z.infer<typeof formSchema>>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      email: '',
      password: '',
    },
  })

  async function onSubmit(data: z.infer<typeof formSchema>) {
    if (isLoading) return
    setIsLoading(true)
    try {
      // Real authentication: the server sets an HttpOnly session cookie. Nothing about the
      // identity is decided in the browser.
      const response = await fetch('/api/ai/auth/login', {
        method: 'POST',
        credentials: 'include',
        headers: API_HEADERS,
        body: JSON.stringify({ email: data.email, password: data.password }),
      })
      const payload = (await response.json().catch(() => ({}))) as {
        account?: { id: string; email: string; name: string; role: string }
        error?: string
      }
      if (!response.ok || !payload.account) {
        const message =
          response.status === 429
            ? 'Too many attempts. Wait a moment and try again.'
            : 'Email or password is incorrect.'
        toast.error(message)
        return
      }
      auth.setUser({
        accountNo: payload.account.id,
        email: payload.account.email,
        role: [payload.account.role],
        exp: Date.now() + 12 * 60 * 60 * 1000,
      })
      toast.success(`Welcome back, ${payload.account.name || payload.account.email}`)
      navigate({ to: redirectTo || '/', replace: true })
    } catch {
      toast.error('The server could not be reached. Try again.')
    } finally {
      setIsLoading(false)
    }
  }

  return (
    <Form {...form}>
      <form
        onSubmit={form.handleSubmit(onSubmit)}
        className={cn('grid gap-3', className)}
        {...props}
      >
        <FormField
          control={form.control}
          name='email'
          render={({ field }) => (
            <FormItem>
              <FormLabel>{labels.email}</FormLabel>
              <FormControl>
                <Input placeholder='name@example.com' {...field} />
              </FormControl>
              <FormMessage />
            </FormItem>
          )}
        />
        <FormField
          control={form.control}
          name='password'
          render={({ field }) => (
            <FormItem className='relative'>
              <FormLabel>{labels.password}</FormLabel>
              <FormControl>
                <PasswordInput placeholder='********' {...field} />
              </FormControl>
              <FormMessage />
              <Link
                to='/forgot-password'
                className='absolute inset-e-0 -top-0.5 text-sm font-medium text-muted-foreground hover:opacity-75'
              >
                {labels.forgot}
              </Link>
            </FormItem>
          )}
        />
        <Button className='mt-2' disabled={isLoading}>
          {isLoading ? <Loader2 className='animate-spin' /> : <LogIn />}
          {labels.signIn}
        </Button>

      </form>
    </Form>
  )
}
