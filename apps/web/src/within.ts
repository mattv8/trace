import { DATA_RECEIVED, NetworkError } from './api'

const NO_ANSWER = 'The server did not answer in time.'

/**
 * The answer to a request, or an error like that of a lost connection once nothing has arrived for this time.
 * The request also ends when `abandoned` is aborted.
 */
export function within<T>(milliseconds: number, ask: (signal: AbortSignal) => Promise<T>, abandoned?: AbortSignal): Promise<T> {
  const request = new AbortController()
  let timer: ReturnType<typeof setTimeout> | undefined
  let abandon = () => {}
  return new Promise<T>((resolve, reject) => {
    const giveUp = (reason: unknown) => {
      reject(reason)
      request.abort()
    }
    const wait = () => {
      clearTimeout(timer)
      timer = setTimeout(() => giveUp(new NetworkError(NO_ANSWER)), milliseconds)
    }
    abandon = () => giveUp(abandoned?.reason)
    abandoned?.addEventListener('abort', abandon)
    request.signal.addEventListener(DATA_RECEIVED, wait)
    wait()
    ask(request.signal).then(resolve, reject)
  }).finally(() => {
    clearTimeout(timer)
    abandoned?.removeEventListener('abort', abandon)
  })
}
