import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApi, NetworkError } from './api'
import { within } from './within'

const PART = new Uint8Array(1000)
const wait = (milliseconds: number) => vi.advanceTimersByTimeAsync(milliseconds)

/** A server that sends a part of its answer each time `send` is called. */
function slowServer() {
  let body!: ReadableStreamDefaultController<Uint8Array>
  vi.stubGlobal('fetch', vi.fn(async (_path: string, { signal }: RequestInit) => {
    signal!.addEventListener('abort', () => body.error(signal!.reason))
    return new Response(new ReadableStream<Uint8Array>({ start: controller => { body = controller } }))
  }))
  return { send: () => body.enqueue(PART), end: () => body.close() }
}
const download = (abandoned?: AbortSignal) => within(10_000, signal => createApi('').labFieldsData('board', 'one', 'data', signal), abandoned)

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

it('does not give up a download that still receives data', async () => {
  const server = slowServer()
  const answer = download()
  for (let part = 0; part < 20; part++) {
    await wait(9000)
    server.send()
  }
  await wait(9000)
  server.end()
  await expect(answer).resolves.toHaveProperty('byteLength', 20 * PART.length)
  expect(vi.getTimerCount()).toBe(0)
})

it('gives up a download that receives nothing any more', async () => {
  const server = slowServer()
  const failed = vi.fn()
  download().catch(failed)
  await wait(9000)
  server.send()
  await wait(9999)
  expect(failed).not.toHaveBeenCalled()
  await wait(1)
  expect(failed).toHaveBeenCalledExactlyOnceWith(expect.any(NetworkError))
  expect(vi.getTimerCount()).toBe(0)
})

it('aborts a request that nobody wants any more', async () => {
  slowServer()
  const page = new AbortController(), failed = vi.fn()
  download(page.signal).catch(failed)
  await wait(1000)
  page.abort()
  await wait(0)
  expect(failed).toHaveBeenCalledExactlyOnceWith(page.signal.reason)
  expect(vi.mocked(fetch).mock.lastCall![1]!.signal!.aborted).toBe(true)
  expect(vi.getTimerCount()).toBe(0)
})
