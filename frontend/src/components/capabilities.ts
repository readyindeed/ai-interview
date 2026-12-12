// What the settings view says about a model's capabilities (M07 D4, D5; REA-77).
import type {
  Capability,
  CapabilityStatus,
  DiscoveredModel,
  ModelProfile,
} from '../api/interview'

/** What any profile's model needs (D5); the other capabilities are optional. */
const REQUIRED: readonly Capability[] = [
  'structured_output',
  'tool_calling',
  'tools_with_structured_output',
  'streaming',
]

/** Worst first, as the backend's settings status. */
const SEVERITY: readonly CapabilityStatus[] = [
  'known_incompatible',
  'unknown',
  'unverified',
  'verified',
]

export const PROFILES: readonly ModelProfile[] = ['fast', 'balanced', 'quality']

export const PROFILE_NAMES: Record<ModelProfile, string> = {
  fast: 'Fast',
  balanced: 'Balanced',
  quality: 'Quality',
}

/** The badge of a discovered model, or `null` when nothing was checked (fake mode). */
export function modelBadge(model: DiscoveredModel): CapabilityStatus | null {
  const statuses = REQUIRED.map((c) => model.capabilities[c]).filter(
    (s): s is CapabilityStatus => s !== undefined,
  )
  return SEVERITY.find((s) => statuses.includes(s)) ?? null
}

/** The warning under a provider's default model, or `null` when there is none. */
export function capabilityWarning(
  status: CapabilityStatus | null,
): string | null {
  switch (status) {
    case 'unverified':
      return "The model's capability is unverified: structured output or tool calling may not work."
    case 'unknown':
      return "The model's capability is unknown: no source says it supports structured output, tool calling or streaming, so it may not work."
    case 'known_incompatible':
      return 'The provider reports that this model cannot be used for an interview.'
    default:
      return null
  }
}
