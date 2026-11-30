import { useCallback, useEffect, useRef, useState } from 'react'
import { getHealth, getReadiness } from '../api/http'

type CheckState = 'loading' | 'ok' | 'unavailable'

interface StatusState {
  api: CheckState
  database: CheckState
}

const LOADING: StatusState = { api: 'loading', database: 'loading' }

const LABELS: Record<CheckState, string> = {
  loading: 'Loading',
  ok: 'OK',
  unavailable: 'Unavailable',
}

// Each check turns every failure (HTTP error, network error, timeout or an
// unexpected body) into 'unavailable'. The page only needs to know whether the
// service works; details belong in the backend logs.

async function checkApi(): Promise<CheckState> {
  try {
    await getHealth()
    return 'ok'
  } catch {
    return 'unavailable'
  }
}

async function checkDatabase(): Promise<CheckState> {
  try {
    // A 503 `not_ready` answer makes getReadiness throw, so it lands in catch.
    const body = await getReadiness()
    return body.status === 'ready' ? 'ok' : 'unavailable'
  } catch {
    return 'unavailable'
  }
}

function Indicator({ label, state }: { label: string; state: CheckState }) {
  return (
    <div className="indicator" role="group" aria-label={label}>
      <span className="indicator-label">{label}</span>
      <span className="indicator-state" data-state={state}>
        {LABELS[state]}
      </span>
    </div>
  )
}

/**
 * The API and database checks (REA-14), shown as a small bar above the
 * interview views. "Check again" runs both checks once more.
 */
export default function ServiceStatus() {
  const [status, setStatus] = useState<StatusState>(LOADING)

  // Counts check runs. A run applies its result only if it is still the latest
  // one, so a slow earlier run can never overwrite a newer result. This also
  // covers React StrictMode, which runs the mount effect twice in development.
  const latestRun = useRef(0)

  // Starts both checks at once. Each one updates only its own indicator as
  // soon as it finishes, so a slow /api/ready does not hold back the API
  // result. The functional `setStatus(prev => ...)` form is needed because the
  // two updates arrive at different times: each must keep the other's latest
  // value, not the value from when the run started.
  const runChecks = useCallback(() => {
    latestRun.current += 1
    const run = latestRun.current

    function apply(key: keyof StatusState, state: CheckState) {
      if (run === latestRun.current) {
        setStatus((prev) => ({ ...prev, [key]: state }))
      }
    }

    void checkApi().then((state) => {
      apply('api', state)
    })
    void checkDatabase().then((state) => {
      apply('database', state)
    })
  }, [])

  // Check once on mount. There is no polling loop; Retry checks again.
  useEffect(() => {
    runChecks()
  }, [runChecks])

  function handleRetry() {
    setStatus(LOADING)
    runChecks()
  }

  const checking = status.api === 'loading' || status.database === 'loading'

  return (
    <section className="service-status" aria-label="Service status">
      <Indicator label="API" state={status.api} />
      <Indicator label="Database" state={status.database} />
      <button type="button" onClick={handleRetry} disabled={checking}>
        Check again
      </button>
    </section>
  )
}
