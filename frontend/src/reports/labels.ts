// Display text for reports (M06 D3, D4). Kept apart from the components so the
// progress view, the report and the history say the same thing.

import type { CoverageStatus, CriterionStatus, PhaseScore } from './api'

const STATUS_TEXT: Record<Exclude<CriterionStatus, 'scored'>, string> = {
  // D3: the interview reached the phase and the candidate never addressed it.
  not_addressed: 'Not addressed (counts as 0)',
  // D3: the evidence supports no score; excluded from the score (D4).
  insufficient_evidence: 'Not enough evidence to judge',
}

export function criterionStatusText(
  status: CriterionStatus,
  score: number | null,
): string {
  if (status === 'scored') return `Score ${String(score)} of 4`
  return STATUS_TEXT[status]
}

export const NOT_ENOUGH_EVIDENCE = 'Not enough evidence'

/**
 * A stored score (`"55.55"`, 2 decimals, D4) with 1 decimal, rounded half-up.
 * Integer arithmetic on the string: a float would round `55.55` down.
 */
export function formatScore(score: string | null): string {
  if (score === null) return NOT_ENOUGH_EVIDENCE
  // Group 2 is always a string: empty when there is no fraction.
  const match = /^(\d+)(?:\.(?=\d))?(\d{0,2})$/.exec(score)
  if (match === null) return score
  const hundredths = Number(match[1]) * 100 + Number(match[2].padEnd(2, '0'))
  const tenths = Math.floor((hundredths + 5) / 10)
  return `${String(Math.floor(tenths / 10))}.${String(tenths % 10)}`
}

export function phaseScoreText(phase: PhaseScore | undefined): string {
  if (phase === undefined) return NOT_ENOUGH_EVIDENCE
  if (phase.reason === 'no_criteria') return 'No criteria in this phase'
  return formatScore(phase.score)
}

/**
 * A phase's active time (REA-144), in whole seconds rounded down: `45 s`,
 * `7 min 31 s`. `null` means it was not recorded (a session from before the
 * column existed), so it reads "unknown", never zero.
 */
export function formatActiveTime(ms: number | null): string {
  if (ms === null) return 'unknown'
  const seconds = Math.floor(ms / 1000)
  if (seconds < 60) return `${String(seconds)} s`
  return `${String(Math.floor(seconds / 60))} min ${String(seconds % 60)} s`
}

export const COVERAGE_TEXT: Record<CoverageStatus, string> = {
  met: 'met',
  partial: 'partly met',
  not_met: 'not met',
}

export function speakerOf(role: string): string {
  return role === 'candidate' ? 'You said' : 'The interviewer said'
}
