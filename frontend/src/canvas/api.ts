// Canvas REST calls (M04 D8), through the shared fetch client in api/http.ts.
//
// The draft has a version. `PUT` sends the version the page last loaded or
// saved as `If-Match: "<version>"`; the server writes only if the draft is
// still at that version, else it answers 412 `stale_canvas_write`. So two
// tabs, or a late save, can never silently overwrite newer work.
//
// The version is read from the JSON body, which always equals the `ETag`
// header; the client never needs to read response headers.
//
// No AI write path: `getCanvas` is the only call whose answer becomes the
// graph shown in the editor. `putCanvas` returns only the new version.

import { ApiError, fetchJson, isObject, sendJson } from '../api/http'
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

/** Replaces the whole draft; resolves the new version. Errors are `ApiError`. */
export async function putCanvas(
  sessionId: string,
  version: number,
  document: CanvasDocument,
): Promise<number> {
  const path = canvasPath(sessionId)
  const body = await sendJson(
    'PUT',
    path,
    { schema_version: 1, ...document },
    { 'If-Match': `"${String(version)}"` },
  )
  if (!isObject(body) || !isVersion(body.version)) throw invalid(path)
  return body.version
}
