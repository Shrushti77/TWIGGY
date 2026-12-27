"""Twiggy Genie FastAPI application — Commerce API + Remote MCP Server + Genie Agent."""
import asyncio
import json
import logging
import os
import secrets
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent import router as genie_router
from app.config import settings
from app.db import SessionLocal, check_db_health, engine, ensure_schema_migrations, get_db
from app.mcp_client import MCPToolClient
from app.mcp_server import build_mcp_asgi_app, mcp
from app.models import User
from app.schemas import (
    CartAddIn,
    CartUpdateIn,
    LoginIn,
    PlaceIn,
    PreviewIn,
    ProfileIn,
    SearchIn,
    SignupIn,
)
from app.security import (
    current_user,
    extract_bearer_token,
    hash_password,
    issue_token,
    verify_password,
)
from app.services import commerce

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("twiggy.api")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if settings.is_production and settings.app_secret_key in ("dev-only-change-me", ""):
        raise RuntimeError("APP_SECRET_KEY must be set to a strong secret in production")
    ensure_schema_migrations(engine)
    logger.info("Twiggy Genie started (env=%s, gemini_configured=%s)", settings.app_env, settings.gemini_configured)
    async with mcp.session_manager.run():
        yield
    logger.info("Twiggy Genie shutting down")


app = FastAPI(
    title="Twiggy Genie Commerce + MCP",
    version="1.1.0",
    lifespan=lifespan,
)

# Simple in-memory per-IP sliding-window rate limiter (documented as single-process baseline)
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)


@app.middleware("http")
async def correlation_and_rate_limit(request: Request, call_next):
    req_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    request.state.request_id = req_id

    path = request.url.path
    if path not in ("/health", "/ready") and settings.rate_limit_per_minute > 0:
        client_ip = request.client.host if request.client else "unknown"
        now_t = time.monotonic()
        bucket = _rate_buckets[client_ip]
        while bucket and now_t - bucket[0] > 60.0:
            bucket.popleft()
        if len(bucket) >= settings.rate_limit_per_minute:
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Please slow down and retry shortly."},
                headers={"X-Request-ID": req_id, "Retry-After": "60"},
            )
        bucket.append(now_t)

    started = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - started) * 1000
    response.headers["X-Request-ID"] = req_id
    logger.info("%s %s -> %s (%.1fms) rid=%s", request.method, path, response.status_code, elapsed_ms, req_id)
    return response


mcp_asgi_app = build_mcp_asgi_app()


class DirectMCPDispatchMiddleware:
    """Route /mcp and /mcp/ directly to the authenticated Streamable HTTP MCP ASGI app.

    Avoids Starlette Mount's HTTP 307 trailing-slash redirect on POST /mcp while
    keeping CORS headers intact for browser-based MCP clients (e.g. MCP Inspector).
    """

    def __init__(self, asgi_app, mcp_app):
        self.asgi_app = asgi_app
        self.mcp_app = mcp_app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") in ("/mcp", "/mcp/"):
            await self.mcp_app(scope, receive, send)
            return
        await self.asgi_app(scope, receive, send)


# Add DirectMCPDispatchMiddleware inside CORS so preflight & headers work on /mcp.
# Render frontend origins are added explicitly because settings.allowed_origins may
# not include the deployed Static Site URL by default.
app.add_middleware(DirectMCPDispatchMiddleware, mcp_app=mcp_asgi_app)


def _normalise_origins(value) -> list[str]:
    """Convert configured CORS origins (string, list, tuple, or None) to clean origins."""
    if not value:
        return []

    values = value.split(",") if isinstance(value, str) else value
    return [
        str(origin).strip().rstrip("/")
        for origin in values
        if origin and str(origin).strip()
    ]


# Keep the allowlist explicit. You can override/add domains in Render using
# FRONTEND_URL or FRONTEND_ORIGINS (comma-separated); do not use wildcard origins
# together with allow_credentials=True.
_allowed_origins = _normalise_origins(settings.allowed_origins)
_allowed_origins.extend(_normalise_origins(os.getenv("FRONTEND_URL")))
_allowed_origins.extend(_normalise_origins(os.getenv("FRONTEND_ORIGINS")))
_allowed_origins.append("https://twiggy-1-0j4d.onrender.com")
_allowed_origins = list(dict.fromkeys(_allowed_origins))

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id", "X-Request-ID"],
)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, exc: RequestValidationError):
    """Return consistent, human-readable validation messages alongside structured details."""
    messages = []
    clean_errors = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", []) if x != "body")
        msg = str(err.get("msg", "Invalid value"))
        if loc:
            messages.append(f"{loc}: {msg}")
        else:
            messages.append(msg)
        clean_errors.append({"field": loc, "message": msg, "type": err.get("type", "")})
    return JSONResponse(
        status_code=422,
        content={
            "detail": "; ".join(messages) if messages else "Invalid request payload",
            "errors": clean_errors,
        },
    )


