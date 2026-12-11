import {
  addNode,
  expect,
  getDraft,
  sessionIdOf,
  startSession,
  test,
  waitForSave,
} from './support/guard.js'

// A completed session locks the canvas (M04 D8; REA-55, REA-87): the editor
// turns read-only, and a direct PUT, even with the current version and the
// CSRF headers, is refused with 409 `session_completed`. The canvas can still
// be read.

test('finishing the session makes the canvas read-only and a PUT returns 409', async ({
  page,
  request,
  baseURL,
  guard,
}) => {
  test.setTimeout(60_000)
  // The completed view asks whether the session has a report job; with none
  // the API answers 404 `report_job_not_found` (M06 A22, REA-73), which the
  // browser logs as a failed resource.
  guard.allowConsoleError(/status of 404 \(Not Found\)/)
  if (!baseURL) throw new Error('baseURL is not configured')
  const canvas = await startSession(page)
  const sessionId = sessionIdOf(page)
  await addNode(canvas, 'Service')
  await waitForSave(canvas)

  await page.getByRole('button', { name: 'Finish interview' }).click()
  await page
    .getByRole('dialog', { name: 'Finish the interview?' })
    .getByRole('button', { name: 'Finish now' })
    .click()
  await expect(
    page.getByRole('region', { name: 'Interview completed' }),
  ).toBeVisible()

  // Read-only: no palette, no save status, nodes cannot be dragged or deleted.
  await expect(canvas).toContainText(
    'The interview has ended: the canvas is read-only.',
  )
  await expect(
    canvas.getByRole('group', { name: 'Add component' }),
  ).toHaveCount(0)
  await expect(canvas.getByTestId('canvas-status')).toHaveCount(0)
  const n1 = canvas.getByTestId('rf__node-n1')
  await expect(n1).toContainText('Service')
  await n1.click()
  await page.keyboard.press('Delete')
  await expect(n1).toBeVisible()

  // A direct PUT with the current version: refused, nothing changes.
  const draft = await getDraft(request, sessionId)
  const response = await request.put(`/api/sessions/${sessionId}/canvas`, {
    headers: {
      Origin: new URL(baseURL).origin,
      'X-App-Request': '1',
      'Content-Type': 'application/json',
      'If-Match': `"${String(draft.version)}"`,
    },
    data: {
      schema_version: 1,
      semantic_graph: { schema_version: 1, nodes: [], edges: [] },
      layout: { nodes: {}, edges: {} },
    },
  })
  expect(response.status()).toBe(409)
  expect(await response.json()).toMatchObject({
    error: { code: 'session_completed' },
  })
  expect(await getDraft(request, sessionId)).toEqual(draft)
})
