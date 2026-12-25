"""The MCP server at /mcp. Each tool is a thin wrapper: the rules live below it."""
import os
from contextlib import closing
from urllib.parse import urlparse

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from . import commerce, service
from .db import connect
from .rules import RuleError
from .schemas import Cart, Menu, Order, Placed, Preview, SearchResult


def public_url():
    # Render sets RENDER_EXTERNAL_URL for you.
    url = os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "http://127.0.0.1:8000"
    return url.rstrip("/")


class DatabaseTokenVerifier:
    async def verify_token(self, token):
        with closing(connect()) as conn:
            try:
                user_id = service.user_for_token(conn, token)
            except RuleError:
                return None
        return AccessToken(token=token, client_id="twiggy", scopes=[], subject=str(user_id))


def _run(function, **arguments):
    """Call a service function as the token's owner. The AI cannot choose the user."""
    access = get_access_token()
    if access is None:
        raise ToolError("unauthorised: send a bearer token.")
    with closing(connect()) as conn:
        try:
            return function(conn, int(access.subject), **arguments)
        except RuleError as error:
            raise ToolError(f"{error.code}: {error}") from None


def create_mcp():
    mcp = MCPServer(
        "twiggy",
        instructions=(
            "Order food from Twiggy. Before place_order, call preview_order, show the user the "
            "items, total and address, and wait for them to say yes. If the user mentions an "
            "allergy, pass it in exclude_allergens."),
        token_verifier=DatabaseTokenVerifier(),
        auth=AuthSettings(issuer_url=public_url(), resource_server_url=f"{public_url()}/mcp",
                          validate_token_resource=False),
    )

    @mcp.tool()
    def search_restaurants(
        query: str | None = None, cuisine: str | None = None, veg_only: bool = False,
        max_price: int | None = None, min_rating: float | None = None,
        max_eta_minutes: int | None = None, min_spice: int | None = None,
        exclude_allergens: list[str] | None = None, limit: int = 8,
    ) -> SearchResult:
        """Find open restaurants and dishes the user can safely eat.

        query matches a restaurant or dish name. max_price is per dish, in rupees.
        min_spice runs 0 to 5. Cuisines: Biryani, Chinese, Desserts, Healthy,
        North Indian, Seafood, South Indian, Street Food.
        """
        return _run(commerce.search_restaurants, query=query, cuisine=cuisine, veg_only=veg_only,
                    max_price=max_price, min_rating=min_rating, max_eta_minutes=max_eta_minutes,
                    min_spice=min_spice, exclude_allergens=exclude_allergens or [], limit=limit)

    @mcp.tool()
    def get_menu(restaurant_id: str) -> Menu:
        """A restaurant's menu. `blocked` lists dishes this user must not have, and why."""
        return _run(commerce.get_menu, restaurant_id=restaurant_id)

    @mcp.tool()
    def add_to_cart(dish_id: str, quantity: int = 1,
                    exclude_allergens: list[str] | None = None) -> Cart:
        """Add a dish to the cart. A cart holds one restaurant's dishes."""
        return _run(service.add_to_cart, dish_id=dish_id, quantity=quantity,
                    exclude_allergens=exclude_allergens or [])

    @mcp.tool()
    def update_cart(dish_id: str, quantity: int) -> Cart:
        """Set a dish's quantity, for example 'make it two'. 0 removes the dish."""
        return _run(service.set_quantity, dish_id=dish_id, quantity=quantity)

    @mcp.tool()
    def view_cart() -> Cart:
        """What is in the cart now."""
        return _run(service.view_cart)

    @mcp.tool()
    def preview_order(max_total: int | None = None) -> Preview:
        """Preview the cart and get a confirmation_id. Set max_total if the user gave a limit."""
        return _run(service.preview_order, max_total=max_total)

    @mcp.tool()
    def place_order(confirmation_id: str, confirm_large_order: bool = False) -> Placed:
        """Place the previewed order, only after the user says yes.

        confirm_large_order: true only if the user confirmed a total above ₹2,000 a second time.
        """
        return _run(service.place_order, confirmation_id=confirmation_id,
                    confirm_large_order=confirm_large_order)

    @mcp.tool()
    def track_order(order_id: str | None = None) -> Order:
        """Status of an order. Without order_id, the latest one."""
        return _run(commerce.track_order, order_id=order_id)

    @mcp.tool()
    def cancel_order(order_id: str) -> Order:
        """Cancel an order that is not yet being prepared."""
        return _run(commerce.cancel_order, order_id=order_id)

    return mcp


def create_mcp_app(mcp):
    host = urlparse(public_url()).netloc
    security = TransportSecuritySettings(
        allowed_hosts=["127.0.0.1:*", "localhost:*", host],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", public_url()])
    return mcp.streamable_http_app(stateless_http=True, json_response=True,
                                   transport_security=security)
