import { useState } from 'react'
import { ApiError } from '../api/http'
import {
  type ProviderStatus,
  deleteProviderKey,
  putProviderKey,
} from '../api/interview'
import { PROVIDER_NAMES } from './providers'

function keyStatus(status: ProviderStatus): string {
  if (!status.key_required) {
    return status.key_source === null
      ? 'Not needed (fake mode)'
      : 'Not needed (fake mode); a stored key is not used'
  }
  if (status.key_source === 'memory')
    return 'Configured (entered here, kept in memory)'
  if (status.key_source === 'env') return 'Configured (from .env)'
  return 'Not configured'
}

function ProviderCard({
  status,
  onChanged,
}: {
  status: ProviderStatus
  onChanged: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const name = PROVIDER_NAMES[status.provider]
  const inputId = `key-${status.provider}`

  async function change(action: () => Promise<void>) {
    setBusy(true)
    setError(null)
    try {
      await action()
      onChanged()
    } catch (caught) {
      setError(
        caught instanceof ApiError ? caught.message : 'The request failed.',
      )
    } finally {
      setBusy(false)
    }
  }

  function handleSubmit(event: React.SubmitEvent<HTMLFormElement>) {
    event.preventDefault()
    // The input is uncontrolled: the key is read from the form once, the form
    // is reset at once, and the key goes only into the request body. It never
    // enters React state or browser storage.
    const form = event.currentTarget
    const key = new FormData(form).get('api_key')
    form.reset()
    if (typeof key !== 'string' || key.trim() === '') return
    void change(() => putProviderKey(status.provider, key.trim()))
  }

  return (
    <fieldset className="provider" role="group" aria-label={name}>
      <legend>{name}</legend>
      <dl>
        <dt>Key</dt>
        <dd>{keyStatus(status)}</dd>
        <dt>Model</dt>
        <dd>{status.models?.balanced ?? 'Not configured'}</dd>
      </dl>
      {status.capability_status === 'unverified' && (
        <p className="warning">
          The model&apos;s capability is unverified: structured output or tool
          calling may not work.
        </p>
      )}
      {/* Shown in fake mode too: a key can still be stored, it is just not needed. */}
      <form onSubmit={handleSubmit}>
        <label htmlFor={inputId}>{`${name} API key`}</label>
        {/* Not type="password": browsers ignore autocomplete="off" when they
            offer to save a password, and Chrome offered to save the key
            (REA-114), which could sync it off this machine (M01 D14). A text
            input is masked with CSS (.masked-key) instead. */}
        <input
          id={inputId}
          name="api_key"
          type="text"
          className="masked-key"
          autoComplete="off"
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          disabled={busy}
        />
        <button type="submit" disabled={busy}>
          Save key
        </button>
        {status.key_source === 'memory' && (
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              void change(() => deleteProviderKey(status.provider))
            }
          >
            Remove key
          </button>
        )}
      </form>
      {error !== null && <p role="alert">{error}</p>}
    </fieldset>
  )
}

interface Props {
  providers: ProviderStatus[]
  /** Called after a key was saved or removed, to reload the status. */
  onChanged: () => void
}

export default function ProviderSettings({ providers, onChanged }: Props) {
  return (
    <section className="panel" aria-labelledby="providers-heading">
      <h2 id="providers-heading">2. Provider</h2>
      <p className="hint">
        A key entered here stays in the backend&apos;s memory until it restarts.
        The browser never stores it.
      </p>
      {providers.map((status) => (
        <ProviderCard
          key={status.provider}
          status={status}
          onChanged={onChanged}
        />
      ))}
    </section>
  )
}
