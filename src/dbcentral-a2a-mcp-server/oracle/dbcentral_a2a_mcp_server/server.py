"""Expose the DB Central A2A agent over MCP stdio.

Copyright (c) 2026, Oracle and/or its affiliates.
Licensed under the Universal Permissive License v1.0 as shown at
https://oss.oracle.com/licenses/upl.
"""

import json
import os
import re
from typing import Annotated
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

import requests
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from oracle_mcp_common import build_auth_context
from pydantic import Field
from requests import RequestException

from . import __project__, __version__
from .models import AgentCardResponse, AgentMessageResponse

USER_AGENT = f"{__project__.removeprefix('oracle.').removesuffix('-server')}/{__version__}"


class AgentClient:
    """Send signed requests to a single configured regional origin."""

    def __init__(self, region, origin, agent, signer):
        self.region = region
        self.url = f"{origin}/20200630/agents/{agent}"
        self.signer = signer
        self.scope = (region, origin, agent)

    def request(self, route, compartment_id, message=None, recovery=""):
        if not re.fullmatch(r"ocid1\.compartment\.[A-Za-z0-9._-]+", compartment_id):
            raise ToolError("compartment_id must be a compartment OCID")
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        method = "GET"
        body = None
        if message is None:
            headers["A2A-Version"] = "1.0"
        else:
            method = "POST"
            headers["Content-Type"] = "application/json"
            body = {"message": message}
        try:
            response = requests.request(
                method,
                f"{self.url}/{route}",
                params={"compartmentId": compartment_id},
                json=body,
                headers=headers,
                auth=self.signer,
                timeout=(10, 180),
                allow_redirects=False,
            )
        except RequestException:
            raise ToolError(f"A2A connection failed.{recovery}") from None
        if response.status_code != 200:
            detail = ""
            try:
                error = response.json()
                if isinstance(error, dict) and isinstance(error.get("error"), dict):
                    upstream_message = error["error"].get("message")
                    if upstream_message in (
                        "compartmentId must match the conversation scope",
                        "messageId is already used for a different message",
                    ):
                        detail = f" {upstream_message}."
            except ValueError:
                pass
            retry_hint = recovery if response.status_code >= 500 else ""
            raise ToolError(f"A2A returned HTTP {response.status_code}.{detail}{retry_hint}")
        try:
            payload = response.json()
        except ValueError:
            raise ToolError(f"A2A returned invalid JSON.{recovery}") from None
        if not isinstance(payload, dict):
            raise ToolError(f"A2A returned an unexpected response.{recovery}")
        return payload

    def send(self, compartment_id, text, context_id, request_message_id):
        if not text.strip():
            raise ToolError("text must be nonblank")
        for identifier in (context_id, request_message_id):
            if identifier is not None and not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", identifier):
                raise ToolError("Invalid context or request message ID")
        message_id = request_message_id or str(uuid4())
        if context_id is None:
            scope = json.dumps((*self.scope, compartment_id, message_id))
            context_id = str(uuid5(NAMESPACE_URL, scope))
        recovery = (
            f" If the outcome is unknown, retry the same inputs in {self.region}"
            f" with request_message_id={message_id} and context_id={context_id}."
        )
        payload = self.request(
            "send",
            compartment_id,
            {
                "messageId": message_id,
                "contextId": context_id,
                "role": "ROLE_USER",
                "parts": [{"text": text}],
            },
            recovery,
        )
        try:
            reply = payload["message"]
            if reply["role"] != "ROLE_AGENT" or reply["contextId"] != context_id:
                raise ValueError
            reply_id = reply["messageId"]
            parts = [part["text"] for part in reply["parts"]]
            if not isinstance(reply_id, str) or not reply_id or not parts:
                raise ValueError
            reply_text = "\n".join(parts)
        except (KeyError, TypeError, ValueError):
            raise ToolError(f"A2A returned an invalid agent message.{recovery}") from None
        return {
            "region": self.region,
            "reply_text": reply_text,
            "context_id": context_id,
            "request_message_id": message_id,
            "reply_message_id": reply_id,
        }


