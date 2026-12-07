# DB Central A2A MCP server

A stdio MCP server for discovering the DB Central agent and holding synchronous
conversations through its OCI A2A API.

```json
{
  "mcpServers": {
    "dbcentral-a2a-phoenix": {
      "command": "uvx",
      "args": ["oracle.dbcentral-a2a-mcp-server"],
      "env": {
        "OCI_REGION": "us-phoenix-1",
        "OCI_CONFIG_PROFILE": "DEFAULT",
        "OCI_MCP_AUTH_TYPE": "security_token",
        "DBCENTRAL_A2A_BASE_URL": "https://operationsinsights-dev.us-phoenix-1.oci.oraclecloud.com"
      }
    }
  }
}
```

Configure an existing OCI security-token session in the selected profile. The
caller needs the `DB_FLEET_CENTRAL_AGENT_CARD_READ` and
`DB_FLEET_CENTRAL_AGENT_MESSAGE_SEND` permissions on the target compartment.
Set `DBCENTRAL_A2A_AGENT_NAME` when the deployment uses a name other than
`troubleshooting-agent`. For Toronto, add a separate entry with
`OCI_REGION=ca-toronto-1` and the verified regional HTTPS origin.

Use `get_agent_card` with your compartment OCID. To start a chat, call
`send_agent_message` with the compartment OCID and your question. Pass the
returned `context_id` on follow-ups and keep using the original MCP entry and
compartment. Leave `request_message_id` unset for new turns, or supply a UUID
before sending so you can recover if the MCP connection drops.

After an ambiguous failure, retry with the same text, compartment, context and
request message ID through the original entry. For an initial call, omitting
the context again reconstructs the same context. The server makes one POST per
tool call. History and replay require persistence on the A2A deployment.

From the monorepo root, run `moon run dbcentral-a2a-mcp-server:test` and
`moon run root:lint`.
