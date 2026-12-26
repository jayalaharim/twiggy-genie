import pytest

from app import extras, service
from app.rules import RuleError


def test_group_order_keeps_friend_safe(conn):
    host = service.create_user(conn, diet="veg", city="Mumbai")[0]
    with pytest.raises(RuleError):
        extras.create_group(conn, host)          # empty cart
    dish = conn.execute("SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
                        "WHERE r.city = 'Mumbai' AND r.is_open = 1 AND d.veg_type = 'veg' "
                        "AND d.allergens LIKE '%dairy%'").fetchone()["id"]
    service.add_to_cart(conn, host, dish)
    code = extras.create_group(conn, host)["code"]
    with pytest.raises(RuleError):
        extras.add_to_group(conn, code, dish, allergens=["dairy"])
    extras.add_to_group(conn, code, dish)
    assert service.view_cart(conn, host)["items"][0]["quantity"] == 2
    preview = service.preview_order(conn, host)
    service.place_order(conn, host, preview["confirmation_id"], confirm_large_order=True)
    with pytest.raises(RuleError):
        extras.view_group(conn, code)            # closed once ordered


def test_suggestions_follow_weather_and_diet(conn):
    user = service.create_user(conn, diet="veg", city="Mumbai")[0]
    result = extras.suggest(conn, user, weather={"temp": 25, "rain": 2}, hour=17)
    assert "raining" in result["reason"] and result["dishes"]
