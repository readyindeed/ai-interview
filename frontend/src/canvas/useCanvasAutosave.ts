// The page's handle on the canvas draft: load, autosave, flush (M04 D9, T06).
//
// It replaces T05's temporary Save button. The hook lives in `App`, above both
// the canvas panel and the chat: the panel shows the status and the conflict
// banner, and the chat's composer calls `flush()` before it submits a turn, so
// the turn carries the version the candidate saw saved (D10).
//
// The saving rules are in autosave.ts (`CanvasSaver`); this file connects
// them to React and the browser:
//
// * One `CanvasSaver` per loaded draft. The effect that loads it also disposes
//   it in its cleanup (session change, unmount). In development React runs
//   effects twice (StrictMode); because each run owns the saver it created,
//   the second run never uses a disposed one.
// * `useSyncExternalStore` re-renders when the saver's snapshot changes. It
//   is React's hook for reading state that lives outside React.
// * `pagehide` (and the cleanup) send unsaved work with `keepalive`, best
//   effort, when the body is at most 60 KiB.
//
// The hook calls only the `/canvas` routes: saving never triggers inference.

import { useCallback, useEffect, useState, useSyncExternalStore } from 'react'
import { getCanvas, keepaliveBody, putCanvas, sendKeepalive } from './api'
import {
  CanvasSaver,
  FlushError,
  type SaveProblem,
  type SaverSnapshot,
} from './autosave'
import type { CanvasDocument } from './model'
import type { CanvasIssue } from './validation'

export type CanvasLoad =
  /** No session (the setup view). */
  | { kind: 'idle' }
  | { kind: 'loading' }
  | { kind: 'failed' }
  /** `editorKey` changes when the editor must start again from `initial`. */
  | { kind: 'ready'; initial: CanvasDocument; editorKey: number }

export interface CanvasAutosave {
  load: CanvasLoad
  /** `null` until a draft is loaded. */
  snapshot: SaverSnapshot | null
  /** For the editor's `onChange`. */
  edit: (document: CanvasDocument, issues: CanvasIssue[]) => void
  /** Saves now; resolves the saved version or rejects with a `FlushError`. */
  flush: () => Promise<number>
  /** The conflict banner's "Load latest". */
  loadLatest: () => void
  /** The conflict banner's "Overwrite". */
  overwrite: () => void
  /** The last "Load latest" failed (the GET did not answer). */
  loadLatestFailed: boolean
  /** "Load the canvas again" after a failed load. */
  retryLoad: () => void
  /** A turn was refused with `canvas_out_of_sync` after its resubmit. */
  markOutOfSync: (serverVersion: number | null) => void
  /** Why a turn cannot be sent now, written for the candidate; else `null`. */
  blockReason: string | null
}

/** What the load effect produced, for which session and which attempt. */
type Loaded =
  | { sessionId: string; attempt: number; kind: 'failed' }
  | {
      sessionId: string
      attempt: number
      kind: 'ready'
      saver: CanvasSaver
      initial: CanvasDocument
      editorKey: number
    }

/** Send the unsaved canvas with `keepalive`, if there is any and it fits. */
function sendUnsaved(saver: CanvasSaver, sessionId: string): void {
  saver.keepalive((version, document) => {
    const body = keepaliveBody(document)
    if (body === null) return false
    sendKeepalive(sessionId, version, body)
    return true
  })
}

const NO_SUBSCRIPTION = () => () => undefined

function problemReason(problem: SaveProblem | null): string {
  if (problem?.kind === 'too_large') {
    return 'The canvas is too large to save. Make it smaller before you send.'
  }
  if (problem?.kind === 'rejected') {
    return 'The canvas could not be saved. Edit it to try again before you send.'
  }
  return 'Fix the problems on the canvas before you send.'
}

