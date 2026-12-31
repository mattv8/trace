import { expect, test } from 'vitest'
import { buildCursorInstallLink, buildHarnessGuide, buildStarterPrompt, buildVerifyPrompt, defaultTransport, HARNESS_CLIENTS, harnessClients, resolveMcpUrl } from './onboarding'
import type { OnboardingInfo } from './onboarding'

const info: OnboardingInfo = {
  mode: 'hosted', http_mcp_enabled: true, mcp_path: 'custom', public_url: ' https://example.test/// ',
  project_count: 0, tools: { kicad_cli: true, ngspice: false },
}

test('selects HTTP only when enabled', () => {
  expect(defaultTransport(info)).toBe('http')
  expect(defaultTransport({ ...info, http_mcp_enabled: false })).toBe('stdio')
  expect(defaultTransport(null)).toBe('stdio')
})

test('resolves endpoint precedence, paths and defaults', () => {
  expect(resolveMcpUrl(info, 'https://browser.test')).toBe('https://example.test/custom')
  expect(resolveMcpUrl({ ...info, public_url: '', mcp_path: ' ' }, ' https://browser.test/ ')).toBe('https://browser.test/mcp')
  expect(resolveMcpUrl(null, '')).toBe('http://127.0.0.1:8300/mcp')
})

test('generates transport-specific configurations for all clients', () => {
  const syntax = {
    opencode: '{env:TRACE_MCP_TOKEN}',
    'claude-code': '${TRACE_MCP_TOKEN}',
    codex: 'bearer_token_env_var = "TRACE_MCP_TOKEN"',
    cursor: '${env:TRACE_MCP_TOKEN}',
    'claude-desktop': '--header-file',
    continue: '${{ secrets.TRACE_MCP_TOKEN }}',
    cline: '<YOUR_TRACE_TOKEN>',
  }
  for (const { id, label } of harnessClients(false)) {
    if (id === 'chatgpt') continue
    for (const transport of ['http', 'stdio'] as const) {
      const guide = buildHarnessGuide({ clientId: id, transport, mcpUrl: 'https://example.test/mcp', browserOrigin: 'http://localhost:8300/' })
      expect(guide.clientLabel).toBe(label)
      expect(guide.locations.length).toBeGreaterThan(0)
      expect(guide.locations.every(location => !/[·•|]/.test(location))).toBe(true)
      if (['opencode', 'claude-code', 'cursor', 'claude-desktop', 'cline'].includes(id)) {
        expect(() => JSON.parse(guide.primarySnippet!)).not.toThrow()
      }
      if (transport === 'http') {
        expect(guide.primarySnippet).toContain(syntax[id])
      } else {
        expect(guide.primarySnippet).toContain('/ABSOLUTE/PATH/TO/trace/.trace')
        expect(guide.primarySnippet).toContain('http://localhost:8300')
        expect(guide.primarySnippet).not.toMatch(/Bearer|TRACE_MCP_TOKEN/)
        expect(guide.cursorInstallUrl).toBeUndefined()
      }
    }
  }
})

test('generates structured OpenCode remote and local configurations', () => {
  const guide = (transport: 'http' | 'stdio') => buildHarnessGuide({
    clientId: 'opencode', transport, mcpUrl: 'https://example.test/mcp', browserOrigin: 'http://localhost:8300/',
  })
  expect(JSON.parse(guide('http').primarySnippet!)).toEqual({
    $schema: 'https://opencode.ai/config.json',
    mcp: { servers: { trace: { type: 'remote', url: 'https://example.test/mcp', oauth: false, headers: { Authorization: 'Bearer {env:TRACE_MCP_TOKEN}' } } } },
  })
  expect(JSON.parse(guide('stdio').primarySnippet!)).toEqual({
    $schema: 'https://opencode.ai/config.json',
    mcp: { servers: { trace: {
      type: 'local', command: ['uv', 'run', '--directory', '/ABSOLUTE/PATH/TO/trace', '--frozen', 'tracecad', 'mcp'],
      environment: { TRACE_HOME: '/ABSOLUTE/PATH/TO/trace/.trace', TRACE_URL: 'http://localhost:8300' },
    } } },
  })
})

