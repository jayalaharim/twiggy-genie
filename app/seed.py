"""Load the dataset into the database.  Run:  python -m app.seed"""
import json
from pathlib import Path

from .db import connect, transaction

DATA = Path(__file__).resolve().parent.parent / "data"

RESTAURANT_COLUMNS = ["id", "name", "city", "cuisine", "description", "lat", "lng",
                      "rating", "open_hours", "is_open", "price_band"]
DISH_COLUMNS = ["id", "restaurant_id", "name", "veg_type", "jain_friendly", "spice_level",
                "allergens", "price", "prep_minutes", "rating"]


def _upsert(conn, table, columns, rows):
    marks = ",".join("?" * len(columns))
    updates = ",".join(f"{c}=excluded.{c}" for c in columns[1:])
    sql = (f"INSERT INTO {table} ({','.join(columns)}) VALUES ({marks}) "
           f"ON CONFLICT(id) DO UPDATE SET {updates}")
    conn.executemany(sql, [
        [json.dumps(r[c]) if c == "allergens" else r[c] for c in columns] for r in rows
    ])


def seed(conn):
    """Safe to run again and again: existing rows are updated, not duplicated."""
    restaurants = json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))
    with transaction(conn):
        _upsert(conn, "restaurants", RESTAURANT_COLUMNS, restaurants)
        _upsert(conn, "dishes", DISH_COLUMNS, dishes)
    return len(restaurants), len(dishes)


if __name__ == "__main__":
    restaurant_count, dish_count = seed(connect())
    print(f"Loaded {restaurant_count} restaurants and {dish_count} dishes.")
