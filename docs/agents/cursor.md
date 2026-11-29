# Side Project Tracker MCP for Cursor

Start the tracker. In your Cursor project, add the server to `.cursor/mcp.json`. Merge this entry
into `mcpServers` if the file already lists other servers.

```json
{
  "mcpServers": {
    "sideproject-tracker": {
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {
        "Authorization": "Bearer ${env:SP_AGENT_TOKEN}"
      }
    }
  }
}
```

Start Cursor with `SP_AGENT_TOKEN` in its environment. The project file can contain the variable
reference while the token value stays private. For a remote tracker, use its HTTPS URL ending in
`/mcp`. Omit `headers` only for the tokenless loopback demo, which gives access to all tools.
Use the distinct agent token for day-to-day work and reserve the operator token for decisions.

Enable `sideproject-tracker` under Cursor's MCP settings. In Agent chat, try “Which project earned
the most this month?”, “Add a Next task to KettleWatch to review pricing”, or “What needs attention
across my portfolio today?”

**Troubleshooting.** If the tools fail with 401, fully quit Cursor and relaunch it from a shell that
exports the agent token. A GUI-launched process may have a different environment. [Cursor MCP configuration](https://cursor.com/docs/mcp)
