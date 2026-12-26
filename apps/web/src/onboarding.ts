export interface OnboardingTools {
  kicad_cli: boolean
  ngspice: boolean
}

export interface OnboardingInfo {
  mode: 'hosted' | 'local'
  http_mcp_enabled: boolean
  mcp_path: string
  public_url: string
  project_count: number | null
  tools: OnboardingTools
}

export type OnboardingTransport = 'http' | 'stdio'
export type HarnessClientId = 'opencode' | 'claude-code' | 'codex' | 'cursor' | 'claude-desktop' | 'continue' | 'cline' | 'chatgpt'

export const HARNESS_CLIENTS: readonly { id: HarnessClientId; label: string }[] = [
  { id: 'claude-desktop', label: 'Claude Desktop' },
  { id: 'claude-code', label: 'Claude Code' },
  { id: 'cursor', label: 'Cursor' },
  { id: 'chatgpt', label: 'ChatGPT' },
  { id: 'cline', label: 'Cline' },
  { id: 'continue', label: 'Continue' },
  { id: 'opencode', label: 'OpenCode' },
  { id: 'codex', label: 'Codex' },
]

export function harnessClients(signInAvailable: boolean): typeof HARNESS_CLIENTS {
  return signInAvailable ? HARNESS_CLIENTS : HARNESS_CLIENTS.filter(client => client.id !== 'chatgpt')
}

export const TRACE_SERVER_NAME = 'trace'
export const TRACE_TOKEN_ENV = 'TRACE_MCP_TOKEN'
export const TRACE_TOKEN_PLACEHOLDER = '<YOUR_TRACE_TOKEN>'
export const TRACE_HEADERS_FILE_PLACEHOLDER = '/ABSOLUTE/PRIVATE/PATH/trace-headers.txt'
export const TRACE_REPO_PLACEHOLDER = '/ABSOLUTE/PATH/TO/trace'
export const TRACE_HOME_PLACEHOLDER = '/ABSOLUTE/PATH/TO/trace/.trace'

export function defaultTransport(info: OnboardingInfo | null | undefined): OnboardingTransport {
  return info?.http_mcp_enabled === true ? 'http' : 'stdio'
}

export function resolveMcpUrl(info: OnboardingInfo | null | undefined, browserOrigin: string): string {
  const base = (info?.public_url?.trim() || browserOrigin.trim() || 'http://127.0.0.1:8300').replace(/\/+$/, '')
  const path = info?.mcp_path?.trim() || '/mcp'
  return `${base}${path.startsWith('/') ? path : `/${path}`}`
}

export interface HarnessGuideOptions {
  clientId: HarnessClientId
  transport: OnboardingTransport
  mcpUrl: string
  browserOrigin?: string
}

export interface SignInStep {
  text: string
  snippet?: string
  link?: { href: string; label: string }
}

export interface HarnessGuide {
  clientId: HarnessClientId
  clientLabel: string
  transport: OnboardingTransport
  primaryLabel: string
  primarySnippet?: string
  signInSteps: readonly SignInStep[] | null
  secondaryLabel?: string
  secondarySnippet?: string
  cursorInstallUrl?: string
  locations: string[]
  prerequisite: string
  verifyHint: string
  note?: string
}

const clientDetails: Record<HarnessClientId, { locations: string[]; verifyHint: string }> = {
  opencode: { locations: ['~/.config/opencode/opencode.json', 'opencode.json'], verifyHint: 'Run opencode mcp list or check /mcps in OpenCode.' },
  'claude-code': { locations: ['~/.claude.json', '.mcp.json'], verifyHint: 'Run claude mcp get trace or check /mcp in Claude Code.' },
  codex: { locations: ['~/.codex/config.toml', '.codex/config.toml'], verifyHint: 'Run codex mcp list or check /mcp in Codex.' },
  cursor: { locations: ['~/.cursor/mcp.json', '.cursor/mcp.json'], verifyHint: 'Open Cursor Settings → MCP and confirm trace shows green.' },
  'claude-desktop': { locations: ['~/Library/Application Support/Claude/claude_desktop_config.json', '%APPDATA%\\Claude\\claude_desktop_config.json'], verifyHint: 'Restart Claude Desktop and check Settings → Developer → trace.' },
  chatgpt: { locations: ['ChatGPT → Plugins'], verifyHint: 'Open the plugin in ChatGPT and check its tools.' },
  continue: { locations: ['~/.continue/config.yaml', '~/.continue/.env'], verifyHint: 'Reload Continue config and check the MCP tools list.' },
  cline: { locations: ['Cline → MCP Servers → Configure MCP Servers'], verifyHint: 'Confirm trace connects in Cline MCP Servers using streamableHttp.' },
}