@app.exception_handler(SQLAlchemyError)
async def db_error_handler(_request: Request, _exc: SQLAlchemyError):
    logger.exception("Database error occurred")
    return JSONResponse(
        status_code=503,
        content={"detail": "Database is temporarily unavailable. Please retry shortly."},
    )


def user_out(u: User) -> dict:
    return {
        "id": u.id,
        "email": u.email,
        "name": u.name,
        "diet": u.diet,
        "allergens": u.allergens or [],
        "city": u.city,
        "budget": u.budget,
        "address": u.address or {},
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "twiggy-genie",
        "version": "1.1.0",
        "gemini_configured": settings.gemini_configured,
    }


@app.get("/ready")
def ready(db: Session = Depends(get_db)):
    db_ok = check_db_health(db)
    if not db_ok:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": "unavailable"},
        )
    return {
        "status": "ready",
        "database": "ok",
        "gemini_configured": settings.gemini_configured,
        "mcp_endpoint": "/mcp",
    }


# ---------- M1: Authentication & Profile ----------

@app.post("/api/auth/signup", status_code=201)
def signup(data: SignupIn, db: Session = Depends(get_db)):
    if db.scalar(select(User).where(User.email == data.email)):
        raise HTTPException(409, "An account with this email already exists. Please sign in instead.")
    u = User(
        email=data.email,
        password_hash=hash_password(data.password),
        name=data.name.strip() or "Twiggy User",
        diet=data.diet,
        allergens=data.allergens,
        city=data.city,
        budget=data.budget,
        address=data.address,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return {"token": issue_token(u.id), "user": user_out(u)}


@app.post("/api/auth/login")
def login(data: LoginIn, db: Session = Depends(get_db)):
    u = db.scalar(select(User).where(User.email == data.email))
    if not u or not verify_password(data.password, u.password_hash):
        raise HTTPException(401, "Incorrect email or password.")
    return {"token": issue_token(u.id), "user": user_out(u)}


@app.post("/api/eval/token")
def eval_token(data: ProfileIn, db: Session = Depends(get_db)):
    """Required evaluator endpoint: creates a brand-new isolated user on every call."""
    u = User(
        email=f"eval-{secrets.token_hex(12)}@twiggy.test",
        password_hash=hash_password(secrets.token_urlsafe(24)),
        name=data.name or "Evaluation User",
        diet=data.diet,
        allergens=data.allergens,
        city=data.city,
        budget=data.budget,
        address=data.address,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return {"token": issue_token(u.id)}


@app.get("/api/profile")
def profile(u: User = Depends(current_user)):
    return user_out(u)


@app.put("/api/profile")
def update_profile(data: ProfileIn, db: Session = Depends(get_db), u: User = Depends(current_user)):
    if data.name is not None and data.name.strip():
        u.name = data.name.strip()
    u.diet = data.diet
    u.allergens = data.allergens
    u.city = data.city
    u.budget = data.budget
    u.address = data.address
    db.commit()
    db.refresh(u)
    return user_out(u)


# ---------- M2: Commerce API ----------

@app.post("/api/restaurants/search")
def restaurant_search(data: SearchIn, db: Session = Depends(get_db), u: User = Depends(current_user)):
    return {
        "restaurants": commerce.search_restaurants(
            db,
            u,
            city=data.city,
            cuisine=data.cuisine,
            veg=data.veg,
            max_price=data.max_price,
            min_rating=data.min_rating,
            max_eta=data.max_eta,
            max_spice=data.max_spice,
            min_spice=data.min_spice,
            query=data.query,
            open_only=data.open_only,
            limit=data.limit,
        )
    }


@app.get("/api/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, db: Session = Depends(get_db), u: User = Depends(current_user)):
    return commerce.get_menu(db, u, restaurant_id)


@app.get("/api/cart")
def cart(db: Session = Depends(get_db), u: User = Depends(current_user)):
    return commerce.cart_snapshot(db, u)


@app.post("/api/cart/items")
def cart_add(data: CartAddIn, db: Session = Depends(get_db), u: User = Depends(current_user)):
    return commerce.add_to_cart(
        db,
        u,
        dish_id=data.dish_id,
        quantity=data.quantity,
        action=data.action,
        replace_dish_id=data.replace_dish_id,
    )


@app.patch("/api/cart/items/{dish_id}")
def cart_update_item(
    dish_id: str,
    data: CartUpdateIn,
    db: Session = Depends(get_db),
    u: User = Depends(current_user),
):
    return commerce.add_to_cart(db, u, dish_id=dish_id, quantity=data.quantity, action="set")


@app.delete("/api/cart/items/{dish_id}")
def cart_remove_item(dish_id: str, db: Session = Depends(get_db), u: User = Depends(current_user)):
    return commerce.add_to_cart(db, u, dish_id=dish_id, action="remove")


@app.delete("/api/cart")
def clear_cart(db: Session = Depends(get_db), u: User = Depends(current_user)):
    snap = commerce.add_to_cart(db, u, action="clear")
    return {"cleared": True, **snap}


@app.post("/api/orders/preview")
def preview(
    data: PreviewIn = Body(default_factory=PreviewIn),
    db: Session = Depends(get_db),
    u: User = Depends(current_user),
):
    return commerce.preview_order(
        db,
        u,
        approve_high_value=data.approve_high_value,
        high_value_confirmation_id=data.high_value_confirmation_id,
    )


@app.post("/api/orders")
async def order(
    data: PlaceIn,
    request: Request,
    u: User = Depends(current_user),
):
    """Place an order by delegating to the exact same authenticated MCP `place_order` tool."""
    token = extract_bearer_token(request.headers.get("authorization"))
    if not token:
        raise HTTPException(401, "Bearer token required")
    mcp_client = MCPToolClient(bearer_token=token, asgi_app=request.app)
    result = await mcp_client.call_tool("place_order", {"confirmation_id": data.confirmation_id})
    if result.get("error"):
        raise HTTPException(int(result.get("status_code") or 400), str(result["error"]))
    return result


@app.get("/api/orders")
def orders(db: Session = Depends(get_db), u: User = Depends(current_user)):
    return commerce.list_orders(db, u)


@app.get("/api/orders/{order_id}")
def order_detail(order_id: int, db: Session = Depends(get_db), u: User = Depends(current_user)):
    return commerce.get_order(db, u, order_id)


@app.get("/api/orders/{order_id}/track")
def tracking(
    order_id: int,
    advance: bool = Query(default=False, description="Step simulator one stage forward"),
    db: Session = Depends(get_db),
    u: User = Depends(current_user),
):
    return commerce.track_order(db, u, order_id, advance=advance)


@app.post("/api/orders/{order_id}/track/advance")
def tracking_advance(order_id: int, db: Session = Depends(get_db), u: User = Depends(current_user)):
    return commerce.track_order(db, u, order_id, advance=True)


@app.get("/api/orders/{order_id}/events")
async def tracking_events(
    order_id: int,
    request: Request,
    simulate: bool = Query(default=True),
    u: User = Depends(current_user),
):
    """G3: Authenticated SSE stream pushing live order status updates."""
    # Verify ownership upfront before opening SSE stream
    db0 = SessionLocal()
    try:
        initial = commerce.get_order(db0, u, order_id)
    finally:
        db0.close()

    uid = u.id

    async def event_stream():
        current = initial
        yield f"event: order_status\ndata: {json.dumps(current, ensure_ascii=False)}\n\n"
        while current["status"] not in ("DELIVERED", "CANCELLED"):
            if await request.is_disconnected():
                break
            await asyncio.sleep(max(0.2, settings.tracking_sse_step_seconds))
            if await request.is_disconnected():
                break
            db_step = SessionLocal()
            try:
                owner = db_step.get(User, uid)
                if not owner:
                    break
                next_state = commerce.track_order(db_step, owner, order_id, advance=simulate)
                if next_state["status"] != current["status"] or not simulate:
                    current = next_state
                    yield f"event: order_status\ndata: {json.dumps(current, ensure_ascii=False)}\n\n"
                if next_state["status"] in ("DELIVERED", "CANCELLED"):
                    break
            except HTTPException:
                break
            finally:
                db_step.close()
        yield f"event: done\ndata: {json.dumps({'order_id': order_id, 'status': current['status']})}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/orders/{order_id}/cancel")
def cancel(order_id: int, db: Session = Depends(get_db), u: User = Depends(current_user)):
    return commerce.cancel_order(db, u, order_id)


app.include_router(genie_router)
