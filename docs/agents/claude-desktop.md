# Side Project Tracker MCP for Claude Desktop

Use a custom connector in the Claude Desktop app to access a tracker you host. Desktop's remote
connectors run through your Claude account, so the tracker needs a reachable HTTPS endpoint on
port 443. Follow the proxy and token setup in the [claude.ai guide](claude-ai.md).

1. Open **Customize → Connectors** in Claude Desktop and choose **Add custom connector**.
2. Name it `sideproject-tracker` and enter your full tracker URL, for example
   `https://tracker.example.org/mcp`.
3. Choose **No sign-in** and open **Request headers**. Add a required `Authorization` header with the
   value `Bearer ` followed by the actual `SP_AGENT_TOKEN` value. Save the connector. Keep the operator
   token and spending approval key private.
4. In a new chat, open **+ → Connectors** and enable the tracker.

Ask “Which project earned the most this month?”, “Add a task to KettleWatch in Next to test its office
signup”, or “What needs attention across my projects?” KettleWatch is included in the demo data.

**Troubleshooting.** If Desktop reports that the server is unreachable but your browser opens the console,
check whether the connector URL uses localhost or a VPN-only hostname. The remote service must be able
to reach the HTTPS endpoint. [Claude Desktop and remote connectors](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)
