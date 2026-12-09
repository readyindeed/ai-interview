import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/http'
import type { CanvasDraft } from './api'
import {
  CanvasSaver,
  FlushError,
  backoffDelay,
  issuesFromDetails,
  type SaverApi,
} from './autosave'
import type { CanvasDocument } from './model'

function doc(label: string): CanvasDocument {
  return {
    semantic_graph: {
      schema_version: 1,
      nodes: [{ id: 'n1', type: 'client', label }],
      edges: [],
    },
    layout: { nodes: { n1: { x: 0, y: 0 } }, edges: {} },
  }
}

interface Deferred<T> {
  promise: Promise<T>
  resolve: (value: T) => void
  reject: (error: unknown) => void
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  let reject!: (error: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

interface PutCall {
  version: number
  document: CanvasDocument
  signal: AbortSignal
  at: number
  answer: Deferred<number>
}

/** A canvas API whose answers the test gives one by one. */
function fakeApi() {
  const puts: PutCall[] = []
  const gets: Deferred<CanvasDraft>[] = []
  const api: SaverApi = {
    put: (version, document, signal) => {
      const answer = deferred<number>()
      puts.push({ version, document, signal, at: Date.now(), answer })
      return answer.promise
    },
    get: () => {
      const answer = deferred<CanvasDraft>()
      gets.push(answer)
      return answer.promise
    },
  }
  return { api, puts, gets }
}

function httpError(
  status: number,
  code: string,
  extra: ConstructorParameters<typeof ApiError>[4] = {},
): ApiError {
  return new ApiError('http', `refused: ${code}`, status, code, extra)
}

const SERVER_DOWN = () => httpError(503, 'not_ready')

/** Lets the promise callbacks of an answered request run. */
async function settle() {
  await vi.advanceTimersByTimeAsync(0)
}

describe('CanvasSaver (M04 D9)', () => {
  let server: ReturnType<typeof fakeApi>
  let saver: CanvasSaver

  beforeEach(() => {
    vi.useFakeTimers()
    server = fakeApi()
    saver = new CanvasSaver({
      api: server.api,
      version: 3,
      document: doc('Browser'),
    })
  })

  afterEach(() => {
    saver.dispose()
    vi.useRealTimers()
  })

  describe('timing', () => {
    it('saves 1000 ms after the last edit (trailing debounce)', async () => {
      saver.edit(doc('A'), 0)
      expect(saver.snapshot.status).toBe('unsaved')

      await vi.advanceTimersByTimeAsync(999)
      expect(server.puts).toHaveLength(0)
      await vi.advanceTimersByTimeAsync(1)
      expect(server.puts).toHaveLength(1)
      expect(server.puts[0]).toMatchObject({ version: 3, document: doc('A') })
      expect(saver.snapshot.status).toBe('saving')

      server.puts[0].answer.resolve(4)
      await settle()
      expect(saver.snapshot).toMatchObject({ status: 'saved', version: 4 })
    })

    it('each edit restarts the 1000 ms wait', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(800)
      saver.edit(doc('AB'), 0)
      await vi.advanceTimersByTimeAsync(800)
      expect(server.puts).toHaveLength(0)
      await vi.advanceTimersByTimeAsync(200)
      expect(server.puts).toHaveLength(1)
      expect(server.puts[0].document).toEqual(doc('AB'))
    })

    it('saves at the 5000 ms max wait under continuous edits', async () => {
      const start = Date.now()
      // An edit every 500 ms never leaves the debounce 1000 ms of quiet.
      for (let i = 1; i <= 12; i += 1) {
        saver.edit(doc(`edit ${String(i)}`), 0)
        await vi.advanceTimersByTimeAsync(500)
      }
      expect(server.puts).toHaveLength(1)
      expect(server.puts[0].at - start).toBe(5000)
      // The save carries the latest edit at that moment (the 10th).
      expect(server.puts[0].document).toEqual(doc('edit 10'))
    })

    it('does nothing without an edit', async () => {
      await vi.advanceTimersByTimeAsync(60_000)
      expect(server.puts).toHaveLength(0)
      expect(saver.snapshot.status).toBe('saved')
    })
  })

  describe('single flight', () => {
    it('merges edits made during a request into one follow-up PUT with the new version', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      expect(server.puts).toHaveLength(1)

      // Edits while the first PUT is in flight; their debounce runs out too.
      saver.edit(doc('AB'), 0)
      await vi.advanceTimersByTimeAsync(300)
      saver.edit(doc('ABC'), 0)
      await vi.advanceTimersByTimeAsync(3000)
      expect(server.puts).toHaveLength(1) // never two at once

      server.puts[0].answer.resolve(4)
      await settle()
      expect(server.puts).toHaveLength(2)
      expect(server.puts[1]).toMatchObject({
        version: 4,
        document: doc('ABC'),
      })

      server.puts[1].answer.resolve(5)
      await settle()
      await vi.advanceTimersByTimeAsync(10_000)
      expect(server.puts).toHaveLength(2)
      expect(saver.snapshot).toMatchObject({ status: 'saved', version: 5 })
    })

    it('stays unsaved after a request when newer edits wait for their debounce', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      saver.edit(doc('AB'), 0)
      server.puts[0].answer.resolve(4)
      await settle()
      expect(saver.snapshot.status).toBe('unsaved')
      await vi.advanceTimersByTimeAsync(1000)
      expect(server.puts).toHaveLength(2)
      expect(server.puts[1].version).toBe(4)
    })
  })

