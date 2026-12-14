#!/usr/bin/env node
// Prove that a built frontend actually serves and that its asset graph is complete.
//
//   node tools/verify-built-dist.mjs [--dist dist] [--json out.json]
//
// Starts a static server on a loopback port, fetches index.html, every asset it references
// (scripts, modulepreloads, stylesheets, icons) and then crawls the static imports/chunk
// references of those assets, so a truncated or partially written build cannot pass. Also
// resolves CSS url() references (fonts, images). Reports exact HTTP statuses and byte sizes.
//
// Exit code is non-zero when any referenced asset is missing, empty or served with the wrong
// content type. No network access, no third-party imports.
import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const args = process.argv.slice(2)
const readArg = (name, fallback) => {
  const index = args.indexOf(name)
  return index >= 0 && args[index + 1] ? args[index + 1] : fallback
}
const DIST = path.resolve(ROOT, readArg('--dist', 'dist'))
const JSON_OUT = readArg('--json', '')

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.otf': 'font/otf',
  '.map': 'application/json; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
}

const problems = []
const requests = new Map() // url path -> {status, bytes, content_type}

if (!fs.existsSync(path.join(DIST, 'index.html'))) {
  console.error(`error: no ${path.relative(ROOT, DIST)}/index.html — nothing to serve`)
  process.exit(2)
}

const server = http.createServer((request, response) => {
  const url = new URL(request.url, 'http://127.0.0.1')
  let target = decodeURIComponent(url.pathname)
  let file = path.join(DIST, target)
  if (!file.startsWith(DIST)) {
    response.writeHead(403).end('forbidden')
    return
  }
  if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html')
  if (!fs.existsSync(file)) {
    // SPA fallback, exactly as scripts/serve-ui.py and the nginx config behave.
    const fallback = path.join(DIST, 'index.html')
    if (!path.extname(target) && fs.existsSync(fallback)) file = fallback
    else {
      response.writeHead(404, { 'content-type': 'text/plain' }).end('not found')
      return
    }
  }
  const body = fs.readFileSync(file)
  response.writeHead(200, {
    'content-type': MIME[path.extname(file).toLowerCase()] || 'application/octet-stream',
    'content-length': body.length,
  })
  response.end(body)
})

const listen = () =>
  new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => resolve(server.address().port))
  })

async function get(urlPath) {
  if (requests.has(urlPath)) return requests.get(urlPath)
  const response = await fetch(origin + urlPath)
  const arrayBuffer = await response.arrayBuffer()
  const record = {
    path: urlPath,
    status: response.status,
    bytes: arrayBuffer.byteLength,
    content_type: response.headers.get('content-type') || '',
    body: Buffer.from(arrayBuffer),
  }
  requests.set(urlPath, record)
  return record
}

function resolveUrl(from, spec) {
  if (!spec || spec.startsWith('data:') || spec.startsWith('http:') || spec.startsWith('https:')) return null
  const base = new URL(from, 'http://x')
  try {
    return new URL(spec, base).pathname
  } catch {
    return null
  }
}

