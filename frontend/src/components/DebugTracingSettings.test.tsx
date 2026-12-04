import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DebugTracingSettings from './DebugTracingSettings'

const SETTING = '/api/settings/debug-tracing'
const TRACES = '/api/debug-traces'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function d6Error(status: number, code: string, message: string): Response {
  return jsonResponse({ error: { code, message } }, status)
}

/** The checkbox, once the GET has answered and it is enabled. */
async function loadedToggle(): Promise<HTMLInputElement> {
  const toggle = screen.getByRole<HTMLInputElement>('checkbox', {
    name: 'Debug tracing',
  })
  await waitFor(() => {
    expect(toggle.disabled).toBe(false)
  })
  return toggle
}

/** The requests sent with a method other than GET. */
function mutations(): { url: string; init: RequestInit }[] {
  return fetchMock.mock.calls
    .filter(([, init]) => init?.method !== undefined)
    .map(([input, init]) => ({ url: input as string, init: init ?? {} }))
}

function expectCsrfHeaders(init: RequestInit) {
  const headers = init.headers as Record<string, string>
  expect(headers['X-App-Request']).toBe('1')
  expect(headers['Content-Type']).toBe('application/json')
}

const fetchMock = vi.fn<typeof fetch>()

beforeEach(() => {
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  fetchMock.mockReset()
  localStorage.clear()
  sessionStorage.clear()
})

