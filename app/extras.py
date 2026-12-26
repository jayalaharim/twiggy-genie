"""Bonus features: group orders from a shared link, and time and weather suggestions."""
import hashlib
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.request import urlopen

from . import commerce, rules, service
from .rules import RuleError

LINK_SECONDS = 3600
MAX_FRIEND_QUANTITY = 5


def _hash(code):
    return hashlib.sha256(code.encode()).hexdigest()


def create_group(conn, user_id):
    cart = service.view_cart(conn, user_id)
    if not cart["items"]:
        raise RuleError("empty_cart", "Add one dish first, so friends order from the same restaurant.")
    code = secrets.token_urlsafe(16)
    conn.execute("INSERT INTO group_links (code_hash, user_id, restaurant_id, created_at) VALUES (?,?,?,?)",
                 (_hash(code), user_id, cart["restaurant_id"], time.time()))
    return {"code": code, "restaurant": cart["restaurant_name"]}


def _link(conn, code):
    link = conn.execute("SELECT * FROM group_links WHERE code_hash = ?", (_hash(code),)).fetchone()
    closed = not link or time.time() - link["created_at"] > LINK_SECONDS or conn.execute(
        "SELECT 1 FROM orders WHERE user_id = ? AND created_at >= ?",
        (link["user_id"], link["created_at"])).fetchone()
    if closed:
        raise RuleError("group_closed", "This group order is closed.")
    return link


def view_group(conn, code):
    """What a friend sees: the menu and the shared cart, never the host's profile."""
    link = _link(conn, code)
    menu = commerce.get_menu(conn, link["user_id"], link["restaurant_id"])
    cart = service.view_cart(conn, link["user_id"])
    return {"restaurant": menu["name"],
            "dishes": [{"dish_id": d["dish_id"], "name": d["name"], "price": d["price"]}
                       for d in menu["dishes"]],
            "items": [{"name": i["name"], "quantity": i["quantity"]} for i in cart["items"]],
            "total": cart["total"]}


def add_to_group(conn, code, dish_id, quantity=1, allergens=()):
    """A friend's dish must pass the host's rules and the friend's own allergies."""
    link = _link(conn, code)
    if type(quantity) is not int or not 1 <= quantity <= MAX_FRIEND_QUANTITY:
        raise RuleError("bad_quantity", f"Choose 1 to {MAX_FRIEND_QUANTITY}.")
    dish = conn.execute("SELECT * FROM dishes WHERE id = ? AND restaurant_id = ?",
                        (dish_id, link["restaurant_id"])).fetchone()
    if not dish:
        raise RuleError("no_such_dish", "That dish is not on this menu.")
    clash = set(rules.normalise_allergens(allergens)) & set(json.loads(dish["allergens"]))
    if clash:
        raise RuleError("allergen", f"{dish['name']} contains {', '.join(sorted(clash))}.")
    service.add_to_cart(conn, link["user_id"], dish_id, quantity)
    return view_group(conn, code)


def current_weather(lat, lng):
    """Live weather from Open-Meteo (free, no key). None if it cannot be reached."""
    try:
        url = (f"https://api.open-meteo.com/v1/forecast?latitude={lat:.2f}&longitude={lng:.2f}"
               "&current=temperature_2m,precipitation")
        with urlopen(url, timeout=3) as reply:
            now = json.load(reply)["current"]
        return {"temp": now["temperature_2m"], "rain": now["precipitation"]}
    except Exception:
        return None


def suggest(conn, user_id, weather=None, hour=None):
    if hour is None:
        hour = datetime.now(timezone(timedelta(hours=5, minutes=30))).hour
    if 5 <= hour < 11:
        meal, words = "breakfast", ["idli", "dosa", "upma"]
    elif 11 <= hour < 16:
        meal, words = "lunch", ["thali", "biryani", "khichdi"]
    elif 16 <= hour < 19:
        meal, words = "an evening snack", ["chaat", "vada pav", "puri"]
    elif 19 <= hour < 23:
        meal, words = "dinner", ["paneer", "biryani", "dal"]
    else:
        meal, words = "a late bite", ["roll", "brownie", "noodles"]
    reason = f"It's time for {meal}."
    if weather and weather["rain"] > 0:
        reason, words = "It's raining, so something hot.", ["vada", "noodles", "soup"] + words
    elif weather and weather["temp"] >= 32:
        reason = f"It's {round(weather['temp'])}°C, so something cool."
        words = ["lassi", "rasmalai", "custard", "salad"] + words
    found = {}
    for word in words:
        for r in commerce.search_restaurants(conn, user_id, query=word, limit=2)["restaurants"]:
            for d in r["matching_dishes"][:2]:
                found[d["dish_id"]] = {**d, "restaurant": r["name"], "restaurant_id": r["restaurant_id"]}
        if len(found) >= 8:
            break
    return {"reason": reason, "dishes": list(found.values())}
