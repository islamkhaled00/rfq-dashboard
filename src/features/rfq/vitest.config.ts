import { defineConfig } from 'vitest/config'

// Focused pure-model tests: no browser, Vite app plugins or installs needed.
export default defineConfig({
  test: { environment: 'node', include: ['src/features/rfq/model.test.ts'] },
})
