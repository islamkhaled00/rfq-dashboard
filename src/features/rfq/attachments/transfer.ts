/**
 * Secure attachment transfer client (Beta.2).
 *
 * The JSON API caps bodies at 256 KiB, so large files go through the dedicated routes:
 * a short-lived single-use ticket, then a streamed upload with real progress and abort, then
 * an authorized download URL. Everything here is same-origin and rides the server session
 * cookie; the CSRF header the bridge requires (`X-RFQ-Review`) is sent on every call.
 *
 * The client never reports success until the server has confirmed storage and returned the
 * SHA-256 it computed while streaming.
 */

import { BRIDGE } from '../central-api'

/** The bridge is its own origin (127.0.0.1:8798); cookies stay same-site across ports. */
export const API_BASE = BRIDGE
export const CSRF_HEADERS = { 'X-RFQ-Review': '1' } as const
export const DEFAULT_MAX_BYTES = 26 * 1024 * 1024

export type TransferFailure =
  | 'too_large'
  | 'quota'
  | 'ticket_expired'
  | 'integrity'
  | 'unauthorized'
  | 'server'
  | 'network'
  | 'cancelled'

export class AttachmentTransferError extends Error {
  readonly kind: TransferFailure
  readonly status: number

  constructor(kind: TransferFailure, status: number, message: string) {
    super(message)
    this.name = 'AttachmentTransferError'
    this.kind = kind
    this.status = status
  }
}

export interface AttachmentRecord {
  rfq_id: string
  language: string
  slot: number
  name: string
  size: number
  type: string
  sha256: string
  created_at: string
}

export interface UploadTicket {
  ticket: string
  expires_in: number
  max_bytes: number
  upload_url: string
}

export interface UploadRequest {
  file: File
  rfqId: string
  language: 'ar' | 'en'
  slot: number
  signal?: AbortSignal
  onProgress?: (sent: number, total: number) => void
}

export interface UploadResult {
  attachment: AttachmentRecord
  sha256: string
  size: number
}

function kindFor(status: number, message: string): TransferFailure {
  if (status === 429) return 'quota'
  if (status === 413) return 'too_large'
  if (status === 401) return 'unauthorized'
  if (status === 403) {
    return /expired/.test(message) ? 'ticket_expired' : 'unauthorized'
  }
  if (status === 422) return /sha256/.test(message) ? 'integrity' : 'server'
  return status >= 500 ? 'server' : 'network'
}

async function readError(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { error?: string }
    return body.error ?? response.statusText
  } catch {
    return response.statusText
  }
}

/** Ask the server for a ticket. The server decides the size ceiling and the quota. */
export async function requestTicket(
  file: File,
  rfqId: string,
  language: 'ar' | 'en',
  slot: number,
  signal?: AbortSignal
): Promise<UploadTicket> {
  const response = await fetch(`${API_BASE}/api/ai/attachments/tickets`, {
    method: 'POST',
    credentials: 'include',
    signal,
    headers: { 'Content-Type': 'application/json', ...CSRF_HEADERS },
    body: JSON.stringify({
      rfq_id: rfqId,
      language,
      slot,
      name: file.name,
      size: file.size,
      content_type: file.type || 'application/octet-stream',
    }),
  })
  if (!response.ok) {
    const message = await readError(response)
    throw new AttachmentTransferError(kindFor(response.status, message), response.status, message)
  }
  return (await response.json()) as UploadTicket
}

/**
 * Upload one file. Uses XMLHttpRequest because `fetch` still cannot report upload progress in
 * every browser this app supports, and because abort has to be immediate on a 25 MiB body.
 */
export function uploadAttachment(request: UploadRequest): Promise<UploadResult> {
  return new Promise<UploadResult>((resolve, reject) => {
    void (async () => {
      let ticket: UploadTicket
      try {
        ticket = await requestTicket(request.file, request.rfqId, request.language,
                                     request.slot, request.signal)
      } catch (error) {
        reject(error)
        return
      }
      if (request.file.size > ticket.max_bytes) {
        reject(new AttachmentTransferError(
          'too_large', 413,
          `${request.file.size} bytes exceeds the server ceiling ${ticket.max_bytes}`))
        return
      }
      const xhr = new XMLHttpRequest()
      const done = () => {
        request.signal?.removeEventListener('abort', abort)
      }
      const abort = () => {
        xhr.abort()
        done()
        reject(new AttachmentTransferError('cancelled', 0, 'transfer cancelled'))
      }
      if (request.signal?.aborted) {
        abort()
        return
      }
      request.signal?.addEventListener('abort', abort)
      // The bridge returns a path; the client resolves it against the bridge origin.
      const target = /^https?:/.test(ticket.upload_url) ? ticket.upload_url : `${API_BASE}${ticket.upload_url}`
      xhr.open('POST', target, true)
      xhr.withCredentials = true
      xhr.setRequestHeader('X-RFQ-Review', '1')
      xhr.setRequestHeader('X-RFQ-Ticket', ticket.ticket)
      xhr.setRequestHeader('Content-Type', 'application/octet-stream')
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) request.onProgress?.(event.loaded, event.total)
      }
      xhr.onerror = () => {
        done()
        reject(new AttachmentTransferError('network', 0, 'network error during upload'))
      }
      xhr.onabort = () => {
        done()
        reject(new AttachmentTransferError('cancelled', 0, 'transfer cancelled'))
      }
      xhr.onload = () => {
        done()
        let body: UploadResult | { error?: string } = {}
        try {
          body = JSON.parse(xhr.responseText || '{}')
        } catch {
          body = {}
        }
        if (xhr.status !== 201) {
          const message = ('error' in body && body.error) || `HTTP ${xhr.status}`
          reject(new AttachmentTransferError(kindFor(xhr.status, message), xhr.status, message))
          return
        }
        resolve(body as UploadResult)
      }
      xhr.send(request.file)
    })()
  })
}

/** Authorized download URL; the server re-checks the record's platform on every GET. */
export function downloadUrl(rfqId: string, language: 'ar' | 'en', slot: number): string {
  return `${API_BASE}/api/ai/attachments/blob/${encodeURIComponent(rfqId)}/${language}/${slot}`
}

/** Fetch the bytes (used for previews and for the ZIP/verify steps). */
export async function downloadAttachment(
  rfqId: string,
  language: 'ar' | 'en',
  slot: number
): Promise<Blob> {
  const response = await fetch(downloadUrl(rfqId, language, slot), {
    credentials: 'include',
    headers: CSRF_HEADERS,
  })
  if (!response.ok) {
    const message = await readError(response)
    throw new AttachmentTransferError(kindFor(response.status, message), response.status, message)
  }
  return response.blob()
}

/** `crypto.subtle` digest as lowercase hex, matching the server's SHA-256 format. */
export async function sha256Hex(blob: Blob): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer())
  return Array.from(new Uint8Array(digest), (n) => n.toString(16).padStart(2, '0')).join('')
}
