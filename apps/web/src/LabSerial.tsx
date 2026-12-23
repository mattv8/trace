import { useEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import type { Terminal } from '@xterm/xterm'
import { CopyButton } from './CopyButton'
import { decodePieces, plainText, terminalTheme } from './labSerial'
import './LabSerial.css'

type SerialProps = {
  text?: string
  pieces?: Uint8Array[]
  live: boolean
  caption: string
  note?: string
  allowed: boolean
  resolvedTheme: 'dark' | 'light'
}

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

export function LabSerial({ text, pieces, live, caption, note, allowed, resolvedTheme }: SerialProps) {
  const container = useRef<HTMLDivElement>(null)
  const layer = useRef<HTMLDivElement>(null)
  const plain = useRef<HTMLPreElement>(null)
  const terminal = useRef<Terminal | null>(null)
  const current = useRef({ text, pieces, live })
  current.current = { text, pieces, live }
  const written = useRef<{ text?: string; pieces?: Uint8Array[] }>({})
  const [loaded, setLoaded] = useState(false)
  const shown = useMemo(() => plainText(text ?? decodePieces(pieces ?? [])), [text, pieces])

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
      if (next.text !== previous.text || previous.pieces !== undefined) {
        term.reset()
        term.write(next.text)
      }
    } else if (next.pieces !== previous.pieces) {
      const old = previous.pieces ?? []
      const nextPieces = next.pieces ?? []
      const appended = previous.text === undefined && old.length <= nextPieces.length && old.every((piece, index) => piece === nextPieces[index])
      if (!appended) term.reset()
      for (const piece of nextPieces.slice(appended ? old.length : 0)) term.write(piece)
    }
    written.current = { text: next.text, pieces: next.pieces?.slice() }
    if (next.live && atBottom) term.scrollToBottom()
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
          disableStdin: true, convertEol: true, cursorBlink: false, cursorInactiveStyle: 'none',
          scrollback: 5000, fontSize: 12, fontFamily: getComputedStyle(element).getPropertyValue('--font-mono').trim(),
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

  useEffect(() => { updateOutput() }, [text, pieces, live])
  useEffect(() => {
    if (terminal.current && container.current) terminal.current.options.theme = readTheme(container.current)
  }, [resolvedTheme])

  return <section id="firmware-serial" className="panel" aria-labelledby="firmware-serial-title">
    <div className="lab-serial-head" data-serial-head>
      <h3 id="firmware-serial-title" className="section-title">Serial output</h3>
      <span className="muted">{caption}</span>
      {allowed && <CopyButton target="serial" name="serial output" text={shown} source={plain} idleLabel="Copy" />}
    </div>
    {!allowed ? <p className="muted">Only owners and editors can read serial output, because firmware can print passwords.</p> : <>
      <div ref={container} className="lab-serial-terminal" role="log" aria-label="Serial output" aria-live="off" tabIndex={0} onKeyDown={scrollTerminal}>
        <pre ref={plain} className="sr-only">{shown}</pre>
        <div ref={layer} className="lab-serial-layer" data-serial-layer aria-hidden="true">
          {!loaded && <pre className="lab-serial-fallback mono">{shown}</pre>}
        </div>
      </div>
      {note && <p className="muted">{note}</p>}
    </>}
  </section>
}
