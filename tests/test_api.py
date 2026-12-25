import asyncio
import socket
import threading
import time

import httpx2
import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from app.main import create_app

PROFILE = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
         "place_order", "track_order", "cancel_order", "update_cart"}


@pytest.fixture
def server_env(tmp_path, monkeypatch):
    monkeypatch.setenv("TWIGGY_DB", str(tmp_path / "api.db"))
    monkeypatch.setenv("ENFORCE_HOURS", "0")


@pytest.fixture
def web(server_env):
    with TestClient(create_app(), base_url="http://127.0.0.1:8000") as client:
        yield client


def login(web, **changes):
    token = web.post("/api/eval/token", json={**PROFILE, **changes}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def pick(web, me, **params):
    found = web.get("/api/restaurants", headers=me, params=params).json()
    return found["restaurants"][0]["matching_dishes"][0]


def order(web, me):
    web.post("/api/cart/items", headers=me, json={"dish_id": pick(web, me)["dish_id"]})
    preview = web.post("/api/orders/preview", headers=me, json={}).json()
    return web.post("/api/orders", headers=me,
                    json={"confirmation_id": preview["confirmation_id"]}).json()["order_id"]


def test_needs_a_token(web):
    assert web.get("/api/cart").status_code == 401
    assert web.post("/mcp", json={}).status_code == 401
    assert web.post("/mcp", json={}, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_signup_login_profile(web):
    account = {**PROFILE, "email": "a@b.com", "password": "long-password"}
    assert web.post("/api/signup", json=account).status_code == 200
    assert web.post("/api/signup", json=account).status_code == 409
    token = web.post("/api/login", json=account).json()["token"]
    me = {"Authorization": f"Bearer {token}"}
    assert web.put("/api/me", headers=me, json={"diet": "jain"}).json()["diet"] == "jain"


def test_search_filters(web):
    me = login(web)
    found = web.get("/api/restaurants", headers=me, params={
        "max_price": 300, "min_spice": 4, "max_eta_minutes": 30}).json()
    assert found["restaurants"]
    for restaurant in found["restaurants"]:
        assert restaurant["orderable"] and restaurant["city"] == "Bengaluru"
        for dish in restaurant["matching_dishes"]:
            assert dish["price"] <= 300 and dish["spice_level"] >= 4
            assert dish["eta_minutes"] <= 30 and "peanut" not in dish["allergens"]
            assert dish["veg_type"] == "veg"


def test_allergy_said_in_chat_applies_to_the_order(web):
    me = login(web, allergens=[])
    dish = pick(web, me, query="Paneer")
    assert "dairy" in dish["allergens"]
    reply = web.post("/api/cart/items", headers=me,
                     json={"dish_id": dish["dish_id"], "exclude_allergens": ["dairy"]})
    assert reply.json()["error"] == "allergen"
    # it stays blocked even if the next request forgets to mention it
    reply = web.post("/api/cart/items", headers=me, json={"dish_id": dish["dish_id"]})
    assert reply.json()["error"] == "allergen"


def test_order_lifecycle(web, monkeypatch):
    me = login(web)
    monkeypatch.setenv("SIM_STEP_SECONDS", "1000")
    order_id = order(web, me)
    assert web.get(f"/api/orders/{order_id}", headers=me).json()["status"] == "PLACED"
    for status, seconds in [("ACCEPTED", 1500), ("PREPARING", 2500),
                            ("OUT_FOR_DELIVERY", 3500), ("DELIVERED", 9000)]:
        monkeypatch.setattr(time, "time", lambda s=seconds, t=REAL_TIME(): t + s)
        assert web.get(f"/api/orders/{order_id}", headers=me).json()["status"] == status


REAL_TIME = time.time


def test_cancel(web, monkeypatch):
    me = login(web)
    monkeypatch.setenv("SIM_STEP_SECONDS", "1000")
    first = order(web, me)
    assert web.post(f"/api/orders/{first}/cancel", headers=me).json()["status"] == "CANCELLED"
    second = order(web, me)
    monkeypatch.setenv("SIM_STEP_SECONDS", "0")
    assert web.post(f"/api/orders/{second}/cancel", headers=me).status_code == 400


def test_users_cannot_see_each_others_orders(web):
    order_id = order(web, login(web))
    other = login(web)
    assert web.get(f"/api/orders/{order_id}", headers=other).status_code == 404
    assert web.post(f"/api/orders/{order_id}/cancel", headers=other).status_code == 404


@pytest.fixture
def live_url(server_env, monkeypatch):
    """A real server on a free port, so we test MCP the way a client uses it."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("PUBLIC_URL", url)
    server = uvicorn.Server(uvicorn.Config(create_app(), port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = REAL_TIME() + 20
    while not server.started:
        assert REAL_TIME() < deadline, "server did not start"
        time.sleep(0.05)
    yield url
    server.should_exit = True
    thread.join(10)


def test_mcp_end_to_end(live_url):
    async def session(token, work):
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx2.AsyncClient(headers=headers, timeout=30) as http:
            async with Client(streamable_http_client(f"{live_url}/mcp", http_client=http)) as c:
                return await work(c)

    def new_token(diet):
        return httpx2.post(f"{live_url}/api/eval/token",
                           json={**PROFILE, "diet": diet}).json()["token"]

    async def first_user(c):
        tools = (await c.list_tools()).tools
        assert {t.name for t in tools} == TOOLS
        assert all(t.input_schema and t.output_schema for t in tools)

        menu = (await c.call_tool("get_menu", {"restaurant_id": "R001"})).structured_content
        assert menu["dishes"] and menu["blocked"]
        refused = await c.call_tool("add_to_cart", {"dish_id": "D0002"})   # chicken
        assert refused.is_error and "diet" in refused.content[0].text

        dish = menu["dishes"][0]["dish_id"]
        assert not (await c.call_tool("add_to_cart", {"dish_id": dish})).is_error
        assert (await c.call_tool("place_order", {"confirmation_id": "x"})).is_error
        preview = (await c.call_tool("preview_order", {})).structured_content
        placed = await c.call_tool("place_order",
                                   {"confirmation_id": preview["confirmation_id"]})
        assert placed.structured_content["status"] == "PLACED"

    async def second_user(c):
        assert (await c.call_tool("view_cart", {})).structured_content["items"] == []
        assert (await c.call_tool("track_order", {})).is_error   # not the first user's order

    asyncio.run(session(new_token("veg"), first_user))
    asyncio.run(session(new_token("veg"), second_user))


def test_chat_orders_through_mcp_over_http(server_env, monkeypatch):
    from app import agent
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(create_app(), log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    try:
        with httpx2.Client(base_url=base, timeout=30) as http:
            token = http.post("/api/eval/token", json=PROFILE).json()["token"]
            me = {"Authorization": f"Bearer {token}"}
            found = http.get("/api/restaurants", headers=me).json()
            dish = found["restaurants"][0]["matching_dishes"][0]["dish_id"]
            script = [{"role": "model", "parts": [
                          {"functionCall": {"name": "add_to_cart", "args": {"dish_id": dish}}},
                          {"functionCall": {"name": "preview_order", "args": {}}}]},
                      {"role": "model", "parts": [{"text": "Type yes."}]}]
            monkeypatch.setattr(agent, "ask_model", lambda h, emit=None: script.pop(0))
            first = http.post("/api/chat", headers=me, json={"message": "order"}).text
            assert '"preview_order", "args": {}, "status": "ok"' in first
            second = http.post("/api/chat", headers=me, json={"message": "yes"}).text
            assert "Order placed" in second and '"place_order"' in second
    finally:
        server.should_exit = True
        thread.join()


def test_web_page_signup_and_login_flow(server_env):
    from fastapi.testclient import TestClient
    with TestClient(create_app()) as http:
        login = {"email": "a@example.com", "password": "password123"}
        assert http.post("/api/signup", json={**PROFILE, **login}).status_code == 200
        token = http.post("/api/login", json=login).json()["token"]
        me = {"Authorization": f"Bearer {token}"}
        assert http.get("/api/me", headers=me).json()["city"]
        assert http.get("/api/cart", headers=me).json()["items"] == []