const json = (value: unknown): string => JSON.stringify(value, null, 2)
const server = (value: object): string => json({ mcpServers: { trace: value } })

export function buildCursorInstallLink(mcpUrl: string): string {
  return cursorLink({ url: mcpUrl, headers: { Authorization: 'Bearer ${env:TRACE_MCP_TOKEN}' } })
}

function cursorLink(value: object): string {
  const config = JSON.stringify(value)
  const bytes = new TextEncoder().encode(config)
  const encoded = btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(''))
  return `cursor://anysphere.cursor-deeplink/mcp/install?${new URLSearchParams({ name: TRACE_SERVER_NAME, config: encoded })}`
}

const SHELL_SAFE = /^[A-Za-z0-9._~:/%+-]+$/

// Plain URLs stay unquoted because Windows cmd.exe passes single quotes through literally.
function shellQuote(value: string): string {
  return SHELL_SAFE.test(value) ? value : `'${value.replace(/'/g, "'\\''")}'`
}

function signInSteps(clientId: HarnessClientId, mcpUrl: string): readonly SignInStep[] {
  const quotedUrl = shellQuote(mcpUrl)
  let steps: SignInStep[]
  switch (clientId) {
    case 'claude-desktop':
      steps = [
        { text: 'Make sure Trace is reachable from the public internet over HTTPS on port 443. In Claude, open Customize → Connectors → Add custom connector.' },
        { text: 'Paste the MCP URL, continue, select OAuth and Automatic registration (DCR), and add the connector.', snippet: mcpUrl },
        { text: 'Connect the connector.' },
      ]
      break
    case 'claude-code':
      steps = [{ text: 'Add Trace in a terminal.', snippet: `claude mcp add --scope user --transport http trace ${quotedUrl}` }, { text: 'In Claude Code, run /mcp and select trace to authenticate.' }]
      break
    case 'cursor':
      steps = [{ text: 'Install Trace in Cursor.', link: { href: cursorLink({ url: mcpUrl }), label: 'Install in Cursor' } }, { text: 'Open MCP settings and select trace to authenticate.' }]
      break
    case 'chatgpt':
      steps = [{ text: 'Make sure Trace is reachable from the public internet over HTTPS. In ChatGPT, open Plugins and choose Add custom MCP server.' }, { text: 'Enter a name and paste the MCP URL, choose OAuth for authentication, and create the plugin.', snippet: mcpUrl }]
      break
    case 'opencode':
      steps = [{ text: 'Add Trace in a terminal.', snippet: `opencode mcp add trace --global --url ${quotedUrl}` }, { text: 'In OpenCode, run /mcps and select trace to authenticate.' }]
      break
    case 'codex':
      steps = [{ text: 'Add Trace in a terminal.', snippet: `codex mcp add trace --url ${quotedUrl}` }, { text: 'Start authentication.', snippet: 'codex mcp login trace' }]
      break
    case 'cline':
      steps = [{ text: 'In Cline, select the MCP Servers icon and open the Remote Servers tab.' }, { text: 'Enter trace as the Server Name, paste the MCP URL as the Server URL, choose Streamable HTTP as the Transport Type, and choose Add Server.', snippet: mcpUrl }, { text: 'In the server list, choose Authenticate on trace.' }]
      break
    case 'continue':
      steps = [{ text: 'Add Trace to ~/.continue/config.yaml. Continue signs in through mcp-remote, a small bridge that runs with Node.js.', snippet: `mcpServers:\n  - name: trace\n    command: npx\n    args: ["-y", "mcp-remote", ${JSON.stringify(mcpUrl)}]` }, { text: 'Reload the Continue config. Your browser opens to sign in.' }]
      break
  }
  return [...steps, { text: 'Sign in to Trace when asked, then choose Allow.' }]
}