export function useCanvasAutosave(sessionId: string | null): CanvasAutosave {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  // Bumped by "Load the canvas again" to run the load effect once more.
  const [attempt, setAttempt] = useState(0)
  // The saver whose last "Load latest" failed. Tied to the saver, so a new
  // session or load never shows an old failure.
  const [loadLatestFailedFor, setLoadLatestFailedFor] =
    useState<CanvasSaver | null>(null)

  useEffect(() => {
    if (sessionId === null) return
    // `ignore` drops a late answer after the session changed or the page went
    // away; `created` is the saver this run made, disposed by this cleanup.
    let ignore = false
    let created: CanvasSaver | null = null
    getCanvas(sessionId).then(
      (draft) => {
        if (ignore) return
        created = new CanvasSaver({
          api: {
            put: (version, document, signal) =>
              putCanvas(sessionId, version, document, signal),
            get: () => getCanvas(sessionId),
          },
          version: draft.version,
          document: draft.document,
        })
        setLoaded({
          sessionId,
          attempt,
          kind: 'ready',
          saver: created,
          initial: draft.document,
          editorKey: 0,
        })
      },
      () => {
        if (!ignore) setLoaded({ sessionId, attempt, kind: 'failed' })
      },
    )
    return () => {
      ignore = true
      if (created !== null) {
        sendUnsaved(created, sessionId)
        created.dispose()
      }
    }
  }, [sessionId, attempt])

  // The answer of an earlier session or attempt is not shown: until the
  // current one arrives, the canvas is loading. Deriving this here avoids
  // setting state at the start of the effect.
  const current =
    sessionId !== null &&
    loaded?.sessionId === sessionId &&
    loaded.attempt === attempt
      ? loaded
      : null
  const saver = current?.kind === 'ready' ? current.saver : null

  useEffect(() => {
    if (saver === null || sessionId === null) return
    const onPageHide = () => {
      sendUnsaved(saver, sessionId)
    }
    window.addEventListener('pagehide', onPageHide)
    return () => {
      window.removeEventListener('pagehide', onPageHide)
    }
  }, [saver, sessionId])

  const subscribe = useCallback(
    (listener: () => void) =>
      saver === null ? NO_SUBSCRIPTION() : saver.subscribe(listener),
    [saver],
  )
  const snapshot = useSyncExternalStore(
    subscribe,
    () => saver?.snapshot ?? null,
  )

  const edit = useCallback(
    (document: CanvasDocument, issues: CanvasIssue[]) => {
      saver?.edit(document, issues.length)
    },
    [saver],
  )

  const flush = useCallback(
    () =>
      saver === null
        ? Promise.reject(new FlushError('not_loaded'))
        : saver.flush(),
    [saver],
  )

  const loadLatest = useCallback(() => {
    if (saver === null) return
    void saver.loadLatest().then((draft) => {
      setLoadLatestFailedFor(draft === null ? saver : null)
      if (draft === null) return
      // A new editor key: the editor reads `initial` only when it mounts.
      setLoaded((previous) =>
        previous?.kind === 'ready' && previous.saver === saver
          ? {
              ...previous,
              initial: draft.document,
              editorKey: previous.editorKey + 1,
            }
          : previous,
      )
    })
  }, [saver])

  const overwrite = useCallback(() => {
    setLoadLatestFailedFor(null)
    saver?.overwrite()
  }, [saver])

  const retryLoad = useCallback(() => {
    setAttempt((n) => n + 1)
  }, [])

  const markOutOfSync = useCallback(
    (serverVersion: number | null) => {
      saver?.markOutOfSync(serverVersion)
    },
    [saver],
  )

  let load: CanvasLoad
  if (sessionId === null) load = { kind: 'idle' }
  else if (current === null) load = { kind: 'loading' }
  else if (current.kind === 'failed') load = { kind: 'failed' }
  else {
    load = {
      kind: 'ready',
      initial: current.initial,
      editorKey: current.editorKey,
    }
  }

  let blockReason: string | null = null
  if (load.kind === 'loading') {
    blockReason = 'The canvas is still loading.'
  } else if (load.kind === 'failed') {
    blockReason =
      'The canvas could not be loaded. Load it again before you send.'
  } else if (snapshot !== null && !snapshot.completed) {
    if (snapshot.status === 'conflict') {
      blockReason =
        'The canvas was changed somewhere else. Load the latest canvas or overwrite it before you send.'
    } else if (snapshot.status === 'invalid') {
      blockReason = problemReason(snapshot.problem)
    }
  }

  return {
    load,
    snapshot,
    edit,
    flush,
    loadLatest,
    overwrite,
    loadLatestFailed: saver !== null && loadLatestFailedFor === saver,
    retryLoad,
    markOutOfSync,
    blockReason,
  }
}
