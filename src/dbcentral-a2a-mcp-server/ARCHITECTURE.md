# DB Central A2A MCP architecture

The DB Central MCP server gives Codex and other MCP hosts a conversational
entry point for OCI Oracle Database observability. A host can inspect the
agent's advertised capabilities, delegate a diagnostic question, and continue
the conversation. The DB Central agent in `genai-service` executes the request
and owns conversation history and replay.

## Components and request path

```mermaid
flowchart LR
    Host["Codex or another MCP host"] -->|MCP over stdio| Bridge["DB Central FastMCP server"]
    Auth["Shared OCI authentication"] -->|Caller signer| Bridge
    Bridge -->|Signed HTTPS and A2A JSON| API["Regional genai-service A2A API"]
    API --> Runtime["DB Central agent runtime"]
    Runtime --> Store["A2A conversation store"]
```

1. The MCP host launches the Python FastMCP server as a local stdio process.
   The server publishes instructions that help the host route database
   performance and ADDM questions. Pydantic field descriptions document tool
   inputs and typed results in the MCP schema.
2. At startup, the server validates its regional HTTPS origin and agent name.
   It uses `oracle_mcp_common.build_auth_context()` to resolve OCI credentials.
   The documented Codex setup uses an existing OCI security-token session.
3. Each tool signs its HTTPS request to the configured regional endpoint.
   `genai-service` authorizes the target compartment and applies its A2A
   feature gate. The MCP server returns the Agent Card or final agent reply
   as structured content.

## Tool and A2A contracts

| MCP tool | Inputs | Upstream route | Result |
| --- | --- | --- | --- |
| `get_agent_card` | `compartment_id` | `GET /20200630/agents/{agentName}/agent-card.json` | `region` and `agent_card` |
| `send_agent_message` | `compartment_id`, `text`, optional `context_id` and `request_message_id` | `POST /20200630/agents/{agentName}/send` | `region`, `reply_text`, `context_id`, `request_message_id`, and `reply_message_id` |

Both routes send the compartment OCID as the `compartmentId` query parameter.
The card request sends `A2A-Version: 1.0`. The send request carries an A2A
`message` with role `ROLE_USER`, a single text part, and both IDs. The server
waits for a final `ROLE_AGENT` reply. A host can fetch the card when it needs
to check whether a question fits the agent's advertised skills.

## Conversation lifecycle

| Action | Context ID | Request message ID |
| --- | --- | --- |
| Start a chat | Omit it in the MCP call. The server derives a stable context UUID from the request ID, region, origin, agent, and compartment. | Supply a new ID or let the server generate a UUID. |
| Continue a chat | Send the returned ID through the same MCP entry and compartment. | Use a fresh ID for the new turn. |
| Retry a turn | Preserve the original context input, text, compartment, and MCP entry. The first-turn context can be derived again. | Reuse the original request ID. |

A stable first-turn context matters when the upstream service commits a turn
but the reply is lost. The persistent A2A store finds the original turn using
the context and request message IDs. Resending a changed payload under the
same IDs produces a conflict. Conversation history and replay depend on the
persistent store being enabled on the upstream deployment.

The MCP server sends one POST per call and reports the effective region and
IDs when the outcome is unknown. Callers that need to recover after losing
the entire MCP connection can supply a request ID before the first attempt.

## Regional configuration and failure handling

Configure one named MCP entry per region. Each entry uses `OCI_REGION`,
`OCI_CONFIG_PROFILE`, `OCI_MCP_AUTH_TYPE`, and `DBCENTRAL_A2A_BASE_URL`.
`DBCENTRAL_A2A_AGENT_NAME` defaults to `troubleshooting-agent`. Set the exact
HTTPS origin for the deployment. Follow-ups and retries stay with their
original entry, and the HTTP client disables redirects.

The server reports connection failures, unexpected responses, and upstream
HTTP errors as MCP tool errors. It exposes known conversation conflicts and
compartment mismatches without forwarding arbitrary upstream error bodies.
The OCI service remains responsible for access to the target compartment.

## Verification

The package tests exercise MCP discovery and invocation, regional routing,
request signing integration with a fake signer, independent chats, follow-ups,
replay after a lost response, and upstream errors. Run
`moon run dbcentral-a2a-mcp-server:test` from the MCP repository root to
enforce 90% coverage. See the [README](README.md) for installation and client
configuration.
