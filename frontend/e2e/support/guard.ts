import {
  expect,
  test as base,
  type APIRequestContext,
  type BrowserContext,
  type Locator,
  type Page,
} from '@playwright/test'

// Shared setup of the keyless canvas E2E specs (REA-87), against the E2E stack
// (scripts/e2e-smoke.sh): the production build served by FastAPI with the M00
// D7 Content-Security-Policy, the fake adapter and no provider key.
//
// `test` from this module adds an automatic `guard` fixture. For every page of
// the test's browser context (so both tabs of a two-tab test) it records:
//
// * `securitypolicyviolation` events. A blocked style is dropped silently and
//   nothing throws, so a listener is installed before any page script runs.
//   It reports through a binding, so events before a reload are kept;
// * requests to any other origin, which are also aborted;
// * uncaught page errors and console errors.
//
// After the test, all four lists must be empty. A test that provokes one on
// purpose takes it out with `take*()` or allows a console error by pattern.
//
// The code that runs inside the page is written as strings: the e2e type check
// has no DOM types (tsconfig.node.json). Playwright evaluates it through the
// DevTools protocol, which the page's CSP does not restrict.

export interface Violation {
  effectiveDirective: string
  blockedURI: string
  sourceFile: string
  lineNumber: number
}

export interface Guard {
  /** Returns the violations so far and forgets them. */
  takeViolations: () => Promise<Violation[]>
  /** Returns the blocked other-origin requests so far and forgets them. */
  takeForeign: () => string[]
  /** A console error matching `pattern` is expected and not reported. */
  allowConsoleError: (pattern: RegExp) => void
}

const BINDING = '__reportCspViolation'

// Registered before any page script, so nothing the bundle does is missed.
const LISTEN_FOR_VIOLATIONS = `
  document.addEventListener('securitypolicyviolation', (event) => {
    window.${BINDING}({
      effectiveDirective: event.effectiveDirective,
      blockedURI: event.blockedURI,
      sourceFile: event.sourceFile,
      lineNumber: event.lineNumber,
    })
  })
`

/** Violation events are dispatched as tasks; give pending ones time to land. */
async function settle(context: BrowserContext): Promise<void> {
  for (const page of context.pages()) {
    if (page.isClosed()) continue
    try {
      await page.evaluate(
        'new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve, 100)))',
      )
    } catch {
      // A page that is navigating or on an error page has nothing to settle.
    }
  }
}

export const test = base.extend<{ guard: Guard }>({
  guard: [
    async ({ context, baseURL }, use) => {
      if (!baseURL) throw new Error('baseURL is not configured')
      const ownOrigin = new URL(baseURL).origin
      let violations: Violation[] = []
      let foreign: string[] = []
      const pageErrors: string[] = []
      const consoleErrors: string[] = []
      const allowed: RegExp[] = []

      await context.exposeBinding(BINDING, (_source, violation: Violation) => {
        violations.push(violation)
      })
      await context.addInitScript({ content: LISTEN_FOR_VIOLATIONS })
      await context.route('**/*', (route) => {
        const url = route.request().url()
        if (new URL(url).origin !== ownOrigin) {
          foreign.push(url)
          return route.abort()
        }
        return route.continue()
      })
      const watch = (page: Page) => {
        page.on('websocket', (socket) => foreign.push(socket.url()))
        page.on('pageerror', (error) => pageErrors.push(error.message))
        page.on('console', (message) => {
          if (message.type() === 'error') consoleErrors.push(message.text())
        })
      }
      context.pages().forEach(watch)
      context.on('page', watch)

      await use({
        takeViolations: async () => {
          await settle(context)
          const taken = violations
          violations = []
          return taken
        },
        takeForeign: () => {
          const taken = foreign
          foreign = []
          return taken
        },
        allowConsoleError: (pattern) => {
          allowed.push(pattern)
        },
      })

      await settle(context)
      expect(violations, 'CSP violations').toEqual([])
      expect(foreign, 'requests to another origin').toEqual([])
      expect(pageErrors, 'uncaught page errors').toEqual([])
      expect(
        consoleErrors.filter((text) => !allowed.some((re) => re.test(text))),
        'console errors',
      ).toEqual([])
    },
    { auto: true },
  ],
})

export { expect }

/**
 * Text that must never reach the logs (D14). scripts/e2e-smoke.sh passes a
 * fresh value per run and searches the stack's logs for it afterwards.
 */
export const SENTINEL =
  process.env.E2E_LOG_SENTINEL ?? 'SENTINEL-e2e-canvas-label'

