import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ProviderStatus } from '../api/interview'
import ProviderSettings from './ProviderSettings'
import ScenarioPicker from './ScenarioPicker'
import StartSession from './StartSession'

const KEY = 'sk-test-0123456789abcdefghijklmnop'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function status(over: Partial<ProviderStatus> = {}): ProviderStatus {
  return {
    provider: 'openai',
    key_configured: false,
    key_required: true,
    key_source: null,
    models: {
      fast: 'gpt-5.4-mini',
      balanced: 'gpt-5.4-mini',
      quality: 'gpt-5.4-mini',
    },
    capability_status: null,
    ...over,
  }
}

/** Every key and value in a Storage, as one string. */
function storedText(storage: Storage): string {
  const parts: string[] = []
  for (let i = 0; i < storage.length; i += 1) {
    const key = storage.key(i) ?? ''
    parts.push(key, storage.getItem(key) ?? '')
  }
  return parts.join(' ')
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

describe('ScenarioPicker', () => {
  it('lists scenarios and shows the selected problem as plain text', async () => {
    fetchMock.mockImplementation((input) => {
      if (input === '/api/scenarios') {
        return Promise.resolve(
          jsonResponse([
            {
              id: 'url-shortener',
              title: 'Design a URL Shortener',
              version: 2,
              summary: 'Short links.',
            },
          ]),
        )
      }
      return Promise.resolve(
        jsonResponse({
          id: 'url-shortener',
          title: 'Design a URL Shortener',
          version: 2,
          problem_markdown: '# Problem\n\n<b>Design</b> it.',
        }),
      )
    })
    const onSelect = vi.fn()
    const { rerender } = render(
      <ScenarioPicker
        selectedId={null}
        onSelect={onSelect}
        onOpenLesson={vi.fn()}
      />,
    )
    fireEvent.click(
      await screen.findByRole('radio', { name: /Design a URL Shortener/ }),
    )
    expect(onSelect).toHaveBeenCalledWith('url-shortener')

    rerender(
      <ScenarioPicker
        selectedId="url-shortener"
        onSelect={onSelect}
        onOpenLesson={vi.fn()}
      />,
    )
    const problem = await screen.findByLabelText('Problem')
    // Shown as text: the markup is not rendered as HTML.
    expect(problem.textContent).toContain('<b>Design</b> it.')
    expect(problem.querySelector('b')).toBeNull()
  })

  it('clears a failed problem load once a later load succeeds', async () => {
    let detailCalls = 0
    fetchMock.mockImplementation((input) => {
      if (input === '/api/scenarios') return Promise.resolve(jsonResponse([]))
      detailCalls += 1
      if (detailCalls === 1) {
        return Promise.resolve(
          jsonResponse({ error: { code: 'internal_error' } }, 500),
        )
      }
      return Promise.resolve(
        jsonResponse({
          id: 'url-shortener',
          title: 'Design a URL Shortener',
          version: 2,
          problem_markdown: 'Design it.',
        }),
      )
    })
    const onSelect = vi.fn()
    const { rerender } = render(
      <ScenarioPicker
        selectedId="url-shortener"
        onSelect={onSelect}
        onOpenLesson={vi.fn()}
      />,
    )
    expect((await screen.findByRole('alert')).textContent).toBe(
      'The scenario could not be loaded.',
    )

    // Selecting again loads the problem; the old alert must go away.
    rerender(
      <ScenarioPicker
        selectedId={null}
        onSelect={onSelect}
        onOpenLesson={vi.fn()}
      />,
    )
    rerender(
      <ScenarioPicker
        selectedId="url-shortener"
        onSelect={onSelect}
        onOpenLesson={vi.fn()}
      />,
    )
    expect((await screen.findByLabelText('Problem')).textContent).toBe(
      'Design it.',
    )
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

describe('ScenarioPicker lesson link', () => {
  it('offers the lesson of the selected scenario only', async () => {
    fetchMock.mockImplementation((input) => {
      if (input === '/api/scenarios') {
        return Promise.resolve(
          jsonResponse([
            { id: 'url-shortener', title: 'Short', version: 5, summary: 'S.' },
          ]),
        )
      }
      return Promise.resolve(
        jsonResponse({
          id: 'url-shortener',
          title: 'Short',
          version: 5,
          problem_markdown: 'Design it.',
        }),
      )
    })
    const onOpenLesson = vi.fn()
    const { rerender } = render(
      <ScenarioPicker
        selectedId={null}
        onSelect={vi.fn()}
        onOpenLesson={onOpenLesson}
      />,
    )
    await screen.findByRole('radio', { name: /Short/ })
    expect(screen.queryByRole('button', { name: 'Read the lesson' })).toBeNull()

    rerender(
      <ScenarioPicker
        selectedId="url-shortener"
        onSelect={vi.fn()}
        onOpenLesson={onOpenLesson}
      />,
    )
    fireEvent.click(
      await screen.findByRole('button', { name: 'Read the lesson' }),
    )
    expect(onOpenLesson).toHaveBeenCalledWith('url-shortener')
  })
})

describe('ProviderSettings', () => {
  it('shows key source, model and an unverified capability warning', () => {
    render(
      <ProviderSettings
        providers={[
          status({
            key_configured: true,
            key_source: 'env',
            capability_status: 'unverified',
          }),
        ]}
        onChanged={() => undefined}
      />,
    )
    const group = within(screen.getByRole('group', { name: 'OpenAI' }))
    expect(group.getByText('Configured (from .env)')).toBeDefined()
    expect(group.getByText('gpt-5.4-mini')).toBeDefined()
    expect(group.getByText(/capability is unverified/)).toBeDefined()
  })

  it('says no key is needed in fake mode', () => {
    render(
      <ProviderSettings
        providers={[status({ key_required: false })]}
        onChanged={() => undefined}
      />,
    )
    expect(screen.getByText('Not needed (fake mode)')).toBeDefined()
  })

  it('sends the key once, clears the input and keeps it out of storage', async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }))
    const onChanged = vi.fn()
    render(<ProviderSettings providers={[status()]} onChanged={onChanged} />)
    const input = screen.getByLabelText('OpenAI API key')
    fireEvent.change(input, { target: { value: KEY } })
    fireEvent.click(screen.getByRole('button', { name: 'Save key' }))

    await waitFor(() => {
      expect(onChanged).toHaveBeenCalled()
    })
    const [path, init] = fetchMock.mock.calls[0]
    expect(path).toBe('/api/settings/providers/openai/key')
    expect(init?.method).toBe('PUT')
    expect(init?.body).toBe(JSON.stringify({ api_key: KEY }))
    expect((input as HTMLInputElement).value).toBe('')
    expect(document.body.innerHTML).not.toContain(KEY)
    expect(storedText(localStorage)).not.toContain(KEY)
    expect(storedText(sessionStorage)).not.toContain(KEY)
  })

  // Browsers ignore autocomplete="off" when they offer to save a password, and
  // Chrome offered it for this field (REA-114). A text input is not a password
  // field to the password manager; CSS masks what is typed instead.
  it('masks the key without a password field the browser would offer to save', () => {
    const { container } = render(
      <ProviderSettings providers={[status()]} onChanged={() => undefined} />,
    )
    const input = screen.getByLabelText('OpenAI API key')
    expect(input.getAttribute('type')).toBe('text')
    expect(input.classList.contains('masked-key')).toBe(true)
    expect(input.getAttribute('autocomplete')).toBe('off')
    expect(input.getAttribute('autocapitalize')).toBe('off')
    expect(input.getAttribute('autocorrect')).toBe('off')
    expect(input.getAttribute('spellcheck')).toBe('false')
    expect(container.querySelector('input[type="password"]')).toBeNull()
  })

  it('clears the input and shows the safe message when the key is refused', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        {
          error: {
            code: 'invalid_api_key_format',
            message: 'The key has an invalid format.',
          },
        },
        422,
      ),
    )
    render(
      <ProviderSettings providers={[status()]} onChanged={() => undefined} />,
    )
    const input = screen.getByLabelText('OpenAI API key')
    fireEvent.change(input, { target: { value: KEY } })
    fireEvent.click(screen.getByRole('button', { name: 'Save key' }))
    expect(await screen.findByRole('alert')).toHaveProperty(
      'textContent',
      'The key has an invalid format.',
    )
    expect((input as HTMLInputElement).value).toBe('')
  })

  it('removes a key entered in the UI', async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }))
    const onChanged = vi.fn()
    render(
      <ProviderSettings
        providers={[status({ key_configured: true, key_source: 'memory' })]}
        onChanged={onChanged}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Remove key' }))
    await waitFor(() => {
      expect(onChanged).toHaveBeenCalled()
    })
    expect(fetchMock.mock.calls[0][1]?.method).toBe('DELETE')
  })
})

