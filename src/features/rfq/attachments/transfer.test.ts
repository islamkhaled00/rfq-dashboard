import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  AttachmentTransferError,
  CSRF_HEADERS,
  downloadUrl,
  requestTicket,
  sha256Hex,
  uploadAttachment,
} from './transfer'
import { runMigration, type LocalAttachment } from './migrate'

const file = (body: string, name = 'report.pdf', type = 'application/pdf') =>
  new File([body], name, { type })

const ticket = { ticket: 'T-1', expires_in: 120, max_bytes: 26 * 1024 * 1024, upload_url: '/api/ai/attachments/upload' }

describe('attachment transfer client', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('requests a ticket with the session CSRF header and the exact size', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(ticket), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)

    const result = await requestTicket(file('abc'), 'RFQ-1', 'ar', 2)

    expect(result.ticket).toBe('T-1')
    const [, init] = fetchMock.mock.calls[0]
    // 'include': the bridge is a different port on the same site, so the session cookie rides along.
    expect(init.credentials).toBe('include')
    expect((init.headers as Record<string, string>)['X-RFQ-Review']).toBe(CSRF_HEADERS['X-RFQ-Review'])
    const body = JSON.parse(init.body as string)
    expect(body).toMatchObject({ rfq_id: 'RFQ-1', language: 'ar', slot: 2, name: 'report.pdf', size: 3 })
  })

  it('maps server refusals to typed failures', async () => {
    const cases: Array<[number, string, string]> = [
      [413, 'attachment_too_large: 9 > 8', 'too_large'],
      [429, 'daily_transfer_quota_exceeded: 1+9 > 8', 'quota'],
      [403, 'transfer_ticket_expired', 'ticket_expired'],
      [422, 'sha256_mismatch', 'integrity'],
      [401, 'Client credential required', 'unauthorized'],
    ]
    for (const [status, message, kind] of cases) {
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ error: message }), { status })))
      await expect(requestTicket(file('abc'), 'RFQ-1', 'ar', 0)).rejects.toMatchObject({ kind })
    }
  })

  it('reports progress and resolves only on a server-confirmed 201', async () => {
    const payload = { attachment: { rfq_id: 'RFQ-1', language: 'ar', slot: 0, name: 'report.pdf',
      size: 3, type: 'application/pdf', sha256: 'a'.repeat(64), created_at: 'now' },
      sha256: 'a'.repeat(64), size: 3 }
    class FakeXHR {
      static last: FakeXHR
      upload: { onprogress?: (e: { lengthComputable: boolean; loaded: number; total: number }) => void } = {}
      status = 201
      responseText = JSON.stringify(payload)
      withCredentials = false
      onload?: () => void
      onerror?: () => void
      onabort?: () => void
      headers: Record<string, string> = {}
      open = vi.fn()
      setRequestHeader = (key: string, value: string) => { this.headers[key] = value }
      send = (_body: unknown) => {
        this.upload.onprogress?.({ lengthComputable: true, loaded: 2, total: 3 })
        this.upload.onprogress?.({ lengthComputable: true, loaded: 3, total: 3 })
        this.onload?.()
      }
      abort = vi.fn(() => this.onabort?.())
      constructor() { FakeXHR.last = this }
    }
    vi.stubGlobal('XMLHttpRequest', FakeXHR as unknown as typeof XMLHttpRequest)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify(ticket), { status: 200 })))

    const seen: number[] = []
    const result = await uploadAttachment({
      file: file('abc'), rfqId: 'RFQ-1', language: 'ar', slot: 0,
      onProgress: (sent) => seen.push(sent),
    })

    expect(result.sha256).toBe('a'.repeat(64))
    expect(seen).toEqual([2, 3])
    expect(FakeXHR.last.headers['X-RFQ-Ticket']).toBe('T-1')
    expect(FakeXHR.last.withCredentials).toBe(true)
  })

  it('rejects an oversize file locally using the server ceiling', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ ...ticket, max_bytes: 2 }), { status: 200 })))
    await expect(uploadAttachment({ file: file('abc'), rfqId: 'RFQ-1', language: 'ar', slot: 0 }))
      .rejects.toBeInstanceOf(AttachmentTransferError)
  })

  it('cancels an in-flight upload through the abort signal', async () => {
    class SlowXHR {
      upload: Record<string, unknown> = {}
      status = 0
      responseText = ''
      withCredentials = false
      onload?: () => void
      onerror?: () => void
      onabort?: () => void
      open = vi.fn()
      setRequestHeader = vi.fn()
      send = () => { this.onabort?.() }
      abort = vi.fn()
    }
    vi.stubGlobal('XMLHttpRequest', SlowXHR as unknown as typeof XMLHttpRequest)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify(ticket), { status: 200 })))
    const controller = new AbortController()
    const pending = uploadAttachment({
      file: file('abc'), rfqId: 'RFQ-1', language: 'ar', slot: 0, signal: controller.signal,
    })
    controller.abort()
    await expect(pending).rejects.toMatchObject({ kind: 'cancelled' })
  })

  it('encodes the download path and digests bytes as lowercase hex', async () => {
    // Same-origin by default: no localhost address may appear in any bundle.
    expect(downloadUrl('RFQ/1', 'en', 2)).toBe('/api/ai/attachments/blob/RFQ%2F1/en/2')
    const digest = await sha256Hex(new Blob(['abc']))
    expect(digest).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')
  })
})

