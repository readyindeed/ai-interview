// Canvas REST calls (M04 D8), through the shared fetch client in api/http.ts.
//
// The draft has a version. `PUT` sends the version the page last loaded or
// saved as `If-Match: "<version>"`; the server writes only if the draft is
// still at that version, else it answers 412 `stale_canvas_write`. So two
// tabs, or a late save, can never silently overwrite newer work.
//
// The version of a successful answer is read from the JSON body, which always
// equals the `ETag` header. A refusal (412 `stale_canvas_write`, 409
// `canvas_out_of_sync`) has no version in its body: `versionFromEtag` reads it
// from the `ApiError`'s `etag`.
//
// No AI write path: `getCanvas` is the only call whose answer becomes the
// graph shown in the editor; `getCanvasRevision` feeds a read-only viewer. `putCanvas` returns only the new version.

import {
  ApiError,
  MUTATION_HEADERS,
  fetchJson,
  isObject,
  sendJson,
} from '../api/http'
import type { CanvasDocument } from './model'

export interface CanvasDraft {
  version: number
  document: CanvasDocument
}

function canvasPath(sessionId: string): string {
  return `/api/sessions/${encodeURIComponent(sessionId)}/canvas`
}

function invalid(path: string): ApiError {
  return new ApiError('invalid_response', `${path} returned an unexpected body`)
}

function isVersion(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0
}

/** The draft (an empty graph at version 0 if the session never saved). */
export async function getCanvas(sessionId: string): Promise<CanvasDraft> {
  const path = canvasPath(sessionId)
  const body = await fetchJson(path)
  // Only the outer shape is checked here: the backend validated the document
  // with the D5/D6 models before sending it.
  if (
    !isObject(body) ||
    !isVersion(body.version) ||
    !isObject(body.semantic_graph) ||
    !isObject(body.layout)
  ) {
    throw invalid(path)
  }
  return {
    version: body.version,
    document: {
      semantic_graph:
        body.semantic_graph as unknown as CanvasDocument['semantic_graph'],
      layout: body.layout as unknown as CanvasDocument['layout'],
    },
  }
}

/** One frozen revision (M04 D7): its number and its document, read-only. */
export interface CanvasRevisionView {
  revisionNo: number
  document: CanvasDocument
}

/**
 * A frozen canvas revision of the session, for report evidence (M06 A12).
 * Read-only: nothing here can change a revision.
 */
export async function getCanvasRevision(
  sessionId: string,
  revisionId: string,
): Promise<CanvasRevisionView> {
  const path = `${canvasPath(sessionId)}/revisions/${encodeURIComponent(revisionId)}`
  const body = await fetchJson(path)
  if (
    !isObject(body) ||
    !isVersion(body.revision_no) ||
    !isObject(body.semantic_graph) ||
    !isObject(body.layout)
  ) {
    throw invalid(path)
  }
  return {
    revisionNo: body.revision_no,
    document: {
      semantic_graph:
        body.semantic_graph as unknown as CanvasDocument['semantic_graph'],
      layout: body.layout as unknown as CanvasDocument['layout'],
    },
  }
}

function ifMatch(version: number): Record<string, string> {
  return { 'If-Match': `"${String(version)}"` }
}

/**
 * Replaces the whole draft; resolves the new version. Errors are `ApiError`.
 * `signal` cancels the request (the autosave hook aborts on unmount).
 */
export async function putCanvas(
  sessionId: string,
  version: number,
  document: CanvasDocument,
  signal?: AbortSignal,
): Promise<number> {
  const path = canvasPath(sessionId)
  const body = await sendJson(
    'PUT',
    path,
    { schema_version: 1, ...document },
    ifMatch(version),
    signal,
  )
  if (!isObject(body) || !isVersion(body.version)) throw invalid(path)
  return body.version
}

// The same spelling the server accepts (backend/app/canvas/api.py): ASCII
// digits, no leading zero, in double quotes. A weak ETag is not a version.
const STRONG_ETAG = /^"(0|[1-9][0-9]*)"$/

/** The version a strong `ETag` names, or `null`. */
export function versionFromEtag(etag: string | undefined): number | null {
  const match = etag === undefined ? null : STRONG_ETAG.exec(etag)
  return match === null ? null : Number(match[1])
}

/**
 * Browsers keep at most 64 KiB of `keepalive` bodies in flight; 60 KiB leaves
 * room for another small request (M04 D9).
 */
export const KEEPALIVE_MAX_BYTES = 60 * 1024

/**
 * The PUT body for a `keepalive` save, or `null` when it is too large. The
 * limit is in bytes: `TextEncoder` gives the UTF-8 size, while a string's
 * `length` counts UTF-16 units (a euro sign is 1 unit but 3 bytes).
 */
export function keepaliveBody(document: CanvasDocument): string | null {
  const body = JSON.stringify({ schema_version: 1, ...document })
  return new TextEncoder().encode(body).length <= KEEPALIVE_MAX_BYTES
    ? body
    : null
}

/**
 * A best-effort save while the page goes away (`pagehide`) or the canvas view
 * closes. `keepalive` lets the request outlive the page. Nobody reads the
 * answer: a refusal (412, 422, ...) is simply lost, so this never throws.
 */
export function sendKeepalive(
  sessionId: string,
  version: number,
  body: string,
): void {
  try {
    fetch(canvasPath(sessionId), {
      method: 'PUT',
      headers: { ...MUTATION_HEADERS, ...ifMatch(version) },
      body,
      keepalive: true,
    }).catch(() => undefined)
  } catch {
    // A browser may throw synchronously (for example over the keepalive quota).
  }
}