test('sign-in guides exist only for supported HTTP clients and contain no credentials', () => {
  expect(HARNESS_CLIENTS.map(client => client.id)).toEqual(['claude-desktop', 'claude-code', 'cursor', 'chatgpt', 'cline', 'continue', 'opencode', 'codex'])
  expect(harnessClients(false).some(client => client.id === 'chatgpt')).toBe(false)
  expect(harnessClients(true)).toEqual(HARNESS_CLIENTS)
  for (const { id } of HARNESS_CLIENTS) {
    const guide = buildHarnessGuide({ clientId: id, transport: 'http', mcpUrl: 'https://example.test/mcp' })
    expect(guide.signInSteps).not.toBeNull()
    expect(JSON.stringify(guide.signInSteps)).not.toMatch(/authorization|bearer|token/i)
    expect(guide.signInSteps!.at(-1)!.text).toMatch(/sign in.*allow/i)
    expect(buildHarnessGuide({ clientId: id, transport: 'stdio', mcpUrl: 'https://example.test/mcp' }).signInSteps).toBeNull()
  }
  expect(buildHarnessGuide({ clientId: 'chatgpt', transport: 'http', mcpUrl: 'https://example.test/mcp' }).primarySnippet).toBeUndefined()
})

test('sign-in commands leave plain addresses unquoted so they work in any shell', () => {
  for (const clientId of ['claude-code', 'opencode', 'codex'] as const) {
    const [first] = buildHarnessGuide({ clientId, transport: 'http', mcpUrl: 'https://example.test:8443/mcp' }).signInSteps!
    expect(first.snippet).toMatch(/ https:\/\/example\.test:8443\/mcp$/)
  }
})

test('sign-in commands quote shell metacharacters and Cursor link contains only the URL', () => {
  const url = "https://example.test/mcp?x=$(touch bad)&name=it's"
  for (const id of ['claude-code', 'opencode', 'codex'] as const) {
    const steps = buildHarnessGuide({ clientId: id, transport: 'http', mcpUrl: url }).signInSteps!
    expect(steps[0].snippet).toContain("'https://example.test/mcp?x=$(touch bad)&name=it'\\''s'")
  }
  const steps = buildHarnessGuide({ clientId: 'cursor', transport: 'http', mcpUrl: url }).signInSteps!
  const link = new URL(steps.find(step => step.link)!.link!.href)
  const bytes = Uint8Array.from(atob(link.searchParams.get('config')!), char => char.charCodeAt(0))
  expect(JSON.parse(new TextDecoder().decode(bytes))).toEqual({ url })
})

test('encodes a UTF-8 Cursor HTTP installation payload', () => {
  const url = 'https://example.test/電路'
  const link = new URL(buildCursorInstallLink(url))
  expect(`${link.protocol}//${link.host}${link.pathname}`).toBe('cursor://anysphere.cursor-deeplink/mcp/install')
  expect(link.searchParams.get('name')).toBe('trace')
  const bytes = Uint8Array.from(atob(link.searchParams.get('config')!), char => char.charCodeAt(0))
  expect(JSON.parse(new TextDecoder().decode(bytes))).toEqual({ url, headers: { Authorization: 'Bearer ${env:TRACE_MCP_TOKEN}' } })
  expect(buildHarnessGuide({ clientId: 'cursor', transport: 'http', mcpUrl: url }).cursorInstallUrl).toBe(link.toString())
})

test('prompts preserve read-only and verification boundaries', () => {
  const verify = buildVerifyPrompt()
  const starter = buildStarterPrompt()
  expect(verify).toContain('Do not create or change anything.')
  expect(starter).toContain('not evidence of passing ERC or DRC, complete routing, or fabrication readiness')
  for (const prompt of [verify, starter]) {
    expect(prompt).not.toMatch(/theme|verified design|production-ready/i)
  }
})

test('Continue uses the exact multiline bridge configuration with a JSON-quoted URL', () => {
  const url = 'https://example.test/mcp?name="trace"'
  const steps = buildHarnessGuide({ clientId: 'continue', transport: 'http', mcpUrl: url }).signInSteps!
  expect(steps[0].snippet).toBe(`mcpServers:\n  - name: trace\n    command: npx\n    args: ["-y", "mcp-remote", ${JSON.stringify(url)}]`)
})
