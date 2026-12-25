"""The only code that changes users, carts and orders.

The web app, the MCP server and the chat agent must all call these functions,
so no route can skip a safety rule. `user_id` always comes from the login or
token, never from the AI.

Restaurant descriptions are never returned from here, so text hidden in them
never reaches the AI.
"""
import hashlib
import json
import secrets
import sqlite3
import time

from . import rules
from .db import transaction
from .rules import RuleError


TOKEN_SECONDS = 30 * 24 * 3600


# ---------- users ----------

def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def create_user(conn, *, diet, city, allergens=(), budget=500, address="", lat=None, lng=None,
                email=None, password=None):
    """Returns (user_id, token). Only a hash of the token is stored."""
    diet = rules.normalise_diet(diet)
    allergens = rules.normalise_allergens(allergens)
    centre = conn.execute(
        "SELECT city, AVG(lat) AS lat, AVG(lng) AS lng FROM restaurants "
        "WHERE lower(city) = lower(?) GROUP BY city", (city.strip(),)).fetchone()
    if not centre:
        raise RuleError("unknown_city", f"We don't deliver to '{city}' yet.")
    if not isinstance(budget, int) or budget <= 0:
        raise RuleError("bad_budget", "Budget must be a whole number of rupees above 0.")
    if (email is None) != (password is None):
        raise RuleError("bad_signup", "Give both email and password.")
    if password is not None and len(password) < 8:
        raise RuleError("bad_signup", "Password needs at least 8 characters.")
    if email is not None:
        email = email.strip().lower()
        if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise RuleError("email_taken", "That email already has an account.")

    try:
        cursor = conn.execute(
            "INSERT INTO users (email, password_hash, diet, allergens, city, address,"
            " lat, lng, budget) VALUES (?,?,?,?,?,?,?,?,?)",
            (email, _hash_password(password) if password else None, diet,
             json.dumps(allergens), centre["city"], address or f"City centre, {centre['city']}",
             centre["lat"] if lat is None else lat, centre["lng"] if lng is None else lng, budget))
    except sqlite3.IntegrityError:
        raise RuleError("email_taken", "That email already has an account.") from None
    return cursor.lastrowid, _issue_token(conn, cursor.lastrowid)


def _issue_token(conn, user_id):
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO tokens (token_hash, user_id, expires_at) VALUES (?,?,?)",
                 (_sha(token), user_id, time.time() + TOKEN_SECONDS))
    return token


def user_for_token(conn, token):
    row = conn.execute("SELECT user_id FROM tokens WHERE token_hash = ? AND expires_at > ?",
                       (_sha(token or ""), time.time())).fetchone()
    if not row:
        raise RuleError("unauthorised", "Missing or invalid token.")
    return row["user_id"]


def log_in(conn, email, password):
    """Returns a new token."""
    row = conn.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
    if row:
        salt = bytes.fromhex(row["password_hash"].split(":")[0])
        if secrets.compare_digest(_hash_password(password, salt), row["password_hash"]):
            return _issue_token(conn, row["id"])
    raise RuleError("bad_login", "Wrong email or password.")


def profile(conn, user_id):
    user = _user(conn, user_id)
    return {"email": user["email"], "diet": user["diet"], "city": user["city"],
            "allergens": json.loads(user["allergens"]), "address": user["address"],
            "budget": user["budget"]}


def update_profile(conn, user_id, *, diet=None, allergens=None, address=None, budget=None):
    """Only the signed-in person's web app calls this, never the AI."""
    with transaction(conn):
        user = _user(conn, user_id)
        if budget is not None and budget <= 0:
            raise RuleError("bad_budget", "Budget must be above 0.")
        conn.execute(
            "UPDATE users SET diet = ?, allergens = ?, address = ?, budget = ? WHERE id = ?",
            (rules.normalise_diet(diet) if diet is not None else user["diet"],
             json.dumps(rules.normalise_allergens(allergens)) if allergens is not None
             else user["allergens"],
             address or user["address"], budget or user["budget"], user_id))
    return profile(conn, user_id)


def _user(conn, user_id):
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise RuleError("unauthorised", "Unknown user.")
    return row


