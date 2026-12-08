// Client-side canvas checks that mirror M04 D5.
//
// They exist so the candidate sees a problem while editing, next to the field,
// instead of after a save. The server stays the authority: it runs the same
// rules again (backend/app/canvas/schemas.py) and answers 422 when they fail.
//
// Lengths are counted like the server counts them: in Unicode code points
// after NFC normalisation. A JavaScript string's `length` counts UTF-16 units,
// so an emoji would count as 2 there.

import type { ComponentNode, ConnectionEdge } from './model'

export const MAX_NODES = 100
export const MAX_EDGES = 200
export const MAX_ATTRIBUTES = 8
export const MAX_LABEL = 60
export const MAX_DESCRIPTION = 280
export const MAX_ATTRIBUTE_VALUE = 100
export const MAX_ATTRIBUTE_KEY = 32

const ATTRIBUTE_KEY = /^[a-z][a-z0-9_]{0,31}$/
const LINE_BREAK = /[\n\r\u2028\u2029]/
const LINE_BREAK_EXCEPT_LF = /[\r\u2028\u2029]/
const CONTROL = /\p{Cc}/u
// With the `u` flag a lone surrogate is one "character" of category Cs; a
// valid pair is one astral character and does not match.
const LONE_SURROGATE = /\p{Cs}/u

export interface CanvasIssue {
  /** The node or edge ID, or `null` for a canvas-wide limit. */
  elementId: string | null
  /** `label`, `description`, `attributes[2].key`, `kind`, ... */
  field: string
  code: string
  /** Fixed text for the candidate; never repeats what they typed. */
  message: string
}

const MESSAGES: Record<string, string> = {
  required: 'Required.',
  too_long: 'Too long.',
  newline_not_allowed: 'Line breaks are not allowed here.',
  control_character: 'Control characters (such as tabs) are not allowed.',
  invalid_character: 'Contains an invalid character.',
  too_many_attributes: `At most ${String(MAX_ATTRIBUTES)} attributes.`,
  invalid_attribute_key:
    'Keys start with a-z and use only a-z, 0-9 and _ (at most 32).',
  duplicate_attribute_key: 'This key is already used.',
  self_loop: 'A connection cannot start and end at the same component.',
  duplicate_edge:
    'These components already have a connection of this kind in this direction.',
  unknown_node_ref: 'This connection points to a missing component.',
  too_many_nodes: `At most ${String(MAX_NODES)} components.`,
  too_many_edges: `At most ${String(MAX_EDGES)} connections.`,
}

/** The fixed text for an issue code, or `null` for a code this client does not know. */
export function issueMessage(code: string): string | null {
  return Object.hasOwn(MESSAGES, code) ? MESSAGES[code] : null
}

/** Length as the server counts it (code points after NFC). */
export function textLength(value: string): number {
  // `Array.from` splits a string by code point, which is what the server
  // counts (not by grapheme: a flag emoji is two characters for both sides).
  return Array.from(value.normalize('NFC')).length
}

/** The code of the first problem with one text value, or `null`. */
function textProblem(
  value: string,
  max: number,
  { required, multiLine }: { required: boolean; multiLine: boolean },
): string | null {
  if (value === '') return required ? 'required' : null
  if (textLength(value) > max) return 'too_long'
  if ((multiLine ? LINE_BREAK_EXCEPT_LF : LINE_BREAK).test(value)) {
    return 'newline_not_allowed'
  }
  // "\n" is a control character too; it was allowed above for descriptions.
  if (CONTROL.test(multiLine ? value.replaceAll('\n', '') : value)) {
    return 'control_character'
  }
  if (LONE_SURROGATE.test(value)) return 'invalid_character'
  return null
}

export function checkCanvas(
  nodes: readonly ComponentNode[],
  edges: readonly ConnectionEdge[],
): CanvasIssue[] {
  const issues: CanvasIssue[] = []
  const add = (elementId: string | null, field: string, code: string) => {
    issues.push({ elementId, field, code, message: MESSAGES[code] ?? code })
  }

  if (nodes.length > MAX_NODES) add(null, 'nodes', 'too_many_nodes')
  if (edges.length > MAX_EDGES) add(null, 'edges', 'too_many_edges')

  for (const node of nodes) {
    const { label, description, attributes } = node.data
    const labelProblem = textProblem(label, MAX_LABEL, {
      required: true,
      multiLine: false,
    })
    if (labelProblem) add(node.id, 'label', labelProblem)
    const descriptionProblem = textProblem(description, MAX_DESCRIPTION, {
      required: false,
      multiLine: true,
    })
    if (descriptionProblem) add(node.id, 'description', descriptionProblem)

    if (attributes.length > MAX_ATTRIBUTES) {
      add(node.id, 'attributes', 'too_many_attributes')
    }
    const seen = new Set<string>()
    attributes.forEach(({ key, value }, index) => {
      const at = `attributes[${String(index)}]`
      if (!ATTRIBUTE_KEY.test(key)) {
        add(node.id, `${at}.key`, 'invalid_attribute_key')
      } else if (seen.has(key)) {
        add(node.id, `${at}.key`, 'duplicate_attribute_key')
      }
      seen.add(key)
      const valueProblem = textProblem(value, MAX_ATTRIBUTE_VALUE, {
        required: true,
        multiLine: false,
      })
      if (valueProblem) add(node.id, `${at}.value`, valueProblem)
    })
  }

  const nodeIds = new Set(nodes.map((node) => node.id))
  const connections = new Set<string>()
  for (const edge of edges) {
    const kind = edge.data?.kind ?? 'sync_request'
    for (const end of ['source', 'target'] as const) {
      if (!nodeIds.has(edge[end])) add(edge.id, end, 'unknown_node_ref')
    }
    const connection = `${edge.source}\u0000${edge.target}\u0000${kind}`
    if (edge.source === edge.target) {
      add(edge.id, 'source', 'self_loop')
    } else if (connections.has(connection)) {
      add(edge.id, 'kind', 'duplicate_edge')
    }
    connections.add(connection)
    const labelProblem = textProblem(edge.data?.label ?? '', MAX_LABEL, {
      required: false,
      multiLine: false,
    })
    if (labelProblem) add(edge.id, 'label', labelProblem)
  }
  return issues
}
