"""Structured MCP responses.

Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

from typing import Any

from pydantic import BaseModel, Field


class AgentCardResponse(BaseModel):
    """Agent discovery result for the configured region."""

    region: str = Field(description="OCI region that served the Agent Card.")
    agent_card: dict[str, Any] = Field(description="Upstream A2A Agent Card, including advertised skills.")


class AgentMessageResponse(BaseModel):
    """Final agent reply and identifiers for continuation or replay."""

    region: str = Field(description="OCI region that served the turn. Use the same region for follow-ups.")
    reply_text: str = Field(description="Final text reply from the DB Central agent.")
    context_id: str = Field(description="Conversation ID to pass on a follow-up in the same compartment.")
    request_message_id: str = Field(
        description="ID submitted to A2A. Reuse it with the same inputs to retry."
    )
    reply_message_id: str = Field(description="ID assigned by A2A to the agent's reply.")
