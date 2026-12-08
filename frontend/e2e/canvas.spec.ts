import { expect, test, type Locator, type Page } from '@playwright/test'

// The candidate canvas editor (REA-55) in a real browser, against the E2E
// stack (scripts/e2e-smoke.sh): the production build served by FastAPI with
// the M00 D7 Content-Security-Policy (`style-src 'self'`).
//
// A blocked style is silently dropped by the browser; nothing throws. So each
// test records `securitypolicyviolation` events from before the first page
// script runs (`addInitScript`), drives the editor, and asserts that there
// were none. The positive control proves the listener sees violations. Same
// pattern as the T02 spike (spikes/m04-react-flow-csp/e2e/csp.spec.ts).
//
// The code that runs inside the page is written as strings: this project's
// e2e type check has no DOM types (tsconfig.node.json). Playwright evaluates
// them through the DevTools protocol, which the page's CSP does not restrict.

interface Violation {
  effectiveDirective: string
  blockedURI: string
  sourceFile: string
  lineNumber: number
}

// Registered before any page script, so nothing the bundle does is missed.
const LISTEN_FOR_VIOLATIONS = `
  window.__cspViolations = []
  document.addEventListener('securitypolicyviolation', (event) => {
    window.__cspViolations.push({
      effectiveDirective: event.effectiveDirective,
      blockedURI: event.blockedURI,
      sourceFile: event.sourceFile,
      lineNumber: event.lineNumber,
    })
  })
`

interface Recorder {
  foreign: string[]
  pageErrors: string[]
  consoleErrors: string[]
  violations: () => Promise<Violation[]>
}

async function record(page: Page, baseURL: string): Promise<Recorder> {
  await page.addInitScript({ content: LISTEN_FOR_VIOLATIONS })
  const recorder: Recorder = {
    foreign: [],
    pageErrors: [],
    consoleErrors: [],
    violations: () => page.evaluate<Violation[]>('window.__cspViolations'),
  }
  // A request to any other origin is blocked and recorded.
  const ownOrigin = new URL(baseURL).origin
  await page.route('**/*', (route) => {
    const url = route.request().url()
    if (new URL(url).origin !== ownOrigin) {
      recorder.foreign.push(url)
      return route.abort()
    }
    return route.continue()
  })
  page.on('websocket', (socket) => recorder.foreign.push(socket.url()))
  page.on('pageerror', (error) => recorder.pageErrors.push(error.message))
  page.on('console', (message) => {
    if (message.type() === 'error') recorder.consoleErrors.push(message.text())
  })
  return recorder
}

// Violation events are dispatched as tasks; give pending ones time to land.
async function settledViolations(page: Page, recorder: Recorder) {
  await page.evaluate(
    'new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve, 100)))',
  )
  return recorder.violations()
}

async function center(locator: Locator): Promise<{ x: number; y: number }> {
  const box = await locator.boundingBox()
  if (box === null) throw new Error('element has no bounding box')
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 }
}

/** The inline CSS transform React Flow positions a node with. */
function transformOf(node: Locator): Promise<string> {
  return node.evaluate<string, undefined>(
    '(element) => element.style.transform',
  )
}

async function dragBy(page: Page, locator: Locator, dx: number, dy: number) {
  const from = await center(locator)
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(from.x + dx / 2, from.y + dy / 2, { steps: 5 })
  await page.mouse.move(from.x + dx, from.y + dy, { steps: 5 })
  await page.mouse.up()
}

async function startSession(page: Page) {
  await page.goto('/')
  await page.getByRole('radio', { name: /Design a URL Shortener/ }).check()
  await page
    .getByRole('button', { name: 'Start interview', exact: true })
    .click()
  const canvas = page.getByRole('region', { name: 'Design canvas' })
  await expect(canvas.getByTestId('rf__wrapper')).toBeVisible()
  return canvas
}

test('the listener catches an inline <style> and a style attribute', async ({
  page,
  baseURL,
}) => {
  if (!baseURL) throw new Error('baseURL is not configured')
  const recorder = await record(page, baseURL)
  await startSession(page)

  await page.evaluate(`
    const style = document.createElement('style')
    style.textContent = 'body { color: red; }'
    document.head.append(style)
    document.body.setAttribute('style', 'color: red')
  `)

  await expect
    .poll(async () =>
      (await recorder.violations()).map((v) => v.effectiveDirective).sort(),
    )
    .toEqual(['style-src-attr', 'style-src-elem'])
})

