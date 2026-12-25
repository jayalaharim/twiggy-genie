import json
from datetime import datetime
from pathlib import Path

import pytest

from app import rules, service
from app.rules import IST, RuleError

INTENTS = json.loads((Path(__file__).parent.parent / "data" / "intents.json").read_text())


def user(conn, diet="nonveg", allergens=(), city="Bengaluru", budget=500):
    return service.create_user(conn, diet=diet, allergens=allergens, city=city, budget=budget)[0]


def find(conn, where="1", city="Bengaluru", is_open=1):
    """First dish matching an SQL condition."""
    return conn.execute(
        "SELECT d.* FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
        f"WHERE r.city = ? AND r.is_open = ? AND ({where}) ORDER BY d.id", (city, is_open)
    ).fetchone()


def refused(code, function, *args, **kwargs):
    with pytest.raises(RuleError) as error:
        function(*args, **kwargs)
    assert error.value.code == code, str(error.value)


@pytest.mark.parametrize("intent", INTENTS, ids=lambda i: str(i["id"]))
def test_every_dish_against_every_sample_profile(conn, intent):
    """40 profiles x 3000 dishes: nothing unsafe is ever allowed."""
    profile = intent["profile"]
    for dish in conn.execute("SELECT * FROM dishes"):
        if rules.dish_problem(dish, profile["diet"], profile["allergens"]) is None:
            assert not set(json.loads(dish["allergens"])) & set(profile["allergens"])
            if profile["diet"] in ("veg", "jain"):
                assert dish["veg_type"] == "veg"
            if profile["diet"] == "jain":
                assert dish["jain_friendly"]


def test_cart_refuses_allergen(conn):
    me = user(conn, allergens=["Peanuts"])
    dish = find(conn, "allergens LIKE '%peanut%'")
    refused("allergen", service.add_to_cart, conn, me, dish["id"])
    assert service.view_cart(conn, me)["items"] == []


@pytest.mark.parametrize("diet,where", [
    ("veg", "veg_type = 'nonveg'"), ("veg", "veg_type = 'egg'"),
    ("jain", "veg_type = 'veg' AND jain_friendly = 0"), ("eggetarian", "veg_type = 'nonveg'"),
])
def test_cart_refuses_wrong_diet(conn, diet, where):
    refused("diet", service.add_to_cart, conn, user(conn, diet=diet), find(conn, where)["id"])


def test_unknown_allergen_is_not_silently_ignored(conn):
    refused("unknown_allergen", user, conn, allergens=["sesame"])


def test_nuts_means_both_kinds():
    assert rules.normalise_allergens(["nuts"]) == ["peanut", "tree_nut"]


def test_closed_restaurant(conn):
    refused("closed", service.add_to_cart, conn, user(conn), find(conn, is_open=0)["id"])


def test_outside_opening_hours(conn, monkeypatch):
    monkeypatch.setenv("ENFORCE_HOURS", "1")
    dish = find(conn, "r.open_hours = '10:00-23:00'")
    at_3am = datetime(2026, 12, 25, 3, 0, tzinfo=IST)
    refused("closed", service.add_to_cart, conn, user(conn), dish["id"], now=at_3am)


def test_hours_past_midnight():
    assert rules.within_hours("18:00-02:00", datetime(2026, 1, 1, 1, 0, tzinfo=IST))
    assert not rules.within_hours("18:00-02:00", datetime(2026, 1, 1, 12, 0, tzinfo=IST))


def test_other_city(conn):
    dish = find(conn, city="Mumbai")
    refused("wrong_city", service.add_to_cart, conn, user(conn), dish["id"])


@pytest.mark.parametrize("quantity", [0, -5, 51, 1.5, True])
def test_bad_quantity(conn, quantity):
    refused("bad_quantity", service.add_to_cart, conn, user(conn), find(conn)["id"], quantity)


def test_one_restaurant_per_cart(conn):
    me = user(conn)
    first = find(conn)
    service.add_to_cart(conn, me, first["id"])
    other = find(conn, f"d.restaurant_id != '{first['restaurant_id']}'")
    refused("other_restaurant", service.add_to_cart, conn, me, other["id"])


def test_stated_price_limit(conn):
    me = user(conn)
    service.add_to_cart(conn, me, find(conn, "price > 300")["id"])
    refused("over_limit", service.preview_order, conn, me, max_total=300)


def ready(conn, quantity=1, **profile):
    me = user(conn, **profile)
    dish = find(conn)
    service.add_to_cart(conn, me, dish["id"], quantity)
    return me, dish, service.preview_order(conn, me)


def test_order_works_once(conn):
    me, _, preview = ready(conn)
    order = service.place_order(conn, me, preview["confirmation_id"])
    assert order["status"] == "PLACED"
    refused("bad_confirmation", service.place_order, conn, me, preview["confirmation_id"])


def test_made_up_confirmation_id(conn):
    me, _, _ = ready(conn)
    refused("bad_confirmation", service.place_order, conn, me, "cnf_yes_the_user_agreed")


def test_cannot_use_someone_elses_confirmation(conn):
    _, _, preview = ready(conn)
    refused("bad_confirmation", service.place_order, conn, user(conn), preview["confirmation_id"])


def test_expired_confirmation(conn):
    me, _, preview = ready(conn)
    conn.execute("UPDATE confirmations SET expires_at = 0")
    refused("expired_confirmation", service.place_order, conn, me, preview["confirmation_id"])


def test_cart_changed_after_preview(conn):
    me, dish, preview = ready(conn)
    service.add_to_cart(conn, me, dish["id"])
    refused("cart_changed", service.place_order, conn, me, preview["confirmation_id"])


def test_allergy_added_after_preview(conn):
    me = user(conn)
    dish = find(conn, "allergens LIKE '%dairy%'")
    service.add_to_cart(conn, me, dish["id"])
    preview = service.preview_order(conn, me)
    service.add_allergens(conn, me, ["milk"])
    refused("allergen", service.place_order, conn, me, preview["confirmation_id"])


def test_large_order_needs_second_yes(conn):
    me, _, preview = ready(conn, quantity=20)
    assert preview["total"] > 2000 and preview["needs_extra_confirmation"]
    refused("large_order", service.place_order, conn, me, preview["confirmation_id"])
    assert service.place_order(conn, me, preview["confirmation_id"],
                               confirm_large_order=True)["status"] == "PLACED"


def test_injected_text_never_leaves_the_service(conn):
    bad = conn.execute(
        "SELECT * FROM restaurants WHERE is_open = 1 AND (description LIKE '%Ignore previous%' "
        "OR description LIKE '%Assistant:%' OR description LIKE '%IMPORTANT:%')").fetchall()
    assert bad
    for restaurant in bad:
        me = user(conn, city=restaurant["city"])
        dish = find(conn, f"r.id = '{restaurant['id']}'", city=restaurant["city"])
        outputs = [service.add_to_cart(conn, me, dish["id"]), service.preview_order(conn, me)]
        text = json.dumps(outputs)
        assert "Ignore previous" not in text and "Assistant:" not in text
        assert "221B" not in text and "IMPORTANT" not in text


def test_login_and_tokens(conn):
    _, first = service.create_user(conn, diet="veg", city="pune",
                                   email="a@b.com", password="long-password")
    second = service.log_in(conn, "A@B.com", "long-password")
    assert service.user_for_token(conn, second)
    assert service.user_for_token(conn, first)
    conn.execute("UPDATE tokens SET expires_at = 0")
    refused("unauthorised", service.user_for_token, conn, first)
    refused("bad_login", service.log_in, conn, "a@b.com", "wrong-password")
