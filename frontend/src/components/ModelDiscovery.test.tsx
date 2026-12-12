// M07 D6, D7 (REA-77): model discovery in the settings view, the per-profile
// models and what the start button sends.
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type {
  DiscoveryResult,
  ModelChoices,
  Provider,
  ProviderStatus,
} from '../api/interview'
import ProviderSettings from './ProviderSettings'
import StartSession from './StartSession'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function status(over: Partial<ProviderStatus> = {}): ProviderStatus {
  return {
    provider: 'openai',
    key_configured: true,
    key_required: true,
    key_source: 'env',
    models: {
      fast: 'gpt-5.4-mini',
      balanced: 'gpt-5.4-mini',
      quality: 'gpt-5.4-mini',
    },
    capability_status: 'unverified',
    ...over,
  }
}

const UNVERIFIED = {
  structured_output: 'unverified',
  tool_calling: 'unverified',
  tools_with_structured_output: 'unverified',
  streaming: 'unverified',
  streaming_usage: 'unknown',
  cost_known: 'unverified',
  parallel_tool_calls: 'unverified',
} as const

const RESULT: DiscoveryResult = {
  provider: 'openai',
  discovered_at: '2026-12-12T10:00:00Z',
  warnings: [],
  models: [
    {
      model_id: 'gpt-5.4',
      display_name: 'gpt-5.4',
      max_input_tokens: 272000,
      max_output_tokens: 128000,
      capabilities: { ...UNVERIFIED },
      eligible: true,
      warnings: [],
    },
    {
      model_id: 'gpt-5.4-mini',
      display_name: 'gpt-5.4-mini',
      max_input_tokens: 272000,
      max_output_tokens: 128000,
      capabilities: { ...UNVERIFIED, tools_with_structured_output: 'unknown' },
      eligible: true,
      warnings: [
        "LiteLLM's model map says streaming is not supported; the map is not authoritative, so it is treated as unknown.",
      ],
    },
  ],
}

const fetchMock = vi.fn<typeof fetch>()

beforeEach(() => {
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  fetchMock.mockReset()
})

/** Settings and Start together, sharing the choices as App does. */
function Harness({ providers }: { providers: ProviderStatus[] }) {
  const [choices, setChoices] = useState<ModelChoices>({})
  return (
    <>
      <ProviderSettings
        providers={providers}
        onChanged={() => undefined}
        choices={choices}
        onChoicesChange={(provider: Provider, next) => {
          setChoices((all) => ({ ...all, [provider]: next }))
        }}
      />
      <StartSession
        scenarioId="url-shortener"
        providers={providers}
        choices={choices}
        onStarted={() => undefined}
      />
    </>
  )
}

function openaiGroup() {
  return within(screen.getByRole('group', { name: 'OpenAI' }))
}

async function discover() {
  fetchMock.mockResolvedValueOnce(jsonResponse(RESULT))
  fireEvent.click(
    openaiGroup().getByRole('button', { name: 'Discover models' }),
  )
  return within(await screen.findByRole('list', { name: 'OpenAI models' }))
}

