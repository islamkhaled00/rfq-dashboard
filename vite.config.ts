/// <reference types="vitest/config" />
import fs from 'node:fs'
import path from 'path'
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { tanstackRouter } from '@tanstack/router-plugin/vite'
import { playwright } from '@vitest/browser-playwright'
import {
  FINGERPRINT_FILE,
  FINGERPRINT_SCHEMA,
  FINGERPRINT_UI,
  UI_MARKERS,
  fingerprintDigest,
  isBundleFile,
  type FingerprintEntries,
} from './src/lib/build-fingerprint'

/**
 * Writes `dist/build-fingerprint.json` — the packaging guard's proof of provenance.
 *
 * The RC.2 failure this exists for: the shipped `app/frontend/dist` was older than the source
 * beside it, so the package served a dashboard with no Supplier Requests section while
 * `VERSION.json` claimed the frontend had been validated. Checking the *source* for a feature
 * cannot catch that; the check has to compare the built output with the source tree it was
 * built from, and both sides of that comparison are recomputed from the packaged payload by
 * `tools/build-rc2-packages.py --frontend-provenance` (or by the engineer build itself).
 *
 * The record holds:
 *
 *   source  — digest of `src/**` plus `index.html` (the UI source that produced this output)
 *   bundle  — digest of every emitted dist file (the output that will be served)
 *   markers — whether the RC.2.1 supplier-request strings are really in the emitted bundles
 *
 * The digest format itself lives in `src/lib/build-fingerprint.ts`, which is unit-tested.
 */
/** Directories under `src/` that are local tool output rather than UI source. */
const LOCAL_ONLY_DIRECTORIES = new Set(['__pycache__', '__screenshots__'])

function listFiles(root: string, prefix = ''): string[] {
  const found: string[] = []
  for (const entry of fs.readdirSync(root, { withFileTypes: true }).sort((a, b) =>
    a.name < b.name ? -1 : a.name > b.name ? 1 : 0
  )) {
    const relative = prefix ? `${prefix}/${entry.name}` : entry.name
    if (entry.isDirectory()) {
      // Local tool output, never UI source: Python caches, and vitest's failure screenshots,
      // which are written under src/ and would otherwise change the source digest every time a
      // test fails on this machine.
      if (LOCAL_ONLY_DIRECTORIES.has(entry.name)) continue
      found.push(...listFiles(path.join(root, entry.name), relative))
    } else if (entry.isFile()) {
      found.push(relative)
    }
  }
  return found
}

const decoder = new TextDecoder()

function readEntries(root: string, relatives: readonly string[]): FingerprintEntries {
  const entries = relatives.map((relative) => [relative, fs.readFileSync(path.resolve(root, relative))] as const)
  return {
    files: entries.length,
    bytes: entries.reduce((total, [, blob]) => total + blob.length, 0),
    entries,
  }
}

function buildFingerprint(): Plugin {
  let root = ''
  let outDir = 'dist'
  return {
    name: 'rc21-build-fingerprint',
    apply: 'build',
    configResolved(config) {
      root = config.root
      outDir = config.build.outDir
    },
    async closeBundle() {
      const distDir = path.resolve(root, outDir)
      const bundle = readEntries(distDir, listFiles(distDir).filter(isBundleFile))
      const source = readEntries(root, [
        ...listFiles(path.join(root, 'src')).map((relative) => `src/${relative}`),
        'index.html',
      ])

      const text = bundle.entries
        .filter(([relative]) => /\.(?:js|css|html)$/.test(relative))
        .map(([, blob]) => decoder.decode(blob))
        .join('\n')
      const markers = UI_MARKERS.map(([name, needle]) => ({ name, needle, present: text.includes(needle) }))

      const fingerprint = {
        schema: FINGERPRINT_SCHEMA,
        ui: FINGERPRINT_UI,
        generator: 'vite.config.ts → rc21-build-fingerprint',
        source: { files: source.files, bytes: source.bytes, digest: await fingerprintDigest(source.entries) },
        bundle: { files: bundle.files, bytes: bundle.bytes, digest: await fingerprintDigest(bundle.entries) },
        markers,
      }
      fs.writeFileSync(path.join(distDir, FINGERPRINT_FILE), `${JSON.stringify(fingerprint, null, 2)}\n`)

      const missing = markers.filter((marker) => !marker.present).map((marker) => marker.needle)
      if (missing.length)
        throw new Error(
          `rc21-build-fingerprint: the emitted bundles do not contain ${missing
            .map((needle) => JSON.stringify(needle))
            .join(', ')} — this dist is not the RC.2.1 UI; refusing to publish a fingerprint for it`
        )
      console.log(
        `[rc21-build-fingerprint] ${bundle.files} bundle files, source ${fingerprint.source.digest.slice(0, 19)}…, ` +
          `bundle ${fingerprint.bundle.digest.slice(0, 19)}…, ${markers.length}/${markers.length} markers`
      )
    },
  }
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [
    tanstackRouter({
      target: 'react',
      autoCodeSplitting: true,
    }),
    react(),
    tailwindcss(),
    buildFingerprint(),
  ],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return
          if (id.includes('react-dom') || id.includes('/react/'))
            return 'vendor-react'
          if (id.includes('@tanstack')) return 'vendor-router'
          if (id.includes('lucide-react') || id.includes('radix'))
            return 'vendor-ui'
          if (id.includes('zod')) return 'vendor-schema'
          // Everything else keeps Rollup's natural (often lazy) chunking.
          return
        },
      },
    },
  },
  test: {
    silent: 'passed-only',
    unstubEnvs: true,
    browser: {
      enabled: true,
      provider: playwright(),
      instances: [{ browser: 'chromium' }],
    },
    coverage: {
      // include: ['src/**/*.{js,jsx,ts,tsx}'], // Uncomment to expand the report to all src/**/* so untested modules appear as 0% coverage.
      exclude: [
        'src/components/ui/**',
        'src/assets/**',
        'src/tanstack-table.d.ts',
        'src/routeTree.gen.ts',
        'src/test-utils/**',
        'src/routes/**',
      ],
    },
  },
})
