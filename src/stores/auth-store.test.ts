import { beforeEach, describe, expect, it, vi } from 'vitest'

async function importAuthStore() {
  const { useAuthStore } = await import('./auth-store')
  return useAuthStore
}

const sampleUser = {
  accountNo: 'ACC-1',
  email: 'user@example.com',
  role: ['user'],
  exp: 1_700_000_000,
}

describe('useAuthStore', () => {
  beforeEach(() => {
    vi.resetModules()
  })

  it('starts signed out', async () => {
    const useAuthStore = await importAuthStore()

    expect(useAuthStore.getState().auth.user).toBeNull()
  })

  it('holds no token-shaped state at all', async () => {
    const useAuthStore = await importAuthStore()
    const auth = useAuthStore.getState().auth as unknown as Record<string, unknown>

    // The session lives in an HttpOnly cookie the browser never exposes to JavaScript.
    expect(Object.keys(auth).sort()).toEqual(['reset', 'setUser', 'user'])
  })

  it('updates the signed-in user via setUser', async () => {
    const useAuthStore = await importAuthStore()

    useAuthStore.getState().auth.setUser({ ...sampleUser })

    expect(useAuthStore.getState().auth.user).toEqual(sampleUser)
  })

  it('reset clears the user and leaves no persisted identity', async () => {
    const useAuthStore = await importAuthStore()
    useAuthStore.getState().auth.setUser({ ...sampleUser })

    useAuthStore.getState().auth.reset()

    expect(useAuthStore.getState().auth.user).toBeNull()
    vi.resetModules()
    const reloaded = await importAuthStore()
    expect(reloaded.getState().auth.user).toBeNull()
  })
})