test('canvas editing causes no CSP violation, autosaves and survives a reload', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(60_000)
  if (!baseURL) throw new Error('baseURL is not configured')
  const recorder = await record(page, baseURL)
  const canvas = await startSession(page)
  const palette = canvas.getByRole('group', { name: 'Add component' })
  const inspector = canvas.getByRole('complementary', { name: 'Inspector' })

  // The attribution stays visible and is a plain link (M04 D1, T02 finding 1).
  const attribution = canvas.locator('.react-flow__attribution a')
  await expect(attribution).toBeVisible()
  await expect(attribution).toHaveAttribute(
    'href',
    'https://reactflow.dev?utm_source=attribution',
  )

  // Palette: add a client and a service, then move the service aside.
  await palette.getByRole('button', { name: 'Client', exact: true }).click()
  await palette.getByRole('button', { name: 'Service', exact: true }).click()
  const n1 = canvas.getByTestId('rf__node-n1')
  const n2 = canvas.getByTestId('rf__node-n2')
  await expect(n1).toContainText('Client')
  await expect(n2).toContainText('Service')
  await dragBy(page, n2, 220, 90)

  // Connect n1's source handle to n2's target handle.
  await n1
    .locator('.react-flow__handle.source')
    .dragTo(n2.locator('.react-flow__handle.target'))
  const edge = canvas.getByTestId('rf__edge-e1')
  await expect(edge).toBeAttached()

  // Inspector: label and an attribute of the service.
  await n2.click()
  await inspector
    .getByRole('textbox', { name: 'Label', exact: true })
    .fill('Orders API')
  await expect(n2).toContainText('Orders API')
  await inspector
    .getByRole('button', { name: 'Add attribute', exact: true })
    .click()
  await inspector
    .getByRole('textbox', { name: 'Attribute 1 key', exact: true })
    .fill('runtime')
  await inspector
    .getByRole('textbox', { name: 'Attribute 1 value', exact: true })
    .fill('python')
  await inspector
    .getByRole('button', { name: 'Add attribute', exact: true })
    .click()
  await inspector
    .getByRole('button', { name: 'Remove attribute 2', exact: true })
    .click()
  await expect(
    inspector.getByRole('textbox', { name: 'Attribute 2 key', exact: true }),
  ).toHaveCount(0)

  // Inspector: kind and label of the edge.
  await edge.locator('.react-flow__edge-interaction').click({ force: true })
  await inspector
    .getByRole('combobox', { name: 'Kind', exact: true })
    .selectOption('async_message')
  await inspector
    .getByRole('textbox', { name: 'Label', exact: true })
    .fill('places order')
  await expect(canvas.locator('.edge-label')).toHaveText('places order')

  // Add a cache and delete it with the keyboard.
  await palette.getByRole('button', { name: 'Cache', exact: true }).click()
  const n3 = canvas.getByTestId('rf__node-n3')
  await expect(n3).toBeVisible()
  await n3.click()
  await page.keyboard.press('Delete')
  await expect(n3).toHaveCount(0)

  // Autosave (T06), then reload: graph and positions come back from the server.
  // "Unsaved" lasts at least the 1000 ms debounce, so waiting for it first
  // makes sure "Saved" is the save of these edits.
  await expect(canvas.getByTestId('canvas-status')).toHaveText('Unsaved')
  await expect(canvas.getByTestId('canvas-status')).toHaveText('Saved', {
    timeout: 10_000,
  })
  const before = await transformOf(n2)

  await page.reload()
  await expect(n2).toContainText('Orders API')
  await expect(n1).toContainText('Client')
  await expect(edge).toBeAttached()
  await expect(canvas.locator('.edge-label')).toHaveText('places order')
  expect(await transformOf(n2)).toBe(before)
  await expect(canvas.getByTestId('rf__node-n3')).toHaveCount(0)

  // Deleting a node removes its edges.
  await n1.click()
  await page.keyboard.press('Delete')
  await expect(n1).toHaveCount(0)
  await expect(edge).toHaveCount(0)

  expect(await settledViolations(page, recorder)).toEqual([])
  expect(recorder.pageErrors).toEqual([])
  expect(recorder.consoleErrors).toEqual([])
  expect(recorder.foreign).toEqual([])
})

test('a node drag saves nothing while it runs and once when it stops (M04 D9)', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(60_000)
  if (!baseURL) throw new Error('baseURL is not configured')
  const recorder = await record(page, baseURL)
  const canvas = await startSession(page)
  const status = canvas.getByTestId('canvas-status')
  await canvas
    .getByRole('group', { name: 'Add component' })
    .getByRole('button', { name: 'Service', exact: true })
    .click()
  const n1 = canvas.getByTestId('rf__node-n1')
  await expect(n1).toBeVisible()
  await expect(status).toHaveText('Unsaved')
  await expect(status).toHaveText('Saved', { timeout: 10_000 })

  const puts: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'PUT' && request.url().endsWith('/canvas')) {
      puts.push(request.url())
    }
  })

  // A slow drag: longer than the 1000 ms debounce, but no save while the
  // mouse button is down.
  const from = await center(n1)
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  for (let step = 1; step <= 6; step += 1) {
    await page.mouse.move(from.x + step * 20, from.y + step * 10, { steps: 3 })
    await page.waitForTimeout(300)
  }
  expect(puts).toEqual([])
  await page.mouse.up()

  await expect(status).toHaveText('Unsaved')
  await expect(status).toHaveText('Saved', { timeout: 10_000 })
  expect(puts).toHaveLength(1)
  // Nothing more after the save.
  await page.waitForTimeout(1500)
  expect(puts).toHaveLength(1)

  expect(await settledViolations(page, recorder)).toEqual([])
  expect(recorder.pageErrors).toEqual([])
  expect(recorder.consoleErrors).toEqual([])
  expect(recorder.foreign).toEqual([])
})
