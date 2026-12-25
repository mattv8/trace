import { NetworkError } from './api'

const NO_ANSWER = 'The server did not answer in time.'

/** The answer to a request, or an error like that of a lost connection once the time is up. */
export function within<T>(milliseconds: number, ask: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const request = new AbortController()
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new NetworkError(NO_ANSWER))
      request.abort()
    }, milliseconds)
    ask(request.signal).then(resolve, reject).finally(() => clearTimeout(timer))
  })
}