  describe('network and server errors', () => {
    it('backs off 2, 4, 8, 16 s, then every 30 s', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      const gaps: number[] = []
      for (let attempt = 0; attempt < 7; attempt += 1) {
        const call = server.puts[attempt]
        call.answer.reject(SERVER_DOWN())
        await settle()
        expect(saver.snapshot.status).toBe('retrying')
        const before = server.puts.length
        // Step to the next attempt one second at a time.
        let waited = 0
        while (server.puts.length === before) {
          await vi.advanceTimersByTimeAsync(1000)
          waited += 1000
        }
        gaps.push(waited)
      }
      expect(gaps).toEqual([2000, 4000, 8000, 16000, 30000, 30000, 30000])
    })

    it('has no attempt limit: it keeps retrying every 30 s until the server answers (REA-132)', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      // 40 failed attempts: 2 + 4 + 8 + 16 s, then 36 waits of 30 s.
      for (let attempt = 0; attempt < 40; attempt += 1) {
        server.puts[attempt].answer.reject(SERVER_DOWN())
        await settle()
        expect(saver.snapshot.status).toBe('retrying')
        await vi.advanceTimersByTimeAsync(backoffDelay(attempt))
        expect(server.puts).toHaveLength(attempt + 2)
      }
      // The server is back: the next attempt saves, with nothing to click.
      server.puts[40].answer.resolve(4)
      await settle()
      expect(saver.snapshot).toMatchObject({ status: 'saved', version: 4 })
      expect(server.puts[40].document).toEqual(doc('A'))
    })

