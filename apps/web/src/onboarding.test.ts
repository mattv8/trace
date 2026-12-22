import { expect, test } from 'vitest'
import { buildCursorInstallLink, buildHarnessGuide, buildStarterPrompt, buildVerifyPrompt, defaultTransport, HARNESS_CLIENTS, resolveMcpUrl } from './onboarding'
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
  for (const { id, label } of HARNESS_CLIENTS) {
    for (const transport of ['http', 'stdio'] as const) {
      const guide = buildHarnessGuide({ clientId: id, transport, mcpUrl: 'https://example.test/mcp', browserOrigin: 'http://localhost:8300/' })
      expect(guide.clientLabel).toBe(label)
      expect(guide.locations.length).toBeGreaterThan(0)
      expect(guide.locations.every(location => !/[·•|]/.test(location))).toBe(true)
      if (['opencode', 'claude-code', 'cursor', 'claude-desktop', 'cline'].includes(id)) {
        expect(() => JSON.parse(guide.primarySnippet)).not.toThrow()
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
