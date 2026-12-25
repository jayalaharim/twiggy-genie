"""The shapes of what the MCP tools return."""
from pydantic import BaseModel


class Dish(BaseModel):
    dish_id: str
    name: str
    price: int
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    rating: float
    eta_minutes: int


class Restaurant(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    rating: float
    orderable: bool
    unavailable_reason: str | None


class SearchHit(Restaurant):
    matching_dishes: list[Dish]
    total_matches: int


class SearchResult(BaseModel):
    city: str
    restaurants: list[SearchHit]
    total_restaurants: int


class BlockedDish(BaseModel):
    dish_id: str
    name: str
    reason: str


class Menu(Restaurant):
    dishes: list[Dish]
    blocked: list[BlockedDish]


class CartItem(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    allergens: list[str]


class Cart(BaseModel):
    restaurant_id: str | None
    restaurant_name: str | None
    eta_minutes: int | None
    items: list[CartItem]
    total: int
    budget: int
    over_budget: bool
    excluded_allergens: list[str]


class Preview(Cart):
    confirmation_id: str
    address: str
    expires_in_seconds: int
    needs_extra_confirmation: bool


class Placed(BaseModel):
    order_id: str
    status: str
    total: int
    eta_minutes: int


class Order(Placed):
    restaurant_id: str
    address: str
    items: list[CartItem]
