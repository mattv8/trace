import { useEffect, useRef, useState } from 'react'
import type { RefObject } from 'react'
import { copyLabel } from './package'
import type { CopyState } from './package'

const FEEDBACK_MS = 2000

interface CopyButtonProps {
  target: string
  name: string
  text: string
  source: RefObject<HTMLElement | null>
  idleLabel?: string
  variant?: 'primary' | 'secondary'
}

function selectForManualCopy(element: HTMLElement) {
  element.closest('details')?.setAttribute('open', '')
  const range = document.createRange()
  range.selectNodeContents(element)
  const selection = window.getSelection()
  selection?.removeAllRanges()
  selection?.addRange(range)
}

export function CopyButton({ target, name, text, source, idleLabel = copyLabel('idle'), variant = 'secondary' }: CopyButtonProps) {
  const [state, setState] = useState<CopyState>('idle')
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(timer.current), [])

  async function copy() {
    let result: CopyState = 'copied'
    try {
      await navigator.clipboard.writeText(text)
    } catch {
      result = 'failed'
      if (source.current) selectForManualCopy(source.current)
    }
    window.clearTimeout(timer.current)
    setState(result)
    timer.current = window.setTimeout(() => setState('idle'), FEEDBACK_MS)
  }

  return <>
    <button className="btn" data-variant={variant} type="button" data-copy={target} onClick={() => void copy()}>{state === 'idle' ? idleLabel : copyLabel(state)}<span className="sr-only"> {name}</span></button>
    <span className="sr-only" aria-live="polite">{state === 'idle' ? '' : `${copyLabel(state)} ${name}`}</span>
  </>
}
