/** Minimal ZIP writer (stored, no compression) with CRC32, manifest and checksums. */
export type ZipEntry = { path: string; bytes: Uint8Array }

const table = (() => {
  const values = new Uint32Array(256)
  for (let i = 0; i < 256; i += 1) {
    let c = i
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
    values[i] = c >>> 0
  }
  return values
})()

export function crc32(bytes: Uint8Array): number {
  let crc = 0xffffffff
  for (let i = 0; i < bytes.length; i += 1)
    crc = table[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8)
  return (crc ^ 0xffffffff) >>> 0
}

export async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest(
    'SHA-256',
    bytes as unknown as BufferSource
  )
  return Array.from(new Uint8Array(digest), (n) =>
    n.toString(16).padStart(2, '0')
  ).join('')
}

const u16 = (view: DataView, offset: number, value: number) =>
  view.setUint16(offset, value, true)
const u32 = (view: DataView, offset: number, value: number) =>
  view.setUint32(offset, value >>> 0, true)

/** Build a valid ZIP archive. Sizes here are small by design (export bundles only). */
export function buildZip(entries: ZipEntry[]): Uint8Array {
  const encoder = new TextEncoder()
  const locals: Uint8Array[] = []
  const centrals: Uint8Array[] = []
  let offset = 0
  for (const entry of entries) {
    const name = encoder.encode(entry.path)
    const crc = crc32(entry.bytes)
    const local = new Uint8Array(30 + name.length)
    const localView = new DataView(local.buffer)
    u32(localView, 0, 0x04034b50)
    u16(localView, 4, 20)
    u16(localView, 6, 0x0800)
    u16(localView, 8, 0)
    u16(localView, 10, 0)
    u16(localView, 12, 0)
    u32(localView, 14, crc)
    u32(localView, 18, entry.bytes.length)
    u32(localView, 22, entry.bytes.length)
    u16(localView, 26, name.length)
    u16(localView, 28, 0)
    local.set(name, 30)
    locals.push(local, entry.bytes)

    const central = new Uint8Array(46 + name.length)
    const centralView = new DataView(central.buffer)
    u32(centralView, 0, 0x02014b50)
    u16(centralView, 4, 20)
    u16(centralView, 6, 20)
    u16(centralView, 8, 0x0800)
    u16(centralView, 10, 0)
    u16(centralView, 12, 0)
    u16(centralView, 14, 0)
    u32(centralView, 16, crc)
    u32(centralView, 20, entry.bytes.length)
    u32(centralView, 24, entry.bytes.length)
    u16(centralView, 28, name.length)
    u16(centralView, 30, 0)
    u16(centralView, 32, 0)
    u16(centralView, 34, 0)
    u16(centralView, 36, 0)
    u32(centralView, 38, 0)
    u32(centralView, 42, offset)
    central.set(name, 46)
    centrals.push(central)
    offset += local.length + entry.bytes.length
  }
  const centralSize = centrals.reduce((total, part) => total + part.length, 0)
  const end = new Uint8Array(22)
  const endView = new DataView(end.buffer)
  u32(endView, 0, 0x06054b50)
  u16(endView, 8, entries.length)
  u16(endView, 10, entries.length)
  u32(endView, 12, centralSize)
  u32(endView, 16, offset)
  const total = offset + centralSize + end.length
  const output = new Uint8Array(total)
  let cursor = 0
  for (const part of locals) {
    output.set(part, cursor)
    cursor += part.length
  }
  for (const part of centrals) {
    output.set(part, cursor)
    cursor += part.length
  }
  output.set(end, cursor)
  return output
}
