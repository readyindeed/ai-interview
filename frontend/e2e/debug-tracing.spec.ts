import { expect, test } from '@playwright/test'

// The debug tracing panel against the real D12 endpoints (REA-50), on the E2E
// stack. The toggle lives in backend memory, so a reload must show what the
// server holds. PUT and DELETE succeed only with the CSRF header (M00 D7), so a
// passing run also shows the page sends it. The test leaves tracing off.

test('debug tracing: toggle survives a reload, delete needs confirmation', async ({
  page,
  baseURL,
}) => {
  if (!baseURL) throw new Error('baseURL is not configured')
  const ownOrigin = new URL(baseURL).origin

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
  const panel = page.getByRole('region', { name: 'Debug tracing' })
  const toggle = panel.getByRole('checkbox', { name: 'Debug tracing' })
  await expect(panel).toContainText('full interview content')

  // Off after restart: the stack is fresh.
  await expect(toggle).toBeEnabled()
  await expect(toggle).not.toBeChecked()

  // On, then the server still says on after a reload.
  await toggle.check()
  await expect(toggle).toBeEnabled()
  await page.reload()
  await expect(toggle).toBeEnabled()
  await expect(toggle).toBeChecked()
  const state: unknown = await (
    await page.request.get('/api/settings/debug-tracing')
  ).json()
  expect(state).toEqual({ enabled: true })

  // Off again, which is also the state the stack is left in.
  await toggle.uncheck()
  await expect(toggle).toBeEnabled()
  await page.reload()
  await expect(toggle).toBeEnabled()
  await expect(toggle).not.toBeChecked()

  // Delete: cancel first, then confirm.
  await panel.getByRole('button', { name: 'Delete all debug traces' }).click()
  await panel.getByRole('button', { name: 'Cancel' }).click()
  await expect(panel.getByRole('dialog')).toHaveCount(0)
  await panel.getByRole('button', { name: 'Delete all debug traces' }).click()
  await panel.getByRole('button', { name: 'Delete traces' }).click()
  await expect(panel.getByRole('status')).toHaveText(
    'All debug traces were deleted.',
  )
  await expect(panel.getByRole('alert')).toHaveCount(0)
  // Not "the list is empty": Playwright runs spec files in parallel, and a turn
  // of interview.spec that started while tracing was on may still write one.
  // What DELETE removes is covered by the REA-46 integration tests.

  // Nothing in browser storage, and no request left this origin.
  const stored = await page.evaluate(
    () => localStorage.length + sessionStorage.length,
  )
  expect(stored).toBe(0)
  expect(foreign).toEqual([])
})
