import {
  addNode,
  documentOf,
  expect,
  getDraft,
  getRevision,
  getTurns,
  sessionIdOf,
  startSession,
  test,
  waitForSave,
} from './support/guard.js'

// One complete keyless session (REA-88, M07-T05): every phase, canvas edits, a
// tool turn, a failed turn and its retry, pause and resume, an explicit finish,
// an explicit report, and the session found again in the history.
//
// The fake adapter plays tests/fixtures/llm_streams/e2e_session.yaml from its
// start for every session (shared and ordered), so turns 1-3 are the same as in
// structured.spec.ts. Turn 4 calls estimate_capacity (the tool turn; the stack
// script checks its tool_executions row), turns 5 and 6 move on to the deep
// dive and the wrap-up.
//
// REA-93: debug tracing is on for the tool turn; at the end the Execution
// Inspector opens this session from the history, shows the tool call, and
// deletes the session's traces. Tracing is process-wide and other spec files
// run in parallel (debug-tracing.spec switches it and deletes every trace), so
// the traces are counted right after the tool turn, and the test switches
// tracing off again whatever happens.

// Tracing is process-wide: leave it off whatever the test did.
test.afterEach(async ({ request, baseURL }) => {
  if (!baseURL) return
  await request.put('/api/settings/debug-tracing', {
    headers: {
      Origin: new URL(baseURL).origin,
      'X-App-Request': '1',
      'Content-Type': 'application/json',
    },
    data: { enabled: false },
  })
})

