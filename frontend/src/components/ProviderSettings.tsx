import { useState } from 'react'
import { ApiError } from '../api/http'
import {
  type DiscoveryResult,
  type ModelChoices,
  type ModelConfigRequest,
  type Provider,
  type ProviderStatus,
  deleteProviderKey,
  discoverModels,
  putProviderKey,
} from '../api/interview'
import {
  PROFILE_NAMES,
  PROFILES,
  capabilityWarning,
  modelBadge,
} from './capabilities'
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

function DiscoveredModels({
  name,
  result,
}: {
  name: string
  result: DiscoveryResult
}) {
  return (
    <>
      {result.warnings.map((warning) => (
        <p key={warning} className="warning">
          {warning}
        </p>
      ))}
      <ul className="models" aria-label={`${name} models`}>
        {result.models.map((model) => {
          const badge = modelBadge(model)
          return (
            <li key={model.model_id}>
              <code>{model.display_name}</code>{' '}
              {badge !== null && (
                <span className={`badge badge-${badge}`}>{badge}</span>
              )}
              {model.warnings.map((warning) => (
                <p key={warning} className="warning">
                  {warning}
                </p>
              ))}
            </li>
          )
        })}
      </ul>
    </>
  )
}

/**
 * The three per-profile selects (M07 D7). Collapsed by default: one model for
 * every profile is the normal case. An empty value is the provider's default.
 */
function ProfileModels({
  status,
  result,
  choice,
  onChange,
}: {
  status: ProviderStatus
  result: DiscoveryResult
  choice: ModelConfigRequest
  onChange: (next: ModelConfigRequest) => void
}) {
  return (
    <details className="advanced">
      <summary>Advanced: per-profile models</summary>
      {PROFILES.map((profile) => {
        const id = `model-${status.provider}-${profile}`
        return (
          <div key={profile}>
            <label htmlFor={id}>{`${PROFILE_NAMES[profile]} model`}</label>
            <select
              id={id}
              value={choice[profile] ?? ''}
              onChange={(event) => {
                onChange({ ...choice, [profile]: event.target.value })
              }}
            >
              <option value="">{`Default (${status.models?.[profile] ?? 'none'})`}</option>
              {result.models.map((model) => (
                <option key={model.model_id} value={model.model_id}>
                  {model.model_id}
                </option>
              ))}
            </select>
          </div>
        )
      })}
    </details>
  )
}

function ProviderCard({
  status,
  onChanged,
  choice,
  onChoiceChange,
}: {
  status: ProviderStatus
  onChanged: () => void
  choice: ModelConfigRequest
  onChoiceChange: (next: ModelConfigRequest) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // The last discovery, kept here only: the backend owns the cache (D6).
  const [discovery, setDiscovery] = useState<DiscoveryResult | null>(null)
  const name = PROVIDER_NAMES[status.provider]
  const inputId = `key-${status.provider}`
  const warning = capabilityWarning(status.capability_status)
  const keyMissing = status.key_required && !status.key_configured

  async function change(action: () => Promise<void>) {
    setBusy(true)
    setError(null)
    try {
      await action()
      // A new or removed key clears the backend's model list (D6), so the
      // list and the per-profile choices here go too.
      setDiscovery(null)
      onChoiceChange({})
      onChanged()
    } catch (caught) {
      setError(
        caught instanceof ApiError ? caught.message : 'The request failed.',
      )
    } finally {
      setBusy(false)
    }
  }

  async function discover() {
    setBusy(true)
    setError(null)
    try {
      setDiscovery(await discoverModels(status.provider))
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
      {warning !== null && <p className="warning">{warning}</p>}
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
      {/* M07 D6: an explicit action, never part of an interview. */}
      <button
        type="button"
        disabled={busy || keyMissing}
        onClick={() => void discover()}
      >
        Discover models
      </button>
      {keyMissing && <p className="hint">Add an API key to discover models.</p>}
      {discovery !== null && (
        <>
          <DiscoveredModels name={name} result={discovery} />
          <ProfileModels
            status={status}
            result={discovery}
            choice={choice}
            onChange={onChoiceChange}
          />
        </>
      )}
      {error !== null && <p role="alert">{error}</p>}
    </fieldset>
  )
}

interface Props {
  providers: ProviderStatus[]
  /** Called after a key was saved or removed, to reload the status. */
  onChanged: () => void
  /** The per-profile models picked so far, per provider (M07 D7). */
  choices?: ModelChoices
  onChoicesChange?: (provider: Provider, next: ModelConfigRequest) => void
}

export default function ProviderSettings({
  providers,
  onChanged,
  choices = {},
  onChoicesChange = () => undefined,
}: Props) {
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
          choice={choices[status.provider] ?? {}}
          onChoiceChange={(next) => {
            onChoicesChange(status.provider, next)
          }}
        />
      ))}
    </section>
  )
}
