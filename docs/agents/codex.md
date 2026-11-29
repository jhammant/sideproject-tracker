# Side Project Tracker MCP for Codex

Start the tracker and add this table to `~/.codex/config.toml`.

```toml
[mcp_servers.sideproject-tracker]
url = "http://127.0.0.1:8765/mcp"
bearer_token_env_var = "SP_AGENT_TOKEN"
```

Export `SP_AGENT_TOKEN` in the environment that starts Codex. The setting names the variable, so the
credential stays out of the file. Configure distinct operator and agent tokens on the tracker and give
Codex the agent token. For the tokenless local demo, omit `bearer_token_env_var` to use the full tool
catalogue. Use an HTTPS endpoint ending in `/mcp` for a remote tracker.

Start a new Codex session and check `/mcp` for `sideproject-tracker`. Try these questions and requests on the demo portfolio.

- Which project earned the most this month, and how much did it earn?
- Add a task to KettleWatch in the Next lane to check its pricing page.
- What needs attention today?

**Troubleshooting.** If startup reports a missing token, make the variable available to the Codex
process and restart it. If discovery returns 401, check that its value matches the tracker's agent token.
[Codex MCP configuration](https://developers.openai.com/codex/mcp/)