/** Starts a URL Shortener session and returns the canvas region. */
export async function startSession(page: Page): Promise<Locator> {
  await page.goto('/')
  await page.getByRole('radio', { name: /Design a URL Shortener/ }).check()
  await page
    .getByRole('button', { name: 'Start interview', exact: true })
    .click()
  await expect(page).toHaveURL(/#\/session\//)
  return canvasOf(page)
}

/** The canvas region of a page, once the editor is there. */
export async function canvasOf(page: Page): Promise<Locator> {
  const canvas = page.getByRole('region', { name: 'Design canvas' })
  await expect(canvas.getByTestId('rf__wrapper')).toBeVisible()
  return canvas
}

/** The session id from the page's `#/session/<id>` hash. */
export function sessionIdOf(page: Page): string {
  const match = /#\/session\/([0-9a-f-]{36})$/.exec(page.url())
  if (match === null) throw new Error(`no session in ${page.url()}`)
  return match[1]
}

/** Adds a node of the palette type `name` (for example "Service"). */
export async function addNode(canvas: Locator, name: string): Promise<void> {
  await canvas
    .getByRole('group', { name: 'Add component' })
    .getByRole('button', { name, exact: true })
    .click()
}

/** Selects a node and sets its label in the inspector. */
export async function setNodeLabel(
  canvas: Locator,
  node: Locator,
  label: string,
): Promise<void> {
  // The top-left corner: new nodes are placed 16 px down and right of the
  // previous one, so the centre of an older node can be covered.
  await node.click({ position: { x: 4, y: 4 } })
  await canvas
    .getByRole('complementary', { name: 'Inspector' })
    .getByRole('textbox', { name: 'Label', exact: true })
    .fill(label)
  await expect(node).toContainText(label)
}

/**
 * Waits for the autosave of the edits just made (D9). "Unsaved" lasts at least
 * the 1000 ms debounce, so waiting for it first makes sure "Saved" is the save
 * of these edits and not an earlier one. No fixed sleeps.
 */
export async function waitForSave(canvas: Locator): Promise<void> {
  const status = canvas.getByTestId('canvas-status')
  await expect(status).toHaveText('Unsaved')
  await expect(status).toHaveText('Saved', { timeout: 10_000 })
}

export async function center(
  locator: Locator,
): Promise<{ x: number; y: number }> {
  const box = await locator.boundingBox()
  if (box === null) throw new Error('element has no bounding box')
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 }
}

export async function dragBy(
  page: Page,
  locator: Locator,
  dx: number,
  dy: number,
): Promise<void> {
  const from = await center(locator)
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(from.x + dx / 2, from.y + dy / 2, { steps: 5 })
  await page.mouse.move(from.x + dx, from.y + dy, { steps: 5 })
  await page.mouse.up()
}

/**
 * The CSS transform React Flow positions a node (or the viewport) with, read
 * from the inline style it sets. Read through `getAttribute`: a function given
 * to `evaluate` as a string is evaluated as an expression, not called, so it
 * would return `undefined` for every element.
 */
export async function transformOf(element: Locator): Promise<string> {
  const style = (await element.getAttribute('style')) ?? ''
  const match = /(?:^|;)\s*transform:\s*([^;]+)/.exec(style)
  if (match === null) throw new Error(`no transform in style "${style}"`)
  return match[1].trim()
}

// --- The canvas REST API (M04 D8), read and written outside the page ---------

export interface CanvasDocument {
  semantic_graph: unknown
  layout: unknown
}

export interface TurnEntry {
  id: string
  seq: number
  client_turn_id: string
  status: string
  attempt_count: number
  canvas_revision_id: string | null
}

/** The draft: graph, layout and version (`GET /api/sessions/{id}/canvas`). */
export async function getDraft(
  request: APIRequestContext,
  sessionId: string,
): Promise<CanvasDocument & { version: number }> {
  const response = await request.get(`/api/sessions/${sessionId}/canvas`)
  expect(response.status()).toBe(200)
  return (await response.json()) as CanvasDocument & { version: number }
}

/** A frozen revision (`GET /api/sessions/{id}/canvas/revisions/{rid}`). */
export async function getRevision(
  request: APIRequestContext,
  sessionId: string,
  revisionId: string,
): Promise<CanvasDocument & { revision_no: number }> {
  const response = await request.get(
    `/api/sessions/${sessionId}/canvas/revisions/${revisionId}`,
  )
  expect(response.status()).toBe(200)
  return (await response.json()) as CanvasDocument & { revision_no: number }
}

/** The session's turns from `GET /api/sessions/{id}`, oldest first. */
export async function getTurns(
  request: APIRequestContext,
  sessionId: string,
): Promise<TurnEntry[]> {
  const response = await request.get(`/api/sessions/${sessionId}`)
  expect(response.status()).toBe(200)
  const body = (await response.json()) as { turns: TurnEntry[] }
  return body.turns
}

/** Only the parts a revision freezes: graph and layout. */
export function documentOf(document: CanvasDocument): CanvasDocument {
  return { semantic_graph: document.semantic_graph, layout: document.layout }
}