function httpGuide(clientId: HarnessClientId, mcpUrl: string): Partial<HarnessGuide> {
  switch (clientId) {
    case 'opencode':
      return {
        primarySnippet: json({ $schema: 'https://opencode.ai/config.json', mcp: { servers: { trace: { type: 'remote', url: mcpUrl, oauth: false, headers: { Authorization: 'Bearer {env:TRACE_MCP_TOKEN}' } } } } }),
        secondaryLabel: 'CLI command',
        secondarySnippet: `opencode mcp add --global --url ${JSON.stringify(mcpUrl)} --header "Authorization=Bearer {env:TRACE_MCP_TOKEN}" trace`,
      }
    case 'claude-code':
      return {
        primarySnippet: server({ type: 'http', url: mcpUrl, headers: { Authorization: 'Bearer ${TRACE_MCP_TOKEN}' } }),
        secondaryLabel: 'CLI command',
        secondarySnippet: `claude mcp add --scope user --transport http trace ${JSON.stringify(mcpUrl)} --header 'Authorization: Bearer \${TRACE_MCP_TOKEN}'`,
      }
    case 'codex':
      return { primaryLabel: 'TOML configuration', primarySnippet: `[mcp_servers.trace]\nurl = ${JSON.stringify(mcpUrl)}\nbearer_token_env_var = "TRACE_MCP_TOKEN"` }
    case 'cursor':
      return {
        primarySnippet: server({ url: mcpUrl, headers: { Authorization: 'Bearer ${env:TRACE_MCP_TOKEN}' } }),
        cursorInstallUrl: buildCursorInstallLink(mcpUrl),
        note: 'Export TRACE_MCP_TOKEN in the environment that launches Cursor; remote MCP entries ignore envFile.',
      }
    case 'claude-desktop':
      return {
        primaryLabel: 'JSON configuration (mcp-remote bridge)',
        primarySnippet: server({ command: 'npx', args: ['-y', 'mcp-remote', mcpUrl, '--header-file', TRACE_HEADERS_FILE_PLACEHOLDER] }),
        secondaryLabel: 'Custom web connector (HTTPS org beta)',
        secondarySnippet: `Connector URL: ${mcpUrl}\nAuthentication: No sign-in (add header Authorization: Bearer ${TRACE_TOKEN_PLACEHOLDER})`,
        prerequisite: 'Save Authorization: Bearer <YOUR_TRACE_TOKEN> in a 0600 file outside any repository so the token never appears in process arguments.',
      }
    case 'continue':
      return {
        primaryLabel: 'YAML configuration',
        primarySnippet: `mcpServers:\n  - name: trace\n    type: streamable-http\n    url: ${JSON.stringify(mcpUrl)}\n    requestOptions:\n      headers:\n        Authorization: "Bearer \${{ secrets.TRACE_MCP_TOKEN }}"`,
        prerequisite: 'Add TRACE_MCP_TOKEN=<YOUR_TRACE_TOKEN> to ~/.continue/.env outside version control.',
      }
    case 'cline':
      return {
        primarySnippet: server({ type: 'streamableHttp', url: mcpUrl, headers: { Authorization: 'Bearer <YOUR_TRACE_TOKEN>' }, disabled: false, autoApprove: [] }),
        prerequisite: 'Cline does not expand environment variables in headers; keep cline_mcp_settings.json in local user storage outside Git.',
      }
    case 'chatgpt':
      return {}
  }
}

