import { act, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ServiceStatus from './ServiceStatus'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

type Route = () => Promise<Response>

/** A fake fetch that answers each API path with its own handler. */
function routeFetch(routes: Partial<Record<string, Route>>) {
  return (input: RequestInfo | URL) => {
    if (typeof input !== 'string') {
      return Promise.reject(new Error('expected a string URL'))
    }
    const route = routes[input]
    if (route === undefined) {
      return Promise.reject(new Error(`unexpected request: ${input}`))
    }
    return route()
  }
}

const healthOk: Route = () => Promise.resolve(jsonResponse({ status: 'ok' }))
const readyOk: Route = () => Promise.resolve(jsonResponse({ status: 'ready' }))
const readyNotReady: Route = () =>
  Promise.resolve(jsonResponse({ status: 'not_ready' }, 503))

/** The status text shown inside the indicator with the given label. */
function indicator(name: 'API' | 'Database') {
  return within(screen.getByRole('group', { name }))
}

describe('service status', () => {
  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    fetchMock.mockReset()
  })

  it('shows loading while the checks are in flight', () => {
    fetchMock.mockImplementation(() => new Promise<Response>(() => undefined))

    render(<ServiceStatus />)

    expect(indicator('API').getByText('Loading')).toBeDefined()
    expect(indicator('Database').getByText('Loading')).toBeDefined()
  })

  it('shows both indicators ok when both endpoints answer ok', async () => {
    fetchMock.mockImplementation(
      routeFetch({ '/api/health': healthOk, '/api/ready': readyOk }),
    )

    render(<ServiceStatus />)

    expect(await indicator('API').findByText('OK')).toBeDefined()
    expect(await indicator('Database').findByText('OK')).toBeDefined()
  })

  it('shows the database unavailable when /api/ready returns 503', async () => {
    fetchMock.mockImplementation(
      routeFetch({ '/api/health': healthOk, '/api/ready': readyNotReady }),
    )

    render(<ServiceStatus />)

    expect(await indicator('API').findByText('OK')).toBeDefined()
    expect(await indicator('Database').findByText('Unavailable')).toBeDefined()
  })

  it('shows both indicators unavailable on a network error', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'))

    render(<ServiceStatus />)

    expect(await indicator('API').findByText('Unavailable')).toBeDefined()
    expect(await indicator('Database').findByText('Unavailable')).toBeDefined()
  })

  it('shows unavailable when a request times out', async () => {
    vi.useFakeTimers()
    fetchMock.mockImplementation((_input, init) => {
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('The operation was aborted.', 'AbortError'))
        })
      })
    })

    render(<ServiceStatus />)
    await act(() => vi.advanceTimersByTimeAsync(5000))

    expect(indicator('API').getByText('Unavailable')).toBeDefined()
    expect(indicator('Database').getByText('Unavailable')).toBeDefined()
  })

  it('updates each indicator as soon as its own check finishes', async () => {
    vi.useFakeTimers()
    fetchMock.mockImplementation((input, init) => {
      if (input === '/api/health') {
        return healthOk()
      }
      // /api/ready never answers; only the 5 s timeout ends it.
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('The operation was aborted.', 'AbortError'))
        })
      })
    })

    render(<ServiceStatus />)
    await act(() => vi.advanceTimersByTimeAsync(0))

    expect(indicator('API').getByText('OK')).toBeDefined()
    expect(indicator('Database').getByText('Loading')).toBeDefined()
    expect(
      screen
        .getByRole('button', { name: 'Check again' })
        .hasAttribute('disabled'),
    ).toBe(true)

    await act(() => vi.advanceTimersByTimeAsync(5000))

    expect(indicator('API').getByText('OK')).toBeDefined()
    expect(indicator('Database').getByText('Unavailable')).toBeDefined()
    expect(
      screen
        .getByRole('button', { name: 'Check again' })
        .hasAttribute('disabled'),
    ).toBe(false)
  })

  it('treats an unexpected body on a 2xx response as unavailable', async () => {
    fetchMock.mockImplementation(
      routeFetch({
        '/api/health': () => Promise.resolve(jsonResponse({ status: 'nope' })),
        '/api/ready': () => Promise.resolve(jsonResponse({ status: 'nope' })),
      }),
    )

    render(<ServiceStatus />)

    expect(await indicator('API').findByText('Unavailable')).toBeDefined()
    expect(await indicator('Database').findByText('Unavailable')).toBeDefined()
  })

  it('runs the checks again when Check again is clicked', async () => {
    fetchMock.mockImplementation(
      routeFetch({ '/api/health': healthOk, '/api/ready': readyNotReady }),
    )
    render(<ServiceStatus />)
    expect(await indicator('Database').findByText('Unavailable')).toBeDefined()
    expect(fetchMock).toHaveBeenCalledTimes(2)

    fetchMock.mockImplementation(
      routeFetch({ '/api/health': healthOk, '/api/ready': readyOk }),
    )
    act(() => {
      screen.getByRole('button', { name: 'Check again' }).click()
    })

    expect(await indicator('Database').findByText('OK')).toBeDefined()
    expect(fetchMock).toHaveBeenCalledTimes(4)
    const paths = fetchMock.mock.calls.map(([input]) => input)
    expect(paths.slice(2).sort()).toEqual(['/api/health', '/api/ready'])
  })

  it('disables Check again while the checks are running', () => {
    fetchMock.mockImplementation(() => new Promise<Response>(() => undefined))

    render(<ServiceStatus />)

    expect(
      screen
        .getByRole('button', { name: 'Check again' })
        .hasAttribute('disabled'),
    ).toBe(true)
  })

  it('does not poll on its own', async () => {
    vi.useFakeTimers()
    fetchMock.mockImplementation(
      routeFetch({ '/api/health': healthOk, '/api/ready': readyOk }),
    )

    render(<ServiceStatus />)
    await act(() => vi.advanceTimersByTimeAsync(60_000))

    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})
