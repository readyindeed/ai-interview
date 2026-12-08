import {
  addNode,
  canvasOf,
  expect,
  getDraft,
  sessionIdOf,
  startSession,
  test,
  waitForSave,
} from './support/guard.js'

// Two tabs on one session (M04 D8, D9; REA-60, REA-87). Every save sends
// `If-Match`, so the tab that saves second gets 412 `stale_canvas_write` and
// shows the conflict banner instead of overwriting. "Load latest" takes the
// server's canvas; "Overwrite" replaces it with this tab's canvas.

/** The node types on a draft, in ID order. */
function typesOf(draft: { semantic_graph: unknown }): string[] {
  const { nodes } = draft.semantic_graph as {
    nodes: { id: string; type: string }[]
  }
  return nodes.map((node) => node.type)
}

test('two tabs: the second save shows the conflict; Load latest and Overwrite resolve it', async ({
  page,
  context,
  request,
  guard,
}) => {
  test.setTimeout(90_000)
  // Chromium logs every 412 response as a console error; they are expected here.
  guard.allowConsoleError(/status of 412 \(Precondition Failed\)/)

  const canvasA = await startSession(page)
  const sessionId = sessionIdOf(page)
  await addNode(canvasA, 'Client')
  await waitForSave(canvasA)

  const tabB = await context.newPage()
  await tabB.goto(page.url())
  const canvasB = await canvasOf(tabB)
  await expect(canvasB.getByTestId('rf__node-n1')).toContainText('Client')
  await expect(canvasB.getByTestId('canvas-status')).toHaveText('Saved')

  // Both edit. A saves first; B's save is stale.
  await addNode(canvasA, 'Service')
  await waitForSave(canvasA)
  await addNode(canvasB, 'Cache')
  const statusB = canvasB.getByTestId('canvas-status')
  await expect(statusB).toHaveText('Conflict', { timeout: 10_000 })
  const bannerB = canvasB.getByRole('alert')
  await expect(bannerB).toContainText('The canvas was changed somewhere else')
  // B's edit is kept locally but not saved: the server still has A's canvas.
  expect(typesOf(await getDraft(request, sessionId))).toEqual([
    'client',
    'service',
  ])

  // Load latest: B now shows A's canvas and autosaves again.
  await bannerB.getByRole('button', { name: 'Load latest' }).click()
  await expect(statusB).toHaveText('Saved')
  await expect(bannerB).toHaveCount(0)
  await expect(canvasB.getByTestId('rf__node-n2')).toContainText('Service')
  await expect(canvasB.locator('.react-flow__node')).toHaveCount(2)

  // The other way round: B saves first, then A's save is stale.
  await addNode(canvasB, 'Database')
  await waitForSave(canvasB)
  await addNode(canvasA, 'Worker')
  const statusA = canvasA.getByTestId('canvas-status')
  await expect(statusA).toHaveText('Conflict', { timeout: 10_000 })
  expect(typesOf(await getDraft(request, sessionId))).toEqual([
    'client',
    'service',
    'database',
  ])

  // Overwrite: A's canvas replaces the server's.
  const bannerA = canvasA.getByRole('alert')
  await bannerA.getByRole('button', { name: 'Overwrite' }).click()
  await expect(statusA).toHaveText('Saved')
  await expect(bannerA).toHaveCount(0)
  const draft = await getDraft(request, sessionId)
  expect(typesOf(draft)).toEqual(['client', 'service', 'worker'])

  // B only learns about it on its next save: one more conflict, Load latest.
  await addNode(canvasB, 'Other')
  await expect(statusB).toHaveText('Conflict', { timeout: 10_000 })
  await bannerB.getByRole('button', { name: 'Load latest' }).click()
  await expect(statusB).toHaveText('Saved')
  await expect(canvasB.getByTestId('rf__node-n3')).toContainText('Worker')
  expect((await getDraft(request, sessionId)).version).toBe(draft.version)
})
