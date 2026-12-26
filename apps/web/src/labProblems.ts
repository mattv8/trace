import { ApiError, NetworkError } from './api'

export type LabAction = 'upload' | 'run' | 'power' | 'press' | 'reuse' | 'result'

/** While the page finds out what became of a start. */
export const START_UNKNOWN = 'The server gave no answer. Checking whether the run started…'

const CODE_MESSAGES: Record<string, string> = {
  'image-invalid': 'The server could not read the file.',
  'no-mcu': 'This module is no longer in the design.',
  'mcu-issues': "This module can't run until its design issues are fixed.",
  'mcu-unsupported': 'The emulator does not support this module.',
  'archive-full': 'This project already stores 64 firmware images, the most it can hold.',
  'no-firmware': 'Upload firmware first.',
  'no-scenario': 'This scenario is no longer stored.',
  'queue-full': 'Eight runs of this project are already open. Wait for one to end, or stop one.',
  'runs-full': 'This project has reached its limit of 10,000 runs.',
  'already-assigned': 'This revision already has firmware.',
  'nothing-to-reuse': 'That revision has no firmware to reuse.',
  'image-gone': 'The older firmware file is no longer stored. Upload it again.',
  'target-changed': 'The module changed, so the older firmware does not fit. Upload firmware for the new module.',
  'already-on': 'A device of this project is already on. Switch it off first.',
  'not-live': 'This session has ended.',
  'not-injectable': 'The firmware does not read this pin as an input now.',
  'storage-full': "The project owner's firmware storage is full.",
  'too-many-runs': 'You already have as many open runs as one person may have. Wait for one to end, or stop one.',
  'storage-unavailable': 'Firmware storage is not available right now. Try again.',
}

export function problemText(error: unknown, action: LabAction): string {
  if (error instanceof NetworkError) return action === 'upload'
    ? 'Connection lost. The upload may not have finished. Check the firmware hash, then try again.'
    : 'Connection lost. Try again.'
  if (!(error instanceof ApiError)) return 'Something went wrong. Try again.'
  if (error.code === 'revision-conflict') {
    if (action === 'upload') return 'The design changed while uploading. Nothing was saved. Upload again for the new revision.'
    if (action === 'press') return 'The design changed. Power off and on again to press buttons.'
    return 'The design changed. Switch to the latest revision and try again.'
  }
  if (error.code && Object.hasOwn(CODE_MESSAGES, error.code)) return CODE_MESSAGES[error.code]
  if (error.code === 'too-long-to-qualify') return error.message
  if (error.status === 413) return 'The files are larger than the server accepts.'
  if (error.status === 429) return 'Too many uploads. Wait a moment and try again.'
  if (error.status === 503) return 'Firmware runs are not available on this server.'
  if (error.status === 403) return 'Only owners and editors can do this.'
  if (error.status === 404) return action === 'result' ? 'This result is no longer stored.' : 'This is no longer available. Reload the page.'
  const message = /[.!?]$/.test(error.message) ? error.message : `${error.message}.`
  return action === 'upload' ? `The server refused the upload: ${message}` : `The server refused this: ${message}`
}
