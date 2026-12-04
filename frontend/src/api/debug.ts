// Debug tracing calls (M03 D12). The toggle lives in backend memory only
// (D11): the server is its single source, so nothing here caches it.

import { ApiError, fetchJson, isObject, sendJson } from './http'

const SETTING_PATH = '/api/settings/debug-tracing'
const TRACES_PATH = '/api/debug-traces'

function enabledFrom(body: unknown): boolean {
  if (isObject(body) && typeof body.enabled === 'boolean') return body.enabled
  throw new ApiError(
    'invalid_response',
    `${SETTING_PATH} returned an unexpected body`,
  )
}

/** `GET /api/settings/debug-tracing`: whether later turns are traced. */
export async function getDebugTracing(): Promise<boolean> {
  return enabledFrom(await fetchJson(SETTING_PATH))
}

/** `PUT /api/settings/debug-tracing`; resolves the state the server now has. */
export async function putDebugTracing(enabled: boolean): Promise<boolean> {
  return enabledFrom(await sendJson('PUT', SETTING_PATH, { enabled }))
}

/** `DELETE /api/debug-traces` (204): every trace, domain data unchanged. */
export async function deleteDebugTraces(): Promise<void> {
  await sendJson('DELETE', TRACES_PATH)
}