def add_allergens(conn, user_id, new_allergens):
    """For 'no peanuts' said in chat. It can only add restrictions, never remove them."""
    extra = rules.normalise_allergens(new_allergens)
    with transaction(conn):
        current = json.loads(_user(conn, user_id)["allergens"])
        merged = sorted(set(current) | set(extra))
        conn.execute("UPDATE users SET allergens = ? WHERE id = ?", (json.dumps(merged), user_id))
    return merged


def blocked_allergens(conn, user_id):
    """Profile allergens plus any named for the current order."""
    extra = conn.execute("SELECT allergen FROM cart_exclusions WHERE user_id = ?", (user_id,))
    return sorted(set(json.loads(_user(conn, user_id)["allergens"])) | {r[0] for r in extra})


def exclude_for_order(conn, user_id, allergens):
    """Adds restrictions until the order is placed. There is no way to remove one by AI."""
    with transaction(conn):
        for allergen in rules.normalise_allergens(allergens):
            conn.execute("INSERT OR IGNORE INTO cart_exclusions VALUES (?,?)", (user_id, allergen))


# ---------- cart ----------

def _cart_rows(conn, user_id):
    return conn.execute(
        "SELECT d.*, c.quantity FROM cart_items c JOIN dishes d ON d.id = c.dish_id "
        "WHERE c.user_id = ? ORDER BY d.id", (user_id,)).fetchall()


def _restaurant(conn, restaurant_id):
    return conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()


def _check(problem):
    if problem:
        raise RuleError(*problem)


def view_cart(conn, user_id):
    user = _user(conn, user_id)
    rows = _cart_rows(conn, user_id)
    cart = {
        "restaurant_id": None, "restaurant_name": None, "eta_minutes": None,
        "items": [{"dish_id": r["id"], "name": r["name"], "quantity": r["quantity"],
                   "unit_price": r["price"], "line_total": r["price"] * r["quantity"],
                   "allergens": json.loads(r["allergens"])} for r in rows],
        "total": sum(r["price"] * r["quantity"] for r in rows),
        "budget": user["budget"],
        "excluded_allergens": blocked_allergens(conn, user_id),
    }
    cart["over_budget"] = cart["total"] > user["budget"]
    if rows:
        restaurant = _restaurant(conn, rows[0]["restaurant_id"])
        cart["restaurant_id"] = restaurant["id"]
        cart["restaurant_name"] = restaurant["name"]
        cart["eta_minutes"] = rules.eta_minutes(
            max(r["prep_minutes"] for r in rows), restaurant, user["lat"], user["lng"])
    return cart


def set_quantity(conn, user_id, dish_id, quantity, now=None):
    """Set how many of a dish are in the cart. 0 removes it."""
    if type(quantity) is not int or not 0 <= quantity <= rules.MAX_QUANTITY:
        raise RuleError("bad_quantity", f"Quantity must be 0 to {rules.MAX_QUANTITY}.")
    with transaction(conn):
        _set_quantity(conn, user_id, dish_id, quantity, now)
    return view_cart(conn, user_id)


def add_to_cart(conn, user_id, dish_id, quantity=1, exclude_allergens=(), now=None):
    """Add more of a dish."""
    exclude_for_order(conn, user_id, exclude_allergens)
    if type(quantity) is not int or quantity < 1:
        raise RuleError("bad_quantity", "Quantity must be at least 1.")
    with transaction(conn):
        row = conn.execute("SELECT quantity FROM cart_items WHERE user_id = ? AND dish_id = ?",
                           (user_id, dish_id)).fetchone()
        total = quantity + (row["quantity"] if row else 0)
        if total > rules.MAX_QUANTITY:
            raise RuleError("bad_quantity", f"At most {rules.MAX_QUANTITY} of one dish.")
        _set_quantity(conn, user_id, dish_id, total, now)
    return view_cart(conn, user_id)


def _set_quantity(conn, user_id, dish_id, quantity, now):
    user = _user(conn, user_id)
    if quantity == 0:
        conn.execute("DELETE FROM cart_items WHERE user_id = ? AND dish_id = ?", (user_id, dish_id))
        return
    dish = conn.execute("SELECT * FROM dishes WHERE id = ?", (dish_id,)).fetchone()
    if not dish:
        raise RuleError("no_such_dish", f"There is no dish '{dish_id}'.")
    restaurant = _restaurant(conn, dish["restaurant_id"])
    _check(rules.restaurant_problem(restaurant, user["city"], now))
    _check(rules.dish_problem(dish, user["diet"], blocked_allergens(conn, user_id)))
    others = {r["restaurant_id"] for r in _cart_rows(conn, user_id)}
    if others and others != {dish["restaurant_id"]}:
        raise RuleError("other_restaurant",
                        "The cart has dishes from another restaurant. Remove them first.")
    conn.execute(
        "INSERT INTO cart_items (user_id, dish_id, quantity) VALUES (?,?,?) "
        "ON CONFLICT(user_id, dish_id) DO UPDATE SET quantity = excluded.quantity",
        (user_id, dish_id, quantity))


