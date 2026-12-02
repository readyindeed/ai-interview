// Display text for phases and exit reasons (M02 D1, D2). Kept apart from the
// components so the stepper, the phase notice and the completed view say the
// same thing. Exit reasons describe how a phase ended, never how well the
// candidate did: completion is not competence (D2).

import type { ExitReason, InterviewPhase, Phase } from '../api/interview'

export const PHASE_LABELS: Record<InterviewPhase, string> = {
  problem_introduction: 'Problem introduction',
  requirements_clarification: 'Requirements clarification',
  capacity_estimation: 'Capacity estimation',
  high_level_design: 'High-level design',
  deep_dive: 'Deep dive',
  tradeoffs_wrapup: 'Trade-offs and wrap-up',
}

export function phaseLabel(phase: Phase): string {
  return phase === 'completed' ? 'Completed' : PHASE_LABELS[phase]
}

export const EXIT_REASON_TEXT: Record<ExitReason, string> = {
  coverage_met: 'its checklist was covered',
  candidate_request: 'moved on at your request',
  turn_limit: 'the phase turn limit was reached',
  early_finish: 'ended by Finish',
}
