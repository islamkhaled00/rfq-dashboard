import { create } from 'zustand'

/**
 * The UI's view of the signed-in account.
 *
 * There is deliberately no access token here: identity is carried by the server's HttpOnly
 * session cookie, which JavaScript cannot read. Beta.1.1 kept a fake `accessToken` in a
 * JS-readable cookie - that was both a mock and a token-shaped value shipped in the bundle,
 * so it is gone. A reload re-reads the session from `/api/ai/auth/session`.
 */
interface AuthUser {
  accountNo: string
  email: string
  role: string[]
  exp: number
}

interface AuthState {
  auth: {
    user: AuthUser | null
    setUser: (user: AuthUser | null) => void
    reset: () => void
  }
}

export const useAuthStore = create<AuthState>()((set) => ({
  auth: {
    user: null,
    setUser: (user) => set((state) => ({ ...state, auth: { ...state.auth, user } })),
    reset: () => set((state) => ({ ...state, auth: { ...state.auth, user: null } })),
  },
}))

