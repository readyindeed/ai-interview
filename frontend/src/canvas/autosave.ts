// Autosave for the canvas draft (M04 D9, T06).
//
// `CanvasSaver` is plain TypeScript, not React: it owns the timers, the one
// request in flight and the error states, so its rules can be tested with fake
// timers and without rendering anything. `useCanvasAutosave` wraps it for the
// page.
//
// The rules, in short:
//
// * Debounce: an edit saves 1000 ms after the last edit (trailing), and never
//   later than 5000 ms after the first unsaved edit (max wait), so continuous
//   editing still saves. The editor reports a node position once, when the
//   drag stops, so a drag is one edit.
// * Single flight: at most one PUT at a time. Edits made meanwhile wait; the
//   next PUT carries all of them and the version the previous PUT returned.
//   A newer edit never aborts the request in flight.
// * Errors: a network failure, a timeout or a 5xx is retried after 2, 4, 8,
//   16 s, then every 30 s ("Retrying"), with no attempt limit: the server is
//   local, so it saves by itself once the app is back (REA-132). 412 pauses
//   autosave until the candidate chooses "Load latest" or "Overwrite"
//   ("Conflict"). 422, 413 and other refusals keep the local canvas and wait
//   for the next edit ("Invalid"). 409 `session_completed` stops autosave for
//   good.
// * `flush()` saves now and resolves the saved version, for the turn submit
//   (D10). It rejects when the canvas cannot be saved, so the turn is not
//   sent with a canvas the candidate did not see saved.
//
// A lost answer: a PUT that timed out may still have been written. The next
// PUT then sends an old version and gets 412 for our own write. So after a
// lost answer (or a keepalive save) a 412 first reads the draft: if it holds
// exactly what we sent, the version is adopted and nothing is shown.
//
// Privacy: canvas content lives in memory only. Nothing here touches
// localStorage, sessionStorage or IndexedDB.

import { ApiError, type ErrorDetail } from '../api/http'
import { type CanvasDraft, versionFromEtag } from './api'
import type { CanvasDocument } from './model'
import { type CanvasIssue, issueMessage } from './validation'

export const DEBOUNCE_MS = 1000
export const MAX_WAIT_MS = 5000
const BACKOFF_START_MS = 2000
const BACKOFF_CAP_MS = 30_000

/** The wait before retry number `step` (0-based): 2, 4, 8, 16 s, then 30 s. */
export function backoffDelay(step: number): number {
  return Math.min(BACKOFF_START_MS * 2 ** step, BACKOFF_CAP_MS)
}

/** The status shown to the candidate (D9). */
export type SaveStatus =
  'saved' | 'saving' | 'unsaved' | 'retrying' | 'conflict' | 'invalid'

/** Why the status is `invalid`. */
export type SaveProblem =
  /** The editor's own checks found problems (validation.ts); nothing is sent. */
  | { kind: 'local'; count: number }
  /** 422 `invalid_canvas_graph`, with its details mapped to node and edge IDs. */
  | { kind: 'server'; issues: CanvasIssue[] }
  /** 413 `payload_too_large`. */
  | { kind: 'too_large' }
  /** Another refusal (404, 428, ...), with the server's message. */
  | { kind: 'rejected'; message: string }

export interface SaverSnapshot {
  status: SaveStatus
  /** The draft version of the last successful save (or the load). */
  version: number
  /** The candidate's canvas, saved or not. */
  document: CanvasDocument
  problem: SaveProblem | null
  /** In conflict: the server's version, which "Overwrite" sends as If-Match. */
  conflictVersion: number | null
  /** 409 `session_completed`: the editor is read-only, autosave has stopped. */
  completed: boolean
}

export type FlushReason =
  'conflict' | 'invalid' | 'unavailable' | 'completed' | 'not_loaded'

const FLUSH_MESSAGES: Record<FlushReason, string> = {
  conflict:
    'The canvas was changed somewhere else. Load the latest canvas or overwrite it, then send again.',
  invalid: 'The canvas has problems. Fix them, then send again.',
  unavailable:
    'The canvas could not be saved. Check that the app is running, then send again.',
  completed: 'The interview has ended.',
  not_loaded: 'The canvas is not loaded. Load it, then send again.',
}

