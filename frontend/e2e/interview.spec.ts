import { expect, test } from '@playwright/test'

// The first interview slice in a real browser (REA-86), against the E2E stack:
// APP_LLM_ADAPTER=fake with APP_FAKE_SCRIPT=e2e_session.yaml and no provider
// key (scripts/lib/compose.e2e.yaml). For every new session the script breaks
// the first answer after its first text (a retryable error); the retry
// streams the answer with usage. No provider is called and nothing is paid.

// Long enough to pass the backend's format check; never a real key.
const KEY = 'E2E-SENTINEL-not-a-real-key-0123456789'
const ANSWER =
  'Thanks. Who will use the short links, and how many are created per day?'

test('keyless interview: start, error, retry, streamed answer and usage', async ({
  page,
  baseURL,
}) => {
  if (!baseURL) throw new Error('baseURL is not configured')
  const ownOrigin = new URL(baseURL).origin

  // Every request goes through this route, including the document. A request
  // to any other origin is blocked and recorded, and fails the test below.
  const foreign: string[] = []
  await page.route('**/*', (route) => {
    const url = route.request().url()
    if (new URL(url).origin !== ownOrigin) {
      foreign.push(url)
      return route.abort()
    }
    return route.continue()
  })

  await page.goto('/')

  // 1. Scenario: the problem is shown as plain text.
  await page.getByRole('radio', { name: /Design a URL Shortener/ }).check()
  await expect(page.getByRole('region', { name: 'Problem' })).toContainText(
    'URL',
  )

  // 2. Provider: fake mode needs no key. A key can still be stored; it goes to
  //    the backend only, then the input is empty and nothing keeps it.
  const openai = page.getByRole('group', { name: 'OpenAI' })
  await expect(openai).toContainText('Not needed (fake mode)')
  const keyInput = openai.getByLabel('OpenAI API key')
  await keyInput.fill(KEY)
  await openai.getByRole('button', { name: 'Save key' }).click()
  await expect(openai.getByRole('button', { name: 'Remove key' })).toBeVisible()
  await expect(keyInput).toHaveValue('')
  const stored = await page.evaluate(() => {
    const all: string[] = []
    for (const storage of [localStorage, sessionStorage]) {
      for (let i = 0; i < storage.length; i += 1) {
        const name = storage.key(i) ?? ''
        all.push(name, storage.getItem(name) ?? '')
      }
    }
    return all.join(' ')
  })
  expect(stored).not.toContain(KEY)
  expect(await page.content()).not.toContain(KEY)
  // Remove it again, so a rerun against the same stack starts the same way.
  await openai.getByRole('button', { name: 'Remove key' }).click()
  await expect(openai.getByRole('button', { name: 'Remove key' })).toBeHidden()

  // 3. Start a session with the (fake) OpenAI provider.
  await page.getByRole('button', { name: 'Start interview' }).click()

  // 4. Send a message: the scripted first answer breaks with a retryable error.
  await page.getByLabel('Your message').fill('Hello, I am ready to start.')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByRole('alert')).toContainText(
    'The answer was interrupted',
  )
  // The candidate message is stored before the stream starts, so it stays.
  const transcript = page.getByRole('region', { name: 'Transcript' })
  await expect(transcript).toContainText('Hello, I am ready to start.')

  // 5. Retry the same turn: the answer streams in and is stored.
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(transcript.getByText(ANSWER)).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Send' })).toBeVisible()

  // 6. Usage: the failed attempt reported none, so the totals are partial.
  const usage = page.getByRole('group', { name: 'Usage' })
  await expect(usage).toContainText('120 (partial)')
  await expect(usage).toContainText('input 120, output 18')

  // 7. Reloading the page returns to the same chat (session id in the hash).
  await page.reload()
  await expect(
    page.getByRole('region', { name: 'Transcript' }).getByText(ANSWER),
  ).toBeVisible()

  expect(foreign).toEqual([])
})
