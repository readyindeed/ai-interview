import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { PhaseView } from '../api/interview'
import PhaseStepper from './PhaseStepper'

const PHASES: PhaseView[] = [
  {
    id: 'problem_introduction',
    state: 'done',
    exit_reason: 'candidate_request',
  },
  { id: 'requirements_clarification', state: 'current', exit_reason: null },
  { id: 'capacity_estimation', state: 'pending', exit_reason: null },
  { id: 'high_level_design', state: 'pending', exit_reason: null },
  { id: 'deep_dive', state: 'pending', exit_reason: null },
  { id: 'tradeoffs_wrapup', state: 'pending', exit_reason: null },
]

describe('PhaseStepper', () => {
  it('lists the six phases in order with their state', () => {
    render(<PhaseStepper phases={PHASES} />)
    const nav = screen.getByRole('navigation', { name: 'Interview phases' })
    const items = within(nav).getAllByRole('listitem')
    expect(items.map((item) => item.textContent)).toEqual([
      'Problem introduction (done)',
      'Requirements clarification (current)',
      'Capacity estimation (not started)',
      'High-level design (not started)',
      'Deep dive (not started)',
      'Trade-offs and wrap-up (not started)',
    ])
    expect(items.map((item) => item.dataset.state)).toEqual([
      'done',
      'current',
      'pending',
      'pending',
      'pending',
      'pending',
    ])
  })

  it('marks only the current phase as the current step', () => {
    render(<PhaseStepper phases={PHASES} />)
    const current = screen
      .getAllByRole('listitem')
      .filter((item) => item.getAttribute('aria-current') === 'step')
    expect(current).toHaveLength(1)
    expect(current[0].textContent).toContain('Requirements clarification')
  })

  it('has no current step once every phase is done or pending', () => {
    const finished = PHASES.map((phase) =>
      phase.state === 'current'
        ? {
            ...phase,
            state: 'done' as const,
            exit_reason: 'early_finish' as const,
          }
        : phase,
    )
    render(<PhaseStepper phases={finished} />)
    expect(
      screen
        .getAllByRole('listitem')
        .some((item) => item.hasAttribute('aria-current')),
    ).toBe(false)
  })

  it('shows no checklist items or counts (D12: the stepper only)', () => {
    render(<PhaseStepper phases={PHASES} />)
    const nav = screen.getByRole('navigation', { name: 'Interview phases' })
    expect(nav.textContent).not.toMatch(/\d/)
  })
})
