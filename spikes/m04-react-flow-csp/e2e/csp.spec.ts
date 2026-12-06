import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { expect, test, type Locator, type Page } from '@playwright/test'

// REA-26 (M04 D1, D15): React Flow 13 under the unchanged M00 D7 CSP.
//
// Every test records CSP violations from before the first script runs, every
// request the page makes, page errors and console errors. A violation, a
// request to another origin or a page error fails the test.

interface Violation {
  effectiveDirective: string
  blockedURI: string
  sourceFile: string
  lineNumber: number
  sample: string
}

declare global {
  interface Window {
    __cspViolations: Violation[]
  }
}

// The CSP the app sends, read from the backend source so the two cannot drift.
function appContentSecurityPolicy(): string {
  const headersPy = fileURLToPath(
    new URL('../../../backend/app/security/headers.py', import.meta.url),
  )
  const source = readFileSync(headersPy, 'utf8')
  const block = /CONTENT_SECURITY_POLICY = \(([\s\S]*?)\)/.exec(source)
  if (block?.[1] === undefined) {
    throw new Error('CONTENT_SECURITY_POLICY not found in headers.py')
  }
  return [...block[1].matchAll(/"([^"]*)"/g)].map((m) => m[1]).join('')
}

interface Recorder {
  requests: string[]
  pageErrors: string[]
  consoleErrors: string[]
  violations: () => Promise<Violation[]>
}

async function record(page: Page): Promise<Recorder> {
  // Registered before any page script, so nothing the bundle does is missed.
  await page.addInitScript(() => {
    window.__cspViolations = []
    document.addEventListener('securitypolicyviolation', (event) => {
      window.__cspViolations.push({
        effectiveDirective: event.effectiveDirective,
        blockedURI: event.blockedURI,
        sourceFile: event.sourceFile,
        lineNumber: event.lineNumber,
        sample: event.sample,
      })
    })
  })
  const recorder: Recorder = {
    requests: [],
    pageErrors: [],
    consoleErrors: [],
    violations: () => page.evaluate(() => window.__cspViolations),
  }
  page.on('request', (request) => recorder.requests.push(request.url()))
  page.on('websocket', (socket) => recorder.requests.push(socket.url()))
  page.on('pageerror', (error) => recorder.pageErrors.push(error.message))
  page.on('console', (message) => {
    if (message.type() === 'error') recorder.consoleErrors.push(message.text())
  })
  return recorder
}

// Violation events are dispatched as tasks; give pending ones time to land.
async function settledViolations(page: Page, recorder: Recorder) {
  await page.evaluate(
    () => new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve, 100))),
  )
  return recorder.violations()
}

async function viewportTransform(page: Page): Promise<string> {
  return page
    .locator('.react-flow__viewport')
    .evaluate((element) => (element as HTMLElement).style.transform)
}

async function center(locator: Locator): Promise<{ x: number; y: number }> {
  const box = await locator.boundingBox()
  if (box === null) throw new Error('element has no bounding box')
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 }
}

async function dragBy(page: Page, from: { x: number; y: number }, dx: number, dy: number) {
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(from.x + dx / 2, from.y + dy / 2, { steps: 5 })
  await page.mouse.move(from.x + dx, from.y + dy, { steps: 5 })
  await page.mouse.up()
}

test('the server sends the exact M00 D7 security headers', async ({ request }) => {
  const response = await request.get('/')
  expect(response.status()).toBe(200)
  const headers = response.headers()
  expect(headers['content-security-policy']).toBe(appContentSecurityPolicy())
  expect(headers['x-content-type-options']).toBe('nosniff')
  expect(headers['referrer-policy']).toBe('no-referrer')
})

// Positive control: proves the listener sees violations, so the zero count in
// the main test means something. Both forms are what D1's scan looks for.
test('the listener catches an inline <style> and a style attribute', async ({ page }) => {
  const recorder = await record(page)
  await page.goto('/')
  await expect(page.getByTestId('rf__wrapper')).toBeVisible()

  await page.evaluate(() => {
    const style = document.createElement('style')
    style.textContent = 'body { color: red; }'
    document.head.append(style)
    document.body.setAttribute('style', 'color: red')
  })

  await expect
    .poll(async () => (await recorder.violations()).map((v) => v.effectiveDirective).sort())
    .toEqual(['style-src-attr', 'style-src-elem'])
})

