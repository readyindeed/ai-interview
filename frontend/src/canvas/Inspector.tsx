// Edits the selected node (label, description, attributes) or edge (kind,
// label). The input `maxLength` values are the D5 limits. The browser counts
// them in UTF-16 units, so a label full of emoji stops earlier than the
// server would; it is never longer. The exact rules (characters after NFC,
// line breaks, control characters) are checked in validation.ts and shown
// next to the field.
//
// Read-only (a Completed session): the same information as plain text, with
// no inputs at all.

import { useId } from 'react'
import {
  type Attribute,
  type ComponentData,
  type ComponentNode,
  type ConnectionData,
  type ConnectionEdge,
  EDGE_KINDS,
  EDGE_KIND_LABELS,
  type EdgeKind,
  NODE_TYPE_LABELS,
} from './model'
import {
  type CanvasIssue,
  MAX_ATTRIBUTE_KEY,
  MAX_ATTRIBUTE_VALUE,
  MAX_ATTRIBUTES,
  MAX_DESCRIPTION,
  MAX_LABEL,
} from './validation'

interface Props {
  node: ComponentNode | null
  edge: ConnectionEdge | null
  /** The issues of the selected element only. */
  issues: readonly CanvasIssue[]
  readOnly: boolean
  onNodeChange: (id: string, patch: Partial<ComponentData>) => void
  onEdgeChange: (id: string, patch: Partial<ConnectionData>) => void
}

function FieldIssues({
  issues,
  field,
}: {
  issues: readonly CanvasIssue[]
  field: string
}) {
  const own = issues.filter((issue) => issue.field === field)
  if (own.length === 0) return null
  return (
    <ul className="field-issues">
      {own.map((issue) => (
        <li key={issue.code}>{issue.message}</li>
      ))}
    </ul>
  )
}

export default function Inspector({
  node,
  edge,
  issues,
  readOnly,
  onNodeChange,
  onEdgeChange,
}: Props) {
  return (
    <aside className="inspector" aria-label="Inspector">
      {node !== null ? (
        <NodeFields
          node={node}
          issues={issues}
          readOnly={readOnly}
          onChange={(patch) => {
            onNodeChange(node.id, patch)
          }}
        />
      ) : edge !== null ? (
        <EdgeFields
          edge={edge}
          issues={issues}
          readOnly={readOnly}
          onChange={(patch) => {
            onEdgeChange(edge.id, patch)
          }}
        />
      ) : (
        <p className="hint">Select a component or connection to see it here.</p>
      )}
    </aside>
  )
}

function NodeFields({
  node,
  issues,
  readOnly,
  onChange,
}: {
  node: ComponentNode
  issues: readonly CanvasIssue[]
  readOnly: boolean
  onChange: (patch: Partial<ComponentData>) => void
}) {
  // `useId` gives ids that stay unique if two inspectors ever render.
  const id = useId()
  const { type, label, description, attributes } = node.data
  const title = `${NODE_TYPE_LABELS[type]} ${node.id}`

  if (readOnly) {
    return (
      <>
        <h3>{title}</h3>
        <dl>
          <dt>Label</dt>
          <dd>{label}</dd>
          {description !== '' && (
            <>
              <dt>Description</dt>
              <dd className="message-text">{description}</dd>
            </>
          )}
          {attributes.map(({ key, value }, index) => (
            <div key={index}>
              <dt>{key}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      </>
    )
  }

  const setAttributes = (next: Attribute[]) => {
    onChange({ attributes: next })
  }

  return (
    <>
      <h3>{title}</h3>
      <label htmlFor={`${id}-label`}>Label</label>
      <input
        id={`${id}-label`}
        value={label}
        maxLength={MAX_LABEL}
        onChange={(event) => {
          onChange({ label: event.target.value })
        }}
      />
      <FieldIssues issues={issues} field="label" />

      <label htmlFor={`${id}-description`}>Description</label>
      <textarea
        id={`${id}-description`}
        value={description}
        rows={3}
        maxLength={MAX_DESCRIPTION}
        onChange={(event) => {
          onChange({ description: event.target.value })
        }}
      />
      <FieldIssues issues={issues} field="description" />

      <fieldset className="attributes">
        <legend>Attributes</legend>
        {attributes.map(({ key, value }, index) => {
          const n = String(index + 1)
          const at = `attributes[${String(index)}]`
          return (
            // Rows have no ID of their own; the position is the identity, and
            // removing a row re-renders the rows after it with their values.
            <div className="attribute-row" key={index}>
              <input
                aria-label={`Attribute ${n} key`}
                placeholder="key"
                value={key}
                maxLength={MAX_ATTRIBUTE_KEY}
                onChange={(event) => {
                  setAttributes(
                    attributes.map((attribute, i) =>
                      i === index
                        ? { ...attribute, key: event.target.value }
                        : attribute,
                    ),
                  )
                }}
              />
              <input
                aria-label={`Attribute ${n} value`}
                placeholder="value"
                value={value}
                maxLength={MAX_ATTRIBUTE_VALUE}
                onChange={(event) => {
                  setAttributes(
                    attributes.map((attribute, i) =>
                      i === index
                        ? { ...attribute, value: event.target.value }
                        : attribute,
                    ),
                  )
                }}
              />
              <button
                type="button"
                aria-label={`Remove attribute ${n}`}
                onClick={() => {
                  setAttributes(attributes.filter((_, i) => i !== index))
                }}
              >
                Remove
              </button>
              <FieldIssues issues={issues} field={`${at}.key`} />
              <FieldIssues issues={issues} field={`${at}.value`} />
            </div>
          )
        })}
        <button
          type="button"
          disabled={attributes.length >= MAX_ATTRIBUTES}
          onClick={() => {
            setAttributes([...attributes, { key: '', value: '' }])
          }}
        >
          Add attribute
        </button>
        <FieldIssues issues={issues} field="attributes" />
      </fieldset>
    </>
  )
}

function EdgeFields({
  edge,
  issues,
  readOnly,
  onChange,
}: {
  edge: ConnectionEdge
  issues: readonly CanvasIssue[]
  readOnly: boolean
  onChange: (patch: Partial<ConnectionData>) => void
}) {
  const id = useId()
  const kind = edge.data?.kind ?? 'sync_request'
  const label = edge.data?.label ?? ''
  const title = `Connection ${edge.id}: ${edge.source} → ${edge.target}`

  if (readOnly) {
    return (
      <>
        <h3>{title}</h3>
        <dl>
          <dt>Kind</dt>
          <dd>{EDGE_KIND_LABELS[kind]}</dd>
          {label !== '' && (
            <>
              <dt>Label</dt>
              <dd>{label}</dd>
            </>
          )}
        </dl>
      </>
    )
  }

  return (
    <>
      <h3>{title}</h3>
      <label htmlFor={`${id}-kind`}>Kind</label>
      <select
        id={`${id}-kind`}
        value={kind}
        onChange={(event) => {
          onChange({ kind: event.target.value as EdgeKind })
        }}
      >
        {EDGE_KINDS.map((option) => (
          <option key={option} value={option}>
            {EDGE_KIND_LABELS[option]}
          </option>
        ))}
      </select>
      <FieldIssues issues={issues} field="kind" />
      <FieldIssues issues={issues} field="source" />

      <label htmlFor={`${id}-label`}>Label</label>
      <input
        id={`${id}-label`}
        value={label}
        maxLength={MAX_LABEL}
        onChange={(event) => {
          onChange({ label: event.target.value })
        }}
      />
      <FieldIssues issues={issues} field="label" />
    </>
  )
}
