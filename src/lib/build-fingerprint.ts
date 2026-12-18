/**
 * The shared half of the stale-build guard (`vite.config.ts` writes the fingerprint,
 * `tools/build-rc2-packages.py` recomputes it from the packaged files).
 *
 * Why the algorithm lives here and not inline in the config: the RC.2 archive shipped a
 * `dist/` older than the `src/` beside it, so the served dashboard had no Supplier Requests
 * section while `VERSION.json` claimed the frontend had been validated. The only check that
 * catches that compares the *built output* with the *source tree it was built from* — and both
 * sides must compute the comparison identically or the guard reports false provenance. Keeping
 * the byte format in one readable, tested place is what makes the two implementations agree.
 *
 * Byte format, identical in TypeScript and Python:
 *
 *   per file   `<relative path>\t<sha256 hex of the file>\n`
 *   per tree   sha256 of those lines, sorted by path, UTF-8
 *
 * Text files are compared with canonical line endings (see `canonicalBytes`) because the
 * archiver rewrites CRLF, and a Windows checkout must compare equal to the extracted archive.
 */

/** Written into `dist/` by the build; absent means the dist was produced by something older. */
export const FINGERPRINT_FILE = 'build-fingerprint.json'
/** Bumped when the file's shape changes; the builder refuses a shape it cannot recompute. */
export const FINGERPRINT_SCHEMA = 1
/** The UI generation the archives carry — an older build declares an older value or nothing. */
export const FINGERPRINT_UI = 'rc2.1'

/** Files a build may leave in `dist/` that are not part of the served bundle. */
export const NOT_BUNDLE = /^(?:RFQ-.*\.zip|rc2-.*\.json|SHA256SUMS.*\.txt)$/

/** Extensions whose bytes are canonicalised before hashing; everything else is hashed raw. */
export const FINGERPRINT_TEXT_SUFFIXES = [
  '.ts',
  '.tsx',
  '.js',
  '.jsx',
  '.mjs',
  '.cjs',
  '.css',
  '.html',
  '.json',
  '.svg',
  '.md',
  '.txt',
] as const

/**
 * Strings only the RC.2.1 UI has, checked against the *emitted* bundles rather than the source.
 * The builder re-checks each needle against the packaged javascript, so a dist that is
 * internally consistent but predates the supplier-request section still cannot ship.
 */
export const UI_MARKERS: ReadonlyArray<readonly [string, string]> = [
  ['supplier-requests-en-label', 'Supplier Requests'],
  ['supplier-requests-ar-label', 'طلبات الموردين'],
  ['supplier-requests-route', '/supplier-requests'],
  ['supplier-request-tool', 'supplier_request_list'],
]

/** A tree handed to `fingerprintDigest`: the file list plus the counts the record reports. */
export interface FingerprintEntries {
  files: number
  bytes: number
  entries: ReadonlyArray<readonly [string, Uint8Array]>
}

const encoder = new TextEncoder()
const CR = 13
const LF = 10

/** True when `relative` is hashed with canonical line endings. */
export function isTextPath(relative: string): boolean {
  const lower = relative.toLowerCase()
  return FINGERPRINT_TEXT_SUFFIXES.some((suffix) => lower.endsWith(suffix))
}

/** True when a `dist/` entry is this builder's own output rather than a served asset. */
export function isBundleFile(relative: string): boolean {
  const name = relative.split('/').pop() ?? relative
  return relative !== FINGERPRINT_FILE && !NOT_BUNDLE.test(name)
}

/**
 * Canonicalise line endings idempotently, byte for byte: a run of carriage returns followed by
 * an optional newline, and a lone carriage return, all become one newline.
 *
 * A single CRLF→LF pass is not enough. `index.html` contains `\r\r\n`, the archiver's own
 * normalisation turns that into `\r\n`, and a second pass over the extracted file would then
 * hash `\n` while the first hashed `\r\n` — the guard would refuse a perfectly good package.
 *
 * Deliberately byte-level, not string-level: a `latin1` decode followed by a UTF-8 re-encode
 * would rewrite every non-ASCII byte in the bundle (the Arabic labels included) and stop
 * agreeing with the Python side, which replaces bytes.
 */
export function canonicalBytes(relative: string, blob: Uint8Array): Uint8Array {
  if (!isTextPath(relative)) return blob
  if (blob.includes(0) || !blob.includes(CR)) return blob
  const out = new Uint8Array(blob.length)
  let written = 0
  for (let index = 0; index < blob.length; index++) {
    if (blob[index] !== CR) {
      out[written++] = blob[index]
      continue
    }
    out[written++] = LF
    while (index + 1 < blob.length && blob[index + 1] === CR) index++
    if (index + 1 < blob.length && blob[index + 1] === LF) index++
  }
  return out.subarray(0, written)
}

/**
 * Copy into a fresh `ArrayBuffer`, which is what `crypto.subtle.digest` is typed to accept:
 * a `Buffer` or a `subarray` view carries a `ArrayBufferLike` backing buffer that WebCrypto's
 * type signature rejects, and the copy costs nothing at these sizes.
 */
function digestInput(bytes: Uint8Array): Uint8Array<ArrayBuffer> {
  const copy = new Uint8Array(bytes.byteLength)
  copy.set(bytes)
  return copy
}

/** sha256 of one file, in the canonical form used by both implementations. */
export async function fileDigest(relative: string, blob: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', digestInput(canonicalBytes(relative, blob)))
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('')
}

/**
 * Digest of a whole tree: `<path>\t<sha256>\n` per file, sorted, then sha256 of that listing.
 * Identical to `fingerprint_digest()` in `tools/build-rc2-packages.py`.
 */
export async function fingerprintDigest(
  entries: ReadonlyArray<readonly [string, Uint8Array]>
): Promise<string> {
  const lines: string[] = []
  for (const [relative, blob] of entries) lines.push(`${relative}\t${await fileDigest(relative, blob)}\n`)
  lines.sort()
  const digest = await crypto.subtle.digest('SHA-256', digestInput(encoder.encode(lines.join(''))))
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('')
}
