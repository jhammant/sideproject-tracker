# Side Project Tracker MCP for claude.ai

A claude.ai custom connector calls the tracker from Anthropic's servers. It needs a public HTTPS URL
on port 443, such as `https://tracker.example.org/mcp`. A loopback address in this dialog points
to the remote client.

1. Keep the tracker listening on loopback behind your HTTPS reverse proxy. Set `SP_REQUIRE_TOKEN=1`,
   a strong `SP_ACCESS_TOKEN` and a distinct `SP_AGENT_TOKEN` before starting it.
2. Configure the proxy to forward only the exact `/mcp` path on this public hostname, including its
   Authorization header. Keep the console and `/api` private. Check that a POST to the public endpoint
   without credentials returns 401. Keep header values out of proxy logs.
3. In **Customize → Connectors**, add a custom connector named `sideproject-tracker` and enter the
   HTTPS URL ending in `/mcp`. On a managed workspace an owner may need to add it in organization settings.
4. Choose **No sign-in** for the OAuth setting. Under **Request headers**, add a required
   `Authorization` header. Enter `Bearer ` followed by the actual agent token value. Claude stores the
   credential and sends it on requests. Anyone allowed to use this connector can act as that agent.
5. Add the connector and enable it in the chat's **+ → Connectors** menu.

Try asking “Which project earned the most this month?”, “Add a Next task to KettleWatch to check the
signup form”, or “What needs attention today?” The agent can submit a proposal for your review.
Keep the operator token and spending key in your own console workflow.

**Troubleshooting.** For a connection timeout, check public DNS, the certificate, port 443 and any
firewall allowlist for Anthropic. For a 401, verify the required header includes the word `Bearer`
and a space. [Custom connector authentication](https://claude.com/docs/connectors/custom/add-unlisted) · [Network requirements](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)
