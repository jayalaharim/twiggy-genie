"""Database tables and connection. SQLite: one file, nothing to install."""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "twiggy_genie.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS restaurants (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, city TEXT NOT NULL, cuisine TEXT NOT NULL,
    description TEXT NOT NULL,          -- untrusted text: never sent to the AI
    lat REAL NOT NULL, lng REAL NOT NULL, rating REAL NOT NULL,
    open_hours TEXT NOT NULL, is_open INTEGER NOT NULL, price_band INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS dishes (
    id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
    name TEXT NOT NULL, veg_type TEXT NOT NULL CHECK (veg_type IN ('veg','egg','nonveg')),
    jain_friendly INTEGER NOT NULL, spice_level INTEGER NOT NULL,
    allergens TEXT NOT NULL,            -- JSON list
    price INTEGER NOT NULL CHECK (price > 0), prep_minutes INTEGER NOT NULL, rating REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
    diet TEXT NOT NULL CHECK (diet IN ('veg','jain','eggetarian','nonveg')),
    allergens TEXT NOT NULL, city TEXT NOT NULL, address TEXT NOT NULL,
    lat REAL NOT NULL, lng REAL NOT NULL, budget INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cart_exclusions (   -- "no peanuts" said for this order
    user_id INTEGER NOT NULL REFERENCES users(id), allergen TEXT NOT NULL,
    PRIMARY KEY (user_id, allergen)
);
CREATE TABLE IF NOT EXISTS cart_items (
    user_id INTEGER NOT NULL REFERENCES users(id),
    dish_id TEXT NOT NULL REFERENCES dishes(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (user_id, dish_id)
);
CREATE TABLE IF NOT EXISTS confirmations (
    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    cart_fingerprint TEXT NOT NULL, total INTEGER NOT NULL,
    expires_at REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS group_links (
    code_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id), created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
    items TEXT NOT NULL, total INTEGER NOT NULL, address TEXT NOT NULL,
    eta_minutes INTEGER NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS dishes_by_restaurant ON dishes(restaurant_id);
"""


def connect(path=None):
    conn = sqlite3.connect(str(path or os.getenv("TWIGGY_DB") or DEFAULT_DB), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    return conn


@contextmanager
def transaction(conn):
    """All-or-nothing writes. IMMEDIATE stops two requests changing data at once."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
