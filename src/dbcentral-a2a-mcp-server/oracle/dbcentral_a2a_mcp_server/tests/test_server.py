"""Exercise the conversation contract through FastMCP and a fake A2A service."""

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from fastmcp import Client
from fastmcp.exceptions import ToolError

from oracle.dbcentral_a2a_mcp_server import server

COMPARTMENT = "ocid1.compartment.oc1..test"
PHOENIX = "https://phoenix.example.test"
TORONTO = "https://toronto.example.test"


class FakeAgent:
    def __init__(self):
        self.contexts = {}
        self.requests = []
        self.execute_count = 0
        self.drop_reply = False

    def __call__(self, method, url, **kwargs):
        prepared = requests.Request(
            method,
            url,
            params=kwargs["params"],
            json=kwargs["json"],
            auth=kwargs["auth"],
            headers=kwargs["headers"],
        ).prepare()
        self.requests.append(prepared)
        assert prepared.headers["Authorization"] == "test signature"
        assert not kwargs["allow_redirects"]
        if method == "GET":
            assert prepared.headers["A2A-Version"] == "1.0"
            return response(200, {"name": "Test agent"})
        assert prepared.headers["Content-Type"] == "application/json"
        message = kwargs["json"]["message"]
        assert message["role"] == "ROLE_USER"
        context_id = message["contextId"]
        message_id = message["messageId"]
        text = message["parts"][0]["text"]
        compartment = parse_qs(urlsplit(prepared.url).query)["compartmentId"][0]
        owner, marker, turns = self.contexts.setdefault(context_id, (compartment, text, {}))
        if owner != compartment:
            return response(400, {"error": {"message": "compartmentId must match the conversation scope"}})
        if message_id in turns:
            original, reply = turns[message_id]
            return response(200, reply) if original == text else response(409, {})
        self.execute_count += 1
        reply = {
            "message": {
                "role": "ROLE_AGENT",
                "contextId": context_id,
                "messageId": f"reply-{self.execute_count}",
                "parts": [{"text": marker}],
            }
        }
        turns[message_id] = (text, reply)
        if self.drop_reply:
            self.drop_reply = False
            raise requests.ReadTimeout
        return response(200, reply)


def response(status, payload):
    return SimpleNamespace(status_code=status, json=lambda: payload)


def sign(request):
    request.headers["Authorization"] = "test signature"
    return request


@pytest.fixture
def agent(monkeypatch):
    fake = FakeAgent()
    monkeypatch.setattr(server.requests, "request", fake)
    return fake


@pytest.fixture
def client():
    return server.AgentClient("us-phoenix-1", PHOENIX, "troubleshooting-agent", sign)


@pytest.mark.asyncio
@pytest.mark.parametrize(("region", "origin"), [("us-phoenix-1", PHOENIX), ("ca-toronto-1", TORONTO)])
async def test_configured_mcp_entry(monkeypatch, agent, region, origin):
    monkeypatch.setenv("DBCENTRAL_A2A_BASE_URL", origin + "/")
    monkeypatch.setattr(
        server,
        "build_auth_context",
        lambda: SimpleNamespace(
            config={"region": region},
            signer=sign,
        ),
    )
    async with Client(server.create_server(server.configured_client())) as mcp:
        tools = {tool.name: tool for tool in await mcp.list_tools()}
        assert tools.keys() == {"get_agent_card", "send_agent_message"}
        card_tool = tools["get_agent_card"]
        message_tool = tools["send_agent_message"]
        assert set(card_tool.input_schema["required"]) == {"compartment_id"}
        assert set(message_tool.input_schema["required"]) == {"compartment_id", "text"}
        for tool in tools.values():
            assert all(field["description"] for field in tool.input_schema["properties"].values())
            assert all(field["description"] for field in tool.output_schema["properties"].values())
        assert set(card_tool.output_schema["required"]) == {"region", "agent_card"}
        assert set(message_tool.output_schema["required"]) == {
            "region",
            "reply_text",
            "context_id",
            "request_message_id",
            "reply_message_id",
        }
        card = await mcp.call_tool("get_agent_card", {"compartment_id": COMPARTMENT})
        turn = await mcp.call_tool("send_agent_message", {"compartment_id": COMPARTMENT, "text": "hello"})
    assert card.structured_content["region"] == turn.structured_content["region"] == region
    assert card.structured_content["agent_card"]["name"] == "Test agent"
    assert len(agent.requests) == 2
    assert all(
        request.url.startswith(origin + "/20200630/agents/troubleshooting-agent/")
        for request in agent.requests
    )


def test_independent_conversations(client, agent):
    first = client.send(COMPARTMENT, "red", None, None)
    second = client.send(COMPARTMENT, "blue", None, None)
    assert first["context_id"] != second["context_id"]
    for turn, marker in [(first, "red"), (second, "blue")]:
        follow_up = client.send(COMPARTMENT, "recall", turn["context_id"], None)
        assert follow_up["reply_text"] == marker
        assert follow_up["request_message_id"] != turn["request_message_id"]
    assert agent.execute_count == 4


