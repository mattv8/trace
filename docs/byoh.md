# Connect an AI harness

External MCP clients connect to Trace in one of two ways. Hosted clients use
Streamable HTTP at `/mcp` with a personal login. Local clients start
`tracecad mcp` over `stdio`. When a store has no
projects, the browser workspace opens **Connect your AI harness** automatically.
You can reopen it from **Open menu → Connect AI harness…**.

## Choose a transport

| Transport | Use when | Requirements |
|---|---|---|
| Hosted HTTP (`/mcp`) | Docker or a remote server | An invited account and a browser to sign in once |
| Local stdio (`tracecad mcp`) | A local source checkout | No token; the `0700` store boundary of your OS user; an identical absolute `TRACE_HOME` in the MCP client, `tracecad worker`, and `tracecad serve` |

`/mcp` over HTTP always requires authentication, even on localhost.

## Configure your client

Hosted examples use `https://your-host/mcp`. Replace it with your public
address.

### Hosted HTTP (`/mcp`)

#### Sign in in a browser

An invited Trace account and HTTP MCP are required. Review the client and
destination before choosing **Allow**. The client acts as you, with your
current project permissions.

- **Claude Desktop:** Make Trace publicly reachable over HTTPS on port 443. Open
  **Customize → Connectors → Add custom connector**, paste the MCP URL,
  continue, select OAuth and Automatic registration (DCR), add it, and connect.
  For a server that is not public, use `mcp-remote` with Node.js in
  `claude_desktop_config.json`:

  ```json
  {"mcpServers": {"trace": {"command": "npx", "args": ["-y", "mcp-remote", "https://your-host/mcp"]}}}
  ```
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
- **Cline:** Select **MCP Servers** and open **Remote Servers**. Enter `trace`
  as the Server Name, paste the MCP URL as the Server URL, choose Streamable
  HTTP as the Transport Type, and choose **Add Server**. In the server list,
  choose **Authenticate** on `trace`.
- **Continue:** Install Node.js and add this to `~/.continue/config.yaml`.
  Reload the Continue config; your browser opens to sign in.

  ```yaml
  mcpServers:
    - name: trace
      command: npx
      args: ["-y", "mcp-remote", "https://your-host/mcp"]
  ```

For each client, sign in to Trace when asked, then choose **Allow**. Trace shows
`mcp-remote` as **MCP CLI Proxy**. A client has to sign in again after about 30
days without use. Choosing **Disconnect** under **Account**, changing or
resetting your password, or disabling your account disconnects it at once.

On a machine without a browser, such as one reached over SSH, most clients print
an address for signing in. Its `redirect_uri` names a port on localhost. Forward
that port with `ssh -L PORT:localhost:PORT HOST`, then open the address in your
own browser. Jobs that start from a clean machine each time, such as CI, cannot
sign in.

#### Servers without accounts

A server without accounts runs on your own machine and may use one shared server
token, set with `TRACE_TOKEN` or `TRACE_TOKEN_FILE`. The client sends that token
in a fixed header. **Connect AI harness…** on that server shows the configuration
for each client. Never commit a token to repository config files.

### Local stdio (`tracecad mcp`)

No token is needed. Pin the same absolute `TRACE_HOME` in the client,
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

   Before an agent chooses positions on a board, have it ask `footprint_geometry`
   for each footprint's size and `pcb_capabilities` for the copper rules.

5. Open the `preview_open` link, which points to `/#/projects/first-led`. If the
   browser tab was already open on an empty workspace, it detects the first
   project automatically.

6. Set up your [system notes](system-notes.md), so that agents know which parts
   you have and how you like boards made.

## Local and hosted storage

- `TRACE_HOME` holds one directory per project. Trace creates it with `0700`
  permissions and locks each project with `fcntl.flock`. Use a local
  filesystem, not NFS or SMB.
- Docker keeps the store in the `trace-data` volume, mounted at `/data`. The
  `web` service and the offline workers share that volume, so all must
  point at the same store.
- Stop `web`, `worker`, `sim-worker` and `firmware-worker` before you archive or restore `trace-data`. For older Compose files, stop the writers present in that file. Preserve
  file ownership, and test restores as described in [Hosting Trace](hosting.md).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `401 Unauthorized` on `http://127.0.0.1:8300/mcp`, while the web UI loads without a token | Use local stdio, or configure authentication on the loopback server. |
| `401 Unauthorized` on hosted `/mcp` | With accounts, remove any token or `Authorization` header from the client's configuration, sign in again and choose **Allow**. Without accounts, check that the client sends the server's token. |
| `400 {"detail": "Invalid host"}` | The `Host` header does not match the hostname in `TRACE_PUBLIC_URL`. Check that URL and confirm the reverse proxy preserves `Host`. |
| `403 {"detail": "Cross-origin request denied"}` | `TRACE_PUBLIC_URL` does not match the address you open, or the request sends an unexpected `Origin` header. |
| `project_create` succeeds in the agent, but the browser shows no projects | The agent resolved a relative `.trace` from another working directory. Pin the same absolute `TRACE_HOME` in every process. |
| Jobs stay `queued` | No `tracecad worker`, or the Docker `worker` service, runs against the same store. |
| Preview finishes `partial`, or pads look generic | `KICAD_CLI` or `KICAD10_FOOTPRINT_DIR` was missing when the revision was saved. Configure the libraries, then save a new revision. |
| `component_lookup` says KiCad is unavailable | Set `KICAD10_SYMBOL_DIR` to a readable KiCad symbol library directory in the MCP server environment. See [Component lookup](component-lookup.md). |
| Client tries legacy SSE and fails | Select a Streamable HTTP type: `remote`, `http`, `streamableHttp`, or `streamable-http`, depending on the client. |