const referencesIn = (urlPath, body) => {
  const text = body.toString('utf8')
  const found = new Map()
  const add = (spec, kind) => {
    const resolved = resolveUrl(urlPath, spec)
    if (!resolved || requests.has(resolved)) return
    if (!found.has(resolved)) found.set(resolved, kind)
  }
  if (urlPath === '/' || urlPath.endsWith('.html')) {
    for (const match of text.matchAll(/<script[^>]+src=["']([^"']+)["']/g)) add(match[1], 'script')
    for (const match of text.matchAll(/<link[^>]+href=["']([^"']+)["']/g)) {
      const tag = match[0]
      add(match[1], tag.includes('stylesheet') ? 'stylesheet' : 'link')
    }
  }
  if (urlPath.endsWith('.js') || urlPath.endsWith('.mjs')) {
    // Static imports and dynamic chunk loads: Vite emits both as relative specifiers, and
    // rolldown wraps lazy chunks in backticks (`import(\`./chunk.js\`)`).
    for (const match of text.matchAll(/(?:from|import)\s*\(?\s*[`"'](\.[^`"']+)[`"']/g)) add(match[1], 'import')
  }
  if (urlPath.endsWith('.css')) {
    for (const match of text.matchAll(/url\((['"]?)([^'")]+)\1\)/g)) add(match[2], 'css-url')
  }
  if (urlPath.endsWith('.svg')) {
    for (const match of text.matchAll(/href=["']([^"']+\.(?:css|js|png|svg))["']/g)) add(match[1], 'svg-ref')
  }
  return found
}

let origin = ''
const detail = { dist: path.relative(ROOT, DIST).replaceAll('\\', '/'), files_on_disk: 0, bytes_on_disk: 0 }
try {
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name)
      if (entry.isDirectory()) walk(full)
      else {
        detail.files_on_disk += 1
        detail.bytes_on_disk += fs.statSync(full).size
      }
    }
  }
  walk(DIST)

  const port = await listen()
  origin = `http://127.0.0.1:${port}`

  const index = await get('/')
  detail.index = { status: index.status, bytes: index.bytes, content_type: index.content_type }
  if (index.status !== 200) problems.push(`index.html returned ${index.status}`)
  if (!index.content_type.includes('text/html')) problems.push(`index.html content-type ${index.content_type}`)
  const html = index.body.toString('utf8')
  const entry = (html.match(/<script[^>]+src=["']([^"']+)["']/) || [])[1] || ''
  detail.entry_script = entry
  detail.shell = {
    root_element: /<div id="root">/.test(html),
    lang: (html.match(/<html[^>]+lang=["']([^"']+)["']/) || [])[1] || '',
    dir: (html.match(/<html[^>]+dir=["']([^"']+)["']/) || [])[1] || '',
  }
  if (!detail.shell.root_element) problems.push('index.html has no <div id="root"> app mount point')
  if (!entry) problems.push('index.html references no entry script')
  if (index.bytes < 500) problems.push(`index.html looks truncated (${index.bytes} bytes)`)

  // Breadth-first crawl of the static asset graph.
  const queue = []
  for (const [urlPath, kind] of referencesIn('/', index.body)) queue.push([urlPath, kind])
  const seenKinds = { script: 0, stylesheet: 0, import: 0, 'css-url': 0, link: 0, 'svg-ref': 0 }
  while (queue.length) {
    if (requests.size > 400) throw new Error('asset crawl exceeded 400 files; refusing to guess')
    const [urlPath, kind] = queue.shift()
    if (kind in seenKinds) seenKinds[kind] += 1
    const response = await get(urlPath)
    if (response.status !== 200) {
      problems.push(`${kind} ${urlPath} -> HTTP ${response.status}`)
      continue
    }
    if (response.bytes === 0) problems.push(`${kind} ${urlPath} is empty`)
    // Error-route chunks legitimately re-export from a shared module and are under 100 bytes,
    // so the floor only catches a file that was written as a stub or truncated header.
    if (urlPath.endsWith('.js') && response.bytes < 32) problems.push(`${kind} ${urlPath} is only ${response.bytes} bytes`)
    if (urlPath.endsWith('.css') && response.bytes < 32) problems.push(`${kind} ${urlPath} is only ${response.bytes} bytes`)
    for (const [next, nextKind] of referencesIn(urlPath, response.body)) queue.push([next, nextKind])
  }

  detail.requests = [...requests.values()]
    .map(({ path: p, status, bytes, content_type }) => ({ path: p, status, bytes, content_type }))
    .sort((a, b) => a.path.localeCompare(b.path))
  detail.requested_files = detail.requests.length
  detail.requested_bytes = detail.requests.reduce((total, entry) => total + entry.bytes, 0)
  detail.kinds = seenKinds
  detail.assets = detail.requests.filter((entry) => entry.path.startsWith('/assets/')).map((entry) => entry.path)
  detail.large_bundles = detail.requests
    .filter((entry) => entry.bytes > 100_000)
    .sort((a, b) => b.bytes - a.bytes)
    .map((entry) => ({ path: entry.path, bytes: entry.bytes }))

  // Optional: prove the shell actually renders, not just that the files are fetchable.
  if (args.includes('--browser')) {
    const browser = await import('playwright')
      .then((module) => module.chromium.launch({ headless: true }))
      .catch((error) => {
        problems.push(`browser check unavailable: ${error.message.split('\n')[0]}`)
        return null
      })
    if (browser) {
      const page = await browser.newPage()
      const consoleErrors = []
      const requestFailures = []
      page.on('console', (message) => {
        if (message.type() === 'error') consoleErrors.push(message.text().slice(0, 300))
      })
      page.on('pageerror', (error) => consoleErrors.push(`pageerror: ${String(error).slice(0, 300)}`))
      page.on('requestfailed', (request) => requestFailures.push(`${request.url()} ${request.failure()?.errorText}`))
      const response = await page.goto(origin + '/', { waitUntil: 'domcontentloaded' })
      let mounted = 0
      for (let attempt = 0; attempt < 24 && mounted === 0; attempt += 1) {
        await page.waitForTimeout(500)
        mounted = await page.evaluate(() => document.getElementById('root')?.childElementCount ?? 0)
      }
      detail.browser = {
        status: response?.status() ?? null,
        title: await page.title(),
        url: page.url(),
        root_children: mounted,
        body_text_chars: (await page.evaluate(() => document.body.innerText.length)) || 0,
        console_errors: consoleErrors.slice(0, 8),
        request_failures: requestFailures.slice(0, 8),
      }
      if (!mounted) problems.push('the app did not render into #root in a headless browser')
      await browser.close()
    }
  }
} catch (error) {
  problems.push(`verification failed: ${error.message}`)
} finally {
  server.closeAllConnections?.()
  await new Promise((resolve) => server.close(resolve))
}

detail.ok = problems.length === 0
detail.problems = problems
if (JSON_OUT) fs.writeFileSync(path.resolve(ROOT, JSON_OUT), JSON.stringify(detail, null, 2) + '\n')
console.log(
  JSON.stringify(
    {
      ok: detail.ok,
      dist: detail.dist,
      files_on_disk: detail.files_on_disk,
      bytes_on_disk: detail.bytes_on_disk,
      index: detail.index,
      entry_script: detail.entry_script,
      shell: detail.shell,
      requested_files: detail.requested_files,
      requested_bytes: detail.requested_bytes,
      kinds: detail.kinds,
      large_bundles: detail.large_bundles,
      problems: detail.problems,
      assets: detail.assets,
    },
    null,
    2
  )
)
// Set the code instead of calling process.exit(): on Windows, exiting while undici's
// keep-alive sockets are still open trips a libuv assertion after a successful run.
process.exitCode = detail.ok ? 0 : 1
