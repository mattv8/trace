import { useRef } from 'react'
import { CopyButton } from './CopyButton'
import { MetaRow } from './MetaRow'
import { buildHarnessGuide, buildVerifyPrompt, resolveMcpUrl } from './onboarding'
import type { HarnessClientId, HarnessGuide, OnboardingInfo, OnboardingTools, OnboardingTransport, SignInStep } from './onboarding'

export const AGENT_GUIDE_ID = 'onboarding-guide'

export interface AgentGuideProps {
  clientId: HarnessClientId
  info: OnboardingInfo | null
  infoStatus: 'loading' | 'ready' | 'failed'
  signInAvailable: boolean
  transport: OnboardingTransport
  browserOrigin: string
  onTransportChange: (transport: OnboardingTransport) => void
  onRetryInfo: () => void
}

function Command({ name, text }: { name: string; text: string }) {
  const source = useRef<HTMLElement>(null)
  return <div className="onboarding-command" data-step-command><code className="mono" tabIndex={0} role="group" aria-label={name} ref={source}>{text}</code><CopyButton target="step" name={name} text={text} source={source} /></div>
}

function SignInSteps({ steps, clientLabel }: { steps: readonly SignInStep[]; clientLabel: string }) {
  return <ol id="onboarding-sign-in-steps">{steps.map((step, position) => <li key={step.text} data-sign-in-step>
    <span>{step.text}</span>
    {step.snippet && <Command name={`${clientLabel} step ${position + 1}`} text={step.snippet} />}
    {step.link && <a className="btn" data-variant="secondary" href={step.link.href}>{step.link.label}</a>}
  </li>)}</ol>
}

function Configuration({ guide, snippet }: { guide: HarnessGuide; snippet: string }) {
  const primary = useRef<HTMLPreElement>(null)
  const secondary = useRef<HTMLPreElement>(null)
  const name = `${guide.clientLabel} configuration`
  return <>
    <p className="onboarding-note">{guide.prerequisite}</p>
    <div className="onboarding-block-bar"><span>{guide.primaryLabel}</span><div className="onboarding-block-actions">
      {guide.cursorInstallUrl && <a href={guide.cursorInstallUrl} className="btn" data-variant="secondary">Install in Cursor</a>}
      <CopyButton target="config" name={name} text={snippet} source={primary} />
    </div></div>
    <pre id="onboarding-config-snippet" className="onboarding-snippet mono" tabIndex={0} role="region" aria-label={name} ref={primary}>{snippet}</pre>
    <div className="onboarding-locations"><span>Merge into: </span><MetaRow items={guide.locations.map(location => location.includes('→') ? <span key={location}>{location}</span> : <code className="mono" key={location}>{location}</code>)} /></div>
    {guide.note && <p className="onboarding-note">{guide.note}</p>}
    <p className="onboarding-note">{guide.verifyHint}</p>
    {guide.secondarySnippet && guide.secondaryLabel && <details id="onboarding-secondary-config"><summary>{guide.secondaryLabel}</summary>
      <div className="onboarding-block-bar"><span className="muted">Optional setup alternative</span><CopyButton target="secondary" name={guide.secondaryLabel} text={guide.secondarySnippet} source={secondary} /></div>
      <pre id="onboarding-secondary-snippet" className="onboarding-snippet mono" tabIndex={0} role="region" aria-label={guide.secondaryLabel} ref={secondary}>{guide.secondarySnippet}</pre>
    </details>}
  </>
}

function AccountSetup({ guide }: { guide: HarnessGuide }) {
  const configuration = guide.primarySnippet && <>
    <p className="onboarding-note">Create a personal token under Account in the menu, then use it in this configuration.</p>
    <Configuration guide={guide} snippet={guide.primarySnippet} />
  </>
  if (!guide.signInSteps) return configuration
  return <>
    <SignInSteps steps={guide.signInSteps} clientLabel={guide.clientLabel} />
    {configuration && <details id="onboarding-token-config"><summary>Use a personal token instead</summary>{configuration}</details>}
  </>
}

