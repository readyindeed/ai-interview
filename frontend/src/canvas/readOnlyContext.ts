import { createContext } from 'react'

// React Flow renders the custom node and edge components itself, so the
// editor cannot pass them a `readOnly` prop. A context carries it instead:
// every component below the editor's provider reads the same value.
export const ReadOnlyContext = createContext(false)

// The IDs of the nodes and edges the server refused in the last save (422),
// so their views can be marked. Empty when there is no such refusal.
export const IssueIdsContext = createContext<ReadonlySet<string>>(new Set())
