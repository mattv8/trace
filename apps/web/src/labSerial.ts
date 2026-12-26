export const TERMINAL_TOKENS: Record<string, string> = {
  background: '--term-background', foreground: '--term-foreground',
  black: '--term-black', red: '--term-red', green: '--term-green', yellow: '--term-yellow',
  blue: '--term-blue', magenta: '--term-magenta', cyan: '--term-cyan', white: '--term-white',
  brightBlack: '--term-bright-black', brightRed: '--term-red', brightGreen: '--term-green',
  brightYellow: '--term-yellow', brightBlue: '--term-blue', brightMagenta: '--term-magenta',
  brightCyan: '--term-cyan', brightWhite: '--term-bright-white', cursor: '--term-foreground',
  selectionBackground: '--color-accent-soft',
}

export function terminalTheme(read: (token: string) => string): Record<string, string> {
  return Object.fromEntries(Object.entries(TERMINAL_TOKENS).map(([key, token]) => [key, read(token)]))
}

export function plainText(text: string): string {
  return text.replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[^\r\n]?|[\x00-\x08\x0b-\x1f\x7f]/g, '')
}

const UNFINISHED_ESCAPE = /\x1b(?:\][^\x07\x1b]*\x1b?|\[[0-?]*[ -/]*)?$/
const MOST_ESCAPE_CHARS = 1024

/** Splits off a control sequence at the end that the next text finishes. Of an endless one only its kind is kept. */
export function splitUnfinishedEscape(text: string): { whole: string; escape: string } {
  const match = UNFINISHED_ESCAPE.exec(text)
  if (!match) return { whole: text, escape: '' }
  const [escape] = match
  const kept = escape.length > MOST_ESCAPE_CHARS ? escape.slice(0, 2) + (escape.endsWith('\x1b') ? '\x1b' : '') : escape
  return { whole: text.slice(0, match.index), escape: kept }
}

export function fromBase64(data: string): Uint8Array {
  return Uint8Array.from(atob(data), char => char.charCodeAt(0))
}

export function formatBytes(bytes: number): string {
  return bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(1)} MiB` : `${Math.round(bytes / 1024)} KiB`
}

export function serialNote(shownBytes: number, totalBytes: number, truncated: boolean, live: boolean): string {
  if (truncated) return `Showing the first ${formatBytes(shownBytes)} of ${formatBytes(totalBytes)}.`
  if (shownBytes === 0) return live ? 'Nothing printed yet.' : 'No serial output stored. Runs that ended in an error, and runs from before v0.21.0, have none.'
  return ''
}