function ServerSetup({ guide, info, onTransportChange }: { guide: HarnessGuide; info: OnboardingInfo | null; onTransportChange: (transport: OnboardingTransport) => void }) {
  const httpOff = info?.http_mcp_enabled === false
  return <>
    <div id="onboarding-transport" className="segmented" role="group" aria-label="MCP transport">
      <button type="button" data-transport="http" aria-pressed={guide.transport === 'http'} onClick={() => onTransportChange('http')}>Hosted HTTP (/mcp)</button>
      <button type="button" data-transport="stdio" aria-pressed={guide.transport === 'stdio'} onClick={() => onTransportChange('stdio')}>Local stdio</button>
    </div>
    {guide.transport === 'http' && httpOff && <div id="onboarding-local-http-warning" className="banner" data-tone="warning"><span>HTTP MCP is off because this local server has no token. Start it with <code className="mono">TRACE_TOKEN_FILE</code>, or use Local stdio.</span><div className="banner-actions"><button className="btn" data-variant="link" type="button" onClick={() => onTransportChange('stdio')}>Use Local stdio instead</button></div></div>}
    {guide.transport === 'http' && !httpOff && <p className="onboarding-note">This configuration uses the server token set with <code className="mono">TRACE_TOKEN_FILE</code>.</p>}
    {guide.primarySnippet && <Configuration guide={guide} snippet={guide.primarySnippet} />}
  </>
}

function ToolStatus({ name, found }: { name: string; found: boolean }) {
  return <span className="onboarding-tool-item"><span>{name}</span><span className="badge" data-status={found ? 'pass' : 'warning'}>{found ? 'Found' : 'Not found'}</span></span>
}

function ConnectionCheck({ tools }: { tools?: OnboardingTools }) {
  const source = useRef<HTMLPreElement>(null)
  const prompt = buildVerifyPrompt()
  return <details id="onboarding-check"><summary>Check the connection</summary>
    <div className="onboarding-block-bar"><span className="muted">Run this read-only prompt in your agent.</span><CopyButton target="verify" name="connection check prompt" text={prompt} source={source} /></div>
    <pre id="onboarding-verify-prompt" className="onboarding-prompt" ref={source}>{prompt}</pre>
    {tools && <div className="onboarding-tools"><span className="muted">Local tools</span><MetaRow items={[<ToolStatus name="KiCad" found={tools.kicad_cli} />, <ToolStatus name="ngspice" found={tools.ngspice} />]} /></div>}
  </details>
}

export function AgentGuide({ clientId, info, infoStatus, signInAvailable, transport, browserOrigin, onTransportChange, onRetryInfo }: AgentGuideProps) {
  const guide = buildHarnessGuide({ clientId, transport: signInAvailable ? 'http' : transport, mcpUrl: resolveMcpUrl(info, browserOrigin), browserOrigin })
  const waitingForInfo = !info && infoStatus === 'loading'
  const accountsHttpOff = signInAvailable && info?.http_mcp_enabled === false
  return <section id={AGENT_GUIDE_ID} aria-labelledby="onboarding-guide-title" data-agent={clientId}>
    <h3 id="onboarding-guide-title">Set up {guide.clientLabel}</h3>
    {!info && infoStatus === 'failed' && <div id="onboarding-error" className="banner" data-tone="error" role="alert"><span>Could not load server details. The address below is a default and may be wrong.</span><div className="banner-actions"><button className="btn" data-variant="link" type="button" onClick={onRetryInfo}>Retry</button></div></div>}
    {waitingForInfo ? <div id="onboarding-loading" className="empty-state" data-inline><span className="spinner" aria-hidden="true" /><span>Loading connection details…</span></div>
      : accountsHttpOff ? <div id="onboarding-http-off" className="banner" data-tone="warning"><span>HTTP MCP is off on this server. Ask your administrator to turn it on.</span></div>
        : <>
          {signInAvailable ? <AccountSetup guide={guide} /> : <ServerSetup guide={guide} info={info} onTransportChange={onTransportChange} />}
          <ConnectionCheck tools={signInAvailable ? undefined : info?.tools} />
        </>}
  </section>
}
