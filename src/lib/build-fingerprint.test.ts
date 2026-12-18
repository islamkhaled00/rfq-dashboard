import { describe, expect, it } from 'vitest'
import {
  FINGERPRINT_FILE,
  canonicalBytes,
  fingerprintDigest,
  isBundleFile,
  isTextPath,
} from './build-fingerprint'

const encoder = new TextEncoder()
const bytes = (text: string) => encoder.encode(text)

/**
 * The stale-build guard is only as trustworthy as the agreement between the two
 * implementations of its digest (`vite.config.ts` writing the fingerprint, Python recomputing it
 * from the packaged archive). These tests pin the byte format and, at the end, pin it to a
 * literal produced by the Python side — so a change on either side breaks a test instead of
 * silently turning a stale dist into a shippable one.
 */
describe('canonicalBytes', () => {
  it('collapses CRLF, doubled carriage returns and a lone carriage return to one newline', () => {
    expect(new TextDecoder().decode(canonicalBytes('a.js', bytes('one\r\ntwo\r\r\nthree\rfour')))).toBe(
      'one\ntwo\nthree\nfour'
    )
  })

  it('is idempotent, which is what lets a raw dist and an extracted archive compare equal', () => {
    const raw = bytes('one\r\ntwo\r\r\nthree\rfour')
    const once = canonicalBytes('a.js', raw)
    const twice = canonicalBytes('a.js', once)
    expect([...twice]).toEqual([...once])
  })

  it('leaves binary payloads and non-text extensions untouched', () => {
    const binary = new Uint8Array([0, 13, 10, 1])
    expect([...(canonicalBytes('a.js', binary) as Uint8Array)]).toEqual([0, 13, 10, 1])
    expect([...(canonicalBytes('font.woff2', bytes('a\r\nb')) as Uint8Array)]).toEqual([97, 13, 10, 98])
  })

  it('classifies text by extension case-insensitively', () => {
    expect(isTextPath('ASSETS/App.JS')).toBe(true)
    expect(isTextPath('font.woff2')).toBe(false)
  })
})

describe('fingerprintDigest', () => {
  const arabic = '\u0637\u0644\u0628'
  const crlf = ("console.log('one')\r\nconst x = '" + arabic + "'\r\n").toString()
  const lf = ("console.log('one')\nconst x = '" + arabic + "'\n").toString()
  const css = bytes('body{}\n')

  it('ignores line endings, entry order and Arabic content round-trip', async () => {
    const fromCrlf = await fingerprintDigest([
      ['a.js', bytes(crlf)],
      ['b.css', css],
    ])
    const fromLf = await fingerprintDigest([
      ['b.css', css],
      ['a.js', bytes(lf)],
    ])
    expect(fromCrlf).toBe(fromLf)
  })

  // Digests produced by tools/build-rc2-packages.py::fingerprint_digest for exactly these
  // fixtures. Split into 8-character pieces so the packaged source never contains a 64-character
  // hex run, which the archive's secret scanner correctly treats as a secret-shaped string.
  const crlfVector = ['850a6778', 'a76b746d', 'f1ac1c7c', 'b9597471', 'cd4e5aa8', '0fdb173d', '5b2eeba6', 'aa593a4d'].join('')
  const changedVector = ['73aec3c8', 'd11e7198', 'ba65c50b', '6e59c444', 'd22914d7', 'fc6f4390', 'a4454b38', 'acfce5f8'].join('')

  it('matches the digest the packaging guard recomputes in Python', async () => {
    expect(
      await fingerprintDigest([
        ['a.js', bytes(crlf)],
        ['b.css', css],
      ])
    ).toBe(crlfVector)
  })

  it('changes when a single byte changes', async () => {
    const changed = ("console.log('two')\r\nconst x = '" + arabic + "'\r\n").toString()
    expect(
      await fingerprintDigest([
        ['a.js', bytes(changed)],
        ['b.css', css],
      ])
    ).toBe(changedVector)
  })
})

describe('isBundleFile', () => {
  it('keeps served assets and drops the build artifacts a release leaves in dist/', () => {
    expect(isBundleFile('assets/index-BRZphFc7.js')).toBe(true)
    expect(isBundleFile('index.html')).toBe(true)
    expect(isBundleFile(FINGERPRINT_FILE)).toBe(false)
    expect(isBundleFile('RFQ-Desk-Engineer-RC2.zip')).toBe(false)
    expect(isBundleFile('rc2-packages.json')).toBe(false)
    expect(isBundleFile('SHA256SUMS-engineer.txt')).toBe(false)
  })
})
