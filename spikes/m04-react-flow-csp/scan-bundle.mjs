// Static scan (M04 D1, REA-26). Reads code; runs nothing.
//
//   node scan-bundle.mjs
//
// Part 1 scans React Flow and its runtime dependencies as installed. Any hit of
// a D1 pattern fails (exit 1). Part 2 scans the built bundle (dist/assets/*.js),
// which also contains React DOM and Vite's runtime; its hits are printed for
// review, not failed, because they are not React Flow's code.

import { readdir, readFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = path.dirname(fileURLToPath(import.meta.url))

// The D1 list: network APIs and ways to add inline styles that CSP would block.
const PATTERNS = {
  fetch: /\bfetch\s*\(/g,
  XMLHttpRequest: /\bXMLHttpRequest\b/g,
  sendBeacon: /\bsendBeacon\b/g,
  'createElement("style")': /createElement\(\s*["'`]style["'`]\s*\)/g,
  cssText: /\bcssText\b/g,
  'setAttribute("style")': /setAttribute\(\s*["'`]style["'`]/g,
  // Extras beyond D1: other outbound channels and stylesheet injection.
  WebSocket: /\bWebSocket\b/g,
  EventSource: /\bEventSource\b/g,
  insertRule: /\binsertRule\b/g,
  adoptedStyleSheets: /\badoptedStyleSheets\b/g,
}
const URL_PATTERN = /https?:\/\/[^\s"'`)<>\\]+/g

// React Flow 13 and the runtime packages it pulls into the bundle (D1).
const PACKAGES = [
  '@xyflow/react',
  '@xyflow/system',
  'classcat',
  'zustand',
  'react-compiler-runtime',
  'd3-color',
  'd3-dispatch',
  'd3-drag',
  'd3-ease',
  'd3-interpolate',
  'd3-selection',
  'd3-timer',
  'd3-transition',
  'd3-zoom',
]

async function jsFiles(dir) {
  const out = []
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      if (entry.name !== 'node_modules') out.push(...(await jsFiles(full)))
    } else if (/\.(c|m)?js$/.test(entry.name)) {
      out.push(full)
    }
  }
  return out
}

function scanText(text) {
  const hits = {}
  for (const [name, pattern] of Object.entries(PATTERNS)) {
    const count = [...text.matchAll(pattern)].length
    if (count > 0) hits[name] = count
  }
  const urls = [...new Set([...text.matchAll(URL_PATTERN)].map((m) => m[0]))]
  return { hits, urls }
}

let failed = false

console.log('== React Flow and its runtime dependencies (installed code)')
for (const name of PACKAGES) {
  const dir = path.join(ROOT, 'node_modules', ...name.split('/'))
  const pkg = JSON.parse(await readFile(path.join(dir, 'package.json'), 'utf8'))
  const files = await jsFiles(dir)
  const hits = {}
  const urls = new Set()
  for (const file of files) {
    const result = scanText(await readFile(file, 'utf8'))
    for (const [k, v] of Object.entries(result.hits)) hits[k] = (hits[k] ?? 0) + v
    for (const u of result.urls) urls.add(u)
  }
  const status = Object.keys(hits).length === 0 ? 'clean' : 'HITS'
  if (status !== 'clean') failed = true
  console.log(`${name}@${pkg.version} (${String(files.length)} js files): ${status}`)
  if (status !== 'clean') console.log(`  patterns: ${JSON.stringify(hits)}`)
  if (urls.size > 0) console.log(`  urls: ${[...urls].sort().join(' ')}`)
}

console.log('\n== Built bundle dist/assets/*.js (review only)')
let assets
try {
  assets = (await readdir(path.join(ROOT, 'dist', 'assets'))).filter((f) => f.endsWith('.js'))
} catch {
  assets = []
  console.log('dist/ is missing: run `npm run build` first.')
}
for (const file of assets) {
  const { hits, urls } = scanText(await readFile(path.join(ROOT, 'dist', 'assets', file), 'utf8'))
  console.log(`${file}: patterns ${JSON.stringify(hits)}`)
  console.log(`  urls: ${urls.sort().join(' ')}`)
}

if (failed) {
  console.log('\nFAIL: a D1 pattern appears in React Flow or its runtime dependencies.')
  process.exit(1)
}
console.log('\nOK: no D1 pattern in React Flow or its runtime dependencies.')
