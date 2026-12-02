import type { PhaseView } from '../api/interview'
import { PHASE_LABELS } from './phaseLabels'

const STATE_TEXT: Record<PhaseView['state'], string> = {
  done: 'done',
  current: 'current',
  pending: 'not started',
}

interface Props {
  /** `SessionStateView.phases`: the committed state, never a guess (D12). */
  phases: PhaseView[]
}

/**
 * The six interview phases, each `pending`, `current` or `done`. It shows no
 * checklist items and no counts during the interview (REA-38).
 *
 * `aria-current="step"` tells a screen reader which step is the current one;
 * the state is also written out in text, so it never depends on colour.
 */
export default function PhaseStepper({ phases }: Props) {
  return (
    <nav className="stepper" aria-label="Interview phases">
      <ol>
        {phases.map((phase) => (
          <li
            key={phase.id}
            data-state={phase.state}
            aria-current={phase.state === 'current' ? 'step' : undefined}
          >
            {PHASE_LABELS[phase.id]}{' '}
            <span className="stepper-state">({STATE_TEXT[phase.state]})</span>
          </li>
        ))}
      </ol>
    </nav>
  )
}
