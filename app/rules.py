"""Safety rules. Plain Python, no AI: the model cannot talk its way past these."""
import json
import math
import os
from datetime import datetime, timedelta, timezone

LARGE_ORDER_LIMIT = 2000          # rupees; above this we ask a second time
MAX_QUANTITY = 50
CONFIRMATION_SECONDS = 5 * 60
SPEED_KMH = 20                    # assumed delivery speed
IST = timezone(timedelta(hours=5, minutes=30))

ALLERGENS = {"dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"}
ALIASES = {
    "milk": ["dairy"], "lactose": ["dairy"], "eggs": ["egg"], "wheat": ["gluten"],
    "peanuts": ["peanut"], "groundnut": ["peanut"], "soya": ["soy"],
    "tree_nuts": ["tree_nut"], "nut": ["peanut", "tree_nut"], "nuts": ["peanut", "tree_nut"],
    "prawn": ["shellfish"], "prawns": ["shellfish"], "crab": ["shellfish"],
}
DIETS = {"veg", "jain", "eggetarian", "nonveg"}


class RuleError(Exception):
    """A rule said no. `code` is for programs, the message is for people."""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def normalise_diet(diet):
    value = str(diet).strip().lower().replace("-", "").replace("_", "")
    if value not in DIETS:
        raise RuleError("bad_diet", f"Unknown diet '{diet}'. Use one of {sorted(DIETS)}.")
    return value


def normalise_allergens(values):
    """Unknown allergens are an error. Ignoring one could make someone ill."""
    result = set()
    for raw in values or []:
        key = str(raw).strip().lower().replace(" ", "_").replace("-", "_")
        if key in ALLERGENS:
            result.add(key)
        elif key in ALIASES:
            result.update(ALIASES[key])
        else:
            raise RuleError("unknown_allergen", f"I can't check for the allergen '{raw}'.")
    return sorted(result)


def dish_problem(dish, diet, allergens):
    """Return why this user must not eat this dish, or None if it is fine."""
    contains = set(json.loads(dish["allergens"]))
    if dish["veg_type"] == "egg":
        contains.add("egg")
    clash = contains & set(allergens)
    if clash:
        return "allergen", f"{dish['name']} contains {', '.join(sorted(clash))}."
    allowed = {"veg": {"veg"}, "jain": {"veg"}, "eggetarian": {"veg", "egg"},
               "nonveg": {"veg", "egg", "nonveg"}}[diet]
    if dish["veg_type"] not in allowed or (diet == "jain" and not dish["jain_friendly"]):
        return "diet", f"{dish['name']} does not fit a {diet} diet."
    return None


def restaurant_problem(restaurant, user_city, now=None):
    if restaurant["city"].lower() != user_city.lower():
        return "wrong_city", f"{restaurant['name']} does not deliver to {user_city}."
    if not restaurant["is_open"]:
        return "closed", f"{restaurant['name']} is closed."
    if os.getenv("ENFORCE_HOURS", "1") != "0" and not within_hours(restaurant["open_hours"], now):
        return "closed", f"{restaurant['name']} is open only {restaurant['open_hours']} (IST)."
    return None


def within_hours(open_hours, now=None):
    now = (now or datetime.now(IST)).astimezone(IST).strftime("%H:%M")
    start, end = open_hours.split("-")
    if start <= end:
        return start <= now < end
    return now >= start or now < end      # runs past midnight, e.g. 18:00-02:00


def distance_km(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(a))


def eta_minutes(prep_minutes, restaurant, lat, lng):
    km = distance_km(restaurant["lat"], restaurant["lng"], lat, lng)
    return math.ceil(prep_minutes + km / SPEED_KMH * 60)
