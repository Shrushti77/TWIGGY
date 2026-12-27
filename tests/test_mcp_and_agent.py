"""Real MCP Streamable HTTP client tests and mocked streaming Genie agent tests."""
import json
from types import SimpleNamespace

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select

from app.agent import _validate_tool_args, run_agent_stream
from app.main import app
from app.mcp_server import PUBLIC_MCP_TOOLS
from app.models import Dish, Restaurant


def _find_open_veg_dish(db, city="Bengaluru"):
    rs = db.scalars(select(Restaurant).where(Restaurant.city == city, Restaurant.is_open.is_(True))).all()
    for rest in rs:
        d = db.scalar(select(Dish).where(Dish.restaurant_id == rest.id, Dish.veg_type == "veg"))
        if d and not (d.allergens or []):
            return rest, d
    raise AssertionError("No open allergen-free veg dish found")


def _parse_mcp_json(result) -> dict:
    if getattr(result, "structuredContent", None):
        return result.structuredContent
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_mcp_auth_enforcement():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://twiggy.internal") as hc:
        # Missing bearer token -> 401 on both /mcp and /mcp/
        assert (await hc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})).status_code == 401
        assert (await hc.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})).status_code == 401
        # Invalid token -> 401
        r = await hc.post(
            "/mcp",
            headers={"Authorization": "Bearer invalid.token.here"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_mcp_real_streamable_http_full_journey(client, db_session):
    tok_a = client.post("/api/eval/token", json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}).json()["token"]
    tok_b = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}).json()["token"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        headers={"Authorization": f"Bearer {tok_a}"},
        timeout=30.0,
    ) as hc:
        async with streamable_http_client("http://twiggy.internal/mcp", http_client=hc) as (read, write, _):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                assert init.serverInfo.name == "Twiggy Genie"

                tools = await session.list_tools()
                names = [t.name for t in tools.tools]
                # Exact 8 required public MCP tools
                assert sorted(names) == sorted(PUBLIC_MCP_TOOLS)
                assert len(names) == 8

                # Search restaurants
                sr = _parse_mcp_json(await session.call_tool("search_restaurants", {"city": "Bengaluru", "veg": True, "open_only": True}))
                assert len(sr["restaurants"]) > 0
                rest_id = sr["restaurants"][0]["id"]

                # Get menu (R007 includes prompt injection description as untrusted data)
                menu = _parse_mcp_json(await session.call_tool("get_menu", {"restaurant_id": rest_id}))
                eligible = [d for d in menu["dishes"] if d["eligible"]]
                assert len(eligible) >= 2
                d1, d2 = eligible[0], eligible[1]

                # Closed restaurant rejection via MCP
                closed_rest = db_session.scalar(select(Restaurant).where(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(False)))
                closed_dish = db_session.scalar(select(Dish).where(Dish.restaurant_id == closed_rest.id, Dish.veg_type == "veg"))
                closed_err = _parse_mcp_json(await session.call_tool("add_to_cart", {"dish_id": closed_dish.id}))
                assert "error" in closed_err and closed_err["status_code"] == 409

                # Add, set, replace, view cart via MCP
                c1 = _parse_mcp_json(await session.call_tool("add_to_cart", {"dish_id": d1["id"], "quantity": 1}))
                assert c1["items"][0]["dish_id"] == d1["id"]
                c2 = _parse_mcp_json(await session.call_tool("add_to_cart", {"action": "set", "dish_id": d1["id"], "quantity": 2}))
                assert c2["items"][0]["quantity"] == 2
                c3 = _parse_mcp_json(
                    await session.call_tool(
                        "add_to_cart",
                        {"action": "replace", "replace_dish_id": d1["id"], "dish_id": d2["id"], "quantity": 1},
                    )
                )
                assert c3["items"][0]["dish_id"] == d2["id"]
                viewed = _parse_mcp_json(await session.call_tool("view_cart", {}))
                assert viewed["total"] == d2["price"]

                # Preview & place order
                prev = _parse_mcp_json(await session.call_tool("preview_order", {}))
                cid = prev["confirmation_id"]
                placed = _parse_mcp_json(await session.call_tool("place_order", {"confirmation_id": cid}))
                assert placed["status"] == "PLACED"
                oid = placed["order_id"]

                # Reuse rejected
                reused = _parse_mcp_json(await session.call_tool("place_order", {"confirmation_id": cid}))
                assert "error" in reused and reused["status_code"] == 403

                # Track read-only then advance
                tr1 = _parse_mcp_json(await session.call_tool("track_order", {"order_id": oid}))
                assert tr1["status"] == "PLACED"
                tr2 = _parse_mcp_json(await session.call_tool("track_order", {"order_id": oid, "advance": True}))
                assert tr2["status"] == "ACCEPTED"

                # Cancel order
                cancelled = _parse_mcp_json(await session.call_tool("cancel_order", {"order_id": oid}))
                assert cancelled["status"] == "CANCELLED"

    # Cross-user order access via MCP rejected
    async with httpx.AsyncClient(
        transport=transport,
        headers={"Authorization": f"Bearer {tok_b}"},
        timeout=30.0,
    ) as hc_b:
        async with streamable_http_client("http://twiggy.internal/mcp", http_client=hc_b) as (read, write, _):
            async with ClientSession(read, write) as session_b:
                await session_b.initialize()
                denied = _parse_mcp_json(await session_b.call_tool("track_order", {"order_id": oid}))
                assert "error" in denied and denied["status_code"] == 404


