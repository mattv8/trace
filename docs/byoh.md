# Connect an AI harness

External MCP clients connect to Trace in one of two ways. Hosted clients use
Streamable HTTP at `/mcp` with a personal login. Local clients start
`tracecad mcp` over `stdio`. When a store has no
projects, the browser workspace opens **Connect your AI harness** automatically.
You can reopen it from **Open menu → Connect AI harness…**.

## Choose a transport

| Transport | Use when | Requirements |
|---|---|---|
| Hosted HTTP (`/mcp`) | Docker or a remote server | An invited account and either interactive OAuth or a personal token |
| Local stdio (`tracecad mcp`) | A local source checkout | No token; the `0700` store boundary of your OS user; an identical absolute `TRACE_HOME` in the MCP client, `tracecad worker`, and `tracecad serve` |
| Hybrid local-to-remote (`remote_push`) | Local `stdio` that also pushes to a hosted Trace | `TRACE_REMOTE_URL` and `TRACE_REMOTE_TOKEN` |

`/mcp` over HTTP always requires authentication, even on localhost.

## Configure your client

Hosted examples use `https://your-host/mcp`. Replace it with your public
address. These files hold placeholders only; the client expands the variable.

### Hosted HTTP (`/mcp`)

#### Sign in in a browser

An invited Trace account and HTTP MCP are required. Review the client and
destination before choosing **Allow**. The client acts as you, with your
current project permissions.

- **Claude Desktop:** Make Trace publicly reachable over HTTPS on port 443. Open
  **Customize → Connectors → Add custom connector**, paste the MCP URL,
  continue, select OAuth and Automatic registration (DCR), add it, and connect.
- **Claude Code:** Run `claude mcp add --scope user --transport http trace "https://your-host/mcp"`,
  then open Claude Code, run `/mcp`, and select `trace` to authenticate.
- **Cursor:** Use **Install in Cursor** in Trace's setup guide, then select
  `trace` in Cursor's MCP settings to authenticate.
- **ChatGPT:** Make Trace publicly reachable over HTTPS. Open **Plugins**,
  choose **Add custom MCP server**, name it, paste the MCP URL, select OAuth,
  and create the plugin. Workspace policies can restrict custom servers.
- **OpenCode:** Run `opencode mcp add trace --global --url "https://your-host/mcp"`,
  then run `/mcps` in OpenCode and select `trace` to authenticate.
- **Codex:** Run `codex mcp add trace --url "https://your-host/mcp"`, then
  `codex mcp login trace`.

For each client, sign in to Trace when asked, then choose **Allow**.

#### Personal token configuration

For clients that require a fixed header, create a personal token under
**Account**. The examples below show this alternative.
Export `TRACE_MCP_TOKEN` in the environment that launches your client. Never
commit a token to repository config files.

**OpenCode** (`~/.config/opencode/opencode.json` or `opencode.json`):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": { "servers": { "trace": { "type": "remote", "url": "https://your-host/mcp", "oauth": false, "headers": { "Authorization": "Bearer {env:TRACE_MCP_TOKEN}" } } } }
}
```

CLI command:

```sh
opencode mcp add --global --url "https://your-host/mcp" --header "Authorization=Bearer {env:TRACE_MCP_TOKEN}" trace
```

**Claude Code** (`~/.claude.json` or `.mcp.json`):

```json
{
  "mcpServers": { "trace": { "type": "http", "url": "https://your-host/mcp", "headers": { "Authorization": "Bearer ${TRACE_MCP_TOKEN}" } } }
}
```

CLI command:

```sh
claude mcp add --scope user --transport http trace "https://your-host/mcp" --header 'Authorization: Bearer ${TRACE_MCP_TOKEN}'
```

**Codex** (`~/.codex/config.toml` or `.codex/config.toml`):

```toml
[mcp_servers.trace]
url = "https://your-host/mcp"
bearer_token_env_var = "TRACE_MCP_TOKEN"
```

**Cursor** (`~/.cursor/mcp.json` or `.cursor/mcp.json`):

```json
{
  "mcpServers": { "trace": { "url": "https://your-host/mcp", "headers": { "Authorization": "Bearer ${env:TRACE_MCP_TOKEN}" } } }
}
```

Export `TRACE_MCP_TOKEN` where Cursor launches; remote entries ignore `envFile`.

**Claude Desktop** (`claude_desktop_config.json`) uses the `mcp-remote` bridge.
Save `Authorization: Bearer <YOUR_TRACE_TOKEN>` in a `0600` file outside any
repository, so the token never appears in process arguments.

```json
{
  "mcpServers": { "trace": { "command": "npx", "args": ["-y", "mcp-remote", "https://your-host/mcp", "--header-file", "/ABSOLUTE/PRIVATE/PATH/trace-headers.txt"] } }
}
```

The HTTPS org beta connector takes the same URL with **No sign-in** and the
header `Authorization: Bearer <YOUR_TRACE_TOKEN>`.

**Continue** (`~/.continue/config.yaml`). Add `TRACE_MCP_TOKEN=<YOUR_TRACE_TOKEN>`
to `~/.continue/.env`, outside version control.

```yaml
mcpServers:
  - name: trace
    type: streamable-http
    url: "https://your-host/mcp"
    requestOptions:
      headers:
        Authorization: "Bearer ${{ secrets.TRACE_MCP_TOKEN }}"