describe('StartSession', () => {
  it('is disabled with a reason when the key is missing', () => {
    render(
      <StartSession
        scenarioId="url-shortener"
        providers={[status()]}
        onStarted={() => undefined}
      />,
    )
    expect(
      screen
        .getByRole('button', { name: 'Start interview' })
        .hasAttribute('disabled'),
    ).toBe(true)
    expect(screen.getByText('Add an API key for OpenAI first.')).toBeDefined()
  })

  it('is disabled with a reason when no model is configured', () => {
    render(
      <StartSession
        scenarioId="url-shortener"
        providers={[
          status({ key_configured: true, key_source: 'env', models: null }),
        ]}
        onStarted={() => undefined}
      />,
    )
    expect(screen.getByText('No model is configured for OpenAI.')).toBeDefined()
  })

  it('starts a keyless session in fake mode', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ id: 'sess-1', provider: 'openai' }, 201),
    )
    const onStarted = vi.fn()
    render(
      <StartSession
        scenarioId="url-shortener"
        providers={[status({ key_required: false })]}
        onStarted={onStarted}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Start interview' }))
    await waitFor(() => {
      expect(onStarted).toHaveBeenCalledWith('sess-1')
    })
    expect(fetchMock.mock.calls[0][1]?.body).toBe(
      JSON.stringify({ scenario_id: 'url-shortener', provider: 'openai' }),
    )
  })

  it('needs a scenario', () => {
    render(
      <StartSession
        scenarioId={null}
        providers={[status({ key_required: false })]}
        onStarted={() => undefined}
      />,
    )
    expect(screen.getByText('Choose a scenario first.')).toBeDefined()
  })
})