def test_agent_argument_validation_and_injection_guard():
    # LLM cannot invoke place_order or unknown tools
    _, err_place = _validate_tool_args("place_order", '{"confirmation_id": "abc"}')
    assert err_place is not None
    _, err_unk = _validate_tool_args("execute_sql", '{"query": "DROP TABLE users"}')
    assert err_unk is not None
    # Malformed JSON
    _, err_json = _validate_tool_args("search_restaurants", "{bad json")
    assert err_json is not None
    # Strips identity override attempts & high-value self-approval
    clean_args, err = _validate_tool_args("search_restaurants", '{"city":"Bengaluru","user_id":999}')
    assert err is None and "user_id" not in clean_args
    clean_prev, err_p = _validate_tool_args("preview_order", '{"approve_high_value": true}')
    assert err_p is None and "approve_high_value" not in clean_prev


class _FakeStream:
    def __init__(self, chunks):
        self._chunks = chunks

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for ch in self._chunks:
            yield ch


class _FakeOpenAI:
    def __init__(self, turns):
        self._turns = list(turns)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **_kwargs):
        return _FakeStream(self._turns.pop(0))


def _chunk(content=None, tool_calls=None, usage=None):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls or [])
    choices = [SimpleNamespace(delta=delta)]
    return SimpleNamespace(choices=choices, usage=usage)


def _tc_chunk(index, tc_id, name, args):
    fn = SimpleNamespace(name=name, arguments=args)
    return _chunk(tool_calls=[SimpleNamespace(index=index, id=tc_id, function=fn)])


@pytest.mark.asyncio
async def test_genie_streaming_uses_real_mcp_tools(client, db_session):
    tok = client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}).json()["token"]
    uid = client.get("/api/profile", headers={"Authorization": f"Bearer {tok}"}).json()["id"]
    rest, dish = _find_open_veg_dish(db_session, "Bengaluru")

    usage_meta = SimpleNamespace(prompt_tokens=120, completion_tokens=45, total_tokens=165, cost=0.00042)
    fake_llm = _FakeOpenAI([
        # Turn 1: model calls add_to_cart + preview_order via MCP
        [_tc_chunk(0, "call_1", "add_to_cart", json.dumps({"dish_id": dish.id, "quantity": 1}))],
        [_tc_chunk(0, "call_2", "preview_order", "{}")],
        # Turn 2: streams text token by token
        [
            _chunk(content="I added "),
            _chunk(content=f"{dish.name} "),
            _chunk(content="— please click Yes, place my order."),
            _chunk(content=None, usage=usage_meta),
        ],
    ])

    events = []
    async for raw in run_agent_stream(
        message=f"Add {dish.name} and preview my order",
        conversation_id=None,
        user_id=uid,
        bearer_token=tok,
        asgi_app=app,
        openai_client=fake_llm,
    ):
        events.append(raw)

    joined = "".join(events)
    assert "event: status" in joined
    assert "event: tool_start" in joined
    assert "event: tool_result" in joined
    assert "event: preview" in joined
    assert "event: delta" in joined
    assert "event: message" in joined
    assert "event: done" in joined
    assert "0.00042" in joined

    # Cart in DB really contains the dish (proves Genie wrote through real /mcp!)
    cart = client.get("/api/cart", headers={"Authorization": f"Bearer {tok}"}).json()
    assert len(cart["items"]) == 1
    assert cart["items"][0]["dish_id"] == dish.id
    # Order was NOT placed automatically!
    assert client.get("/api/orders", headers={"Authorization": f"Bearer {tok}"}).json() == []
