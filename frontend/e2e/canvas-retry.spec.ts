import {
  addNode,
  documentOf,
  expect,
  getDraft,
  getRevision,
  getTurns,
  SENTINEL,
  sessionIdOf,
  setNodeLabel,
  startSession,
  test,
  waitForSave,
} from './support/guard.js'

// Retry reuse (M04 D10; REA-68, REA-87): a retry runs on the canvas frozen
// when the turn was first sent, not on the draft edited after the failure.
// Turn 1 of tests/fixtures/llm_streams/e2e_session.yaml breaks its first
// stream (stream_interrupted, retryable); its retry answers.

test('a retried turn keeps the original canvas revision after canvas edits', async ({
  page,
  request,
}) => {
  test.setTimeout(60_000)
  const canvas = await startSession(page)
  const sessionId = sessionIdOf(page)
  const transcript = page.getByRole('region', { name: 'Transcript' })

  await addNode(canvas, 'Client')
  await addNode(canvas, 'Service')
  await setNodeLabel(canvas, canvas.getByTestId('rf__node-n2'), SENTINEL)
  await waitForSave(canvas)
  const sent = await getDraft(request, sessionId)

  // The first attempt fails.
  await page.getByLabel('Your message').fill('Hello, I am ready to start.')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByRole('alert')).toContainText(
    'The answer was interrupted',
  )
  const [failed] = await getTurns(request, sessionId)
  expect(failed.status).toBe('failed')
  expect(failed.attempt_count).toBe(1)
  const revisionId = failed.canvas_revision_id
  if (revisionId === null) throw new Error('the turn has no canvas revision')

  // Edit the canvas after the failure.
  await addNode(canvas, 'Database')
  await setNodeLabel(canvas, canvas.getByTestId('rf__node-n1'), 'Edited')
  await waitForSave(canvas)
  const edited = await getDraft(request, sessionId)
  expect(documentOf(edited)).not.toEqual(documentOf(sent))

  // Retry: the same turn, a second attempt, the original revision.
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(transcript).toContainText('how many are created per day?')
  const turns = await getTurns(request, sessionId)
  expect(turns).toHaveLength(1)
  expect(turns[0]).toMatchObject({
    id: failed.id,
    status: 'completed',
    attempt_count: 2,
    canvas_revision_id: revisionId,
  })
  const revision = await getRevision(request, sessionId, revisionId)
  expect(documentOf(revision)).toEqual(documentOf(sent))
  // The draft keeps the edit.
  expect(documentOf(await getDraft(request, sessionId))).toEqual(
    documentOf(edited),
  )
})
