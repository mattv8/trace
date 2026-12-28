# Connect your agent

Connect an MCP-compatible agent to Trace, then ask it to check the connection without changing a project.

## 1. Open the setup guide

Open the menu in the top left of Trace, choose **Connect AI harness…** and select your agent’s icon. An empty workspace opens this guide automatically.

![OpenCode sign-in steps on the welcome screen of a new Trace workspace](shot:hosted)

## 2. Connect and sign in

If you sign in to Trace, follow the setup steps for your agent using your server’s `/mcp` address. For example, if you open Trace at `https://trace.example.com`, use `https://trace.example.com/mcp`. Check the client and destination before you choose **Allow** because the agent gets your project permissions.

If you run Trace from a source checkout without accounts, choose **Local stdio** instead. Replace the example paths with your own. Use the same absolute `TRACE_HOME` for the agent, worker and server so they see the same projects.

![OpenCode’s Local stdio configuration and Copy button](shot:connect)

## 3. Check without editing

Send your agent:

```text
Call Trace workspace_status, project_list, and design_schema. Report the transport mode, available local tools, existing projects, and required top-level Design fields. Do not create or change anything.
```

Compare the project list with Trace. If jobs remain queued, check that the worker is running against the same store. If a hosted connection fails authentication, sign in again; the [troubleshooting reference](https://github.com/mattv8/trace/blob/development/docs/byoh.md#troubleshooting) has more checks.

## Next

- [Scope your project](/docs/scope/)
- [Create your first circuit](/docs/first-circuit/)