describe('IndexedDB migration', () => {
  const local: LocalAttachment[] = [
    { rfqId: 'RFQ-1', language: 'ar', slot: 0, name: 'a.pdf', file: new Blob(['aaa']) },
    { rfqId: 'RFQ-1', language: 'en', slot: 1, name: 'b.pdf', file: new Blob(['bbb']) },
    { rfqId: 'RFQ-2', language: 'ar', slot: 0, name: 'c.pdf', file: new Blob(['ccc']) },
  ]

  it('migrates, skips what the server already stores, and never deletes the original', async () => {
    const uploaded: string[] = []
    const report = await runMigration(local, {
      upload: async (item) => {
        const sha256 = await sha256Hex(item.file)
        uploaded.push(item.name)
        return { attachment: { rfq_id: item.rfqId, language: item.language, slot: item.slot,
          name: item.name, size: item.file.size, type: 'application/pdf', sha256,
          created_at: 'now' }, sha256, size: item.file.size }
      },
      // The server already holds the Arabic/English pair's English file.
      storedDigests: async () => [await sha256Hex(new Blob(['bbb']))],
    })

    expect(report).toMatchObject({ migrated: 2, skipped: 1, failed: 0 })
    expect(uploaded).toEqual(['a.pdf', 'c.pdf'])
    expect(local).toHaveLength(3)
  })

  it('reports a failed attachment and keeps going', async () => {
    const report = await runMigration(local, {
      upload: async (item) => {
        if (item.name === 'a.pdf') throw new Error('quota')
        const sha256 = await sha256Hex(item.file)
        return { attachment: { rfq_id: item.rfqId, language: item.language, slot: item.slot,
          name: item.name, size: item.file.size, type: 'application/pdf', sha256,
          created_at: 'now' }, sha256, size: item.file.size }
      },
    })

    expect(report.failed).toBe(1)
    expect(report.migrated).toBe(2)
    expect(report.outcomes[0]).toMatchObject({ name: 'a.pdf', status: 'failed', reason: 'quota' })
  })

  it('refuses to record a migration whose server digest differs', async () => {
    const report = await runMigration([local[0]], {
      upload: async () => ({ attachment: {} as never, sha256: 'f'.repeat(64), size: 3 }),
    })
    expect(report.migrated).toBe(0)
    expect(report.failed).toBe(1)
    expect(report.outcomes[0].reason).toContain('server digest')
  })

  it('does not upload attachments the caller is not authorized for', async () => {
    const report = await runMigration(local, {
      upload: async () => { throw new Error('must not be called') },
      allowed: (item) => item.rfqId !== 'RFQ-2',
    })
    expect(report.outcomes.filter((o) => o.status === 'failed' && o.reason === 'not_authorized')).toHaveLength(1)
  })
})
