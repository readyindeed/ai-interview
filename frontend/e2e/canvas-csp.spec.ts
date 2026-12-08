import {
  addNode,
  dragBy,
  expect,
  startSession,
  test,
  transformOf,
  waitForSave,
} from './support/guard.js'

// The canvas editor under the production CSP (M04 D15; REA-55, REA-87): add,
// drag, connect, zoom, edit and delete in the production build, with no
// `securitypolicyviolation` event and no request to another origin. The guard
// fixture (support/guard.ts) records both and fails the test after it ends.
// The controls first prove that the guard sees what it must catch.

test('control: the guard catches an inline <style> and a style attribute', async ({
  page,
  guard,
}) => {
  await startSession(page)
  // Chromium also logs each blocked style as a console error.
  guard.allowConsoleError(/violates the following Content Security Policy/)

  await page.evaluate(`
    const style = document.createElement('style')
    style.textContent = 'body { color: red; }'
    document.head.append(style)
    document.body.setAttribute('style', 'color: red')
  `)

  await expect
    .poll(async () =>
      (await guard.takeViolations()).map((v) => v.effectiveDirective).sort(),
    )
    .toEqual(['style-src-attr', 'style-src-elem'])
})

test('control: the guard blocks and records a request to another origin', async ({
  page,
  guard,
}) => {
  await startSession(page)

  await expect(page.goto('https://example.com/')).rejects.toThrow()
  expect(guard.takeForeign()).toEqual(['https://example.com/'])
})

test('add, drag, connect, zoom, edit and delete cause no CSP violation', async ({
  page,
}) => {
  test.setTimeout(60_000)
  const canvas = await startSession(page)
  const inspector = canvas.getByRole('complementary', { name: 'Inspector' })

  // The attribution stays visible and is a plain link (M04 D1, T02 finding 1).
  const attribution = canvas.locator('.react-flow__attribution a')
  await expect(attribution).toBeVisible()
  await expect(attribution).toHaveAttribute(
    'href',
    'https://reactflow.dev?utm_source=attribution',
  )

  // Palette: add a client and a service, then move the service aside.
  await addNode(canvas, 'Client')
  await addNode(canvas, 'Service')
  const n1 = canvas.getByTestId('rf__node-n1')
  const n2 = canvas.getByTestId('rf__node-n2')
  await expect(n1).toContainText('Client')
  await expect(n2).toContainText('Service')
  await dragBy(page, n2, 220, 90)

  // Connect n1's source handle to n2's target handle.
  await n1
    .locator('.react-flow__handle.source')
    .dragTo(n2.locator('.react-flow__handle.target'))
  const edge = canvas.getByTestId('rf__edge-e1')
  await expect(edge).toBeAttached()

  // Zoom: the control buttons and the mouse wheel all move the viewport.
  const viewport = canvas.locator('.react-flow__viewport')
  const viewportTransform = () => transformOf(viewport)
  let before = await viewportTransform()
  await canvas.locator('.react-flow__controls-zoomin').click()
  await expect.poll(viewportTransform).not.toBe(before)
  before = await viewportTransform()
  await canvas.locator('.react-flow__controls-zoomout').click()
  await expect.poll(viewportTransform).not.toBe(before)
  before = await viewportTransform()
  const pane = canvas.locator('.react-flow__pane')
  const box = await pane.boundingBox()
  if (box === null) throw new Error('the pane has no bounding box')
  // Top right: away from the nodes, the controls and the attribution.
  await page.mouse.move(box.x + box.width - 30, box.y + 30)
  await page.mouse.wheel(0, -300)
  await expect.poll(viewportTransform).not.toBe(before)
  // Fit view brings every node back into sight for the steps below.
  before = await viewportTransform()
  await canvas.locator('.react-flow__controls-fitview').click()
  await expect.poll(viewportTransform).not.toBe(before)

  // Inspector: label and an attribute of the service.
  await n2.click()
  await inspector
    .getByRole('textbox', { name: 'Label', exact: true })
    .fill('Orders API')
  await expect(n2).toContainText('Orders API')
  await inspector
    .getByRole('button', { name: 'Add attribute', exact: true })
    .click()
  await inspector
    .getByRole('textbox', { name: 'Attribute 1 key', exact: true })
    .fill('runtime')
  await inspector
    .getByRole('textbox', { name: 'Attribute 1 value', exact: true })
    .fill('python')
  await inspector
    .getByRole('button', { name: 'Add attribute', exact: true })
    .click()
  await inspector
    .getByRole('button', { name: 'Remove attribute 2', exact: true })
    .click()
  await expect(
    inspector.getByRole('textbox', { name: 'Attribute 2 key', exact: true }),
  ).toHaveCount(0)

  // Inspector: kind and label of the edge.
  await edge.locator('.react-flow__edge-interaction').click({ force: true })
  await inspector
    .getByRole('combobox', { name: 'Kind', exact: true })
    .selectOption('async_message')
  await inspector
    .getByRole('textbox', { name: 'Label', exact: true })
    .fill('places order')
  await expect(canvas.locator('.edge-label')).toHaveText('places order')

  // Add a cache and delete it with the keyboard.
  await addNode(canvas, 'Cache')
  const n3 = canvas.getByTestId('rf__node-n3')
  await expect(n3).toBeVisible()
  await n3.click()
  await page.keyboard.press('Delete')
  await expect(n3).toHaveCount(0)

  // Autosave (T06), then reload: graph and positions come back from the server.
  await waitForSave(canvas)
  const n2Position = await transformOf(n2)

  await page.reload()
  await expect(n2).toContainText('Orders API')
  await expect(n1).toContainText('Client')
  await expect(edge).toBeAttached()
  await expect(canvas.locator('.edge-label')).toHaveText('places order')
  expect(await transformOf(n2)).toBe(n2Position)
  await expect(canvas.getByTestId('rf__node-n3')).toHaveCount(0)

  // Deleting a node removes its edges.
  await n1.click()
  await page.keyboard.press('Delete')
  await expect(n1).toHaveCount(0)
  await expect(edge).toHaveCount(0)
})