```

**Cline** (Cline → MCP Servers → Configure MCP Servers). Cline does not expand
environment variables in headers, so the token is written into the file. Keep
`cline_mcp_settings.json` in local user storage outside Git.

```json
{
  "mcpServers": { "trace": { "type": "streamableHttp", "url": "https://your-host/mcp", "headers": { "Authorization": "Bearer <YOUR_TRACE_TOKEN>" }, "disabled": false, "autoApprove": [] } }
}
```

### Local stdio (`tracecad mcp`)

No bearer token is needed. Pin the same absolute `TRACE_HOME` in the client,
`tracecad worker`, and `tracecad serve`. `TRACE_URL` is the workspace's browser
origin, `http://127.0.0.1:8300` by default.

**OpenCode**:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": { "servers": { "trace": { "type": "local", "command": ["uv", "run", "--directory", "/ABSOLUTE/PATH/TO/trace", "--frozen", "tracecad", "mcp"], "environment": { "TRACE_HOME": "/ABSOLUTE/PATH/TO/trace/.trace", "TRACE_URL": "http://127.0.0.1:8300" } } } }
}
```

**Claude Code** CLI command:

```sh
claude mcp add --scope user trace -e TRACE_HOME=/ABSOLUTE/PATH/TO/trace/.trace -e TRACE_URL=http://127.0.0.1:8300 -- uv run --directory /ABSOLUTE/PATH/TO/trace --frozen tracecad mcp
```

**Codex**:

```toml
[mcp_servers.trace]
command = "uv"
args = ["run", "--directory", "/ABSOLUTE/PATH/TO/trace", "--frozen", "tracecad", "mcp"]
env = { TRACE_HOME = "/ABSOLUTE/PATH/TO/trace/.trace", TRACE_URL = "http://127.0.0.1:8300" }
```

## Check the connection and create a first revision

1. Start Trace.
   - Docker: follow [Docker setup](hosting.md) to initialize accounts
     and start the services.
   - Local checkout: in the repository root, export `TRACE_HOME` in each
     terminal, then keep two processes running.

     ```sh
     export TRACE_HOME="$PWD/.trace"
     uv run tracecad worker
     uv run tracecad serve
     ```

2. Add the client configuration from the previous section, then reload the
   client's MCP tools.
3. Run the read-only connection check. Send this prompt, and expect a report of
   the transport, the local tools, the existing projects, and the required
   Design fields. The agent should not create or change anything.

   ```text
   Call Trace workspace_status, project_list, and design_schema. Report the transport mode, available local tools, existing projects, and required top-level Design fields. Do not create or change anything.
   ```

4. Create a first revision. Send this prompt. The agent creates `first-led`,
   queues `preview_generate` and `pcb_validate`, polls `job_status` until the
   jobs finish, and returns the `preview_open` link. Read the findings it
   reports. A preview or export is not evidence of passing ERC or DRC, complete
   routing, or fabrication readiness.

   ```text
   Call design_schema, then call project_create to create a 2-layer 20x15 mm board named "first-led" with J1 (Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical at 3,6 on VCC/GND), R1 (330, Resistor_SMD:R_0805_2012Metric at 9,6 on VCC/LED_A), and D1 (LED, LED_SMD:LED_0805_2012Metric at 15,6 on GND/LED_A) with autoroute enabled. Queue preview_generate and pcb_validate, poll job_status until finished, and return the preview_open link. Report the actual check findings. A preview or export is not evidence of passing ERC or DRC, complete routing, or fabrication readiness.
   ```

5. Open the `preview_open` link, which points to `/#/projects/first-led`. If the
   browser tab was already open on an empty workspace, it detects the first
   project automatically.

## Local and hosted storage

- `TRACE_HOME` holds one directory per project. Trace creates it with `0700`
  permissions and locks each project with `fcntl.flock`. Use a local
  filesystem, not NFS or SMB.
- Docker keeps the store in the `trace-data` volume, mounted at `/data`. The
  `web` service and the offline `worker` share that volume, so both must
  point at the same store.
- Stop `web` and `worker` before you archive or restore `trace-data`. Preserve
  file ownership, and test restores as described in [Hosting Trace](hosting.md).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `401 Unauthorized` on `http://127.0.0.1:8300/mcp`, while the web UI loads without a token | Use local stdio, or configure authentication on the loopback server. |
| `401 Unauthorized` on hosted `/mcp` | `TRACE_MCP_TOKEN` is missing from the client's process environment, or the config uses the wrong interpolation syntax for that client. |
| `400 {"detail": "Invalid host"}` | The `Host` header does not match the hostname in `TRACE_PUBLIC_URL`. Check that URL and confirm the reverse proxy preserves `Host`. |
| `403 {"detail": "Cross-origin request denied"}` | `TRACE_PUBLIC_URL` does not match the address you open, or the request sends an unexpected `Origin` header. |
| `project_create` succeeds in the agent, but the browser shows no projects | The agent resolved a relative `.trace` from another working directory. Pin the same absolute `TRACE_HOME` in every process. |
| Jobs stay `queued` | No `tracecad worker`, or the Docker `worker` service, runs against the same store. |
| Preview finishes `partial`, or pads look generic | `KICAD_CLI` or `KICAD10_FOOTPRINT_DIR` was missing when the revision was saved. Configure the libraries, then save a new revision. |
| `component_lookup` says KiCad is unavailable | Set `KICAD10_SYMBOL_DIR` to a readable KiCad symbol library directory in the MCP server environment. See [Component lookup](component-lookup.md). |
| Client tries legacy SSE and fails | Select a Streamable HTTP type: `remote`, `http`, `streamableHttp`, or `streamable-http`, depending on the client. |