/** Why `flush()` could not save; the message is written for the candidate. */
export class FlushError extends Error {
  readonly reason: FlushReason

  constructor(reason: FlushReason) {
    super(FLUSH_MESSAGES[reason])
    this.name = 'FlushError'
    this.reason = reason
  }
}

/** The two canvas calls the saver makes (api.ts, bound to one session). */
export interface SaverApi {
  put(
    version: number,
    document: CanvasDocument,
    signal: AbortSignal,
  ): Promise<number>
  get(): Promise<CanvasDraft>
}

interface Options {
  api: SaverApi
  /** The loaded draft. */
  version: number
  document: CanvasDocument
}

/**
 * `normal`: autosave runs. `conflict`: paused until Load latest or Overwrite.
 * `stopped`: refused (422, 413, ...), paused until the next edit.
 * `completed`: the session ended, nothing is saved any more.
 */
type Mode = 'normal' | 'conflict' | 'stopped' | 'completed'

interface Waiter {
  resolve: (version: number) => void
  reject: (error: FlushError) => void
}

/** A write whose outcome is unknown: its answer was lost, or it was a keepalive. */
interface Uncertain {
  gen: number
  document: CanvasDocument
}

type Timer = ReturnType<typeof setTimeout>

export class CanvasSaver {
  private readonly api: SaverApi
  private version: number
  private document: CanvasDocument
  // Each edit bumps `editGen`; a successful save records the generation it
  // sent in `savedGen`. Unsaved changes exist while they differ.
  private editGen = 0
  private savedGen = 0
  private localIssues = 0
  private mode: Mode = 'normal'
  private problem: SaveProblem | null = null
  private conflictVersion: number | null = null
  // The request in flight (a PUT, or the GET that checks a 412). One at a time.
  private inFlight: AbortController | null = null
  // A save came due while a request was in flight: run it right after.
  private queued = false
  private debounceTimer: Timer | null = null
  private maxWaitTimer: Timer | null = null
  private retryTimer: Timer | null = null
  private backoffStep = 0
  private uncertain: Uncertain[] = []
  private waiters: Waiter[] = []
  private disposed = false
  private listeners = new Set<() => void>()
  private current: SaverSnapshot

  constructor({ api, version, document }: Options) {
    this.api = api
    this.version = version
    this.document = document
    this.current = this.compute()
  }

  /** The current state. The same object until something changes. */
  get snapshot(): SaverSnapshot {
    return this.current
  }