describe('DebugTracingSettings', () => {
  it.each([true, false])(
    'shows the server state on load (enabled=%s)',
    async (enabled) => {
      fetchMock.mockResolvedValue(jsonResponse({ enabled }))
      render(<DebugTracingSettings />)
      const toggle = screen.getByRole<HTMLInputElement>('checkbox', {
        name: 'Debug tracing',
      })
      // Disabled until the server has answered: there is no local default.
      expect(toggle.disabled).toBe(true)
      expect((await loadedToggle()).checked).toBe(enabled)
      expect(fetchMock).toHaveBeenCalledWith(SETTING, expect.anything())
    },
  )

  it('shows the D6 message and keeps the toggle disabled when the load fails', async () => {
    fetchMock.mockResolvedValue(
      d6Error(500, 'internal_error', 'Something went wrong.'),
    )
    render(<DebugTracingSettings />)
    expect((await screen.findByRole('alert')).textContent).toBe(
      'Something went wrong.',
    )
    expect(
      screen.getByRole<HTMLInputElement>('checkbox', { name: 'Debug tracing' })
        .disabled,
    ).toBe(true)
  })

  it('renders the D11 warning next to the toggle', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ enabled: false }))
    render(<DebugTracingSettings />)
    const toggle = await loadedToggle()
    const warningId = toggle.getAttribute('aria-describedby')
    expect(warningId).not.toBeNull()
    const warning = document.getElementById(warningId ?? '')
    const text = warning?.textContent ?? ''
    expect(text).toMatch(/full interview content/)
    expect(text).toMatch(/prompts, candidate text and model output/)
    expect(text).toMatch(/stay on this machine/)
    expect(text).toMatch(/off after every restart/)
    expect(text).toMatch(/only later turns/)
  })

  it('sends PUT {enabled} with the CSRF header and reflects the response', async () => {
    fetchMock.mockImplementation((_input, init) =>
      Promise.resolve(
        init?.method === 'PUT'
          ? jsonResponse({ enabled: true })
          : jsonResponse({ enabled: false }),
      ),
    )
    render(<DebugTracingSettings />)
    const toggle = await loadedToggle()
    expect(toggle.checked).toBe(false)

    fireEvent.click(toggle)
    await waitFor(() => {
      expect(toggle.disabled).toBe(false)
    })
    expect(toggle.checked).toBe(true)

    const [put] = mutations()
    expect(put.url).toBe(SETTING)
    expect(put.init.method).toBe('PUT')
    expect(put.init.body).toBe(JSON.stringify({ enabled: true }))
    expectCsrfHeaders(put.init)
  })

  it('shows what the server answered, not what was clicked', async () => {
    fetchMock.mockImplementation((_input, init) =>
      // The server stays off whatever was asked for.
      Promise.resolve(jsonResponse({ enabled: false, method: init?.method })),
    )
    render(<DebugTracingSettings />)
    const toggle = await loadedToggle()
    fireEvent.click(toggle)
    await waitFor(() => {
      expect(mutations()).toHaveLength(1)
    })
    await waitFor(() => {
      expect(toggle.disabled).toBe(false)
    })
    expect(toggle.checked).toBe(false)
  })

  it('reverts the checkbox and shows only the D6 message when the PUT fails', async () => {
    fetchMock.mockImplementation((_input, init) =>
      Promise.resolve(
        init?.method === 'PUT'
          ? d6Error(403, 'csrf_rejected', 'The request was refused.')
          : jsonResponse({ enabled: false }),
      ),
    )
    render(<DebugTracingSettings />)
    const toggle = await loadedToggle()
    fireEvent.click(toggle)

    expect((await screen.findByRole('alert')).textContent).toBe(
      'The request was refused.',
    )
    expect(toggle.checked).toBe(false)
    expect(toggle.disabled).toBe(false)
  })

  it('shows a fixed message when the PUT does not reach the app', async () => {
    fetchMock.mockImplementation((_input, init) =>
      init?.method === 'PUT'
        ? Promise.reject(new TypeError('Failed to fetch'))
        : Promise.resolve(jsonResponse({ enabled: true })),
    )
    render(<DebugTracingSettings />)
    const toggle = await loadedToggle()
    fireEvent.click(toggle)

    expect((await screen.findByRole('alert')).textContent).toBe(
      'The request did not reach the app. Try again.',
    )
    expect(toggle.checked).toBe(true)
  })

  it('never keeps the toggle in browser storage', async () => {
    fetchMock.mockImplementation((_input, init) =>
      Promise.resolve(jsonResponse({ enabled: init?.method === 'PUT' })),
    )
    render(<DebugTracingSettings />)
    const toggle = await loadedToggle()
    fireEvent.click(toggle)
    await waitFor(() => {
      expect(toggle.checked).toBe(true)
    })
    expect(localStorage.length).toBe(0)
    expect(sessionStorage.length).toBe(0)
  })

  it('asks for confirmation before deleting, and cancel sends nothing', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ enabled: false }))
    render(<DebugTracingSettings />)
    await loadedToggle()

    fireEvent.click(
      screen.getByRole('button', { name: 'Delete all debug traces' }),
    )
    expect(screen.getByRole('dialog')).toBeDefined()
    expect(mutations()).toEqual([])

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(mutations()).toEqual([])
  })

  it('sends DELETE /api/debug-traces after confirmation and shows success on 204', async () => {
    fetchMock.mockImplementation((_input, init) =>
      Promise.resolve(
        init?.method === 'DELETE'
          ? new Response(null, { status: 204 })
          : jsonResponse({ enabled: false }),
      ),
    )
    render(<DebugTracingSettings />)
    await loadedToggle()

    fireEvent.click(
      screen.getByRole('button', { name: 'Delete all debug traces' }),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Delete traces' }))

    expect((await screen.findByRole('status')).textContent).toBe(
      'All debug traces were deleted.',
    )
    expect(screen.queryByRole('dialog')).toBeNull()
    const [del] = mutations()
    expect(del.url).toBe(TRACES)
    expect(del.init.method).toBe('DELETE')
    expectCsrfHeaders(del.init)
    expect(mutations()).toHaveLength(1)
  })

  it('shows only the D6 message when the delete fails', async () => {
    fetchMock.mockImplementation((_input, init) =>
      Promise.resolve(
        init?.method === 'DELETE'
          ? d6Error(500, 'internal_error', 'Something went wrong.')
          : jsonResponse({ enabled: false }),
      ),
    )
    render(<DebugTracingSettings />)
    await loadedToggle()

    fireEvent.click(
      screen.getByRole('button', { name: 'Delete all debug traces' }),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Delete traces' }))

    expect((await screen.findByRole('alert')).textContent).toBe(
      'Something went wrong.',
    )
    expect(screen.queryByRole('status')).toBeNull()
  })
})