# ---------- ordering ----------

def _validated_cart(conn, user_id, now):
    """Re-check every rule: the profile or restaurant may have changed since adding."""
    user = _user(conn, user_id)
    rows = _cart_rows(conn, user_id)
    if not rows:
        raise RuleError("empty_cart", "The cart is empty.")
    _check(rules.restaurant_problem(_restaurant(conn, rows[0]["restaurant_id"]), user["city"], now))
    blocked = blocked_allergens(conn, user_id)
    for dish in rows:
        _check(rules.dish_problem(dish, user["diet"], blocked))
    return user, view_cart(conn, user_id)


def _fingerprint(user, cart):
    """Changes if the items, prices or address change."""
    return _sha(json.dumps([cart["items"], user["address"], user["lat"], user["lng"]]))


def preview_order(conn, user_id, max_total=None, now=None):
    """Show what would be ordered and issue a short-lived confirmation id.

    max_total is a limit the user stated for this order ("under 300").
    """
    with transaction(conn):
        user, cart = _validated_cart(conn, user_id, now)
        if max_total is not None and cart["total"] > max_total:
            raise RuleError("over_limit",
                            f"Total ₹{cart['total']} is above your limit of ₹{max_total}.")
        confirmation_id = "cnf_" + secrets.token_urlsafe(16)
        expires_at = time.time() + rules.CONFIRMATION_SECONDS
        # Only the newest preview counts.
        conn.execute("UPDATE confirmations SET used = 1 WHERE user_id = ?", (user_id,))
        conn.execute(
            "INSERT INTO confirmations (id, user_id, cart_fingerprint, total, expires_at) "
            "VALUES (?,?,?,?,?)",
            (confirmation_id, user_id, _fingerprint(user, cart), cart["total"], expires_at))
    return {**cart, "confirmation_id": confirmation_id, "address": user["address"],
            "expires_in_seconds": rules.CONFIRMATION_SECONDS,
            "needs_extra_confirmation": cart["total"] > rules.LARGE_ORDER_LIMIT}


def place_order(conn, user_id, confirmation_id, confirm_large_order=False, now=None):
    with transaction(conn):
        row = conn.execute("SELECT * FROM confirmations WHERE id = ? AND user_id = ?",
                           (confirmation_id, user_id)).fetchone()
        if not row or row["used"]:
            raise RuleError("bad_confirmation", "Invalid confirmation id. Preview the order again.")
        if time.time() > row["expires_at"]:
            raise RuleError("expired_confirmation", "That preview expired. Preview again.")
        user, cart = _validated_cart(conn, user_id, now)
        if _fingerprint(user, cart) != row["cart_fingerprint"]:
            raise RuleError("cart_changed", "The order changed after the preview. Preview again.")
        if cart["total"] > rules.LARGE_ORDER_LIMIT and confirm_large_order is not True:
            raise RuleError(
                "large_order",
                f"Total ₹{cart['total']} is above ₹{rules.LARGE_ORDER_LIMIT}. Ask the user to "
                "confirm this amount again, then retry with confirm_large_order=true.")
        order_id = "ord_" + secrets.token_urlsafe(8)
        conn.execute("UPDATE confirmations SET used = 1 WHERE id = ?", (confirmation_id,))
        conn.execute(
            "INSERT INTO orders (id, user_id, restaurant_id, items, total, address, eta_minutes,"
            " status, created_at) VALUES (?,?,?,?,?,?,?,'PLACED',?)",
            (order_id, user_id, cart["restaurant_id"], json.dumps(cart["items"]), cart["total"],
             user["address"], cart["eta_minutes"], time.time()))
        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM cart_exclusions WHERE user_id = ?", (user_id,))
    return {"order_id": order_id, "status": "PLACED", "total": cart["total"],
            "eta_minutes": cart["eta_minutes"]}
