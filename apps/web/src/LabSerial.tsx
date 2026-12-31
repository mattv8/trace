import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import type { Terminal } from '@xterm/xterm'
import { CopyButton } from './CopyButton'
import { plainText, terminalTheme } from './labSerial'
import { blockText, type SerialTail } from './serialTail'
import { firmwareSerialMode, type FirmwareSerialMode } from './labRunLayout'
import './LabSerial.css'

type SerialProps = {
  /** The whole text or a part of it. A text that grows comes as `tail` instead. */
  text?: string
  tail?: SerialTail
  live: boolean
  caption: string
  note?: string
  linked?: boolean
  allowed: boolean
  resolvedTheme: 'dark' | 'light'
  /** Until the first answer about the run. */
  isLoading?: boolean
  /** For a text that is too long to show at once. Parts are counted from 1. */
  pages?: SerialPages
  /** Overrides the mode that the run state gives. */
  mode?: FirmwareSerialMode
}

/** `wanted` is a part that is not shown yet, because it loads or could not be loaded. */
export type SerialPages = { part: number; count: number; wanted: number | null; hasProblem: boolean; onPart(part: number): void }

/** Reading on opens a part at its top and reading back at its end, so that neither skips anything. */
type PartPlace = 'top' | 'end'

/** Enough for a part of the text in short lines. The terminal takes memory only for lines that exist. */
const SCROLLBACK_LINES = 100_000

function readTheme(container: HTMLElement) {
  const probe = document.createElement('span')
  probe.style.display = 'none'
  container.appendChild(probe)
  try {
    return terminalTheme(token => {
      probe.style.color = `var(${token})`
      return getComputedStyle(probe).color
    })
  } finally {
    probe.remove()
  }
}

/** Writes what the terminal does not show yet, and says how far it has come. */
function writeTail(term: Terminal, { blocks, next }: SerialTail, written: number | undefined): number {
  const start = blocks[0]?.from ?? next
  const goesOn = written !== undefined && start <= written && written <= next
  if (!goesOn) {
    term.reset()
    term.write(blocks[0]?.escape ?? '')
  }
  for (const { from, bytes } of blocks) {
    const known = goesOn ? Math.max(0, written - from) : 0
    if (known < bytes.length) term.write(bytes.subarray(known))
  }
  return next
}

function SerialPager({ part, count, wanted, hasProblem, onPart, onOpen }: SerialPages & { onOpen(part: number, place: PartPlace): void }) {
  const [typed, setTyped] = useState(String(part))
  useEffect(() => setTyped(String(part)), [part])

  function open(event: FormEvent) {
    event.preventDefault()
    const number = Math.round(Number(typed.trim().replace(',', '.')))
    setTyped(String(part))
    if (Number.isNaN(number) || !typed.trim()) onPart(part)
    else onOpen(Math.max(1, Math.min(count, number)), 'top')
  }

  return <form className="toolbar lab-serial-pages" id="firmware-serial-pages" onSubmit={open}>
    <button type="button" className="btn" data-variant="secondary" aria-disabled={part <= 1 || undefined} onClick={() => { if (part > 1) onOpen(part - 1, 'end') }}>Earlier</button>
    <button type="button" className="btn" data-variant="secondary" aria-disabled={part >= count || undefined} onClick={() => { if (part < count) onOpen(part + 1, 'top') }}>Later</button>
    <label>Part <input id="firmware-serial-part" className="num lab-serial-part" inputMode="numeric" autoComplete="off" value={typed} onChange={event => setTyped(event.target.value)} /> of {count}</label>
    {wanted !== null && !hasProblem && <span className="muted">Loading part {wanted}…</span>}
    {wanted !== null && hasProblem && <span role="alert">Part {wanted} could not be loaded. <button type="button" className="btn" data-variant="link" onClick={() => onPart(wanted)}>Retry</button></span>}
  </form>
}

