import { useCallback, useEffect, useState } from 'react'
import { type ProviderStatus, getProviders } from './api/interview'
import ChatView from './components/ChatView'
import DebugTracingSettings from './components/DebugTracingSettings'
import ProviderSettings from './components/ProviderSettings'
import ScenarioPicker from './components/ScenarioPicker'
import ServiceStatus from './components/ServiceStatus'
import StartSession from './components/StartSession'

// No router (M00 D4): the current view is plain React state. "setup" picks the
// scenario and provider; "chat" runs one session.
type View = { kind: 'setup' } | { kind: 'chat'; sessionId: string }

// The running session's id is also kept in the URL hash, so reloading the page
// returns to the same chat. Only a well-formed UUID is accepted.
const SESSION_HASH =
  /^#\/session\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/

function viewFromHash(): View {
  const match = SESSION_HASH.exec(window.location.hash)
  return match === null
    ? { kind: 'setup' }
    : { kind: 'chat', sessionId: match[1] }
}

/** Sets the hash without adding a browser history entry. */
function setHash(hash: string) {
  const { pathname, search } = window.location
  window.history.replaceState(null, '', `${pathname}${search}${hash}`)
}

export default function App() {
  // A function initializer: read the hash once, on the first render only.
  const [view, setView] = useState<View>(viewFromHash)
  const [scenarioId, setScenarioId] = useState<string | null>(null)
  const [providers, setProviders] = useState<ProviderStatus[]>([])
  const [providersError, setProvidersError] = useState<string | null>(null)
  // In the chat view the settings are hidden until a configure_key error asks for them.
  const [showSettings, setShowSettings] = useState(false)

  const loadProviders = useCallback(() => {
    getProviders().then(
      (loaded) => {
        setProviders(loaded)
        setProvidersError(null)
      },
      () => {
        setProvidersError('The provider status could not be loaded.')
      },
    )
  }, [])

  useEffect(() => {
    loadProviders()
  }, [loadProviders])

  const settings = (
    <>
      {providersError !== null && <p role="alert">{providersError}</p>}
      <ProviderSettings providers={providers} onChanged={loadProviders} />
    </>
  )

  return (
    <main className="app">
      <header className="app-header">
        <h1>AI Interview Platform</h1>
        <ServiceStatus />
      </header>

      {view.kind === 'setup' ? (
        <div className="setup">
          <ScenarioPicker selectedId={scenarioId} onSelect={setScenarioId} />
          {settings}
          <StartSession
            scenarioId={scenarioId}
            providers={providers}
            onStarted={(sessionId) => {
              setHash(`#/session/${sessionId}`)
              setView({ kind: 'chat', sessionId })
            }}
          />
          {/* Setup view only: the chat view's settings appear for a missing
              key, and debug tracing is chosen before an interview (REA-50). */}
          <DebugTracingSettings />
        </div>
      ) : (
        <>
          <button
            type="button"
            className="link"
            onClick={() => {
              setHash('')
              setView({ kind: 'setup' })
            }}
          >
            New interview
          </button>
          {showSettings && settings}
          <ChatView
            sessionId={view.sessionId}
            onConfigureKey={() => {
              setShowSettings(true)
            }}
          />
        </>
      )}
    </main>
  )
}
