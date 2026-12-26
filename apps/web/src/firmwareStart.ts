import { ApiError } from './api'
import type { FirmwareRun, FirmwareRunKind } from './firmwareLive'

// What became of a start whose answer never came. The server gives a run its id, so sending the start again would make a second run.

const ASK_AGAIN_MS = 1000
/** A request that the page has given up can still arrive, so one look right after it is not enough to say that nothing started. */
const LOOK_AGAIN_MS = 2000
const LOOKS_WITHOUT_RUN = 2
const UNAUTHORIZED = 401, FIRST_SERVER_ERROR = 500

/** The start as it was asked for. */
export type StartRequest = { ref: string; kind: Extract<FirmwareRunKind, 'start' | 'qualification' | 'experiment'>; endNs?: number; scenarioId?: string }

type StartSteps = {
  send(): Promise<FirmwareRun>
  /** The run that this start has made, or null if the server has none. Throws without an answer. */
  find(): Promise<FirmwareRun | null>
  onUnknown(): void
  /** Rejects once the page has left the project. */
  wait(milliseconds: number): Promise<void>
}

/** The server has read the request and started nothing. */
const isRefusal = (error: unknown): boolean => error instanceof ApiError && (error.status < FIRST_SERVER_ERROR || error.code !== undefined)

export async function startFirmware({ send, find, onUnknown, wait }: StartSteps): Promise<FirmwareRun> {
  try {
    return await send()
  } catch (error) {
    if (isRefusal(error)) throw error
    onUnknown()
    const run = await lookForRun(find, wait)
    if (run) return run
    throw error
  }
}

async function lookForRun(find: StartSteps['find'], wait: StartSteps['wait']): Promise<FirmwareRun | null> {
  let looks = 0
  while (true) {
    let isAnswered = true
    try {
      const run = await find()
      if (run) return run
      looks++
    } catch (error) {
      if (error instanceof ApiError && error.status === UNAUTHORIZED) throw error
      isAnswered = false
    }
    if (looks === LOOKS_WITHOUT_RUN) return null
    await wait(isAnswered ? LOOK_AGAIN_MS : ASK_AGAIN_MS)
  }
}

/** Whether a run is what was asked for. Whose it is only its own detail says. */
export function isRequested(run: FirmwareRun, { ref, kind, endNs, scenarioId }: StartRequest): boolean {
  return run.ref === ref && run.kind === kind && (kind === 'start' ? run.scenario.end_ns === endNs : run.scenario.id === scenarioId)
}
