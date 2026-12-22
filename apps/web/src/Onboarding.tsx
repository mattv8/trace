import { useEffect, useRef, useState } from 'react'
import { MetaRow } from './MetaRow'
import { copyLabel } from './package'
import type { CopyState } from './package'
import { buildHarnessGuide, buildStarterPrompt, buildVerifyPrompt, defaultTransport, HARNESS_CLIENTS, resolveMcpUrl } from './onboarding'
import type { HarnessClientId, OnboardingInfo, OnboardingTransport } from './onboarding'
import './Onboarding.css'

export interface OnboardingProps {
  info: OnboardingInfo | null
  infoStatus: 'loading' | 'ready' | 'failed'
  clientId: HarnessClientId
  transportOverride: OnboardingTransport | null
  hasProjects: boolean
  checkingProjects: boolean
  browserOrigin: string
  onClientChange: (clientId: HarnessClientId) => void
  onTransportChange: (transport: OnboardingTransport) => void
  onRetryInfo: () => void
  onRefreshProjects: () => void
  onClose?: () => void
}

const issues = [
  ['unauthorized-local', '401 local', <>HTTP <code className="mono">/mcp</code> returns 401 while the web UI opens without a token</>, <>Use Local stdio for untokened local servers, or start <code className="mono">tracecad serve</code> with <code className="mono">TRACE_TOKEN_FILE</code>.</>],
  ['unauthorized-hosted', '401 token', <>Hosted <code className="mono">/mcp</code> returns 401 Unauthorized</>, <>Sign in and approve the client again, or check your personal token and the client's environment variable syntax.</>],
  ['invalid-host', '400 host', 'Server returns 400 Invalid host', <>Set <code className="mono">TRACE_HOST</code> to your domain and preserve the Host header in your reverse proxy.</>],
  ['cross-origin', '403 origin', 'Server returns 403 Cross-origin request denied', <>Set <code className="mono">TRACE_PUBLIC_URL</code> matching <code className="mono">TRACE_HOST</code> and connect with standard Streamable HTTP rather than a browser origin.</>],
  ['store-mismatch', 'Store path', <><code className="mono">project_create</code> succeeds in the agent, but the web UI still shows no projects</>, <>Pin an identical absolute <code className="mono">TRACE_HOME</code> directory across your stdio MCP config, tracecad worker, and <code className="mono">tracecad serve</code>.</>],
  ['worker-queued', 'Queued job', 'Project opens, but preview or check jobs stay queued', <>Start <code className="mono">uv run tracecad worker</code> against the same <code className="mono">TRACE_HOME</code> (or verify the Docker worker container is running).</>],
] as const

export function Onboarding({ info, infoStatus, clientId, transportOverride, hasProjects, checkingProjects, browserOrigin, onClientChange, onTransportChange, onRetryInfo, onRefreshProjects, onClose }: OnboardingProps) {
  const transport = transportOverride ?? defaultTransport(info)
  const mcpUrl = resolveMcpUrl(info, browserOrigin)
  const guide = buildHarnessGuide({ clientId, transport, mcpUrl, browserOrigin })
  const verifyPrompt = buildVerifyPrompt()
  const starterPrompt = buildStarterPrompt()
  const [activeCopy, setActiveCopy] = useState<{ target: string; srTarget: string; state: CopyState } | null>(null)
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(timer.current), [])

  function copy(target: string, srTarget: string, text: string, selectId: string) {
    const finish = (state: CopyState) => {
      window.clearTimeout(timer.current)
      setActiveCopy({ target, srTarget, state })
      timer.current = window.setTimeout(() => setActiveCopy(null), 2000)
    }
    const selectElementText = (id: string) => {
      const element = document.getElementById(id)
      const selection = window.getSelection()
      if (element && selection) {
        const range = document.createRange()
        range.selectNodeContents(element)
        selection.removeAllRanges()
        selection.addRange(range)
      }
    }
    const fail = () => { selectElementText(selectId); finish('failed') }
    if (!navigator.clipboard?.writeText) {
      fail()
      return
    }
    void navigator.clipboard.writeText(text).then(() => finish('copied'), fail)
  }
  const copyButton = (target: string, srTarget: string, text: string, selectId: string) => <button className="btn" data-variant="secondary" type="button" data-copy={target} onClick={() => copy(target, srTarget, text, selectId)}>{copyLabel(activeCopy?.target === target ? activeCopy.state : 'idle')}<span className="sr-only"> {srTarget}</span></button>
  const endpoint = transport === 'http' ? mcpUrl : 'uv run --directory /ABSOLUTE/PATH/TO/trace --frozen tracecad mcp'
  const endpointLabel = transport === 'http' ? 'MCP endpoint' : 'MCP command'

  return <section id="onboarding-panel" className="page"><div className="page-body">
    <div className="page-header"><div><h2 id="onboarding-title" className="page-title" tabIndex={-1}>Connect your AI harness</h2><p className="page-subtitle">Add Trace as an MCP server in your coding agent to create and inspect projects.</p></div>
      {onClose && <button id="onboarding-close" className="btn" data-variant="secondary" type="button" onClick={onClose}>Close</button>}
    </div>
    {!hasProjects && <div id="onboarding-listening" className="banner" data-tone="info"><span role="status">Waiting for your first project. This page checks every 5 seconds.</span><div className="banner-actions"><button id="onboarding-refresh-projects" className="btn" data-variant="link" type="button" aria-disabled={checkingProjects} onClick={() => { if (!checkingProjects) onRefreshProjects() }}>{checkingProjects ? 'Checking…' : 'Refresh projects'}</button></div></div>}
    <div id="onboarding-transport-bar" className="toolbar"><div id="onboarding-transport" className="segmented" role="group" aria-label="MCP transport">
      <button type="button" data-transport="http" aria-pressed={transport === 'http'} onClick={() => onTransportChange('http')}>Hosted HTTP (/mcp)</button>
      <button type="button" data-transport="stdio" aria-pressed={transport === 'stdio'} onClick={() => onTransportChange('stdio')}>Local stdio</button>
    </div></div>
    {transport === 'http' && info !== null && !info.http_mcp_enabled && <div id="onboarding-local-http-warning" className="banner" data-tone="warning"><span>{info.mode === 'local' ? <>HTTP MCP is off because this local server has no token. Start it with <code className="mono">TRACE_TOKEN_FILE</code>, or use Local stdio.</> : <>HTTP MCP is unavailable on this server.</>}</span><div className="banner-actions"><button className="btn" data-variant="link" type="button" onClick={() => onTransportChange('stdio')}>Use Local stdio instead</button></div></div>}
    {infoStatus === 'loading' && !info && <div id="onboarding-loading" className="empty-state" data-inline><span className="spinner" aria-hidden="true" /><span>Loading connection details…</span></div>}
    {infoStatus === 'failed' && !info && <div id="onboarding-error" className="empty-state" data-inline><strong className="empty-state-title">Could not load server details</strong><span>Default configuration templates are shown below.</span><button className="btn" data-variant="secondary" type="button" onClick={onRetryInfo}>Retry</button></div>}
    {(info || infoStatus !== 'loading') && <dl id="onboarding-summary" className="kv"><dt>{endpointLabel}</dt><dd className="onboarding-summary-value"><code id="onboarding-endpoint" className="mono">{endpoint}</code> {copyButton('endpoint', endpointLabel, endpoint, 'onboarding-endpoint')}</dd>
      <dt>Authentication</dt><dd>{transport === 'http' ? info?.http_mcp_enabled === false ? <>HTTP MCP unavailable</> : info?.mode === 'local' ? <>Legacy bearer token configured with <code className="mono">TRACE_TOKEN_FILE</code></> : <>Interactive OAuth or personal token</> : <>None, local OS user boundary (<code className="mono">0700</code> store)</>}</dd>
      {info && <><dt>Local tools</dt><dd><MetaRow items={[<span className="onboarding-tool-item"><span>KiCad</span><span className="badge" data-status={info.tools.kicad_cli ? 'pass' : 'warning'}>{info.tools.kicad_cli ? 'Found' : 'Not found'}</span></span>, <span className="onboarding-tool-item"><span>ngspice</span><span className="badge" data-status={info.tools.ngspice ? 'pass' : 'warning'}>{info.tools.ngspice ? 'Found' : 'Not found'}</span></span>]} /></dd></>}
    </dl>}
    <span className="sr-only" aria-live="polite">{activeCopy ? `${copyLabel(activeCopy.state)} ${activeCopy.srTarget}` : ''}</span>
    <section id="onboarding-step-connect"><h2 className="section-title">Step 1: Add Trace to your client</h2>
      <div id="onboarding-clients" className="segmented" role="group" aria-label="AI client">{HARNESS_CLIENTS.map(client => <button key={client.id} type="button" data-client={client.id} aria-pressed={clientId === client.id} onClick={() => onClientChange(client.id)}>{client.label}</button>)}</div>
      {transport === 'http' && info?.mode !== 'local' && <p className="onboarding-note">For interactive OAuth, enter the MCP endpoint above in your client, then sign in and approve access. If your client does not support interactive sign-in, create a personal token in the Account menu and use the token configuration below with <code className="mono">TRACE_MCP_TOKEN</code>. Never commit a token to a repository.</p>}
      {transport === 'http' && <p className="onboarding-note">{info?.mode === 'local' ? 'The configurations below use the legacy loopback server token.' : 'The configurations below are the personal token fallback, not interactive OAuth.'}</p>}
      <p className="onboarding-note">{guide.prerequisite}</p><div className="onboarding-block-bar"><span>{guide.primaryLabel}</span><div className="onboarding-summary-value">{guide.cursorInstallUrl && <a href={guide.cursorInstallUrl} className="btn" data-variant="secondary">Install in Cursor</a>}{copyButton('config', `${guide.clientLabel} configuration`, guide.primarySnippet, 'onboarding-config-snippet')}</div></div>
      <pre id="onboarding-config-snippet" className="onboarding-snippet mono" tabIndex={0} role="region" aria-label={`${guide.clientLabel} configuration`}>{guide.primarySnippet}</pre>
      <div className="onboarding-locations"><span>Merge into: </span><MetaRow items={guide.locations.map(loc => <code className="mono" key={loc}>{loc}</code>)} /></div>
      {guide.note && <p className="onboarding-note">{guide.note}</p>}<p className="onboarding-note">{guide.verifyHint}</p>
      {guide.secondarySnippet && guide.secondaryLabel && <details id="onboarding-secondary-config"><summary className="section-title">{guide.secondaryLabel}</summary><div className="onboarding-block-bar"><span className="muted">Optional setup alternative</span>{copyButton('secondary', guide.secondaryLabel, guide.secondarySnippet, 'onboarding-secondary-snippet')}</div><pre id="onboarding-secondary-snippet" className="onboarding-snippet mono" tabIndex={0} role="region" aria-label={guide.secondaryLabel}>{guide.secondarySnippet}</pre></details>}
    </section>
    <section id="onboarding-step-check"><div className="onboarding-step-head"><h2 className="section-title">Step 2: Check the connection</h2>{copyButton('verify', 'connection check prompt', verifyPrompt, 'onboarding-verify-prompt')}</div><p className="onboarding-note">Run this read-only prompt in your client to confirm tools and store access.</p><pre id="onboarding-verify-prompt" className="onboarding-prompt">{verifyPrompt}</pre></section>
    <section id="onboarding-step-starter"><div className="onboarding-step-head"><h2 className="section-title">Step 3: Create a first revision</h2>{copyButton('starter', 'first revision prompt', starterPrompt, 'onboarding-starter-prompt')}</div><p className="onboarding-note">Creates a minimal 2-layer LED board, queues preview and engineering checks, and returns a deep link. Ensure <code className="mono">tracecad worker</code> (or the Docker worker service) is running against the same store.</p><pre id="onboarding-starter-prompt" className="onboarding-prompt">{starterPrompt}</pre></section>
    <details id="onboarding-troubleshooting"><summary className="section-title">Troubleshooting</summary><div className="onboarding-issue-list" role="list">{issues.map(([id, label, symptom, fix]) => <div className="record-row onboarding-issue" role="listitem" data-issue={id} key={id}><span className="badge" data-status="neutral">{label}</span><span>{symptom}</span><span className="muted">{fix}</span></div>)}</div></details>
  </div></section>
}
