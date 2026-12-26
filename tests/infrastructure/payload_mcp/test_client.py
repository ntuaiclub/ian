#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Copyright (c) 2026 NTU AI Club
#
# This file is part of Ian, an open-source AI agent framework developed
# and maintained by NTU AI Club.
#
# Ian is licensed under the GNU General Public License, either version 3
# of the License, or (at your option) any later version.
#
# Ian is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
# See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Ian. If not, see <https://www.gnu.org/licenses/>.
#

import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from mcp.types import CallToolResult, ImageContent, TextContent
import pytest

from ian.infrastructure.payload_mcp import client

from ian.infrastructure.payload_mcp.client import (
    PayloadMcpConfigurationError,
    PayloadMcpSchemaError,
    PayloadMcpToolError,
    PayloadMcpTransportError,
    StreamableHttpMcpToolCaller,
    parse_payload_documents,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param('```json\n{"id": 1}\n```', [{"id": 1}], id="single"),
        pytest.param(
            '```json\n{"id": 1}\n```\n```json\n{"id": 2}\n```',
            [{"id": 1}, {"id": 2}],
            id="multiple",
        ),
        pytest.param("Found 0 documents", [], id="empty-found"),
        pytest.param(
            'Collection: "users"\nTotal: 0 documents\nPage: 1 of 1\n',
            [],
            id="empty-total",
        ),
    ],
)
def test_parse_payload_documents_extracts_fenced_json_and_empty_results(text, expected):
    assert parse_payload_documents(text) == expected


@pytest.mark.parametrize("text", ["not JSON", "```json\ninvalid\n```"])
def test_parse_payload_documents_rejects_invalid_text_contract(text):
    with pytest.raises(PayloadMcpSchemaError):
        parse_payload_documents(text)


def test_streamable_caller_requires_complete_shared_configuration():
    with pytest.raises(PayloadMcpConfigurationError):
        StreamableHttpMcpToolCaller("", "", 20)._require_config()


def test_streamable_caller_lists_tools_without_calling_application_tools(monkeypatch):
    calls = []

    class FakeHttpClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class FakeSession:
        def __init__(self, *_args, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def initialize(self):
            calls.append("initialize")

        async def list_tools(self):
            calls.append("list_tools")
            return SimpleNamespace(
                tools=[SimpleNamespace(name="findUsers"), SimpleNamespace(name="findEvents")]
            )

        async def call_tool(self, *_args, **_kwargs):
            raise AssertionError("readiness must not call application tools")

    @asynccontextmanager
    async def fake_streamable_http_client(*_args, **_kwargs):
        yield object(), object(), None

    monkeypatch.setattr(client.httpx, "AsyncClient", lambda **_kwargs: FakeHttpClient())
    monkeypatch.setattr(client, "streamable_http_client", fake_streamable_http_client)
    monkeypatch.setattr(client, "ClientSession", FakeSession)

    tools = asyncio.run(
        StreamableHttpMcpToolCaller(
            "https://example.test/mcp",
            "private-key",
            1,
        ).list_tools()
    )

    assert tools == {"findUsers", "findEvents"}
    assert calls == ["initialize", "list_tools"]


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param(
            CallToolResult(content=[
                TextContent(type="text", text="first"),
                ImageContent(type="image", data="", mimeType="image/png"),
                TextContent(type="text", text="second"),
            ]),
            "first\nsecond",
            id="text",
        ),
        pytest.param(CallToolResult(content=[]), PayloadMcpSchemaError, id="no-text"),
        pytest.param(
            CallToolResult(content=[], isError=True), PayloadMcpToolError, id="tool-error"
        ),
        pytest.param(
            RuntimeError("private detail"), PayloadMcpTransportError, id="transport"
        ),
    ],
)
def test_streamable_caller_maps_tool_results_and_failures(monkeypatch, result, expected):
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.__aexit__.return_value = None
    session.send_request.side_effect = [result]

    @asynccontextmanager
    async def fake_streamable_http_client(*_args, **_kwargs):
        yield object(), object(), None

    monkeypatch.setattr(client, "streamable_http_client", fake_streamable_http_client)
    monkeypatch.setattr(client, "ClientSession", lambda *_args, **_kwargs: session)
    caller = StreamableHttpMcpToolCaller("https://example.test/mcp", "private-key", 1)

    if isinstance(expected, str):
        assert asyncio.run(caller.call_tool("findUsers", {"limit": 1})) == expected
    else:
        with pytest.raises(expected) as error:
            asyncio.run(caller.call_tool("findUsers", {"limit": 1}))
        assert "private" not in str(error.value)

    session.initialize.assert_awaited_once()
    session.send_request.assert_awaited_once()


def test_streamable_caller_calls_a_tool_without_listing_tools(monkeypatch):
    methods = []

    def respond(request):
        message = json.loads(request.content)
        methods.append(message["method"])
        if message["method"] == "initialize":
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "payload", "version": "1"},
            }
        elif message["method"] == "tools/call":
            assert message["params"] == {"name": "findUsers", "arguments": {"limit": 1}}
            result = {"content": [{"type": "text", "text": "found"}]}
        else:
            return httpx.Response(202)
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": message["id"], "result": result}
        )

    http_client = httpx.AsyncClient
    monkeypatch.setattr(
        client.httpx, "AsyncClient",
        lambda **kwargs: http_client(transport=httpx.MockTransport(respond), **kwargs),
    )
    caller = StreamableHttpMcpToolCaller("https://example.test/mcp", "private-key", 5)

    assert asyncio.run(caller.call_tool("findUsers", {"limit": 1})) == "found"
    assert methods == ["initialize", "notifications/initialized", "tools/call"]
