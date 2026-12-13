import { useCallback, useEffect, useState } from 'react'
import {
  type ModelChoices,
  type ProviderStatus,
  type SessionStateView,
  getProviders,
} from './api/interview'
import CanvasPanel from './canvas/CanvasPanel'
import { useCanvasAutosave } from './canvas/useCanvasAutosave'
import ChatView from './components/ChatView'
import DebugTracingSettings from './components/DebugTracingSettings'
import LessonView from './components/LessonView'
import ProviderSettings from './components/ProviderSettings'
import ExecutionInspector, {
  type InspectorView,
} from './inspector/ExecutionInspector'
import ReportHistory from './reports/ReportHistory'
import ReportPage from './reports/ReportPage'
import ScenarioPicker from './components/ScenarioPicker'
import ServiceStatus from './components/ServiceStatus'
import SessionHistory from './components/SessionHistory'
import StartSession from './components/StartSession'

// No router (M00 D4): the current view is plain React state. "setup" picks the
// scenario and provider and lists past sessions (REA-88); "lesson" shows a
// scenario's read-only lesson (REA-83, not kept in the URL); "chat" runs one
// session; "report" shows its report (M06 A12).
type View =
  | { kind: 'setup' }
  | { kind: 'lesson'; scenarioId: string }
  | { kind: 'chat'; sessionId: string }
  | { kind: 'report'; sessionId: string }

// The open session's id is also kept in the URL hash, so reloading the page
// returns to the same view: `#/session/<id>` for the chat and
// `#/session/<id>/report` for its report. Only a well-formed UUID is accepted.
const SESSION_HASH =
  /^#\/session\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(\/report)?$/

function viewFromHash(): View {
  const match = SESSION_HASH.exec(window.location.hash)
  if (match === null) return { kind: 'setup' }
  return match[2] === '/report'
    ? { kind: 'report', sessionId: match[1] }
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
  // M07 D7: per-profile models picked in the settings view, per provider.
  const [modelChoices, setModelChoices] = useState<ModelChoices>({})
  const [providersError, setProvidersError] = useState<string | null>(null)
  // In the chat view the settings are hidden until a configure_key error asks for them.
  const [showSettings, setShowSettings] = useState(false)
  // The chat reports the committed session status. The canvas is editable
  // only while the session is active or paused: read-only once completed,
  // and until the status is known (M04 D8 locks editing after completion).
  const [sessionStatus, setSessionStatus] = useState<
    SessionStateView['status'] | null
  >(null)
  const canvasEditable =
    sessionStatus === 'active' || sessionStatus === 'paused'
  // The canvas draft of the open session: loaded, autosaved and flushed
  // before each turn (M04 D9, D10). It lives here because both the canvas
  // panel and the chat's composer use it.
  const canvas = useCanvasAutosave(view.kind === 'chat' ? view.sessionId : null)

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

  const openChat = (sessionId: string) => {
    setHash(`#/session/${sessionId}`)
    setView({ kind: 'chat', sessionId })
  }
  const openReport = (sessionId: string) => {
    setHash(`#/session/${sessionId}/report`)
    setSessionStatus(null)
    setView({ kind: 'report', sessionId })
  }
  // The Execution Inspector (REA-93) is an overlay, not a view: while it is
  // open the current view stays mounted and is only hidden. Unmounting the
  // chat would abort a running turn (ChatView's cleanup) and dispose the canvas
  // autosave with its unsaved draft. Not kept in the URL.
  const [inspecting, setInspecting] = useState<InspectorView | null>(null)
  const openInspector = (start: InspectorView) => {
    setInspecting(start)
  }
  const newInterview = (
    <button
      type="button"
      className="link"
      onClick={() => {
        setHash('')
        setSessionStatus(null)
        setView({ kind: 'setup' })
      }}
    >
      New interview
    </button>
  )

  const settings = (
    <>
      {providersError !== null && <p role="alert">{providersError}</p>}
      <ProviderSettings
        providers={providers}
        onChanged={loadProviders}
        choices={modelChoices}
        onChoicesChange={(provider, next) => {
          // The functional update keeps the other provider's choices.
          setModelChoices((all) => ({ ...all, [provider]: next }))
        }}
      />
    </>
  )

  return (
    <main className={view.kind === 'chat' ? 'app app-wide' : 'app'}>
      <header className="app-header">
        <h1>AI Interview Platform</h1>
        <ServiceStatus />
      </header>

      {inspecting !== null && (
        <ExecutionInspector
          initial={inspecting}
          onClose={() => {
            setInspecting(null)
          }}
        />
      )}
      {/* Hidden, not unmounted, while the inspector is open (see above). */}
      <div className="view" hidden={inspecting !== null}>
        {view.kind === 'setup' ? (
          <div className="setup">
            <ScenarioPicker
              selectedId={scenarioId}
              onSelect={setScenarioId}
              onOpenLesson={(id) => {
                setView({ kind: 'lesson', scenarioId: id })
              }}
            />
            {settings}
            <StartSession
              scenarioId={scenarioId}
              providers={providers}
              choices={modelChoices}
              onStarted={openChat}
            />
            <ReportHistory scenarioId={scenarioId} onOpen={openReport} />
            {/* Every past session, through the existing hash links (M07 A11). */}
            <SessionHistory
              onOpenSession={openChat}
              onOpenReport={openReport}
              onInspect={(sessionId) => {
                openInspector({ kind: 'session', sessionId })
              }}
            />
            <p>
              <button
                type="button"
                className="link"
                onClick={() => {
                  openInspector({ kind: 'list' })
                }}
              >
                Open execution inspector
              </button>
            </p>
            {/* Setup view only: the chat view's settings appear for a missing
              key, and debug tracing is chosen before an interview (REA-50). */}
            <DebugTracingSettings />
          </div>
        ) : view.kind === 'lesson' ? (
          <LessonView
            key={view.scenarioId}
            scenarioId={view.scenarioId}
            onBack={() => {
              setView({ kind: 'setup' })
            }}
          />
        ) : view.kind === 'report' ? (
          <>
            {newInterview}{' '}
            <button
              type="button"
              className="link"
              onClick={() => {
                openChat(view.sessionId)
              }}
            >
              Back to interview
            </button>
            <ReportPage key={view.sessionId} sessionId={view.sessionId} />
          </>
        ) : (
          <>
            {newInterview}{' '}
            <button
              type="button"
              className="link"
              onClick={() => {
                openInspector({ kind: 'session', sessionId: view.sessionId })
              }}
            >
              Inspect executions
            </button>
            {showSettings && settings}
            {/* Chat and canvas side by side (stacked on narrow screens). */}
            <div className="workspace">
              <ChatView
                sessionId={view.sessionId}
                onConfigureKey={() => {
                  setShowSettings(true)
                }}
                onStatusChange={setSessionStatus}
                flushCanvas={canvas.flush}
                canvasBlockReason={canvas.blockReason}
                onCanvasOutOfSync={canvas.markOutOfSync}
                onOpenReport={() => {
                  openReport(view.sessionId)
                }}
              />
              <CanvasPanel autosave={canvas} readOnly={!canvasEditable} />
            </div>
          </>
        )}
      </div>
    </main>
  )
}