    it('retries a network failure and a timeout like a 5xx', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(new ApiError('timeout', 'timed out'))
      await settle()
      expect(saver.snapshot.status).toBe('retrying')
      await vi.advanceTimersByTimeAsync(2000)
      expect(server.puts).toHaveLength(2)
      server.puts[1].answer.reject(new ApiError('network', 'offline'))
      await settle()
      await vi.advanceTimersByTimeAsync(4000)
      expect(server.puts).toHaveLength(3)
    })

    it('a success resets the backoff', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(SERVER_DOWN())
      await settle()
      await vi.advanceTimersByTimeAsync(2000)
      server.puts[1].answer.reject(SERVER_DOWN())
      await settle()
      await vi.advanceTimersByTimeAsync(4000)
      server.puts[2].answer.resolve(4)
      await settle()
      expect(saver.snapshot.status).toBe('saved')

      saver.edit(doc('B'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[3].answer.reject(SERVER_DOWN())
      await settle()
      await vi.advanceTimersByTimeAsync(2000)
      expect(server.puts).toHaveLength(5)
    })

    it('an edit while retrying joins the next attempt instead of saving sooner', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(SERVER_DOWN())
      await settle()
      saver.edit(doc('AB'), 0)
      expect(saver.snapshot.status).toBe('retrying')
      await vi.advanceTimersByTimeAsync(1999)
      expect(server.puts).toHaveLength(1)
      await vi.advanceTimersByTimeAsync(1)
      expect(server.puts[1].document).toEqual(doc('AB'))
    })

    it('backoffDelay doubles from 2 s and stops at 30 s', () => {
      expect([0, 1, 2, 3, 4, 5, 20].map(backoffDelay)).toEqual([
        2000, 4000, 8000, 16000, 30000, 30000, 30000,
      ])
    })
  })

  describe('412 stale_canvas_write', () => {
    async function conflict() {
      saver.edit(doc('Mine'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(
        httpError(412, 'stale_canvas_write', { etag: '"9"' }),
      )
      await settle()
    }

    it('pauses autosave with the server version', async () => {
      await conflict()
      expect(saver.snapshot).toMatchObject({
        status: 'conflict',
        conflictVersion: 9,
      })
      saver.edit(doc('Mine, more'), 0)
      await vi.advanceTimersByTimeAsync(60_000)
      expect(server.puts).toHaveLength(1)
      expect(saver.snapshot.status).toBe('conflict')
    })

    it('Overwrite sends the local canvas with the server ETag and succeeds', async () => {
      await conflict()
      saver.edit(doc('Mine, more'), 0)
      saver.overwrite()
      expect(server.puts).toHaveLength(2)
      expect(server.puts[1]).toMatchObject({
        version: 9,
        document: doc('Mine, more'),
      })
      server.puts[1].answer.resolve(10)
      await settle()
      expect(saver.snapshot).toMatchObject({
        status: 'saved',
        version: 10,
        conflictVersion: null,
      })
    })

    it('Load latest replaces the local canvas with the server draft', async () => {
      await conflict()
      const loading = saver.loadLatest()
      expect(server.gets).toHaveLength(1)
      server.gets[0].resolve({ version: 9, document: doc('Theirs') })
      expect(await loading).toEqual({ version: 9, document: doc('Theirs') })
      expect(saver.snapshot).toMatchObject({
        status: 'saved',
        version: 9,
        conflictVersion: null,
      })
      // Autosave runs again from the loaded version.
      saver.edit(doc('Theirs, edited'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      expect(server.puts[1].version).toBe(9)
    })

    it('stays in conflict when Load latest fails', async () => {
      await conflict()
      const loading = saver.loadLatest()
      server.gets[0].reject(new ApiError('network', 'offline'))
      expect(await loading).toBeNull()
      expect(saver.snapshot.status).toBe('conflict')
    })

    it('after a lost answer, a 412 for our own write adopts the version silently', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      // The PUT committed, but its answer never arrived.
      server.puts[0].answer.reject(new ApiError('timeout', 'timed out'))
      await settle()
      await vi.advanceTimersByTimeAsync(2000)
      expect(server.puts[1].version).toBe(3)
      server.puts[1].answer.reject(
        httpError(412, 'stale_canvas_write', { etag: '"4"' }),
      )
      await settle()
      // The server holds exactly what we sent: it was our own write.
      expect(server.gets).toHaveLength(1)
      server.gets[0].resolve({ version: 4, document: doc('A') })
      await settle()
      expect(saver.snapshot).toMatchObject({ status: 'saved', version: 4 })
      expect(server.puts).toHaveLength(2)
    })

    it('after a lost answer, a 412 for someone else’s write is a conflict', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(new ApiError('network', 'offline'))
      await settle()
      await vi.advanceTimersByTimeAsync(2000)
      server.puts[1].answer.reject(
        httpError(412, 'stale_canvas_write', { etag: '"4"' }),
      )
      await settle()
      server.gets[0].resolve({ version: 4, document: doc('Other tab') })
      await settle()
      expect(saver.snapshot).toMatchObject({
        status: 'conflict',
        conflictVersion: 4,
      })
    })

    it('after an adopted write, newer edits are saved on the adopted version', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(new ApiError('timeout', 'timed out'))
      await settle()
      saver.edit(doc('AB'), 0)
      await vi.advanceTimersByTimeAsync(2000)
      server.puts[1].answer.reject(
        httpError(412, 'stale_canvas_write', { etag: '"4"' }),
      )
      await settle()
      server.gets[0].resolve({ version: 4, document: doc('A') })
      await settle()
      expect(server.puts).toHaveLength(3)
      expect(server.puts[2]).toMatchObject({ version: 4, document: doc('AB') })
    })

    it('compares documents regardless of key order', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(new ApiError('timeout', 'timed out'))
      await settle()
      await vi.advanceTimersByTimeAsync(2000)
      server.puts[1].answer.reject(
        httpError(412, 'stale_canvas_write', { etag: '"4"' }),
      )
      await settle()
      const reordered = {
        layout: { edges: {}, nodes: { n1: { y: 0, x: 0 } } },
        semantic_graph: {
          edges: [],
          nodes: [{ label: 'A', type: 'client', id: 'n1' }],
          schema_version: 1,
        },
      } as unknown as CanvasDocument
      server.gets[0].resolve({ version: 4, document: reordered })
      await settle()
      expect(saver.snapshot.status).toBe('saved')
    })

    it('markOutOfSync opens the conflict with the version from a turn refusal', () => {
      saver.markOutOfSync(12)
      expect(saver.snapshot).toMatchObject({
        status: 'conflict',
        conflictVersion: 12,
      })
      saver.overwrite()
      expect(server.puts[0]).toMatchObject({
        version: 12,
        document: doc('Browser'),
      })
    })
  })

  describe('422, 413 and other refusals', () => {
    it('422 keeps the local canvas, maps the details and stops until the next edit', async () => {
      saver.edit(doc('Bad'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(
        httpError(422, 'invalid_canvas_graph', {
          details: [
            { path: 'semantic_graph.nodes[0].label', code: 'too_long' },
          ],
        }),
      )
      await settle()
      expect(saver.snapshot.status).toBe('invalid')
      expect(saver.snapshot.problem).toMatchObject({
        kind: 'server',
        issues: [{ elementId: 'n1', field: 'label', code: 'too_long' }],
      })
      expect(saver.snapshot.document).toEqual(doc('Bad'))

      await vi.advanceTimersByTimeAsync(120_000)
      expect(server.puts).toHaveLength(1)

      saver.edit(doc('Good'), 0)
      expect(saver.snapshot).toMatchObject({ status: 'unsaved', problem: null })
      await vi.advanceTimersByTimeAsync(1000)
      expect(server.puts).toHaveLength(2)
    })

    it('413 says the canvas is too large and does not retry', async () => {
      saver.edit(doc('Huge'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(httpError(413, 'payload_too_large'))
      await settle()
      expect(saver.snapshot).toMatchObject({
        status: 'invalid',
        problem: { kind: 'too_large' },
      })
      await vi.advanceTimersByTimeAsync(120_000)
      expect(server.puts).toHaveLength(1)
    })

    it('409 session_completed stops autosave for good', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(httpError(409, 'session_completed'))
      await settle()
      expect(saver.snapshot.completed).toBe(true)
      saver.edit(doc('AB'), 0)
      await vi.advanceTimersByTimeAsync(120_000)
      expect(server.puts).toHaveLength(1)
    })

    it('another refusal (404) shows its message and waits for the next edit', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(httpError(404, 'not_found'))
      await settle()
      expect(saver.snapshot).toMatchObject({
        status: 'invalid',
        problem: { kind: 'rejected', message: 'refused: not_found' },
      })
      await vi.advanceTimersByTimeAsync(120_000)
      expect(server.puts).toHaveLength(1)
    })
  })

  describe('client-side problems', () => {
    it('does not save while the editor reports problems, then saves once fixed', async () => {
      saver.edit(doc(''), 1)
      expect(saver.snapshot).toMatchObject({
        status: 'invalid',
        problem: { kind: 'local', count: 1 },
      })
      await vi.advanceTimersByTimeAsync(60_000)
      expect(server.puts).toHaveLength(0)

      saver.edit(doc('Fixed'), 0)
      expect(saver.snapshot.status).toBe('unsaved')
      await vi.advanceTimersByTimeAsync(1000)
      expect(server.puts).toHaveLength(1)
    })
  })

  describe('flush', () => {
    it('resolves the saved version at once when nothing is pending', async () => {
      await expect(saver.flush()).resolves.toBe(3)
      expect(server.puts).toHaveLength(0)
    })

    it('saves a pending edit now, without waiting for the debounce', async () => {
      saver.edit(doc('A'), 0)
      const flushed = saver.flush()
      expect(server.puts).toHaveLength(1)
      server.puts[0].answer.resolve(4)
      await expect(flushed).resolves.toBe(4)
    })

    it('waits for the request in flight and the follow-up save', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      saver.edit(doc('AB'), 0)
      const flushed = saver.flush()
      expect(server.puts).toHaveLength(1) // still one at a time
      server.puts[0].answer.resolve(4)
      await settle()
      expect(server.puts).toHaveLength(2)
      expect(server.puts[1].version).toBe(4)
      server.puts[1].answer.resolve(5)
      await expect(flushed).resolves.toBe(5)
    })

    it('waits for a request in flight that holds the last edit', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      const flushed = saver.flush()
      server.puts[0].answer.resolve(4)
      await expect(flushed).resolves.toBe(4)
      expect(server.puts).toHaveLength(1)
    })

    it('rejects with the reason while in conflict or invalid', async () => {
      saver.markOutOfSync(7)
      await expect(saver.flush()).rejects.toMatchObject({ reason: 'conflict' })

      const other = new CanvasSaver({
        api: server.api,
        version: 3,
        document: doc('x'),
      })
      other.edit(doc(''), 1)
      const error = await other.flush().catch((e: unknown) => e)
      expect(error).toBeInstanceOf(FlushError)
      expect(error).toMatchObject({ reason: 'invalid' })
      other.dispose()
    })

    it('rejects when the save it waits for turns into a conflict', async () => {
      saver.edit(doc('A'), 0)
      const flushed = saver.flush()
      server.puts[0].answer.reject(
        httpError(412, 'stale_canvas_write', { etag: '"8"' }),
      )
      await expect(flushed).rejects.toMatchObject({ reason: 'conflict' })
    })

    it('while retrying, tries at once; on failure it rejects and the backoff goes on', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(SERVER_DOWN())
      await settle()
      expect(saver.snapshot.status).toBe('retrying')

      const flushed = saver.flush()
      expect(server.puts).toHaveLength(2) // no 2 s wait
      server.puts[1].answer.reject(SERVER_DOWN())
      await expect(flushed).rejects.toMatchObject({ reason: 'unavailable' })
      expect(saver.snapshot.status).toBe('retrying')
      // The next automatic attempt uses the next backoff step (4 s).
      await vi.advanceTimersByTimeAsync(3999)
      expect(server.puts).toHaveLength(2)
      await vi.advanceTimersByTimeAsync(1)
      expect(server.puts).toHaveLength(3)
    })

    it('while retrying, a successful flush resolves', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(SERVER_DOWN())
      await settle()
      const flushed = saver.flush()
      server.puts[1].answer.resolve(4)
      await expect(flushed).resolves.toBe(4)
      await vi.advanceTimersByTimeAsync(60_000)
      expect(server.puts).toHaveLength(2)
    })

    it('rejects once the session is completed', async () => {
      saver.edit(doc('A'), 0)
      const flushed = saver.flush()
      server.puts[0].answer.reject(httpError(409, 'session_completed'))
      await expect(flushed).rejects.toMatchObject({ reason: 'completed' })
    })
  })

  describe('keepalive and dispose', () => {
    it('offers the pending canvas for a keepalive save', () => {
      const send = vi.fn(() => true)
      saver.keepalive(send) // nothing to save yet
      expect(send).not.toHaveBeenCalled()
      saver.edit(doc('A'), 0)
      saver.keepalive(send)
      expect(send).toHaveBeenCalledExactlyOnceWith(3, doc('A'))
    })

    it('offers nothing in conflict or while invalid', () => {
      const send = vi.fn(() => true)
      saver.edit(doc(''), 1)
      saver.keepalive(send)
      saver.edit(doc('A'), 0)
      saver.markOutOfSync(5)
      saver.keepalive(send)
      expect(send).not.toHaveBeenCalled()
    })

    it('a skipped keepalive (too large) is not remembered as a write', async () => {
      saver.edit(doc('A'), 0)
      saver.keepalive(() => false)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(
        httpError(412, 'stale_canvas_write', { etag: '"4"' }),
      )
      await settle()
      expect(server.gets).toHaveLength(0)
      expect(saver.snapshot.status).toBe('conflict')
    })

    it('a later 412 after a keepalive save checks whether it was ours', async () => {
      saver.edit(doc('A'), 0)
      // The page was hidden; the save may have landed.
      saver.keepalive(() => true)
      await vi.advanceTimersByTimeAsync(1000)
      server.puts[0].answer.reject(
        httpError(412, 'stale_canvas_write', { etag: '"4"' }),
      )
      await settle()
      server.gets[0].resolve({ version: 4, document: doc('A') })
      await settle()
      expect(saver.snapshot).toMatchObject({ status: 'saved', version: 4 })
    })

    it('a keepalive while a PUT is in flight sends the pre-flight version (REA-132)', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      expect(server.puts[0].version).toBe(3)
      saver.edit(doc('AB'), 0)
      const send = vi.fn(() => true)
      saver.keepalive(send)
      // Same If-Match as the PUT in flight: if that PUT lands first, the
      // keepalive meets 412 and, with the saver gone, 'AB' is lost.
      expect(send).toHaveBeenCalledExactlyOnceWith(3, doc('AB'))

      // While the saver keeps running nothing is lost: the PUT lands, and the
      // pending edit is saved with the version it returned.
      server.puts[0].answer.resolve(4)
      await settle()
      await vi.advanceTimersByTimeAsync(1000)
      expect(server.puts[1]).toMatchObject({ version: 4, document: doc('AB') })
    })

    it('dispose aborts the request in flight and stops every timer', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      const { signal } = server.puts[0]
      saver.edit(doc('AB'), 0)
      saver.dispose()
      expect(signal.aborted).toBe(true)
      await vi.advanceTimersByTimeAsync(120_000)
      expect(server.puts).toHaveLength(1)
    })

    it('a newer edit never aborts the request in flight', async () => {
      saver.edit(doc('A'), 0)
      await vi.advanceTimersByTimeAsync(1000)
      saver.edit(doc('AB'), 0)
      await vi.advanceTimersByTimeAsync(5000)
      expect(server.puts[0].signal.aborted).toBe(false)
    })
  })
})

