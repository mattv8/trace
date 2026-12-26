import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test } from 'vitest'
import { AgentGuide } from './AgentGuide'
import type { AgentGuideProps } from './AgentGuide'
import { Onboarding } from './Onboarding.tsx'
import type { OnboardingProps } from './Onboarding.tsx'
import { harnessClients } from './onboarding'
import type { OnboardingInfo } from './onboarding'

const localInfo: OnboardingInfo = { mode: 'local', http_mcp_enabled: false, mcp_path: '/mcp', public_url: '', project_count: 0, tools: { kicad_cli: true, ngspice: false } }
const hostedInfo: OnboardingInfo = { ...localInfo, mode: 'hosted', http_mcp_enabled: true, public_url: 'https://trace.example.test' }

const page: OnboardingProps = {
  info: localInfo, infoStatus: 'ready', signInAvailable: false, checkingProjects: false,
  browserOrigin: 'http://localhost:8300', onRetryInfo: () => {}, onRefreshProjects: () => {},
}
const guide: AgentGuideProps = {
  clientId: 'opencode', info: hostedInfo, infoStatus: 'ready', signInAvailable: true, transport: 'http',
  browserOrigin: 'http://localhost:8300', onTransportChange: () => {}, onRetryInfo: () => {},
}
const renderPage = (changes: Partial<OnboardingProps> = {}) => renderToStaticMarkup(createElement(Onboarding, { ...page, ...changes }))
const renderGuide = (changes: Partial<AgentGuideProps> = {}) => renderToStaticMarkup(createElement(AgentGuide, { ...guide, ...changes }))

test('first login welcomes the user with the strip, a first board and a waiting line', () => {
  const html = renderPage()
  for (const id of ['panel', 'title', 'strip', 'hint', 'first-board', 'starter-prompt', 'listening', 'troubleshooting']) expect(html).toContain(`id="onboarding-${id}"`)
  expect(html).toContain('Welcome to Trace')
  expect(html).toContain('data-copy="starter"')
  expect(html).not.toContain('id="onboarding-close"')
  expect(html).not.toContain('id="onboarding-guide"')
  expect(html).not.toContain('aria-pressed="true"')
  expect(html).not.toMatch(/role="(menu|menuitem|radiogroup)"/)
  expect(html).not.toMatch(/theme|verified design|production-ready/i)
})

test('the menu page has a title and Close, without the first-login content', () => {
  const html = renderPage({ onClose: () => {} })
  expect(html).toContain('Connect AI harness')
  for (const id of ['close', 'strip', 'troubleshooting']) expect(html).toContain(`id="onboarding-${id}"`)
  for (const id of ['welcome', 'first-board', 'listening']) expect(html).not.toContain(`id="onboarding-${id}"`)
})

test('offers ChatGPT and account troubleshooting only where sign-in exists', () => {
  const local = renderPage()
  expect(local).not.toContain('data-client="chatgpt"')
  expect(local.match(/data-issue=/g)).toHaveLength(6)
  const account = renderPage({ info: hostedInfo, signInAvailable: true })
  expect(account).toContain('data-client="chatgpt"')
  expect(account).not.toContain('data-issue="unauthorized-local"')
  expect(account).not.toContain('data-issue="store-mismatch"')
})

test('keeps refresh focusable and announces only the static waiting message', () => {
  const html = renderPage({ checkingProjects: true })
  expect(html).toMatch(/<span role="status">Waiting for your first project/)
  expect(html).toMatch(/id="onboarding-refresh-projects"[^>]*aria-disabled="true"/)
  expect(html).not.toMatch(/id="onboarding-refresh-projects"[^>]*\sdisabled=""/)
})

test('account users see sign-in first and never local stdio', () => {
  for (const { id } of harnessClients(true)) {
    const html = renderGuide({ clientId: id, transport: 'stdio' })
    expect(html).not.toMatch(/data-transport|stdio|TRACE_TOKEN_FILE|Local tools/)
    expect(html).toContain('id="onboarding-verify-prompt"')
    expect(html).toContain('id="onboarding-sign-in-steps"')
    expect(html).not.toContain('id="onboarding-token-config"')
    expect(html).not.toContain('id="onboarding-config-snippet"')
    if (id !== 'cursor') expect(html).toContain('trace.example.test/mcp')
  }
})

test('a token server without accounts shows the token configuration, not sign-in', () => {
  const html = renderGuide({ signInAvailable: false })
  expect(html).toContain('data-transport="http" aria-pressed="true"')
  expect(html).toContain('id="onboarding-config-snippet"')
  expect(html).toContain('TRACE_TOKEN_FILE')
  expect(html).not.toMatch(/onboarding-sign-in-steps|onboarding-token-config|personal token/)
  expect(html).not.toContain('id="onboarding-local-http-warning"')
})

test('an untokened local server warns about HTTP and reports local tools', () => {
  const http = renderGuide({ info: localInfo, signInAvailable: false })
  expect(http).toContain('id="onboarding-local-http-warning"')
  expect(http).toContain('Use Local stdio instead')
  const stdio = renderGuide({ info: localInfo, signInAvailable: false, transport: 'stdio' })
  expect(stdio).toContain('data-transport="stdio" aria-pressed="true"')
  expect(stdio).not.toContain('id="onboarding-local-http-warning"')
  expect(stdio).toContain('Found')
  expect(stdio).toContain('Not found')
})

test('waits for server details, then falls back visibly when they fail', () => {
  const loading = renderGuide({ info: null, infoStatus: 'loading' })
  expect(loading).toContain('id="onboarding-loading"')
  expect(loading).not.toContain('localhost:8300')
  const failed = renderGuide({ info: null, infoStatus: 'failed' })
  expect(failed).toContain('id="onboarding-error"')
  expect(failed).toContain('Retry')
  expect(failed).toContain('localhost:8300/mcp')
})

test('sends account users to their administrator when HTTP MCP is off', () => {
  const html = renderGuide({ info: { ...hostedInfo, http_mcp_enabled: false } })
  expect(html).toContain('id="onboarding-http-off"')
  expect(html).not.toContain('id="onboarding-sign-in-steps"')
})

test('hosted 401 advice matches the server account mode', () => {
  const account = renderPage({ info: hostedInfo, signInAvailable: true })
  const local = renderPage()
  const accountFix = "Remove any token or Authorization header from the client's configuration, then follow your agent's setup steps again and choose Allow."
  expect(account).toContain(accountFix.replaceAll("'", '&#x27;'))
  expect(local).not.toContain('Remove any token or Authorization')
  expect(local).toContain('Check that the client sends the server token from <code class="mono">TRACE_TOKEN_FILE</code>, using that client&#x27;s environment variable syntax.')
  expect(account).not.toContain('Check that the client sends the server token from')
  expect(account).toContain('401 hosted')
})