function stdioGuide(clientId: HarnessClientId, previewUrl: string): Partial<HarnessGuide> {
  const args = ['run', '--directory', TRACE_REPO_PLACEHOLDER, '--frozen', 'tracecad', 'mcp']
  const env = { TRACE_HOME: TRACE_HOME_PLACEHOLDER, TRACE_URL: previewUrl }
  switch (clientId) {
    case 'opencode':
      return {
        primarySnippet: json({ $schema: 'https://opencode.ai/config.json', mcp: { servers: { trace: { type: 'local', command: ['uv', ...args], environment: env } } } }),
        secondaryLabel: 'CLI command',
        secondarySnippet: `opencode mcp add --global --env "TRACE_HOME=${TRACE_HOME_PLACEHOLDER}" --env "TRACE_URL=${previewUrl}" trace -- uv run --directory ${TRACE_REPO_PLACEHOLDER} --frozen tracecad mcp`,
      }
    case 'claude-code':
      return {
        primarySnippet: server({ type: 'stdio', command: 'uv', args, env }),
        secondaryLabel: 'CLI command',
        secondarySnippet: `claude mcp add --scope user trace -e TRACE_HOME=${TRACE_HOME_PLACEHOLDER} -e TRACE_URL=${previewUrl} -- uv run --directory ${TRACE_REPO_PLACEHOLDER} --frozen tracecad mcp`,
      }
    case 'codex':
      return {
        primaryLabel: 'TOML configuration',
        primarySnippet: `[mcp_servers.trace]\ncommand = "uv"\nargs = ["run", "--directory", ${JSON.stringify(TRACE_REPO_PLACEHOLDER)}, "--frozen", "tracecad", "mcp"]\nenv = { TRACE_HOME = ${JSON.stringify(TRACE_HOME_PLACEHOLDER)}, TRACE_URL = ${JSON.stringify(previewUrl)} }`,
      }
    case 'continue':
      return {
        primaryLabel: 'YAML configuration',
        primarySnippet: `mcpServers:\n  - name: trace\n    command: uv\n    args:\n      - run\n      - --directory\n      - ${TRACE_REPO_PLACEHOLDER}\n      - --frozen\n      - tracecad\n      - mcp\n    env:\n      TRACE_HOME: ${TRACE_HOME_PLACEHOLDER}\n      TRACE_URL: ${JSON.stringify(previewUrl)}`,
      }
    case 'cline':
      return { primarySnippet: server({ command: 'uv', args, env, disabled: false, autoApprove: [] }) }
    case 'cursor':
    case 'claude-desktop':
      return { primarySnippet: server({ command: 'uv', args, env }) }
    case 'chatgpt':
      return {}
  }
}

export function buildHarnessGuide(options: HarnessGuideOptions): HarnessGuide {
  const { clientId, transport, mcpUrl } = options
  const previewUrl = (options.browserOrigin?.trim() || 'http://127.0.0.1:8300').replace(/\/+$/, '')
  const details = transport === 'http' ? httpGuide(clientId, mcpUrl) : stdioGuide(clientId, previewUrl)
  return {
    clientId,
    clientLabel: HARNESS_CLIENTS.find(client => client.id === clientId)!.label,
    transport,
    primaryLabel: 'JSON configuration',
    signInSteps: transport === 'http' ? signInSteps(clientId, mcpUrl) : null,
    ...clientDetails[clientId],
    prerequisite: transport === 'http'
      ? 'For token-based configuration, export TRACE_MCP_TOKEN in the environment that launches your client. Never commit a token to repository config files.'
      : 'Pin an identical absolute TRACE_HOME path across your MCP client, tracecad worker, and tracecad serve. No bearer token is needed over local stdio.',
    ...details,
  }
}

export function buildVerifyPrompt(): string {
  return 'Call Trace workspace_status, project_list, and design_schema. Report the transport mode, available local tools, existing projects, and required top-level Design fields. Do not create or change anything.'
}

export function buildStarterPrompt(): string {
  return 'Call design_schema, then call project_create to create a 2-layer 20x15 mm board named "first-led" with J1 (Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical at 3,6 on VCC/GND), R1 (330, Resistor_SMD:R_0805_2012Metric at 9,6 on VCC/LED_A), and D1 (LED, LED_SMD:LED_0805_2012Metric at 15,6 on GND/LED_A) with autoroute enabled. Queue preview_generate and pcb_validate, poll job_status until finished, and return the preview_open link. Report the actual check findings. A preview or export is not evidence of passing ERC or DRC, complete routing, or fabrication readiness.'
}