export function LabSerial({ text, tail, live, caption, note, linked, allowed, resolvedTheme, isLoading, pages, mode }: SerialProps) {
  const container = useRef<HTMLDivElement>(null)
  const layer = useRef<HTMLDivElement>(null)
  const plain = useRef<HTMLPreElement>(null)
  const terminal = useRef<Terminal | null>(null)
  const current = useRef({ text, tail, live, part: pages?.part })
  current.current = { text, tail, live, part: pages?.part }
  const opening = useRef<{ part: number; place: PartPlace } | null>(null)
  const written = useRef<{ text?: string; next?: number }>({})
  const [loaded, setLoaded] = useState(false)
  const plainBlocks = useMemo(() => text !== undefined
    ? [{ from: 0, text: plainText(text) }]
    : (tail?.blocks ?? []).map(block => ({ from: block.from, text: blockText(block) })), [text, tail])
  const shown = plainBlocks.map(block => <Fragment key={block.from}>{block.text}</Fragment>)
  const hasText = plainBlocks.some(block => block.text.length > 0)
  const empty = !isLoading && !pages && !hasText
  const resolvedMode = mode ?? firmwareSerialMode({
    serialReadable: allowed,
    isLive: live,
    isOpen: false,
    isLoading: Boolean(isLoading),
    hasText,
    hasPages: Boolean(pages),
  })

  function scrollTerminal(event: KeyboardEvent<HTMLDivElement>) {
    const term = terminal.current
    if (!term) return
    switch (event.key) {
      case 'ArrowUp': term.scrollLines(-1); break
      case 'ArrowDown': term.scrollLines(1); break
      case 'PageUp': term.scrollPages(-1); break
      case 'PageDown': term.scrollPages(1); break
      case 'Home': term.scrollToTop(); break
      case 'End': term.scrollToBottom(); break
      default: return
    }
    event.preventDefault()
  }

  function updateOutput() {
    const term = terminal.current
    if (!term) return
    const next = current.current
    const previous = written.current
    const atBottom = term.buffer.active.viewportY >= term.buffer.active.baseY
    if (next.text !== undefined) {
      if (next.text !== previous.text || previous.next !== undefined) {
        term.reset()
        term.write(next.text)
      }
      written.current = { text: next.text }
    } else if (next.tail) {
      written.current = { next: writeTail(term, next.tail, previous.next) }
    }
    if (next.live && atBottom) term.scrollToBottom()
  }

  function openPart(part: number, place: PartPlace) {
    opening.current = { part, place }
    pages?.onPart(part)
    goToOpening()
  }

  /** Once the part that was asked for is shown. The terminal writes later than it is told to. */
  function goToOpening() {
    const term = terminal.current
    const asked = opening.current
    if (!term || !asked || asked.part !== current.current.part) return
    opening.current = null
    term.write('', () => {
      if (terminal.current !== term) return
      if (asked.place === 'top') term.scrollToTop()
      else term.scrollToBottom()
    })
  }

  useEffect(() => {
    if (!allowed || !layer.current) return
    const element = layer.current
    let cancelled = false
    let observer: ResizeObserver | undefined
    let instance: Terminal | undefined
    setLoaded(false)
    void Promise.all([import('@xterm/xterm'), import('@xterm/addon-fit'), import('@xterm/xterm/css/xterm.css')])
      .then(([xterm, fit]) => {
        if (cancelled) return
        instance = new xterm.Terminal({
          disableStdin: true, convertEol: true, cursorBlink: false, cursorInactiveStyle: 'none', minimumContrastRatio: 4.5,
          scrollback: SCROLLBACK_LINES, fontSize: 12, fontFamily: getComputedStyle(element).getPropertyValue('--font-mono').trim(),
          linkHandler: { activate() {} }, theme: readTheme(element),
        })
        const addon = new fit.FitAddon()
        instance.loadAddon(addon)
        instance.parser.registerOscHandler(8, () => true)
        instance.parser.registerOscHandler(52, () => true)
        instance.open(element)
        if (instance.textarea) instance.textarea.tabIndex = -1
        terminal.current = instance
        written.current = {}
        updateOutput()
        goToOpening()
        addon.fit()
        observer = new ResizeObserver(() => { try { addon.fit() } catch { /* element may be hidden */ } })
        observer.observe(element)
        setLoaded(true)
      })
      .catch(() => {
        observer?.disconnect()
        instance?.dispose()
        terminal.current = null
        if (!cancelled) setLoaded(false)
      })
    return () => {
      cancelled = true
      observer?.disconnect()
      instance?.dispose()
      terminal.current = null
    }
  }, [allowed])

  useEffect(() => {
    updateOutput()
    goToOpening()
  }, [text, tail, live, pages?.part])
  useEffect(() => {
    if (terminal.current && container.current) terminal.current.options.theme = readTheme(container.current)
  }, [resolvedTheme])

  return <section id="firmware-serial" className="panel" data-serial-mode={resolvedMode} data-linked={linked ? 'true' : undefined} aria-labelledby="firmware-serial-title">
    <div className="lab-serial-head" data-serial-head>
      <h3 id="firmware-serial-title" className="section-title">Serial output</h3>
      <span className="muted">{caption}</span>
      {allowed && <CopyButton target="serial" name="serial output" text={plainBlocks.map(block => block.text).join('')} source={plain} idleLabel="Copy" />}
    </div>
    {!allowed ? <p className="muted">Only owners and editors can read serial output, because firmware can print passwords.</p> : <>
      <div ref={container} className="lab-serial-terminal" role="log" aria-label="Serial output" aria-live="off" aria-busy={isLoading || (pages?.wanted && !pages.hasProblem) || undefined} tabIndex={0} onKeyDown={scrollTerminal}>
        <pre ref={plain} className="sr-only">{shown}</pre>
        <div ref={layer} className="lab-serial-layer" data-serial-layer aria-hidden="true">
          {!loaded && <pre className="lab-serial-fallback mono">{shown}</pre>}
        </div>
        {empty && <p className="empty-state" data-inline>{note || (live ? 'Nothing printed yet.' : 'No serial output stored.')}</p>}
      </div>
      {pages && <SerialPager {...pages} onOpen={openPart} />}
      {note && !empty && <p className="muted">{note}</p>}
    </>}
  </section>
}