test('editor interactions cause no CSP violation and no outbound request', async ({
  page,
  baseURL,
}) => {
  const recorder = await record(page)
  await page.goto('/')

  const flow = page.getByTestId('rf__wrapper')
  await expect(flow).toBeVisible()
  await expect(page.getByTestId('rf__node-n1')).toBeVisible()
  await expect(page.getByTestId('rf__node-n2')).toBeVisible()
  // D1: the attribution is a plain link, kept visible, never a loaded asset.
  // 13.0.3 adds a utm_source query that D1 does not mention (see README).
  const attribution = page.locator('.react-flow__attribution a')
  await expect(attribution).toBeVisible()
  await expect(attribution).toHaveAttribute(
    'href',
    'https://reactflow.dev?utm_source=attribution',
  )
  await expect(attribution).toHaveAttribute('rel', 'noopener noreferrer')

  // Add a node.
  await page.getByRole('button', { name: 'Add node' }).click()
  const n3 = page.getByTestId('rf__node-n3')
  await expect(n3).toBeVisible()

  // Drag it.
  const before = await center(n3)
  await dragBy(page, before, 120, 60)
  const after = await center(n3)
  expect(Math.round(after.x - before.x)).toBeGreaterThan(80)
  expect(Math.round(after.y - before.y)).toBeGreaterThan(30)

  // Connect n1's source handle to n2's target handle.
  const sourceHandle = page.getByTestId('rf__node-n1').locator('.react-flow__handle.source')
  const targetHandle = page.getByTestId('rf__node-n2').locator('.react-flow__handle.target')
  await sourceHandle.dragTo(targetHandle)
  const edge = page.getByTestId('rf__edge-e1')
  await expect(edge).toBeAttached()

  // Edit the edge label.
  const label = page.getByTestId('edge-label-e1')
  await expect(label).toHaveText('calls')
  await label.dblclick()
  const input = page.getByRole('textbox', { name: 'Edge label' })
  await input.fill('reads users')
  await input.press('Enter')
  await expect(label).toHaveText('reads users')

  // Zoom with the wheel and with the Controls button. fitView on load
  // leaves this small graph at the maximum zoom, so the wheel zooms out.
  let transform = await viewportTransform(page)
  const paneCenter = await center(page.locator('.react-flow__pane'))
  await page.mouse.move(paneCenter.x, paneCenter.y)
  await page.mouse.wheel(0, 400)
  await expect.poll(() => viewportTransform(page)).not.toBe(transform)
  transform = await viewportTransform(page)
  await page.getByRole('button', { name: 'Zoom In' }).click()
  await expect.poll(() => viewportTransform(page)).not.toBe(transform)

  // Pan by dragging an empty part of the pane (top left: Controls sit at the
  // bottom left and the attribution at the bottom right).
  transform = await viewportTransform(page)
  const flowBox = await flow.boundingBox()
  if (flowBox === null) throw new Error('flow has no bounding box')
  await dragBy(page, { x: flowBox.x + 30, y: flowBox.y + 30 }, 150, 80)
  await expect.poll(() => viewportTransform(page)).not.toBe(transform)

  // fitView through the Controls button.
  transform = await viewportTransform(page)
  await page.getByRole('button', { name: 'Fit View' }).click()
  await expect.poll(() => viewportTransform(page)).not.toBe(transform)

  // Delete n3: select it, then press Delete.
  await n3.click()
  await expect(n3).toHaveClass(/selected/)
  await page.keyboard.press('Delete')
  await expect(n3).toHaveCount(0)

  expect(await settledViolations(page, recorder)).toEqual([])
  expect(recorder.pageErrors).toEqual([])
  expect(recorder.consoleErrors).toEqual([])
  expect(recorder.requests.length).toBeGreaterThan(0)
  const origin = new URL(baseURL ?? '').origin
  const foreign = recorder.requests.filter((url) => new URL(url).origin !== origin)
  expect(foreign).toEqual([])
  console.log(`requests (${String(recorder.requests.length)}):\n${recorder.requests.join('\n')}`)
})
