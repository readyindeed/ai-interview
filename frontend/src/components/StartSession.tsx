import { useState } from 'react'
import { ApiError } from '../api/http'
import {
  type ModelChoices,
  type Provider,
  type ProviderStatus,
  createSession,
} from '../api/interview'
import { PROVIDER_NAMES } from './providers'

/** Why a session cannot start with this provider, or `null` when it can. */
function blocker(
  scenarioId: string | null,
  status: ProviderStatus | undefined,
): string | null {
  if (scenarioId === null) return 'Choose a scenario first.'
  if (status === undefined) return 'Loading the provider status…'
  const name = PROVIDER_NAMES[status.provider]
  if (status.models === null) return `No model is configured for ${name}.`
  if (status.key_required && !status.key_configured) {
    return `Add an API key for ${name} first.`
  }
  return null
}

interface Props {
  scenarioId: string | null
  providers: ProviderStatus[]
  /** Per-profile models from the settings view; none means the defaults (M07 D7). */
  choices?: ModelChoices
  onStarted: (sessionId: string) => void
}

export default function StartSession({
  scenarioId,
  providers,
  choices = {},
  onStarted,
}: Props) {
  const [provider, setProvider] = useState<Provider>('openai')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const reason = blocker(
    scenarioId,
    providers.find((p) => p.provider === provider),
  )

  async function handleStart() {
    if (scenarioId === null) return
    setBusy(true)
    setError(null)
    try {
      const session = await createSession(
        scenarioId,
        provider,
        choices[provider] ?? {},
      )
      onStarted(session.id)
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : 'The session could not start.',
      )
      setBusy(false)
    }
  }

  return (
    <section className="panel" aria-labelledby="start-heading">
      <h2 id="start-heading">3. Start</h2>
      {providers.map((status) => (
        <label key={status.provider} className="choice">
          <input
            type="radio"
            name="provider"
            checked={status.provider === provider}
            onChange={() => {
              setProvider(status.provider)
            }}
          />
          {PROVIDER_NAMES[status.provider]}
        </label>
      ))}
      <button
        type="button"
        disabled={reason !== null || busy}
        onClick={() => void handleStart()}
      >
        Start interview
      </button>
      {reason !== null && <p className="hint">{reason}</p>}
      {error !== null && <p role="alert">{error}</p>}
    </section>
  )
}