describe('issuesFromDetails', () => {
  const sent: CanvasDocument = {
    semantic_graph: {
      schema_version: 1,
      nodes: [
        { id: 'n1', type: 'client', label: 'A' },
        { id: 'n4', type: 'service', label: 'B' },
      ],
      edges: [{ id: 'e2', source: 'n1', target: 'n4', kind: 'data_flow' }],
    },
    layout: { nodes: {}, edges: {} },
  }

  it('maps array indexes to the IDs of the sent document', () => {
    expect(
      issuesFromDetails(
        [
          { path: 'semantic_graph.nodes[1].label', code: 'too_long' },
          { path: 'semantic_graph.nodes[1].attributes.*', code: 'too_long' },
          { path: 'semantic_graph.edges[0].target', code: 'unknown_node_ref' },
          { path: 'semantic_graph.edges[0]', code: 'duplicate_edge' },
          { path: 'layout.nodes.n9', code: 'unknown_layout_key' },
        ],
        sent,
      ),
    ).toEqual([
      expect.objectContaining({
        elementId: 'n4',
        field: 'label',
        code: 'too_long',
      }),
      expect.objectContaining({ elementId: 'n4', field: 'attributes' }),
      expect.objectContaining({ elementId: 'e2', field: 'target' }),
      expect.objectContaining({ elementId: 'e2', field: '' }),
      expect.objectContaining({ elementId: 'n9', field: 'position' }),
    ])
  })

  it('keeps an unknown or canvas-wide path as a canvas issue', () => {
    expect(
      issuesFromDetails(
        [
          { path: 'semantic_graph.nodes', code: 'too_long' },
          { path: 'semantic_graph.nodes[7].label', code: 'too_long' },
          { path: '', code: 'invalid_json' },
        ],
        sent,
      ).map((issue) => issue.elementId),
    ).toEqual([null, null, null])
  })

  it('uses a fixed message for each code, never a value', () => {
    const [known, unknown] = issuesFromDetails(
      [
        { path: 'semantic_graph.nodes[0].label', code: 'too_long' },
        { path: 'semantic_graph.nodes[0].label', code: 'something_new' },
      ],
      sent,
    )
    expect(known.message).toBe('Too long.')
    expect(unknown.message).toBe('The server refused this value.')
  })
})