def configured_client():
    """Resolve startup configuration using the shared OCI credential resolver."""
    origin = os.environ.get("DBCENTRAL_A2A_BASE_URL", "").strip().rstrip("/")
    parsed = urlsplit(origin)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.path
        or "?" in origin
        or "#" in origin
        or any(char.isspace() for char in origin)
    ):
        raise ValueError("DBCENTRAL_A2A_BASE_URL must be an HTTPS origin")
    if parsed.port is not None and not parsed.port:
        raise ValueError("DBCENTRAL_A2A_BASE_URL has an invalid port")
    agent = os.environ.get("DBCENTRAL_A2A_AGENT_NAME", "troubleshooting-agent")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", agent):
        raise ValueError("Invalid DBCENTRAL_A2A_AGENT_NAME")
    auth = build_auth_context()
    region = auth.config.get("region", "")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+-\d+", region):
        raise ValueError("Set OCI_REGION to an OCI region ID")
    return AgentClient(region, origin, agent, auth.signer)


def create_server(client: AgentClient) -> FastMCP:
    """Register the tools for this regional MCP entry."""
    mcp = FastMCP(
        "DB Central A2A",
        instructions=(
            "Use DB Central for read-only OCI Oracle Database observability questions, "
            "including performance diagnosis and ADDM recommendation review. "
            "This is the conversational entry point for workflows previously routed through "
            "oci-db-observability-mcp-server. Delegate the user's question with send_agent_message. "
            "Select the MCP entry for the database's region and obtain the target compartment OCID "
            "from the caller or OCI Identity before invoking a tool. Use get_agent_card when you need "
            "to check the agent's advertised capabilities. Ask the user for any scope you cannot resolve."
        ),
    )

    @mcp.tool
    def get_agent_card(
        compartment_id: Annotated[str, Field(description="OCI compartment OCID for the Agent Card request.")],
    ) -> AgentCardResponse:
        """Read the DB Central Agent Card for an OCI compartment in this entry's region.

        Use this to check whether DB Central covers the user's database observability question.
        The card describes supported skills, example questions, and capabilities.
        For a question that already matches a known skill, call send_agent_message directly.
        """
        card = client.request("agent-card.json", compartment_id)
        return AgentCardResponse(region=client.region, agent_card=card)

    @mcp.tool
    def send_agent_message(
        compartment_id: Annotated[str, Field(description="OCI compartment OCID for the target database.")],
        text: Annotated[
            str,
            Field(
                description="Database observability question. Include the database and incident window when known."
            ),
        ],
        context_id: Annotated[
            str | None,
            Field(
                description="Returned context ID for a follow-up in the same region and compartment. Omit for a new chat."
            ),
        ] = None,
        request_message_id: Annotated[
            str | None,
            Field(
                description="Optional ID for this turn. Omit to generate one, or reuse the original ID and inputs to retry the same turn."
            ),
        ] = None,
    ) -> AgentMessageResponse:
        """Delegate an OCI Oracle Database observability question to DB Central.

        Use this to investigate database slowness, identify likely bottlenecks, or explain
        ADDM findings and recommendations. For example, ask what drove a database's
        slowdown during an incident window and what evidence supports the diagnosis.
        In text, include the database name or OCID, time window, and symptoms when known.
        Supply the target compartment OCID and use the MCP entry for the database's region.

        Omit context_id for a new chat. For a follow-up, reuse the returned context_id
        with the same entry and compartment. Use a fresh request_message_id for each
        new turn. After an ambiguous failure, retry with the original inputs and
        request_message_id. The tool returns the agent's reply and conversation identifiers.
        """
        return AgentMessageResponse(**client.send(compartment_id, text, context_id, request_message_id))

    return mcp


def main():
    """Run the configured server over stdio."""
    create_server(configured_client()).run(transport="stdio")
