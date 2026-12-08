import type { Page } from '@playwright/test'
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

// Turn snapshot (M04 D10; REA-68, REA-87): a turn freezes the canvas it was
// sent with, and edits while its answer streams change only the draft.
//
// Every session plays tests/fixtures/llm_streams/e2e_session.yaml from its
// start. Only turn 3's first answer streams long enough to edit during it
// (a 20 s pause), so this test walks turns 1 and 2 first, like
// structured.spec.ts, and stops turn 3 at the end.

async function send(page: Page, text: string) {
  await page.getByLabel('Your message').fill(text)
  await page.getByRole('button', { name: 'Send' }).click()
}

test('edits while a turn streams do not change the revision frozen for it', async ({
  page,
  request,
}) => {
  test.setTimeout(90_000)
  const canvas = await startSession(page)
  const sessionId = sessionIdOf(page)
  const transcript = page.getByRole('region', { name: 'Transcript' })

  // Turns 1 and 2 of the script: a broken stream, then decision_invalid; each
  // is retried until it answers.
  await send(page, 'Hello, I am ready to start.')
  await expect(page.getByRole('alert')).toContainText(
    'The answer was interrupted',
  )
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(transcript).toContainText('how many are created per day?')
  await send(page, 'Can we move on to the requirements?')
  await expect(page.getByRole('alert')).toContainText(
    'decision could not be read',
  )
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(
    page.getByText('Moved on to Requirements clarification.'),
  ).toBeVisible()

  // Edit, then send turn 3: the flush before sending saves this graph.
  await addNode(canvas, 'Client')
  await addNode(canvas, 'Service')
  await setNodeLabel(canvas, canvas.getByTestId('rf__node-n2'), SENTINEL)
  await waitForSave(canvas)
  const preSubmit = await getDraft(request, sessionId)

  await send(page, 'Features first: shorten a link and redirect.')
  await expect(transcript).toContainText(
    'Let me think about the features you listed.',
  )
  const stop = page.getByRole('button', { name: 'Stop' })
  await expect(stop).toBeVisible()

  // Edit again while the answer streams: the draft moves on.
  await addNode(canvas, 'Database')
  await setNodeLabel(canvas, canvas.getByTestId('rf__node-n1'), 'Edited')
  await waitForSave(canvas)
  const during = await getDraft(request, sessionId)
  expect(during.version).toBeGreaterThan(preSubmit.version)
  expect(documentOf(during)).not.toEqual(documentOf(preSubmit))

  // The turn is still running, and its revision is the pre-submit graph.
  await expect(stop).toBeVisible()
  const turns = await getTurns(request, sessionId)
  expect(turns.map((t) => t.status)).toEqual([
    'completed',
    'completed',
    'running',
  ])
  const revisionId = turns[2].canvas_revision_id
  if (revisionId === null) throw new Error('turn 3 has no canvas revision')
  // Turns 1 and 2 froze the empty canvas; turn 3 froze a new revision.
  expect(revisionId).not.toBe(turns[1].canvas_revision_id)
  const revision = await getRevision(request, sessionId, revisionId)
  expect(documentOf(revision)).toEqual(documentOf(preSubmit))

  // Stop the answer; the revision stays what it was.
  await stop.click()
  await expect(page.getByText(/You stopped the answer/)).toBeVisible()
  const stopped = await getTurns(request, sessionId)
  expect(stopped[2].canvas_revision_id).toBe(revisionId)
  expect(documentOf(await getRevision(request, sessionId, revisionId))).toEqual(
    documentOf(preSubmit),
  )
})