  /** Called after every change of the snapshot; returns the unsubscribe. */
  subscribe(listener: () => void): () => void {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  /** The editor changed the canvas. `issueCount` is its own problem count. */
  edit(document: CanvasDocument, issueCount: number): void {
    if (this.disposed || this.mode === 'completed') return
    this.document = document
    this.editGen += 1
    this.localIssues = issueCount
    if (this.mode === 'stopped') {
      // A refusal waits for the next edit; this is it.
      this.mode = 'normal'
      this.problem = null
    }
    if (this.mode === 'conflict') {
      // Kept locally; the candidate decides what happens to it.
    } else if (issueCount > 0) {
      this.clearSaveTimers()
      this.rejectWaiters('invalid')
    } else if (this.retryTimer === null) {
      // While retrying, the edit joins the next attempt instead.
      this.schedule()
    }
    this.changed()
  }

  /**
   * Save now and resolve the saved version (D10: the turn sends it as
   * `canvas_version`). Rejects with a `FlushError` when the canvas cannot be
   * saved. While retrying it tries at once; a failure rejects and the backoff
   * goes on.
   */
  flush(): Promise<number> {
    if (this.disposed || this.mode === 'completed') {
      return Promise.reject(new FlushError('completed'))
    }
    if (this.mode === 'conflict') {
      return Promise.reject(new FlushError('conflict'))
    }
    if (this.mode === 'stopped' || this.localIssues > 0) {
      return Promise.reject(new FlushError('invalid'))
    }
    if (!this.dirty && this.inFlight === null) {
      return Promise.resolve(this.version)
    }
    return new Promise<number>((resolve, reject) => {
      this.waiters.push({ resolve, reject })
      // With a request in flight, the follow-up save starts when it ends.
      if (this.inFlight === null) this.save()
    })
  }

  /** "Overwrite" in a conflict: PUT the local canvas with the server's version. */
  overwrite(): void {
    if (this.mode !== 'conflict' || this.conflictVersion === null) return
    this.version = this.conflictVersion
    this.conflictVersion = null
    this.mode = 'normal'
    this.problem = null
    this.uncertain = []
    // Send even when the canvas did not change since the last save: the
    // point is to replace what the other writer saved.
    this.editGen += 1
    this.save()
  }

  /**
   * "Load latest": GET the draft and make it the local canvas. Resolves the
   * draft (the page shows it in a fresh editor), or `null` if the GET failed.
   */
  async loadLatest(): Promise<CanvasDraft | null> {
    if (this.disposed) return null
    let draft: CanvasDraft
    try {
      draft = await this.api.get()
    } catch {
      return null
    }
    // Read through a method: TypeScript would otherwise assume `disposed`
    // cannot change across the `await`, but `dispose()` may run meanwhile.
    if (this.isDisposed()) return null
    this.clearSaveTimers()
    this.clearRetry()
    this.inFlight?.abort()
    this.inFlight = null
    this.queued = false
    this.version = draft.version
    this.document = draft.document
    this.editGen += 1
    this.savedGen = this.editGen
    this.localIssues = 0
    if (this.mode !== 'completed') this.mode = 'normal'
    this.problem = null
    this.conflictVersion = null
    this.backoffStep = 0
    this.uncertain = []
    this.settleWaiters()
    this.changed()
    return draft
  }

  /**
   * A turn was refused with 409 `canvas_out_of_sync` even after a flush: the
   * draft moved on somewhere else. Show the same conflict as a 412.
   */
  markOutOfSync(serverVersion: number | null): void {
    if (this.disposed || this.mode === 'completed') return
    this.enterConflict(serverVersion)
  }

  /**
   * A best-effort `keepalive` save (`pagehide`, or the view closing): calls
   * `send` with the unsaved canvas, unless there is nothing that may be sent.
   * `send` returns whether it sent anything (a body over 60 KiB is skipped).
   * A sent write is remembered as uncertain (see the top of this file).
   *
   * With a PUT in flight, the keepalive carries the same pre-flight version.
   * If that PUT lands first, the keepalive meets 412 and nobody reads it: if
   * this saver is gone too (page closed, session changed), the edits made
   * while that PUT was in flight are lost. Accepted as best effort (REA-132).
   */
  keepalive(
    send: (version: number, document: CanvasDocument) => boolean,
  ): void {
    if (
      this.disposed ||
      this.mode !== 'normal' ||
      this.localIssues > 0 ||
      !this.dirty
    ) {
      return
    }
    if (send(this.version, this.document)) {
      this.uncertain.push({ gen: this.editGen, document: this.document })
    }
  }

  /** Stop: abort the request in flight and every timer. */
  dispose(): void {
    if (this.disposed) return
    this.disposed = true
    this.clearSaveTimers()
    this.clearRetry()
    this.inFlight?.abort()
    this.inFlight = null
    this.rejectWaiters('unavailable')
    this.listeners.clear()
  }

  // --- internals ---------------------------------------------------------------

  private isDisposed(): boolean {
    return this.disposed
  }

  private get dirty(): boolean {
    return this.editGen !== this.savedGen
  }

  private schedule(): void {
    if (this.debounceTimer !== null) clearTimeout(this.debounceTimer)
    this.debounceTimer = setTimeout(() => {
      this.debounceTimer = null
      this.save()
    }, DEBOUNCE_MS)
    // The max wait counts from the first unsaved edit, so it is not reset.
    this.maxWaitTimer ??= setTimeout(() => {
      this.maxWaitTimer = null
      this.save()
    }, MAX_WAIT_MS)
  }

  private clearSaveTimers(): void {
    if (this.debounceTimer !== null) clearTimeout(this.debounceTimer)
    if (this.maxWaitTimer !== null) clearTimeout(this.maxWaitTimer)
    this.debounceTimer = null
    this.maxWaitTimer = null
  }

  private clearRetry(): void {
    if (this.retryTimer !== null) clearTimeout(this.retryTimer)
    this.retryTimer = null
  }

  /** A save is due (a timer, a flush, an overwrite, a queued follow-up). */
  private save(): void {
    this.clearSaveTimers()
    this.clearRetry()
    if (this.disposed || this.mode !== 'normal' || this.localIssues > 0) {
      this.changed()
      return
    }
    if (this.inFlight !== null) {
      this.queued = true
      return
    }
    if (!this.dirty) {
      this.settleWaiters()
      this.changed()
      return
    }
    this.send()
  }

  private send(): void {
    const gen = this.editGen
    const document = this.document
    const controller = new AbortController()
    this.inFlight = controller
    this.queued = false
    this.api.put(this.version, document, controller.signal).then(
      (version) => {
        this.saved(controller, gen, version)
      },
      (error: unknown) => {
        this.failed(controller, gen, document, error)
      },
    )
    this.changed()
  }

  private saved(controller: AbortController, gen: number, version: number) {
    if (this.inFlight !== controller) return // disposed or replaced
    this.inFlight = null
    this.version = version
    this.savedGen = gen
    this.backoffStep = 0
    this.uncertain = []
    this.continue()
  }

  /** After a request: run a due follow-up save, else answer waiting flushes. */
  private continue(): void {
    if (
      this.dirty &&
      this.mode === 'normal' &&
      this.localIssues === 0 &&
      (this.queued || this.waiters.length > 0)
    ) {
      this.save()
      return
    }
    this.queued = false
    this.settleWaiters()
    this.changed()
  }

  private failed(
    controller: AbortController,
    gen: number,
    document: CanvasDocument,
    error: unknown,
  ) {
    if (this.inFlight !== controller) return
    this.inFlight = null
    const apiError = error instanceof ApiError ? error : null
    if (apiError?.kind === 'aborted') return

    if (apiError === null || isTransient(apiError)) {
      if (apiError?.kind === 'network' || apiError?.kind === 'timeout') {
        // The write may have happened; the answer is what got lost.
        this.uncertain.push({ gen, document })
      }
      this.retryTimer = setTimeout(() => {
        this.retryTimer = null
        this.save()
      }, backoffDelay(this.backoffStep))
      this.backoffStep += 1
      this.rejectWaiters('unavailable')
      this.changed()
      return
    }

    this.backoffStep = 0
    if (apiError.status === 412) {
      const serverVersion = versionFromEtag(apiError.etag)
      if (this.uncertain.length > 0) this.checkOwnWrite(serverVersion)
      else this.enterConflict(serverVersion)
      return
    }
    if (apiError.status === 409 && apiError.code === 'session_completed') {
      this.mode = 'completed'
      this.clearSaveTimers()
      this.rejectWaiters('completed')
      this.changed()
      return
    }
    this.mode = 'stopped'
    this.problem =
      apiError.status === 422 && apiError.code === 'invalid_canvas_graph'
        ? {
            kind: 'server',
            issues: issuesFromDetails(apiError.details, document),
          }
        : apiError.status === 413
          ? { kind: 'too_large' }
          : { kind: 'rejected', message: apiError.message }
    this.clearSaveTimers()
    this.rejectWaiters('invalid')
    this.changed()
  }

  /**
   * A 412 after an uncertain write: read the draft. If it is exactly one of
   * the uncertain documents, that write was ours: adopt its version and save
   * what changed since. Otherwise someone else wrote: a real conflict.
   */
  private checkOwnWrite(serverVersion: number | null): void {
    const candidates = this.uncertain
    this.uncertain = []
    const controller = new AbortController()
    this.inFlight = controller
    this.api.get().then(
      (draft) => {
        if (this.inFlight !== controller) return
        this.inFlight = null
        const own = candidates.find((c) =>
          sameDocument(c.document, draft.document),
        )
        if (own === undefined) {
          this.enterConflict(draft.version)
          return
        }
        this.version = draft.version
        this.savedGen = own.gen
        this.queued = true // save the edits made after that write, now
        this.continue()
      },
      () => {
        if (this.inFlight !== controller) return
        this.inFlight = null
        this.enterConflict(serverVersion)
      },
    )
    this.changed()
  }

  private enterConflict(serverVersion: number | null): void {
    this.mode = 'conflict'
    this.conflictVersion = serverVersion
    this.problem = null
    this.clearSaveTimers()
    this.clearRetry()
    this.rejectWaiters('conflict')
    this.changed()
  }

  private settleWaiters(): void {
    if (this.waiters.length === 0) return
    if (this.mode === 'conflict') {
      this.rejectWaiters('conflict')
    } else if (this.mode === 'completed') {
      this.rejectWaiters('completed')
    } else if (this.mode === 'stopped' || this.localIssues > 0) {
      this.rejectWaiters('invalid')
    } else if (this.inFlight === null && !this.dirty) {
      const waiters = this.waiters
      this.waiters = []
      for (const waiter of waiters) waiter.resolve(this.version)
    }
  }

  private rejectWaiters(reason: FlushReason): void {
    const waiters = this.waiters
    this.waiters = []
    for (const waiter of waiters) waiter.reject(new FlushError(reason))
  }

  private compute(): SaverSnapshot {
    let status: SaveStatus
    if (this.mode === 'conflict') status = 'conflict'
    else if (this.mode === 'stopped' || this.localIssues > 0) status = 'invalid'
    else if (this.retryTimer !== null) status = 'retrying'
    else if (this.inFlight !== null) status = 'saving'
    else if (this.dirty && this.mode !== 'completed') status = 'unsaved'
    else status = 'saved'
    return {
      status,
      version: this.version,
      document: this.document,
      problem:
        this.mode === 'stopped'
          ? this.problem
          : this.localIssues > 0 && this.mode === 'normal'
            ? { kind: 'local', count: this.localIssues }
            : null,
      conflictVersion: this.mode === 'conflict' ? this.conflictVersion : null,
      completed: this.mode === 'completed',
    }
  }

  private changed(): void {
    if (this.disposed) return
    this.current = this.compute()
    for (const listener of this.listeners) listener()
  }
}

/** Worth retrying: no answer, a garbled answer, or a server error. */
function isTransient(error: ApiError): boolean {
  return (
    error.kind === 'network' ||
    error.kind === 'timeout' ||
    error.kind === 'invalid_response' ||
    (error.status !== undefined && error.status >= 500)
  )
}

/** JSON with object keys sorted, so key order does not matter. */
function canonical(value: unknown): string {
  return JSON.stringify(value, (_key, inner: unknown) =>
    inner !== null && typeof inner === 'object' && !Array.isArray(inner)
      ? Object.fromEntries(
          Object.entries(inner).sort(([a], [b]) =>
            a < b ? -1 : a > b ? 1 : 0,
          ),
        )
      : inner,
  )
}

function sameDocument(a: CanvasDocument, b: CanvasDocument): boolean {
  return canonical(a) === canonical(b)
}

// Server paths (backend/app/canvas/schemas.py): array indexes into the body we
// sent, then a field name; layout entries are keyed by ID.
const ELEMENT_PATH =
  /^semantic_graph\.(nodes|edges)\[(\d+)\](?:\.([A-Za-z_]+))?/
const LAYOUT_PATH = /^layout\.(?:nodes|edges)\.([ne][1-9][0-9]{0,3})$/

const UNKNOWN_CODE_MESSAGE = 'The server refused this value.'

/**
 * 422 details as editor issues: the index in a path becomes the node or edge
 * ID of the document that was sent, so the Inspector can show the problem
 * next to the field. A path that names no element is a canvas-wide issue.
 * Messages are fixed text per code; nothing the candidate typed is shown.
 */
export function issuesFromDetails(
  details: readonly ErrorDetail[],
  sent: CanvasDocument,
): CanvasIssue[] {
  return details.map(({ path, code }) => {
    const message = issueMessage(code) ?? UNKNOWN_CODE_MESSAGE
    const element = ELEMENT_PATH.exec(path)
    if (element !== null) {
      const list =
        element[1] === 'nodes'
          ? sent.semantic_graph.nodes
          : sent.semantic_graph.edges
      const id = list.at(Number(element[2]))?.id
      if (id !== undefined) {
        // An optional group that did not match is `undefined` at runtime.
        return { elementId: id, field: element.at(3) ?? '', code, message }
      }
    }
    const layout = LAYOUT_PATH.exec(path)
    if (layout !== null) {
      return { elementId: layout[1], field: 'position', code, message }
    }
    return { elementId: null, field: path, code, message }
  })
}