@pytest.mark.parametrize("is_follow_up", [False, True])
def test_lost_reply_replays_once(client, agent, is_follow_up):
    context = client.send(COMPARTMENT, "first", None, None)["context_id"] if is_follow_up else None
    baseline = agent.execute_count
    agent.drop_reply = True
    with pytest.raises(ToolError, match=r"us-phoenix-1.*request_message_id=retry-id.*context_id="):
        client.send(COMPARTMENT, "retry me", context, "retry-id")
    assert len(agent.requests) == baseline + 1
    reply = client.send(COMPARTMENT, "retry me", context, "retry-id")
    assert reply["reply_message_id"] == f"reply-{baseline + 1}"
    assert agent.execute_count == baseline + 1
    assert len(agent.requests) == baseline + 2
    assert agent.requests[-1].body == agent.requests[-2].body


def test_conflict_and_scope(client, agent):
    original = client.send(COMPARTMENT, "original", None, "message")
    with pytest.raises(ToolError, match="409"):
        client.send(COMPARTMENT, "changed", original["context_id"], "message")
    with pytest.raises(ToolError, match="400.*conversation scope"):
        client.send(COMPARTMENT + "-other", "original", original["context_id"], "message")
    assert agent.execute_count == 1


@pytest.mark.parametrize(
    "origin", ["", "http://example.test", "https://example.test/path", "https://x.test:0"]
)
def test_invalid_origin(monkeypatch, origin):
    monkeypatch.setenv("DBCENTRAL_A2A_BASE_URL", origin)
    with pytest.raises(ValueError, match="DBCENTRAL_A2A_BASE_URL"):
        server.configured_client()


def test_invalid_agent_and_region(monkeypatch):
    monkeypatch.setenv("DBCENTRAL_A2A_BASE_URL", PHOENIX)
    monkeypatch.setenv("DBCENTRAL_A2A_AGENT_NAME", "../agent")
    with pytest.raises(ValueError, match="AGENT_NAME"):
        server.configured_client()
    monkeypatch.delenv("DBCENTRAL_A2A_AGENT_NAME")
    monkeypatch.setattr(server, "build_auth_context", lambda: SimpleNamespace(config={}, signer=sign))
    with pytest.raises(ValueError, match="OCI_REGION"):
        server.configured_client()


@pytest.mark.parametrize(
    "args",
    [
        ("not-an-ocid", "text", None, None),
        (COMPARTMENT, " ", None, None),
        (COMPARTMENT, "text", "invalid id", None),
    ],
)
def test_invalid_turn(client, agent, args):
    with pytest.raises(ToolError):
        client.send(*args)
    assert not agent.requests


@pytest.mark.parametrize("payload", [[], {}, {"message": {"role": "ROLE_USER"}}])
def test_invalid_response(client, monkeypatch, payload):
    monkeypatch.setattr(server.requests, "request", lambda *args, **kwargs: response(200, payload))
    with pytest.raises(ToolError, match="A2A returned"):
        client.send(COMPARTMENT, "text", None, None)


def test_invalid_json(client, monkeypatch):
    def invalid_json():
        raise ValueError

    monkeypatch.setattr(
        server.requests,
        "request",
        lambda *args, **kwargs: SimpleNamespace(status_code=200, json=invalid_json),
    )
    with pytest.raises(ToolError, match="invalid JSON"):
        client.request("agent-card.json", COMPARTMENT)


def test_main(monkeypatch, client):
    transports = []
    monkeypatch.setattr(server, "configured_client", lambda: client)
    monkeypatch.setattr(server.FastMCP, "run", lambda self, *, transport: transports.append(transport))
    server.main()
    assert transports == ["stdio"]


@pytest.mark.parametrize("status", [502, 409])
def test_non_json_http_errors(client, monkeypatch, status):
    def invalid_json():
        raise ValueError

    monkeypatch.setattr(
        server.requests,
        "request",
        lambda *args, **kwargs: SimpleNamespace(status_code=status, json=invalid_json),
    )
    with pytest.raises(ToolError, match=str(status)) as error:
        client.send(COMPARTMENT, "text", None, "same-id")
    assert ("request_message_id=same-id" in str(error.value)) == (status >= 500)


@pytest.mark.parametrize(("message_id", "parts"), [("", [{"text": "ok"}]), ("reply", [])])
def test_invalid_agent_message(client, monkeypatch, message_id, parts):
    def invalid_reply(*args, **kwargs):
        context_id = kwargs["json"]["message"]["contextId"]
        return response(
            200,
            {
                "message": {
                    "role": "ROLE_AGENT",
                    "contextId": context_id,
                    "messageId": message_id,
                    "parts": parts,
                }
            },
        )

    monkeypatch.setattr(server.requests, "request", invalid_reply)
    with pytest.raises(ToolError, match="invalid agent message"):
        client.send(COMPARTMENT, "text", None, None)
