import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'

const SESSION = '11111111-1111-4111-8111-111111111111'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const SESSION_DETAIL = {
  session: {
    id: SESSION,
    scenario_id: 'url-shortener',
    scenario_version: 2,
    provider: 'openai',
    status: 'active',
    state_version: 1,
    created_at: '2026-11-30T10:00:00Z',
  },
  messages: [
    {
      id: 'm1',
      turn_id: 't1',
      role: 'candidate',
      content: 'Stored message',
      created_at: '2026-11-30T10:00:01Z',
    },
  ],
  turns: [],
  usage_totals: {
    input_tokens: 0,
    output_tokens: 0,
    cached_input_tokens: 0,
    estimated_cost_usd: 0,
    incomplete: false,
  },
}

// GET /api/sessions/{id}/state (M02 D12): a fresh session in its first phase.
const SESSION_STATE = {
  status: 'active',
  completion_kind: null,
  current_phase: 'problem_introduction',
  phases: [
    'problem_introduction',
    'requirements_clarification',
    'capacity_estimation',
    'high_level_design',
    'deep_dive',
    'tradeoffs_wrapup',
  ].map((id, i) => ({
    id,
    state: i === 0 ? 'current' : 'pending',
    exit_reason: null,
  })),
  phase_turn_count: 0,
  phase_turn_limit: 3,
  soft_target_s: 180,
  active_elapsed_s: 0,
  over_soft_target: false,
  state_version: 1,
}

const PROVIDERS = [
  {
    provider: 'openai',
    key_configured: false,
    key_required: false,
    key_source: null,
    models: { fast: 'm', balanced: 'm', quality: 'm' },
    capability_status: null,
  },
]

// The session id lives in the URL hash (no router, M00 D4), so reloading the
// page returns to the same chat instead of the setup view (REA-86 review).
describe('App', () => {
  const fetchMock = vi.fn<typeof fetch>()

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockImplementation((input, init) => {
      const url = input as string
      if (init?.method === 'POST' && url === '/api/sessions') {
        return Promise.resolve(jsonResponse({ id: SESSION }, 201))
      }
      if (url === '/api/health')
        return Promise.resolve(jsonResponse({ status: 'ok' }))
      if (url === '/api/ready')
        return Promise.resolve(jsonResponse({ status: 'ready' }))
      if (url === '/api/settings/providers')
        return Promise.resolve(jsonResponse(PROVIDERS))
      if (url === '/api/settings/debug-tracing')
        return Promise.resolve(jsonResponse({ enabled: false }))
      if (url === '/api/scenarios') {
        return Promise.resolve(
          jsonResponse([
            { id: 'url-shortener', title: 'URL', version: 2, summary: '' },
          ]),
        )
      }
      if (url === '/api/scenarios/url-shortener') {
        return Promise.resolve(
          jsonResponse({
            id: 'url-shortener',
            title: 'URL',
            version: 2,
            problem_markdown: 'P',
          }),
        )
      }
      if (url === `/api/sessions/${SESSION}`)
        return Promise.resolve(jsonResponse(SESSION_DETAIL))
      if (url === `/api/sessions/${SESSION}/state`)
        return Promise.resolve(jsonResponse(SESSION_STATE))
      return Promise.reject(new Error(`unexpected request: ${url}`))
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    fetchMock.mockReset()
    window.location.hash = ''
  })

  it('opens the chat of the session named in the URL hash', async () => {
    window.location.hash = `#/session/${SESSION}`
    render(<App />)
    expect(await screen.findByText('Stored message')).toBeDefined()
  })

  it('shows debug tracing in the setup view only (REA-50)', async () => {
    render(<App />)
    expect(
      await screen.findByRole('checkbox', { name: 'Debug tracing' }),
    ).toBeDefined()

    window.location.hash = `#/session/${SESSION}`
    cleanup()
    render(<App />)
    expect(await screen.findByText('Stored message')).toBeDefined()
    expect(screen.queryByRole('checkbox', { name: 'Debug tracing' })).toBeNull()
  })

  it('ignores a hash that is not a session id', async () => {
    window.location.hash = '#/session/<script>'
    render(<App />)
    expect(
      await screen.findByRole('button', { name: 'Start interview' }),
    ).toBeDefined()
  })

  it('puts a started session in the hash, and clears it for a new interview', async () => {
    render(<App />)
    fireEvent.click(await screen.findByRole('radio', { name: /URL/ }))
    const start = screen.getByRole('button', { name: 'Start interview' })
    await waitFor(() => {
      expect(start.hasAttribute('disabled')).toBe(false)
    })
    fireEvent.click(start)
    expect(await screen.findByText('Stored message')).toBeDefined()
    expect(window.location.hash).toBe(`#/session/${SESSION}`)

    fireEvent.click(screen.getByRole('button', { name: 'New interview' }))
    expect(window.location.hash).toBe('')
  })
})
