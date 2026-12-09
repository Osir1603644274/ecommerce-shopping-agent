"""Contract and failure checks. No network, real orders, or payment channel."""
import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from agent.app.search_agent_v2 import guide_mcp
from agent.app.search_agent_v2.contracts import Decision


@pytest.mark.parametrize("name", ["create_order", "create_payment", "create_refund", "cancel_order", "confirm"])
def test_model_and_dispatch_cannot_execute_business_writes(name):
    with pytest.raises(ValidationError):
        Decision.model_validate({"action": name})
    with pytest.raises(ValidationError):
        Decision.model_validate({"action": "search", "tool": name, "search_query": "手机"})
    client = AsyncMock()
    for provider in ("java", "jd"):
        with pytest.raises(ValueError):
            asyncio.run(guide_mcp.dispatch(provider, client, name, {}))
    client.call_tool.assert_not_called()


@pytest.mark.parametrize("failure,expected", [(httpx.ReadTimeout, 504), (httpx.ConnectError, 503)])
def test_interrupted_order_lookup_never_promotes_a_write(failure, expected):
    seen = []

    def transport(request):
        body = json.loads(request.content)
        seen.append((body["method"], body["params"]["name"]))
        raise failure("injected read failure")

    async def scenario():
        client = guide_mcp.JavaTools(1, "x" * 32, transport=httpx.MockTransport(transport))
        client.ready = True  # Inject at tools/call, after discovery.
        try:
            with pytest.raises(HTTPException) as error:
                await guide_mcp.dispatch("java", client, "list_my_orders", {}, token="fixture")
            assert error.value.status_code == expected
        finally:
            await client.close()

    asyncio.run(scenario())
    assert seen == [("tools/call", "list_my_orders")]