test('complete session: phases, canvas, tool, retry, pause, finish, report, history, inspector', async ({
  page,
  request,
  guard,
  baseURL,
}) => {
  test.setTimeout(120_000)
  if (!baseURL) throw new Error('baseURL is not configured')
  const mutation = {
    Origin: new URL(baseURL).origin,
    'X-App-Request': '1',
    'Content-Type': 'application/json',
  }
  const setTracing = async (enabled: boolean) => {
    const response = await request.put('/api/settings/debug-tracing', {
      headers: mutation,
      data: { enabled },
    })
    expect(response.status()).toBe(200)
  }
  const traceCount = async (sessionId: string) => {
    const response = await request.get(
      `/api/debug-traces?session_id=${sessionId}&limit=200`,
    )
    expect(response.status()).toBe(200)
    return ((await response.json()) as { items: unknown[] }).items.length
  }
  // The report view asks for the report and its job before they exist: the
  // backend answers 404 report_not_found / report_job_not_found (M06 D8), and
  // the browser logs each 404 as a console error.
  guard.allowConsoleError(/status of 404 \(Not Found\)/)
  const canvas = await startSession(page)
  const sessionId = sessionIdOf(page)
  const transcript = page.getByRole('region', { name: 'Transcript' })
  const stepper = page.getByRole('navigation', { name: 'Interview phases' })
  const currentStep = stepper.locator('[aria-current="step"]')
  const message = page.getByLabel('Your message')
  const send = async (text: string) => {
    await message.fill(text)
    await page.getByRole('button', { name: 'Send' }).click()
  }
  const movedTo = async (phase: string) => {
    await expect(page.getByText(`Moved on to ${phase}.`)).toBeVisible()
    await expect(currentStep).toContainText(phase)
  }

  // Canvas edits before the first turn.
  await addNode(canvas, 'Client')
  await addNode(canvas, 'Service')
  await waitForSave(canvas)
  const sent = await getDraft(request, sessionId)

  // A retry runs the original turn: same id, same client_turn_id, same frozen
  // canvas revision, one more attempt, and the message is stored once.
  const turnBefore = async (seq: number, status: string) => {
    const turn = (await getTurns(request, sessionId)).find((t) => t.seq === seq)
    expect(turn).toMatchObject({ status, attempt_count: 1 })
    if (turn?.canvas_revision_id == null)
      throw new Error(`turn ${String(seq)} has no canvas revision`)
    return { ...turn, canvas_revision_id: turn.canvas_revision_id }
  }
  const expectRetriedOriginal = async (
    before: Awaited<ReturnType<typeof turnBefore>>,
    text: string,
  ) => {
    const turns = await getTurns(request, sessionId)
    expect(turns.filter((t) => t.seq === before.seq)).toEqual([
      expect.objectContaining({
        id: before.id,
        client_turn_id: before.client_turn_id,
        canvas_revision_id: before.canvas_revision_id,
        status: 'completed',
        attempt_count: 2,
      }),
    ])
    await expect(transcript.getByText(text, { exact: true })).toHaveCount(1)
    const revision = await getRevision(
      request,
      sessionId,
      before.canvas_revision_id,
    )
    expect(documentOf(revision)).toEqual(documentOf(sent))
  }

  // Turn 1 fails (stream_interrupted, retryable), then Retry answers.
  const turn1 = 'Hello, I am ready to start.'
  await send(turn1)
  const alert = page.getByRole('alert')
  await expect(alert).toContainText(
    'The answer was interrupted. Retry the turn.',
  )
  const failed = await turnBefore(1, 'failed')
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(transcript).toContainText('how many are created per day?')
  await expectRetriedOriginal(failed, turn1)

  // Turn 2: decision_invalid, then Retry moves on.
  await send('Can we move on to the requirements?')
  await expect(alert).toContainText('decision could not be read')
  await page.getByRole('button', { name: 'Retry' }).click()
  await movedTo('Requirements clarification')

  // Turn 3: Stop a long answer, edit the canvas, then Retry moves on. The
  // retry must not send the edited canvas: it keeps the turn's revision.
  // (Edited here, not before turn 2, so the first revision stays the last one
  // of Problem introduction, which the report's scripted evidence cites.)
  const turn3 = 'Features first: shorten a link and redirect.'
  await send(turn3)
  await expect(transcript).toContainText('Let me think about the features')
  await page.getByRole('button', { name: 'Stop' }).click()
  await expect(page.getByText(/You stopped the answer/)).toBeVisible()
  const stopped = await turnBefore(3, 'cancelled')
  await addNode(canvas, 'Database')
  await waitForSave(canvas)
  expect(documentOf(await getDraft(request, sessionId))).not.toEqual(
    documentOf(sent),
  )
  await page.getByRole('button', { name: 'Retry' }).click()
  await movedTo('Capacity estimation')
  await expectRetriedOriginal(stopped, turn3)

  // Pause and resume.
  await page.getByRole('button', { name: 'Pause' }).click()
  await expect(page.getByRole('button', { name: 'Resume' })).toBeEnabled()
  await expect(message).toBeDisabled()
  await page.getByRole('button', { name: 'Resume' }).click()
  await expect(message).toBeEnabled()

  // Turn 4: the tool turn (estimate_capacity), traced, then the design phase.
  await setTracing(true)
  await send('About ten million users, one new link each per day.')
  await expect(transcript).toContainText('about 116 writes per second')
  await movedTo('High-level design')
  expect(await traceCount(sessionId)).toBeGreaterThan(0)

  // Design on the canvas, then turns 5 and 6.
  await addNode(canvas, 'Load balancer')
  await addNode(canvas, 'Cache')
  await waitForSave(canvas)
  await send('Here is my design: a cache in front of the database.')
  await expect(transcript).toContainText('the redirect path')
  await movedTo('Deep dive')
  await send('Redirects read from the cache first.')
  await expect(transcript).toContainText('which trade-offs did you make?')
  await movedTo('Trade-offs and wrap-up')

  // Explicit finish in the last phase.
  await page.getByRole('button', { name: 'Finish interview' }).click()
  await page
    .getByRole('dialog', { name: 'Finish the interview?' })
    .getByRole('button', { name: 'Finish now' })
    .click()
  const summary = page.getByRole('region', { name: 'Interview completed' })
  await expect(summary.getByRole('listitem')).toHaveText([
    'Problem introduction: moved on at your request',
    'Requirements clarification: moved on at your request',
    'Capacity estimation: moved on at your request',
    'High-level design: moved on at your request',
    'Deep dive: moved on at your request',
    'Trade-offs and wrap-up: ended by Finish',
  ])
  // The canvas is locked after completion (M04).
  await expect(canvas.getByText(/read-only/)).toBeVisible()

  // Explicit report.
  await summary.getByRole('button', { name: 'Request report' }).click()
  await expect(page).toHaveURL(/#\/session\/[0-9a-f-]+\/report$/)
  await expect(page.getByRole('region', { name: 'Overall score' })).toBeVisible(
    { timeout: 20_000 },
  )

  // The session in the history, with its report.
  await page.getByRole('button', { name: 'New interview' }).click()
  const history = page.getByRole('region', { name: 'Past interviews' })
  const row = history.locator(`li[data-session-id="${sessionId}"]`)
  // Other specs create sessions at the same time: page until the row is there.
  for (let page_ = 0; page_ < 10 && (await row.count()) === 0; page_ += 1) {
    const more = history.getByRole('button', { name: 'Load more' })
    await expect(history.getByRole('listitem').first()).toBeVisible()
    if ((await row.count()) > 0 || (await more.count()) === 0) break
    await more.click()
  }
  await expect(row).toContainText('Design a URL Shortener')
  await expect(row).toContainText('Finished early')
  await expect(row).toContainText('Report ready')

  // REA-93: the session in the Execution Inspector, from its history row.
  const detailBefore = await request.get(`/api/sessions/${sessionId}`)
  const messagesBefore = (
    (await detailBefore.json()) as { messages: unknown[] }
  ).messages.length
  await row.getByRole('button', { name: 'Inspect executions' }).click()
  const inspector = page.getByRole('region', { name: 'Execution inspector' })
  const callCount = inspector.getByTestId('call-count')
  await expect(callCount).toHaveText(/^[1-9][0-9]*$/)
  const callsBefore = await callCount.textContent()
  const toolTurn = inspector
    .locator('details[data-turn-id]')
    .filter({ hasText: 'estimate_capacity (succeeded)' })
  await toolTurn.locator('summary').first().click()
  await toolTurn
    .getByRole('row')
    .filter({ hasText: 'estimate_capacity (succeeded)' })
    .getByRole('button', { name: 'Open decision call' })
    .click()
  const execution = inspector.getByLabel('Execution detail')
  await expect(execution.getByRole('heading', { level: 3 })).toContainText(
    'decision call',
  )
  await expect(
    execution.getByRole('cell', { name: 'estimate_capacity' }),
  ).toBeVisible()
  await inspector.getByRole('button', { name: 'Back to session' }).click()

  // Delete this session's traces: cancel first, then confirm.
  const deleteButton = inspector.getByRole('button', {
    name: 'Delete traces for this session',
  })
  await deleteButton.click()
  await inspector.getByRole('button', { name: 'Cancel' }).click()
  await expect(inspector.getByRole('dialog')).toHaveCount(0)
  await deleteButton.click()
  await inspector.getByRole('button', { name: 'Delete session traces' }).click()
  await expect(inspector.getByRole('status')).toHaveText(
    "This session's debug traces were deleted.",
  )
  expect(await traceCount(sessionId)).toBe(0)
  // Only traces went: the calls and the messages are all still there.
  const tree = await request.get(
    `/api/inspector/sessions/${sessionId}/executions`,
  )
  expect(
    String(((await tree.json()) as { call_count: number }).call_count),
  ).toBe(callsBefore)
  const detailAfter = await request.get(`/api/sessions/${sessionId}`)
  expect(
    ((await detailAfter.json()) as { messages: unknown[] }).messages.length,
  ).toBe(messagesBefore)
  await inspector.getByRole('button', { name: 'Close inspector' }).click()

  await row.getByRole('button', { name: 'Open report' }).click()
  await expect(page).toHaveURL(new RegExp(`#/session/${sessionId}/report$`))
  await expect(
    page.getByRole('region', { name: 'Overall score' }),
  ).toBeVisible()
})
