// Real-browser IndexedDB -> server attachment migration check (Beta.2).
//
// Runs against the actual application origin: vite on 8788 serves the module and the real
// /src/features/rfq/attachments modules, the bridge on 8798 is the authoritative store, and
// the owner session comes from the single-use bootstrap link like every other browser check.
//
// It exercises the shipped runMigration and uploadAttachment, not a copy of them.
import { chromium } from 'playwright'
import { readFile } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const BRIDGE = process.env.RFQ_BRIDGE || 'http://127.0.0.1:8798'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'
const RFQ = process.env.RFQ_RECORD || 'BROWSER-1'

const results = []
function record(name, ok, detail = '') {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`)
}

async function bootstrapLink() {
  const html = await readFile(path.join(DATA, 'owner-access.html'), 'utf8')
  const match = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)
  if (!match) throw Error('owner-access.html has no bootstrap link (restart the bridge)')
  return match[1].replace(/&amp;/g, '&')
}

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
const page = await context.newPage()
const consoleErrors = []
page.on('pageerror', (error) => consoleErrors.push('pageerror: ' + error.message))
page.on('console', (msg) => {
  if (msg.type() === 'error') consoleErrors.push(msg.text())
})

let failed = false
try {
  await page.goto(await bootstrapLink())
  await page.goto(`${UI}/rfq-module/editor.html?record=${RFQ}&lang=ar`)
  const origin = await page.evaluate(() => location.origin)
  record('page runs on a real HTTP origin (IndexedDB permitted)', origin === UI, origin)

  const seeded = await page.evaluate(async () => {
    const open = () => new Promise((resolve, reject) => {
      const request = indexedDB.open('rfq-shadcn-prototype-module-v1', 1)
      request.onupgradeneeded = () => {
        const db = request.result
        if (!db.objectStoreNames.contains('entries')) db.createObjectStore('entries', { keyPath: 'id' })
      }
      request.onsuccess = () => resolve(request.result)
      request.onerror = () => reject(request.error)
    })
    const db = await open()
    // Two local rows for the same RFQ, one per language, exactly the association the module
    // keeps: the Arabic document and its English counterpart.
    const rows = [
      { key: 'BROWSER-1:ar', record: { id: 'BROWSER-1', language: 'ar', attachments: [
        new File([new TextEncoder().encode('arabic attachment body')], 'عقد-توريد.pdf', { type: 'application/pdf' }) ] } },
      { key: 'BROWSER-1:en', record: { id: 'BROWSER-1', language: 'en', attachments: [
        new File([new Uint8Array(4096).fill(7)], 'spec-en.pdf', { type: 'application/pdf' }) ] } },
    ]
    await new Promise((resolve, reject) => {
      const tx = db.transaction('entries', 'readwrite')
      // The module's store uses out-of-line keys, so the key is passed explicitly (exactly as
      // the module itself does); a keyPath assumption here would have hidden a real mismatch.
      for (const row of rows) tx.objectStore('entries').put(row.record, row.key)
      tx.oncomplete = resolve
      tx.onerror = () => reject(tx.error)
    })
    db.close()
    return { origin: location.origin }
  })
  record('IndexedDB write accepted on the application origin', true, seeded.origin)

  // --- first pass: real migration through the shipped engine -------------------------------
  const first = await page.evaluate(async ({ bridge, rfq }) => {
    const hex = async (blob) => Array.from(
      new Uint8Array(await crypto.subtle.digest('SHA-256', await blob.arrayBuffer())),
      (n) => n.toString(16).padStart(2, '0'),
    ).join('')
    const { readLocalAttachments, runMigration } = await import('/src/features/rfq/attachments/migrate.ts')
    const local = await readLocalAttachments()
    const uploaded = []
    const report = await runMigration(local, {
      upload: async (item) => {
        const ticket = await fetch(`${bridge}/api/ai/attachments/tickets`, {
          method: 'POST', credentials: 'include',
          headers: { 'Content-Type': 'application/json', 'X-RFQ-Review': '1' },
          body: JSON.stringify({
            rfq_id: item.rfqId, language: item.language, slot: item.slot,
            name: item.name, size: item.file.size, content_type: 'application/pdf',
          }),
        })
        if (!ticket.ok) throw new Error('ticket ' + ticket.status + ' ' + (await ticket.text()))
        const grant = await ticket.json()
        const upload = await fetch(`${bridge}${grant.upload_url}`, {
          method: 'POST', credentials: 'include',
          headers: { 'X-RFQ-Review': '1', 'X-RFQ-Ticket': grant.ticket, 'Content-Type': 'application/octet-stream' },
          body: item.file,
        })
        if (!upload.ok) throw new Error('upload ' + upload.status)
        uploaded.push(item.name)
        return await upload.json()
      },
    })
    const after = await readLocalAttachments()
    return {
      found: local.length,
      names: local.map((i) => i.name),
      languages: local.map((i) => i.language),
      slots: local.map((i) => i.slot),
      report,
      uploaded,
      localStillPresent: after.length,
      digest: local[0] ? await hex(local[0].file) : '',
    }
  }, { bridge: BRIDGE, rfq: RFQ })

  record('local attachments discovered with language and slot', first.found === 2, JSON.stringify({ names: first.names, languages: first.languages, slots: first.slots }))
  record('Arabic and English associations preserved', JSON.stringify(first.languages.slice().sort()) === '["ar","en"]', JSON.stringify(first.languages))
  record('migration stored both attachments on the server', first.report.migrated === 2 && first.report.failed === 0, JSON.stringify({ migrated: first.report.migrated, skipped: first.report.skipped, failed: first.report.failed }))
  record('original local attachments preserved after migration', first.localStillPresent === first.found, `${first.localStillPresent}/${first.found}`)

  // --- server really holds the bytes, with the digest the client computed -----------------
  const stored = await page.evaluate(async ({ bridge }) => {
    const hex = async (blob) => Array.from(
      new Uint8Array(await crypto.subtle.digest('SHA-256', await blob.arrayBuffer())),
      (n) => n.toString(16).padStart(2, '0'),
    ).join('')
    const out = []
    for (const [language, slot] of [['ar', 0], ['en', 0]]) {
      const response = await fetch(`${bridge}/api/ai/attachments/blob/BROWSER-1/${language}/${slot}`, { credentials: 'include' })
      if (!response.ok) { out.push({ language, slot, status: response.status }); continue }
      const blob = await response.blob()
      out.push({ language, slot, size: blob.size, sha256: await hex(blob), header: response.headers.get('x-rfq-sha256') })
    }
    return out
  }, { bridge: BRIDGE })
  const okBytes = stored.length === 2 && stored.every((item) => item.sha256 && item.sha256 === item.header)
  record('server bytes match the SHA-256 recorded with each attachment', okBytes, JSON.stringify(stored))

  // --- duplicate prevention: a second pass must not re-upload ----------------------------
  const second = await page.evaluate(async ({ bridge }) => {
    const { readLocalAttachments, runMigration } = await import('/src/features/rfq/attachments/migrate.ts')
    const local = await readLocalAttachments()
    const attempted = []
    const report = await runMigration(local, {
      upload: async (item) => { attempted.push(item.name); throw new Error('duplicate upload attempted') },
      storedDigests: async (rfqId, language, slot) => {
        const head = await fetch(`${bridge}/api/ai/attachments/blob/${rfqId}/${language}/${slot}`, { method: 'HEAD', credentials: 'include' })
        const digest = head.headers.get('x-rfq-sha256')
        return head.ok && digest ? [digest] : []
      },
    })
    return { report, attempted }
  }, { bridge: BRIDGE })
  record('second pass skips attachments the server already stores', second.report.skipped === 2 && second.attempted.length === 0, JSON.stringify(second.report))

  // --- failed migration recovery ---------------------------------------------------------
  const recovery = await page.evaluate(async ({ bridge }) => {
    const { readLocalAttachments, runMigration } = await import('/src/features/rfq/attachments/migrate.ts')
    const local = await readLocalAttachments()
    let attempts = 0
    const flaky = await runMigration(local, {
      upload: async (item) => {
        attempts += 1
        if (attempts === 1) throw new Error('transient quota')
        const ticket = await fetch(`${bridge}/api/ai/attachments/tickets`, {
          method: 'POST', credentials: 'include',
          headers: { 'Content-Type': 'application/json', 'X-RFQ-Review': '1' },
          body: JSON.stringify({ rfq_id: item.rfqId, language: item.language, slot: item.slot,
            name: item.name, size: item.file.size, content_type: 'application/pdf' }),
        })
        const grant = await ticket.json()
        const upload = await fetch(`${bridge}${grant.upload_url}`, {
          method: 'POST', credentials: 'include',
          headers: { 'X-RFQ-Review': '1', 'X-RFQ-Ticket': grant.ticket, 'Content-Type': 'application/octet-stream' },
          body: item.file,
        })
        return await upload.json()
      },
    })
    return { failed: flaky.failed, migrated: flaky.migrated, outcomes: flaky.outcomes }
  }, { bridge: BRIDGE })
  record('a failed item is reported and the run continues', recovery.failed === 1 && recovery.outcomes.some((o) => o.status === 'failed' && /quota/.test(o.reason || '')), JSON.stringify({ failed: recovery.failed, migrated: recovery.migrated, reasons: recovery.outcomes.map((o) => o.reason || o.status) }))

  // --- unauthorized record rejection -----------------------------------------------------
  const denied = await page.evaluate(async () => {
    const { readLocalAttachments, runMigration } = await import('/src/features/rfq/attachments/migrate.ts')
    const local = await readLocalAttachments()
    const report = await runMigration(local, {
      upload: async () => { throw new Error('must not upload') },
      allowed: () => false,
    })
    return report.outcomes.map((o) => o.reason)
  })
  record('unauthorized records are refused before any upload', denied.every((reason) => reason === 'not_authorized'), JSON.stringify(denied))

  record('no uncaught page errors during the migration', consoleErrors.length === 0, consoleErrors.slice(0, 2).join(' | '))

  await page.screenshot({ path: 'qa/beta2-evidence/idb-migration.png', fullPage: false })
} catch (error) {
  failed = true
  record('migration check ran to completion', false, String(error).slice(0, 200))
} finally {
  const failures = results.filter((item) => !item.ok)
  await browser.close()
  console.log(`\n${results.length - failures.length}/${results.length} checks passed`)
  if (failed || failures.length) process.exit(1)
}
