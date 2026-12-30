import { useRef, useState } from 'react'
import { CopyButton } from './CopyButton'
import './AgentPrompt.css'

interface AgentPromptProps {
  target: string
  name: string
  text: string
  idleLabel?: string
  promptKind: string
}

export function AgentPrompt({ target, name, text, idleLabel = 'Copy prompt', promptKind }: AgentPromptProps) {
  const [open, setOpen] = useState(false)
  const source = useRef<HTMLPreElement>(null)
  return <div className="agent-prompt" data-agent-prompt={promptKind}>
    <CopyButton target={target} name={name} text={text} source={source} idleLabel={idleLabel} variant="secondary" />
    <button type="button" className="btn" data-variant="link" data-prompt-toggle={promptKind} aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Hide prompt' : 'Show prompt'}</button>
    {open && <pre className="prompt-text" data-prompt={promptKind} ref={source}>{text}</pre>}
  </div>
}
