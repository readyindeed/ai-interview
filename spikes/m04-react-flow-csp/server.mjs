// Tiny static server for the production build (REA-26). Node built-ins only.
//
// It serves dist/ with the exact M00 D7 security headers, so the browser
// enforces the same Content-Security-Policy as the FastAPI app does
// (backend/app/security/headers.py). Loopback only.
//
//   node server.mjs            # 127.0.0.1:4317
//   SPIKE_PORT=4400 node server.mjs

import { createServer } from 'node:http'
import { readFile, stat } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const CONTENT_SECURITY_POLICY =
  "default-src 'self'; img-src 'self' data:; style-src 'self'; " +
  "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"

const SECURITY_HEADERS = {
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
  'Content-Security-Policy': CONTENT_SECURITY_POLICY,
}

const CONTENT_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.json': 'application/json',
  '.ico': 'image/x-icon',
}

const HOST = '127.0.0.1'
const PORT = Number(process.env.SPIKE_PORT ?? 4317)
const DIST = path.resolve(path.dirname(fileURLToPath(import.meta.url)), 'dist')

function send(res, status, body, contentType) {
  res.writeHead(status, { ...SECURITY_HEADERS, 'Content-Type': contentType })
  res.end(body)
}

// Maps a URL path to a file inside dist/, or null if it would leave dist/.
// path.resolve handles both separators, so this holds on Windows too.
function resolveInDist(urlPath) {
  let decoded
  try {
    decoded = decodeURIComponent(urlPath)
  } catch {
    return null
  }
  if (decoded.includes('\0')) return null
  const relative = decoded === '/' ? 'index.html' : decoded.replace(/^\/+/, '')
  const file = path.resolve(DIST, relative)
  if (file !== DIST && !file.startsWith(DIST + path.sep)) return null
  return file
}

const server = createServer(async (req, res) => {
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    send(res, 405, 'method not allowed', 'text/plain; charset=utf-8')
    return
  }
  const { pathname } = new URL(req.url ?? '/', `http://${HOST}`)
  const file = resolveInDist(pathname)
  if (file === null) {
    send(res, 400, 'bad path', 'text/plain; charset=utf-8')
    return
  }
  try {
    if (!(await stat(file)).isFile()) throw new Error('not a file')
    const body = await readFile(file)
    const type = CONTENT_TYPES[path.extname(file)] ?? 'application/octet-stream'
    send(res, 200, req.method === 'HEAD' ? undefined : body, type)
  } catch {
    send(res, 404, 'not found', 'text/plain; charset=utf-8')
  }
})

try {
  await stat(path.join(DIST, 'index.html'))
} catch {
  console.error('dist/index.html is missing: run `npm run build` first.')
  process.exit(1)
}

server.listen(PORT, HOST, () => {
  console.log(`serving ${DIST} on http://${HOST}:${PORT}`)
})
