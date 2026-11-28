import { expect, test } from '@playwright/test'

// The status page in a real browser against the real stack (REA-14): both
// checks report OK, and the page talks to nobody but its own origin (no remote
// fonts, scripts, analytics or other assets).
test('status page shows API and database OK and requests only its own origin', async ({
  page,
  baseURL,
}) => {
  if (!baseURL) throw new Error('baseURL is not configured')
  const ownOrigin = new URL(baseURL).origin

  // Registered before navigation so the document request itself is included.
  const requested: string[] = []
  page.on('request', (request) => {
    requested.push(request.url())
  })

  await page.goto('/')

  await expect(page.getByRole('group', { name: 'API' })).toContainText('OK')
  await expect(page.getByRole('group', { name: 'Database' })).toContainText(
    'OK',
  )

  // Let late requests (favicon, lazy assets) happen before checking the list.
  await page.waitForLoadState('networkidle')
  expect(requested.length).toBeGreaterThan(0)
  const foreign = requested.filter((url) => new URL(url).origin !== ownOrigin)
  expect(foreign).toEqual([])
})
