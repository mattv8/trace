import { act } from 'react'

export async function waitFor(check: () => boolean, timeoutMs = 2000) {
  const deadline = performance.now() + timeoutMs
  while (!check()) {
    if (performance.now() >= deadline) throw new Error(`Timed out after ${timeoutMs} ms waiting for: ${check}`)
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
  }
}
