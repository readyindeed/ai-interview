import { expect, test } from '@playwright/test'

// The structured interview (REA-38) in a real browser, against the E2E stack:
// APP_LLM_ADAPTER=fake with APP_FAKE_SCRIPT=e2e_session.yaml and no provider
// key (scripts/lib/compose.e2e.yaml). Each new session plays the script from
// its start; see tests/fixtures/llm_streams/e2e_session.yaml:
//
//   turn 1  the stream breaks, the retry answers          (stays in phase 1)
//   turn 2  decision_invalid, the retry moves on (slowly) (phase 2)
//   turn 3  a long answer the user stops, the retry moves on (phase 3)
//
// Then pause, resume and an early finish. No provider is called, nothing is paid.

test('structured interview: phases, retries, Stop, pause, resume and finish', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(90_000)
  if (!baseURL) throw new Error('baseURL is not configured')
  const ownOrigin = new URL(baseURL).origin

  // Every request goes through this route. A request to another origin is
  // blocked and recorded; every request is also kept for the report check.
  const foreign: string[] = []
  const requests: string[] = []
  await page.route('**/*', (route) => {
    const url = route.request().url()
    requests.push(`${route.request().method()} ${url}`)
    if (new URL(url).origin !== ownOrigin) {
      foreign.push(url)
      return route.abort()
    }
    return route.continue()
  })

  await page.goto('/')
  await page.getByRole('radio', { name: /Design a URL Shortener/ }).check()
  await page.getByRole('button', { name: 'Start interview' }).click()

  const transcript = page.getByRole('region', { name: 'Transcript' })
  const stepper = page.getByRole('navigation', { name: 'Interview phases' })
  const currentStep = stepper.locator('[aria-current="step"]')
  const message = page.getByLabel('Your message')
  const send = async (text: string) => {
    await message.fill(text)
    await page.getByRole('button', { name: 'Send' }).click()
  }
  await expect(currentStep).toContainText('Problem introduction')

  // Turn 1: the stream breaks; the retry answers and the phase stays.
  await send('Hello, I am ready to start.')
  await expect(page.getByRole('alert')).toContainText(
    'The answer was interrupted',
  )
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(transcript).toContainText('how many are created per day?')
  await expect(currentStep).toContainText('Problem introduction')

  // Turn 2: the decision cannot be read (decision_invalid), then Retry.
  await send('Can we move on to the requirements?')
  await expect(page.getByRole('alert')).toContainText(
    'decision could not be read',
  )
  await page.getByRole('button', { name: 'Retry' }).click()

  // The answer is streaming (Stop is still offered, so nothing is committed
  // yet). The stepper must not have moved: it waits for session_state.
  await expect(transcript).toContainText(
    'Good, let us clarify the requirements.',
  )
  await expect(page.getByRole('button', { name: 'Stop' })).toBeVisible()
  expect(await currentStep.textContent()).toContain('Problem introduction')
  // The controls are off while the turn runs.
  await expect(page.getByRole('button', { name: 'Pause' })).toBeDisabled()
  await expect(
    page.getByRole('button', { name: 'Finish interview' }),
  ).toBeDisabled()

  // After the commit: the notice, then the stepper in the new phase.
  await expect(
    page.getByText('Moved on to Requirements clarification.'),
  ).toBeVisible()
  await expect(currentStep).toContainText('Requirements clarification')
  await expect(stepper.locator('[data-state="done"]')).toHaveText(
    /Problem introduction/,
  )

  // Turn 3: Stop a long answer, then Retry. The message is stored once.
  const turn3 = 'Features first: shorten a link and redirect.'
  await send(turn3)
  await expect(transcript).toContainText(
    'Let me think about the features you listed.',
  )
  await page.getByRole('button', { name: 'Stop' }).click()
  await expect(page.getByText(/You stopped the answer/)).toBeVisible()
  await expect(currentStep).toContainText('Requirements clarification')
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(transcript).toContainText(
    'How many new links are created per second?',
  )
  await expect(currentStep).toContainText('Capacity estimation')
  await expect(transcript.getByText(turn3, { exact: true })).toHaveCount(1)
  // The stopped answer was never stored.
  await expect(transcript).not.toContainText(
    'Let me think about the features you listed.',
  )

  // Pause: no input while paused, also after a reload.
  await page.getByRole('button', { name: 'Pause' }).click()
  await expect(page.getByRole('button', { name: 'Resume' })).toBeEnabled()
  await expect(message).toBeDisabled()
  await expect(page.getByText(/The interview is paused/)).toBeVisible()
  await page.reload()
  await expect(page.getByRole('button', { name: 'Resume' })).toBeEnabled()
  await expect(message).toBeDisabled()

  // Resume.
  await page.getByRole('button', { name: 'Resume' }).click()
  await expect(page.getByRole('button', { name: 'Pause' })).toBeEnabled()
  await expect(message).toBeEnabled()

  // Finish early, after confirming.
  await page.getByRole('button', { name: 'Finish interview' }).click()
  const dialog = page.getByRole('dialog', { name: 'Finish the interview?' })
  await dialog.getByRole('button', { name: 'Finish now' }).click()
  const summary = page.getByRole('region', { name: 'Interview completed' })
  await expect(summary).toContainText('You finished the interview early.')
  await expect(summary).toContainText('is not a score')
  await expect(summary.getByRole('listitem')).toHaveText([
    'Problem introduction: moved on at your request',
    'Requirements clarification: moved on at your request',
    'Capacity estimation: ended by Finish',
    'High-level design: not reached',
    'Deep dive: not reached',
    'Trade-offs and wrap-up: not reached',
  ])
  await expect(message).toHaveCount(0)

  // The report button is disabled and sends nothing, even when clicked.
  const report = summary.getByRole('button', { name: /report/i })
  await expect(report).toBeDisabled()
  const before = requests.length
  await report.click({ force: true })
  // Give a request that should not exist the time to show up.
  await page.waitForTimeout(500)
  expect(requests.slice(before)).toEqual([])
  expect(requests.filter((r) => /report/i.test(r))).toEqual([])

  expect(foreign).toEqual([])
})
