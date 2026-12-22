import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test } from 'vitest'
import { Onboarding } from './Onboarding.tsx'
import type { OnboardingProps } from './Onboarding.tsx'

const props: OnboardingProps = {
  info: { mode: 'local', http_mcp_enabled: false, mcp_path: '/mcp', public_url: '', project_count: 0, tools: { kicad_cli: true, ngspice: false } },
  infoStatus: 'ready', clientId: 'opencode', transportOverride: null, hasProjects: false, checkingProjects: false,
  browserOrigin: 'http://localhost:8300', onClientChange: () => {}, onTransportChange: () => {}, onRetryInfo: () => {}, onRefreshProjects: () => {},
}
const render = (changes: Partial<OnboardingProps> = {}) => renderToStaticMarkup(createElement(Onboarding, { ...props, ...changes }))

test('renders workspace controls and transport defaults based on server state', () => {
  const html = render()
  for (const id of ['panel', 'title', 'transport', 'summary', 'clients', 'config-snippet', 'verify-prompt', 'starter-prompt', 'troubleshooting', 'listening']) expect(html).toContain(`id="onboarding-${id}"`)
  for (const target of ['endpoint', 'config', 'verify', 'starter']) expect(html).toContain(`data-copy="${target}"`)
  expect(html).toContain('data-client="opencode"')
  expect(html).toContain('data-transport="http"')
  expect(html).toContain('data-transport="stdio" aria-pressed="true"')
  expect(html).not.toContain('id="onboarding-close"')
  expect(html).not.toContain('id="onboarding-local-http-warning"')
  expect(html).toContain('Found')
  expect(html).toContain('Not found')
  expect(html).not.toMatch(/role="(menu|menuitem|radiogroup)"/)
  expect(html).not.toMatch(/theme|verified design|production-ready/i)
  const hosted = render({ hasProjects: true, onClose: () => {}, transportOverride: 'http' })
  expect(hosted).toContain('id="onboarding-close"')
  expect(hosted).not.toContain('id="onboarding-listening"')
  expect(hosted).toContain('id="onboarding-local-http-warning"')
  expect(hosted).toContain('TRACE_TOKEN_FILE')
  expect(hosted).toContain('Use Local stdio instead')
})

test('shows loading and failed details while retaining fallback steps', () => {
  expect(render({ info: null, infoStatus: 'loading' })).toContain('id="onboarding-loading"')
  expect(render({ info: null, infoStatus: 'loading' })).toContain('class="spinner"')
  const failed = render({ info: null, infoStatus: 'failed' })
  expect(failed).toContain('id="onboarding-error"')
  expect(failed).toContain('id="onboarding-summary"')
  expect(failed).toContain('Retry')
  expect(failed).toContain('id="onboarding-step-starter"')
})

test('distinguishes hosted sign-in from legacy local HTTP', () => {
  const hosted = render({ info: { ...props.info!, mode: 'hosted', http_mcp_enabled: true }, transportOverride: 'http' })
  expect(hosted).toContain('OAuth')
  expect(hosted).toContain('Account')
  expect(hosted).toContain('personal token')
  const local = render({ info: { ...props.info!, http_mcp_enabled: true }, transportOverride: 'http' })
  expect(local).toContain('TRACE_TOKEN_FILE')
  expect(local).not.toContain('OAuth')
})

test('keeps refresh focusable and announces only the static listening message', () => {
  const html = render({ checkingProjects: true })
  expect(html).toMatch(/<span role="status">Waiting for your first project/)
  expect(html).toMatch(/id="onboarding-refresh-projects"[^>]*aria-disabled="true"/)
  expect(html).not.toMatch(/id="onboarding-refresh-projects"[^>]*\sdisabled=""/)
})

test('troubleshooting categories are neutral and commands are distinguished', () => {
  const html = render()
  expect(html.match(/class="badge" data-status="neutral"/g)).toHaveLength(6)
  expect(html).toContain('<code class="mono">TRACE_HOST</code>')
})
