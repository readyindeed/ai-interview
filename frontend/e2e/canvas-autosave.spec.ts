import {
  addNode,
  center,
  dragBy,
  expect,
  getDraft,
  getTurns,
  SENTINEL,
  sessionIdOf,
  setNodeLabel,
  startSession,
  test,
  transformOf,
  waitForSave,
} from './support/guard.js'

// Debounced autosave (M04 D9; REA-60, REA-87) in a real browser. The guard
// fixture fails any test with a CSP violation or a request to another origin.

const FIVE = ['Client', 'Load balancer', 'Service', 'Cache', 'Database']
// Where each new node is dragged, as fractions of the pane, so none covers
// another (new nodes appear in the middle, 16 px apart) and none sits on the
// zoom controls (bottom left) or the attribution (bottom right).
const SPOTS: [number, number][] = [
  [0.2, 0.15],
  [0.8, 0.15],
  [0.25, 0.6],
  [0.75, 0.6],
  [0.5, 0.38],
]

test('a 5-node graph autosaves and comes back with its positions after a reload', async ({
  page,
}) => {
  test.setTimeout(60_000)
  const canvas = await startSession(page)

  const nodes = FIVE.map((_, i) =>
    canvas.getByTestId(`rf__node-n${String(i + 1)}`),
  )
  const pane = await canvas.locator('.react-flow__pane').boundingBox()
  if (pane === null) throw new Error('the pane has no bounding box')
  for (const [i, name] of FIVE.entries()) {
    await addNode(canvas, name)
    await expect(nodes[i]).toContainText(name)
    const from = await center(nodes[i])
    const [fx, fy] = SPOTS[i]
    await dragBy(
      page,
      nodes[i],
      pane.x + pane.width * fx - from.x,
      pane.y + pane.height * fy - from.y,
    )
  }
  // A label with the log sentinel: it is saved, but must never be logged (D14).
  await setNodeLabel(canvas, nodes[2], `Orders ${SENTINEL}`)
  await waitForSave(canvas)
  const positions = await Promise.all(nodes.map(transformOf))
  expect(new Set(positions).size).toBe(5)

  await page.reload()
  for (const [i, node] of nodes.entries()) {
    await expect(node).toContainText(i === 2 ? `Orders ${SENTINEL}` : FIVE[i])
  }
  expect(await Promise.all(nodes.map(transformOf))).toEqual(positions)
  await expect(canvas.locator('.react-flow__node')).toHaveCount(5)
})

test('a node drag saves nothing while it runs and once when it stops (M04 D9)', async ({
  page,
}) => {
  test.setTimeout(60_000)
  const canvas = await startSession(page)
  const status = canvas.getByTestId('canvas-status')
  await addNode(canvas, 'Service')
  const n1 = canvas.getByTestId('rf__node-n1')
  await expect(n1).toBeVisible()
  await waitForSave(canvas)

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
})

// Zero inference on save (M04 D9). The page may only talk to the canvas
// routes and read the session; after the run, scripts/e2e-smoke.sh checks in
// the database that no session without a turn has an LLM call.
test('twenty autosaves without a turn call no model', async ({
  page,
  request,
}) => {
  test.setTimeout(120_000)
  const canvas = await startSession(page)
  const sessionId = sessionIdOf(page)

  const api: string[] = []
  page.on('request', (r) => {
    const path = new URL(r.url()).pathname
    if (path.startsWith('/api/')) api.push(`${r.method()} ${path}`)
  })
  const saved: number[] = []
  page.on('response', (r) => {
    if (r.request().method() === 'PUT' && r.url().endsWith('/canvas')) {
      saved.push(r.status())
    }
  })

  await addNode(canvas, 'Service')
  const n1 = canvas.getByTestId('rf__node-n1')
  await waitForSave(canvas)
  for (let i = 2; i <= 20; i += 1) {
    await setNodeLabel(canvas, n1, `Service ${String(i)}`)
    await waitForSave(canvas)
  }

  expect(saved).toEqual(Array<number>(20).fill(200))
  expect((await getDraft(request, sessionId)).version).toBe(20)
  // Only canvas saves and reads of the session; no turn, no other mutation.
  const canvasPath = `/api/sessions/${sessionId}/canvas`
  const unexpected = api.filter(
    (entry) => entry !== `PUT ${canvasPath}` && !entry.startsWith('GET '),
  )
  expect(unexpected).toEqual([])
  expect(await getTurns(request, sessionId)).toEqual([])
})
