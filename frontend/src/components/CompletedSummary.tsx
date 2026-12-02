import type { SessionStateView } from '../api/interview'
import { EXIT_REASON_TEXT, PHASE_LABELS } from './phaseLabels'

interface Props {
  state: SessionStateView
}

/**
 * How a completed interview ended (D2): the completion kind and each phase's
 * exit reason. It is not a score, and it says so. Unmet checklist items are
 * not listed: `SessionStateView` does not carry them (out of scope, REA-38).
 */
export default function CompletedSummary({ state }: Props) {
  return (
    <section className="completed" aria-labelledby="completed-title">
      <h2 id="completed-title">Interview completed</h2>
      <p>
        {state.completion_kind === 'full'
          ? 'You reached the end of the interview.'
          : 'You finished the interview early.'}
      </p>
      <ul>
        {state.phases.map((phase) => (
          <li key={phase.id}>
            {PHASE_LABELS[phase.id]}:{' '}
            {phase.exit_reason === null
              ? 'not reached'
              : EXIT_REASON_TEXT[phase.exit_reason]}
          </li>
        ))}
      </ul>
      <p>
        Completing the interview, or any phase of it, is not a score. It only
        says how the interview ended.
      </p>
      {/* M06 adds reports. Until then the button does nothing: no route, no request. */}
      <button type="button" disabled>
        Report (available later)
      </button>
    </section>
  )
}