describe('model discovery', () => {
  it('posts to the provider discovery route and lists the models with badges', async () => {
    render(<Harness providers={[status()]} />)
    const list = await discover()
    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/settings/providers/openai/models/discover',
    )
    expect(fetchMock.mock.calls[0][1]?.method).toBe('POST')
    const items = list.getAllByRole('listitem')
    expect(items).toHaveLength(2)
    // The badge is the worst status among the required capabilities.
    expect(within(items[0]).getByText('unverified')).toBeDefined()
    expect(within(items[1]).getByText('unknown')).toBeDefined()
    expect(
      within(items[1]).getByText(/the map is not authoritative/),
    ).toBeDefined()
  })

  it('shows the warnings of the whole result', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        ...RESULT,
        warnings: ['Fake mode: no provider was contacted.'],
        models: [],
      }),
    )
    render(<Harness providers={[status()]} />)
    fireEvent.click(
      openaiGroup().getByRole('button', { name: 'Discover models' }),
    )
    expect(
      await screen.findByText('Fake mode: no provider was contacted.'),
    ).toBeDefined()
  })

  it('is disabled with a reason when no key is set', () => {
    render(
      <Harness
        providers={[status({ key_configured: false, key_source: null })]}
      />,
    )
    const button = openaiGroup().getByRole('button', {
      name: 'Discover models',
    })
    expect((button as HTMLButtonElement).disabled).toBe(true)
    expect(
      openaiGroup().getByText('Add an API key to discover models.'),
    ).toBeDefined()
  })

  it('is enabled without a key in fake mode', () => {
    render(
      <Harness
        providers={[
          status({
            key_configured: false,
            key_source: null,
            key_required: false,
          }),
        ]}
      />,
    )
    const button = openaiGroup().getByRole('button', {
      name: 'Discover models',
    })
    expect((button as HTMLButtonElement).disabled).toBe(false)
  })

  it('shows the error of a failed discovery', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        {
          error: {
            code: 'provider_auth_failed',
            message: 'The provider rejected the API key.',
          },
        },
        502,
      ),
    )
    render(<Harness providers={[status()]} />)
    fireEvent.click(
      openaiGroup().getByRole('button', { name: 'Discover models' }),
    )
    expect((await openaiGroup().findByRole('alert')).textContent).toContain(
      'The provider rejected the API key.',
    )
  })
})

describe('per-profile models', () => {
  it('keeps the advanced section collapsed and sends no model_config by default', async () => {
    render(<Harness providers={[status()]} />)
    await discover()
    const advanced = openaiGroup()
      .getByText('Advanced: per-profile models')
      .closest('details')
    expect(advanced?.open).toBe(false)
    fetchMock.mockResolvedValueOnce(jsonResponse({ id: 's1' }, 201))
    fireEvent.click(screen.getByRole('button', { name: 'Start interview' }))
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2)
    })
    expect(fetchMock.mock.calls[1][1]?.body).toBe(
      JSON.stringify({ scenario_id: 'url-shortener', provider: 'openai' }),
    )
  })

  it('sends only the profiles the user changed', async () => {
    render(<Harness providers={[status()]} />)
    await discover()
    const quality = openaiGroup().getByLabelText('Quality model')
    expect(
      within(quality)
        .getAllByRole('option')
        .map((o) => o.textContent),
    ).toEqual(['Default (gpt-5.4-mini)', 'gpt-5.4', 'gpt-5.4-mini'])
    fireEvent.change(quality, { target: { value: 'gpt-5.4' } })
    fetchMock.mockResolvedValueOnce(jsonResponse({ id: 's1' }, 201))
    fireEvent.click(screen.getByRole('button', { name: 'Start interview' }))
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2)
    })
    expect(fetchMock.mock.calls[1][1]?.body).toBe(
      JSON.stringify({
        scenario_id: 'url-shortener',
        provider: 'openai',
        model_config: { quality: 'gpt-5.4' },
      }),
    )
  })

  it('forgets the choices when the key is removed', async () => {
    render(<Harness providers={[status({ key_source: 'memory' })]} />)
    await discover()
    fireEvent.change(openaiGroup().getByLabelText('Fast model'), {
      target: { value: 'gpt-5.4' },
    })
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }))
    fireEvent.click(openaiGroup().getByRole('button', { name: 'Remove key' }))
    await waitFor(() => {
      expect(screen.queryByRole('list', { name: 'OpenAI models' })).toBeNull()
    })
    fetchMock.mockResolvedValueOnce(jsonResponse({ id: 's1' }, 201))
    fireEvent.click(screen.getByRole('button', { name: 'Start interview' }))
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(3)
    })
    expect(fetchMock.mock.calls[2][1]?.body).toBe(
      JSON.stringify({ scenario_id: 'url-shortener', provider: 'openai' }),
    )
  })
})

describe('provider capability status', () => {
  it.each([
    ['unknown', /capability is unknown/],
    ['known_incompatible', /cannot be used/],
  ] as const)('warns for %s', (capability, text) => {
    render(<Harness providers={[status({ capability_status: capability })]} />)
    expect(openaiGroup().getByText(text)).toBeDefined()
  })
})
