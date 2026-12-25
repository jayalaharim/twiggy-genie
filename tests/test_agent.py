import pytest

from app import agent, service
from app.db import connect
from app.seed import seed


@pytest.fixture
def user(tmp_path, monkeypatch):
    monkeypatch.setenv("TWIGGY_DB", str(tmp_path / "agent.db"))
    monkeypatch.setenv("ENFORCE_HOURS", "0")
    agent.sessions.clear()
    conn = connect()
    seed(conn)
    yield service.create_user(conn, diet="veg", city="Bengaluru")[0]
    conn.close()


def call(name, **args):
    return {"role": "model", "parts": [{"functionCall": {"name": name, "args": args}}]}


def test_only_a_typed_yes_places_the_order(user, monkeypatch):
    conn = connect()
    hit = agent.commerce.search_restaurants(conn, user)["restaurants"][0]
    dish = hit["matching_dishes"][0]["dish_id"]
    script = [call("add_to_cart", dish_id=dish), call("preview_order"),
              call("place_order", confirmation_id="x"),
              {"role": "model", "parts": [{"text": "Type yes."}]}]
    monkeypatch.setattr(agent, "ask_model", lambda history, emit=None: script.pop(0))
    assert agent.chat(user, "order it")["preview"]
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    assert "Order placed" in agent.chat(user, "Yes!")["reply"]
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    conn.close()


def test_no_yes_prompt_without_a_preview(user, monkeypatch):
    monkeypatch.setattr(agent, "ask_model", lambda history, emit=None: {
        "role": "model", "parts": [{"text": "Added. Please type **yes** to confirm!"}]})
    result = agent.chat(user, "order it")
    assert "haven't prepared" in result["reply"] and result["preview"] is None


def test_search_handles_plurals_and_restaurant_plus_dish(user):
    conn = connect()
    mumbai = service.create_user(conn, diet="veg", city="Mumbai")[0]
    for query in ("paneer biryanis", "paneer biryani Green House 20"):
        found = agent.commerce.search_restaurants(conn, mumbai, query=query)["restaurants"]
        assert "Green House 20" in [r["name"] for r in found]
    conn.close()


def test_named_restaurant_is_looked_up_in_code(user):
    conn = connect()
    mumbai = service.create_user(conn, diet="veg", city="Mumbai")[0]
    note = agent.restaurant_notes(conn, mumbai, "biryani from green house 20")[0]["text"]
    assert "get_menu" in note
    note = agent.restaurant_notes(conn, user, "biryani from Green House 20")[0]["text"]
    assert "does not deliver to Bengaluru" in note
    assert agent.restaurant_notes(conn, user, "Spice House 7") == []
    conn.close()


def test_restaurant_name_does_not_count_as_the_dish(user):
    conn = connect()
    delhi = service.create_user(conn, diet="nonveg", city="Delhi")[0]
    found = agent.commerce.search_restaurants(conn, delhi, query="chicken biryani")["restaurants"]
    assert all("biryani" in d["name"].lower() for r in found for d in r["matching_dishes"])
    conn.close()


def test_usual_comes_from_past_orders(conn):
    from app import agent, service
    user = service.create_user(conn, diet="nonveg", city="Mumbai")[0]
    assert "no past orders" in agent.usual_note(conn, user, "my usual")[0]["text"]
    dish = conn.execute("SELECT d.id, d.name FROM dishes d JOIN restaurants r ON r.id = "
                        "d.restaurant_id WHERE r.city = 'Mumbai' AND r.is_open = 1").fetchone()
    service.add_to_cart(conn, user, dish["id"])
    preview = service.preview_order(conn, user)
    service.place_order(conn, user, preview["confirmation_id"], confirm_large_order=True)
    assert dish["id"] in agent.usual_note(conn, user, "order my usual")[0]["text"]
    assert agent.usual_note(conn, user, "something spicy") == []
