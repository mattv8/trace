import { useRef, useState } from 'react'
import { AGENT_GUIDE_ID, AgentGuide } from './AgentGuide'
import { AgentStrip } from './AgentStrip'
import { CopyButton } from './CopyButton'
import { LogoMark } from './LogoMark'
import { buildStarterPrompt, defaultTransport, harnessClients } from './onboarding'
import type { HarnessClientId, OnboardingInfo, OnboardingTransport } from './onboarding'
import './Onboarding.css'

const DEFAULT_CLIENT: HarnessClientId = 'opencode'

export interface OnboardingProps {
  info: OnboardingInfo | null
  infoStatus: 'loading' | 'ready' | 'failed'
  signInAvailable: boolean
  checkingProjects: boolean
  browserOrigin: string
  onRetryInfo: () => void
  onRefreshProjects: () => void
  /** Present when the user already has projects; without it this is the first-login page. */
  onClose?: () => void
}

function troubleshootingIssues(signInAvailable: boolean) {
  return [
    ['unauthorized-local', '401 local', <>HTTP <code className="mono">/mcp</code> returns 401 while the web UI opens without a token</>, <>Use Local stdio for untokened local servers, or start <code className="mono">tracecad serve</code> with <code className="mono">TRACE_TOKEN_FILE</code>.</>],
    ['unauthorized-hosted', '401 hosted', <>Hosted <code className="mono">/mcp</code> returns 401 Unauthorized</>, signInAvailable ? <>Remove any token or Authorization header from the client's configuration, then follow your agent's setup steps again and choose Allow.</> : <>Check that the client sends the server token from <code className="mono">TRACE_TOKEN_FILE</code>, using that client's environment variable syntax.</>],
    ['invalid-host', '400 host', 'Server returns 400 Invalid host', <>Set <code className="mono">TRACE_PUBLIC_URL</code> to your public origin and preserve the Host header in your reverse proxy.</>],
    ['cross-origin', '403 origin', 'Server returns 403 Cross-origin request denied', <>Set <code className="mono">TRACE_PUBLIC_URL</code> to your exact public origin and connect with standard Streamable HTTP rather than a browser origin.</>],
    ['store-mismatch', 'Store path', <><code className="mono">project_create</code> succeeds in the agent, but the web UI still shows no projects</>, <>Pin an identical absolute <code className="mono">TRACE_HOME</code> directory across your stdio MCP config, tracecad worker, and <code className="mono">tracecad serve</code>.</>],
    ['worker-queued', 'Queued job', 'Project opens, but preview or check jobs stay queued', <>Start <code className="mono">uv run tracecad worker</code> against the same <code className="mono">TRACE_HOME</code> (or verify the Docker worker container is running).</>],
  ] as const
}
const localOnlyIssues: readonly string[] = ['unauthorized-local', 'store-mismatch']

function Troubleshooting({ signInAvailable }: { signInAvailable: boolean }) {
  const issues = troubleshootingIssues(signInAvailable)
  const relevant = signInAvailable ? issues.filter(([id]) => !localOnlyIssues.includes(id)) : issues
  return <details id="onboarding-troubleshooting"><summary>Troubleshooting</summary><div className="onboarding-issue-list" role="list">{relevant.map(([id, label, symptom, fix]) => <div className="record-row onboarding-issue" role="listitem" data-issue={id} key={id}><span className="badge" data-status="neutral">{label}</span><span>{symptom}</span><span className="muted">{fix}</span></div>)}</div></details>
}

function FirstBoardCard() {
  const source = useRef<HTMLPreElement>(null)
  const prompt = buildStarterPrompt()
  return <section id="onboarding-first-board" aria-labelledby="onboarding-first-board-title">
    <img src="/first-board.webp" alt="" width={480} height={319} />
    <div className="onboarding-first-board-text">
      <h3 id="onboarding-first-board-title">Then make your first board</h3>
      <p>Paste this prompt into your agent. It creates a small LED board and renders it here.</p>
      <div><CopyButton target="starter" name="for your first board" text={prompt} source={source} idleLabel="Copy prompt" variant="primary" /></div>
      <details><summary>Show prompt</summary><pre id="onboarding-starter-prompt" className="onboarding-prompt" ref={source}>{prompt}</pre></details>
    </div>
  </section>
}

export function Onboarding({ info, infoStatus, signInAvailable, checkingProjects, browserOrigin, onRetryInfo, onRefreshProjects, onClose }: OnboardingProps) {
  const [selected, setSelected] = useState<HarnessClientId | null>(null)
  const [transportOverride, setTransportOverride] = useState<OnboardingTransport | null>(null)

  return <section id="onboarding-panel" className="page" data-ground="desk"><div className="page-body">
    {onClose
      ? <div className="page-header"><h2 id="onboarding-title" className="page-title" tabIndex={-1}>Connect AI harness</h2><button id="onboarding-close" className="btn" data-variant="secondary" type="button" onClick={onClose}>Close</button></div>
      : <header id="onboarding-welcome"><LogoMark size={48} /><h2 id="onboarding-title" className="page-title" tabIndex={-1}>Welcome to Trace</h2><p className="page-subtitle">Your coding agent designs the boards. Connect it to get started.</p></header>}
    <AgentStrip clients={harnessClients(signInAvailable)} selected={selected} guideId={AGENT_GUIDE_ID}
      onToggle={() => setSelected(current => current ? null : DEFAULT_CLIENT)}
      onSelect={id => setSelected(current => current === id ? null : id)} />
    {selected
      ? <AgentGuide key={selected} clientId={selected} info={info} infoStatus={infoStatus} signInAvailable={signInAvailable} transport={transportOverride ?? defaultTransport(info)} browserOrigin={browserOrigin} onTransportChange={setTransportOverride} onRetryInfo={onRetryInfo} />
      : <p id="onboarding-hint">Choose your agent to see its setup steps.</p>}
    {!onClose && <>
      <FirstBoardCard />
      <div id="onboarding-listening"><span className="spinner" aria-hidden="true" /><span role="status">Waiting for your first project. It will appear here on its own.</span><button id="onboarding-refresh-projects" className="btn" data-variant="link" type="button" aria-disabled={checkingProjects} onClick={() => { if (!checkingProjects) onRefreshProjects() }}>{checkingProjects ? 'Checking…' : 'Refresh projects'}</button></div>
    </>}
    <Troubleshooting signInAvailable={signInAvailable} />
  </div></section>
}
