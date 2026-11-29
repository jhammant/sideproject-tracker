# Side Project Tracker MCP for Claude Code

Claude Code can work with the tracker running on the same machine. Start the tracker, export its
`SP_AGENT_TOKEN` in the shell that launches Claude Code, and register the HTTP server for this project.

```bash
claude mcp add --transport http --scope project sideproject-tracker http://127.0.0.1:8765/mcp \
  --header 'Authorization: Bearer ${SP_AGENT_TOKEN}'
```

The project entry goes in `.mcp.json`. Keep the single quotes. The shell passes the variable reference through and Claude Code expands it
when connecting. For a remote tracker, substitute its HTTPS URL ending in `/mcp`. For a tokenless
loopback demo, omit the header option. That demo exposes all twelve tools. To give Claude the ten
agent tools, configure distinct operator and agent tokens on the tracker and supply only the agent token.

Open `/mcp` in Claude Code and check that `sideproject-tracker` is connected. Try these on the demo portfolio.

- Which project earned the most this month? Show the amount in GBP.
- Add a Next task to KettleWatch to review its office pricing page.
- What needs attention across my portfolio today?

**Troubleshooting.** A 401 usually means the launching shell lacks the agent token or its value differs
from the server's. Restart Claude Code after updating the environment. [Claude Code MCP setup](https://code.claude.com/docs/en/mcp)
