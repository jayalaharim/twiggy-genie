"""One FastAPI app: the commerce API plus the MCP server.

Run:  uvicorn app.main:app --reload
"""
from contextlib import asynccontextmanager, closing
from pathlib import Path
from queue import Queue
from threading import Thread
import json
import time
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, StrictBool, StrictInt

from . import agent, commerce, extras, service
from .db import connect
from .mcp_server import create_mcp, create_mcp_app
from .rules import RuleError
from .seed import seed

STATUS = {"unauthorised": 401, "bad_login": 401, "email_taken": 409,
          "no_such_dish": 404, "no_such_restaurant": 404, "no_such_order": 404}


class EvalProfile(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str] = []
    city: str
    budget: int = Field(500, gt=0)


class Signup(EvalProfile):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)
    address: str = ""
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)


class Login(BaseModel):
    email: str
    password: str = Field(max_length=128)


class ProfileUpdate(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] | None = None
    allergens: list[str] | None = None
    address: str | None = None
    budget: int | None = Field(None, gt=0)


class ChatMessage(BaseModel):
    message: str = Field(min_length=1, max_length=500)


class AddItem(BaseModel):
    dish_id: str
    quantity: StrictInt = 1
    exclude_allergens: list[str] = []


class GroupItem(BaseModel):
    dish_id: str
    quantity: StrictInt = 1
    allergens: list[str] = []


class Quantity(BaseModel):
    quantity: StrictInt


class PreviewRequest(BaseModel):
    max_total: int | None = None


class PlaceRequest(BaseModel):
    confirmation_id: str
    confirm_large_order: StrictBool = False


def get_conn():
    with closing(connect()) as conn:
        yield conn


bearer = HTTPBearer(auto_error=False)
Conn = Annotated[object, Depends(get_conn)]


def current_user(conn: Conn, header: HTTPAuthorizationCredentials | None = Depends(bearer)):
    return service.user_for_token(conn, header.credentials if header else "")


User = Annotated[int, Depends(current_user)]


def create_app():
    mcp = create_mcp()
    mcp_app = create_mcp_app(mcp)

    @asynccontextmanager
    async def lifespan(app):
        with closing(connect()) as conn:
            seed(conn)
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="Twiggy Genie", lifespan=lifespan)

    @app.exception_handler(RuleError)
    def rule_error(request: Request, error: RuleError):
        return JSONResponse({"error": error.code, "message": str(error)},
                            status_code=STATUS.get(error.code, 400))

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    @app.post("/api/chat")
    def chat(body: ChatMessage, request: Request, user: User,
             header: HTTPAuthorizationCredentials = Depends(bearer)):
        """Streams one JSON event per line: tool calls, reply text, then the result."""
        url = f"http://127.0.0.1:{request.scope['server'][1]}/mcp"
        events = Queue()

        def work():
            try:
                result = agent.chat(user, body.message, (url, header.credentials), events.put)
                events.put({"type": "done", **result})
            except RuleError as error:
                events.put({"type": "error", "message": str(error)})
            except Exception as error:
                print("Genie error:", repr(error), flush=True)
                events.put({"type": "error", "message": "Something went wrong. Try again."})
            events.put(None)

        Thread(target=work, daemon=True).start()
        return StreamingResponse((json.dumps(e) + "\n" for e in iter(events.get, None)),
                                 media_type="application/x-ndjson")

    @app.post("/api/eval/token")
    def eval_token(body: EvalProfile, conn: Conn):
        return {"token": service.create_user(conn, **body.model_dump())[1]}

    app.mount("/img", StaticFiles(directory=Path(__file__).parent / "static" / "img"))

    @app.post("/api/signup")
    def signup(body: Signup, conn: Conn):
        return {"token": service.create_user(conn, **body.model_dump())[1]}

    @app.post("/api/login")
    def login(body: Login, conn: Conn):
        return {"token": service.log_in(conn, body.email, body.password)}

    @app.get("/api/me")
    def me(conn: Conn, user: User):
        return service.profile(conn, user)

    @app.put("/api/me")
    def update_me(body: ProfileUpdate, conn: Conn, user: User):
        return service.update_profile(conn, user, **body.model_dump())

    @app.get("/api/restaurants")
    def restaurants(conn: Conn, user: User, query: str | None = None, cuisine: str | None = None,
                    veg_only: bool = False, max_price: int | None = None,
                    min_rating: float | None = None, max_eta_minutes: int | None = None,
                    min_spice: int | None = None, limit: int = 8):
        return commerce.search_restaurants(
            conn, user, query=query, cuisine=cuisine, veg_only=veg_only, max_price=max_price,
            min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice,
            limit=limit)

    @app.get("/api/restaurants/{restaurant_id}/menu")
    def menu(restaurant_id: str, conn: Conn, user: User):
        return commerce.get_menu(conn, user, restaurant_id)

    @app.get("/api/cart")
    def cart(conn: Conn, user: User):
        return service.view_cart(conn, user)

    @app.post("/api/cart/items")
    def add_item(body: AddItem, conn: Conn, user: User):
        return service.add_to_cart(conn, user, **body.model_dump())

    @app.put("/api/cart/items/{dish_id}")
    def set_item(dish_id: str, body: Quantity, conn: Conn, user: User):
        return service.set_quantity(conn, user, dish_id, body.quantity)

    @app.post("/api/orders/preview")
    def preview(body: PreviewRequest, conn: Conn, user: User):
        return service.preview_order(conn, user, max_total=body.max_total)

    @app.post("/api/orders")
    def place(body: PlaceRequest, conn: Conn, user: User):
        return service.place_order(conn, user, **body.model_dump())

    @app.get("/api/orders/{order_id}")
    def track(order_id: str, conn: Conn, user: User):
        return commerce.track_order(conn, user, order_id)

    @app.get("/api/orders/{order_id}/stream")
    def stream(order_id: str, conn: Conn, user: User):
        """Server-sent events: one message each time the order's status changes."""
        commerce.track_order(conn, user, order_id)   # 404 before the stream starts

        def events():
            last = None
            while last not in ("DELIVERED", "CANCELLED"):
                with closing(connect()) as db:
                    order = commerce.track_order(db, user, order_id)
                if order["status"] != last:
                    last = order["status"]
                    yield f"data: {json.dumps({'status': last})}\n\n"
                else:
                    time.sleep(2)

        return StreamingResponse(events(), media_type="text/event-stream")

    @app.post("/api/orders/{order_id}/cancel")
    def cancel(order_id: str, conn: Conn, user: User):
        return commerce.cancel_order(conn, user, order_id)

    @app.post("/api/group")
    def new_group(conn: Conn, user: User):
        return extras.create_group(conn, user)

    @app.get("/group", include_in_schema=False)
    def group_page():
        return FileResponse(Path(__file__).parent / "static" / "group.html")

    @app.get("/api/group/{code}")
    def group(code: str, conn: Conn):
        return extras.view_group(conn, code)

    @app.post("/api/group/{code}")
    def group_add(code: str, body: GroupItem, conn: Conn):
        return extras.add_to_group(conn, code, **body.model_dump())

    @app.get("/api/suggest")
    def suggest(conn: Conn, user: User):
        row = service._user(conn, user)
        return extras.suggest(conn, user, extras.current_weather(row["lat"], row["lng"]))

    app.mount("/", mcp_app)   # serves /mcp; keep this last
    return app


app = create_app()
