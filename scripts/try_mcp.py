"""Order one dish through the real MCP server. Start the server first.

    python scripts/try_mcp.py
"""
import asyncio

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

BASE = "http://127.0.0.1:8000"
PROFILE = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}


def show(step, text):
    print(f"\n== {step}\n{text}")


async def main():
    async with httpx2.AsyncClient(timeout=30) as web:
        reply = await web.post(f"{BASE}/api/eval/token", json=PROFILE)
        reply.raise_for_status()
        token = reply.json()["token"]
    show("Token (use it in MCP Inspector)", token)

    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
        async with Client(streamable_http_client(f"{BASE}/mcp", http_client=http)) as client:
            async def call(name, **arguments):
                result = await client.call_tool(name, arguments)
                if result.is_error:
                    raise SystemExit(f"{name} failed: {result.content[0].text}")
                return result.structured_content

            tools = await client.list_tools()
            show("Tools", ", ".join(t.name for t in tools.tools))

            found = await call("search_restaurants", max_price=300)
            if not found["restaurants"]:
                raise SystemExit("Nothing is open right now. See ENFORCE_HOURS in the README.")
            dish = found["restaurants"][0]["matching_dishes"][0]
            show("Picked", f"{dish['name']} ₹{dish['price']} ({dish['dish_id']})")

            await call("add_to_cart", dish_id=dish["dish_id"])
            preview = await call("preview_order", max_total=300)
            show("Preview", f"Total ₹{preview['total']}, about {preview['eta_minutes']} minutes")

            made_up = await client.call_tool("place_order", {"confirmation_id": "made-up"})
            show("Ordering with a made-up id", made_up.content[0].text)

            order = await call("place_order", confirmation_id=preview["confirmation_id"])
            show("Placed", f"{order['order_id']} {order['status']}")
            tracked = await call("track_order")
            show("Tracking", tracked["status"])


if __name__ == "__main__":
    asyncio.run(main())
