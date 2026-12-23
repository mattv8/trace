import type { FirmwareEvent, FirmwareRun, FirmwareSerial, FirmwareTrace } from './firmwareLive'

export type RunData = { run: FirmwareRun; events: FirmwareEvent[]; serial: FirmwareSerial | null; complete: boolean }

type LoadOptions = {
  id: string; canReadSerial: boolean; signal: AbortSignal
  status(id: string): Promise<FirmwareRun>
  trace(id: string, after: number): Promise<FirmwareTrace>
  serial(id: string): Promise<FirmwareSerial>
  visible(): boolean
  onChange(data: RunData): void
  wait(ms: number, signal: AbortSignal): Promise<void>
}

export async function loadRun({ id, canReadSerial, signal, status, trace, serial, visible, onChange, wait }: LoadOptions): Promise<void> {
  let cursor = 0
  let events: FirmwareEvent[] = []
  while (!signal.aborted) {
    const isVisible = visible()
    if (signal.aborted) return
    if (!isVisible) {
      await wait(1000, signal)
      continue
    }
    const run = await status(id)
    if (signal.aborted) return
    if (run.id !== id) throw new Error('Run does not match the selection.')
    let more: boolean
    do {
      const page = await trace(id, cursor)
      if (signal.aborted) return
      if (page.next < cursor || (page.more && page.next === cursor)) throw new Error('Invalid trace cursor.')
      cursor = page.next
      more = page.more
      if (page.events.length) events = [...events, ...page.events].slice(-10000)
    } while (more)
    const complete = run.status !== 'queued' && run.status !== 'running'
    let output: FirmwareSerial | null = null
    if (complete && canReadSerial && run.status !== 'error') {
      output = await serial(id)
      if (signal.aborted) return
    }
    onChange({ run, events, serial: output, complete })
    if (signal.aborted || complete) return
    await wait(1000, signal)
  }
}
