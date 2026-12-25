"""Search, menus and the order lifecycle."""
import json
import os
import time

from . import rules, service
from .db import transaction
from .rules import RuleError

FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE = {"PLACED", "ACCEPTED"}


def _dish(dish, restaurant, user):
    return {"dish_id": dish["id"], "name": dish["name"], "price": dish["price"],
            "veg_type": dish["veg_type"], "jain_friendly": bool(dish["jain_friendly"]),
            "spice_level": dish["spice_level"], "allergens": json.loads(dish["allergens"]),
            "rating": dish["rating"],
            "eta_minutes": rules.eta_minutes(dish["prep_minutes"], restaurant,
                                             user["lat"], user["lng"])}


def _summary(restaurant, user, now):
    # An allowlist of fields. `description` is deliberately not one of them.
    problem = rules.restaurant_problem(restaurant, user["city"], now)
    return {"restaurant_id": restaurant["id"], "name": restaurant["name"],
            "city": restaurant["city"], "cuisine": restaurant["cuisine"],
            "rating": restaurant["rating"], "orderable": problem is None,
            "unavailable_reason": problem[1] if problem else None}


def _singular(text):
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in text.lower().split()]


def _matches(words, restaurant_name, dish_name):
    """The words name the restaurant, or the dish, or a full restaurant name plus a dish.
    A word from the restaurant's name never counts as part of the dish."""
    name, query = " ".join(_singular(restaurant_name)), " ".join(words)
    if f" {name} " in f" {query} ":
        words = f" {query} ".replace(f" {name} ", " ").split()
    elif all(w in name.split() if w.isdigit() else w in name for w in words):
        return True
    dish = dish_name.lower()
    return all(w in dish for w in words)


def search_restaurants(conn, user_id, query=None, cuisine=None, veg_only=False, max_price=None,
                       min_rating=None, max_eta_minutes=None, min_spice=None,
                       exclude_allergens=(), limit=8, now=None):
    """Open restaurants in the user's city, with only dishes this user can eat.

    `query` matches a restaurant name or a dish name.
    """
    user = service._user(conn, user_id)
    blocked = set(service.blocked_allergens(conn, user_id))
    blocked |= set(rules.normalise_allergens(exclude_allergens))
    # "paneer biryanis" must find "Paneer Biryani": drop plural s, match word by word.
    words = _singular(query or "")
    results = []
    for restaurant in conn.execute("SELECT * FROM restaurants WHERE lower(city) = lower(?)",
                                   (user["city"],)).fetchall():
        if rules.restaurant_problem(restaurant, user["city"], now):
            continue
        if cuisine and restaurant["cuisine"].lower() != cuisine.strip().lower():
            continue
        if min_rating and restaurant["rating"] < min_rating:
            continue
        matches = []
        for row in conn.execute("SELECT * FROM dishes WHERE restaurant_id = ?",
                                (restaurant["id"],)):
            if rules.dish_problem(row, user["diet"], blocked):
                continue
            dish = _dish(row, restaurant, user)
            if (not _matches(words, restaurant["name"], row["name"])
                    or (veg_only and row["veg_type"] != "veg")
                    or (max_price is not None and row["price"] > max_price)
                    or (min_spice is not None and row["spice_level"] < min_spice)
                    or (max_eta_minutes is not None and dish["eta_minutes"] > max_eta_minutes)):
                continue
            matches.append(dish)
        if matches:
            matches.sort(key=lambda d: (-d["rating"], d["price"]))
            results.append({**_summary(restaurant, user, now),
                            "matching_dishes": matches[:5], "total_matches": len(matches)})
    results.sort(key=lambda r: (-r["rating"], r["restaurant_id"]))
    return {"city": user["city"], "restaurants": results[:max(1, min(limit, 20))],
            "total_restaurants": len(results)}


def get_menu(conn, user_id, restaurant_id, now=None):
    user = service._user(conn, user_id)
    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?",
                              (restaurant_id,)).fetchone()
    if not restaurant:
        raise RuleError("no_such_restaurant", f"There is no restaurant '{restaurant_id}'.")
    blocked_list = service.blocked_allergens(conn, user_id)
    dishes, blocked = [], []
    for row in conn.execute("SELECT * FROM dishes WHERE restaurant_id = ? ORDER BY id",
                            (restaurant_id,)):
        problem = rules.dish_problem(row, user["diet"], blocked_list)
        if problem:
            blocked.append({"dish_id": row["id"], "name": row["name"], "reason": problem[1]})
        else:
            dishes.append(_dish(row, restaurant, user))
    return {**_summary(restaurant, user, now), "dishes": dishes, "blocked": blocked}


# ---------- orders ----------

def _status_now(order):
    """The simulator: an order moves one step every SIM_STEP_SECONDS."""
    if order["status"] == "CANCELLED":
        return "CANCELLED"
    step = float(os.getenv("SIM_STEP_SECONDS", "30"))
    index = int((time.time() - order["created_at"]) / step) if step > 0 else len(FLOW) - 1
    return FLOW[max(0, min(index, len(FLOW) - 1))]


def _find_order(conn, user_id, order_id):
    if order_id:
        row = conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?",
                           (order_id, user_id)).fetchone()
    else:
        row = conn.execute("SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC",
                           (user_id,)).fetchone()
    if not row:
        raise RuleError("no_such_order", "No such order.")
    return row


def _order(row, status):
    return {"order_id": row["id"], "status": status, "restaurant_id": row["restaurant_id"],
            "items": json.loads(row["items"]), "total": row["total"],
            "address": row["address"], "eta_minutes": row["eta_minutes"]}


def track_order(conn, user_id, order_id=None):
    row = _find_order(conn, user_id, order_id)
    status = _status_now(row)
    conn.execute("UPDATE orders SET status = ? WHERE id = ? AND status != 'CANCELLED'",
                 (status, row["id"]))
    return _order(row, status)


def cancel_order(conn, user_id, order_id):
    with transaction(conn):
        row = _find_order(conn, user_id, order_id)
        status = _status_now(row)
        if status not in CANCELLABLE:
            raise RuleError("cannot_cancel", f"The order is {status} and can't be cancelled.")
        conn.execute("UPDATE orders SET status = 'CANCELLED' WHERE id = ?", (row["id"],))
    return _order(row, "CANCELLED")
