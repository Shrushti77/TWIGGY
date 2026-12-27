"""Authoritative Twiggy Commerce business logic.

All REST endpoints, MCP tools, and Genie operations (via MCP) flow through
these deterministic rules. The LLM can never override diet, allergen, budget,
open-status, or confirmation-ID checks.
"""
import hashlib
import json
import math
import secrets
from collections import Counter
from datetime import UTC, datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.models import CartItem, Confirmation, Dish, Order, Restaurant, User
from app.schemas import normalize_allergens

ORDER_STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE_STAGES = ("PLACED", "ACCEPTED")
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
IST = timezone(timedelta(hours=5, minutes=30))


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def distance_km(a_lat: float, a_lng: float, b_lat: float, b_lng: float) -> float:
    radius_km = 6371.0
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp = math.radians(b_lat - a_lat)
    dl = math.radians(b_lng - a_lng)
    x = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius_km * math.asin(math.sqrt(min(1.0, max(0.0, x))))


def travel_estimate(restaurant: Restaurant, user: User) -> tuple[int, float, str]:
    """Calculate (travel_minutes, distance_km, source).

    Assumes 21 km/h (0.35 km/min) average urban delivery speed, minimum 5 min.
    Uses user address lat/lng when provided and numeric; otherwise falls back
    to a transparent deterministic city-centre proxy (never claims live Maps).
    """
    addr = user.address or {}
    lat_val = addr.get("lat")
    lng_val = addr.get("lng")
    use_coords = False
    if lat_val is not None and lng_val is not None:
        try:
            u_lat, u_lng = float(lat_val), float(lng_val)
            if -90 <= u_lat <= 90 and -180 <= u_lng <= 180:
                km = distance_km(restaurant.lat, restaurant.lng, u_lat, u_lng)
                use_coords = True
        except (TypeError, ValueError):
            use_coords = False

    if not use_coords:
        centre = CITY_CENTRES.get(user.city, (restaurant.lat, restaurant.lng))
        km = distance_km(restaurant.lat, restaurant.lng, centre[0], centre[1])
        source = "city_centre_proxy"
    else:
        source = "address_coordinates"

    minutes = max(5, math.ceil(km / 0.35))
    return minutes, round(km, 2), source


def travel_minutes(restaurant: Restaurant, user: User) -> int:
    minutes, _, _ = travel_estimate(restaurant, user)
    return minutes


def is_within_open_hours(open_hours: str | None, at_time: datetime | None = None) -> bool:
    """Check an 'HH:MM-HH:MM' schedule against local IST time (supports overnight)."""
    if not open_hours or "-" not in open_hours:
        return True
    try:
        start_s, end_s = open_hours.strip().split("-", 1)
        sh, sm = (int(x) for x in start_s.split(":", 1))
        eh, em = (int(x) for x in end_s.split(":", 1))
    except ValueError:
        return True
    local_dt = (at_time or _utc_now()).astimezone(IST)
    cur = local_dt.hour * 60 + local_dt.minute
    start = sh * 60 + sm
    end = eh * 60 + em
    if start <= end:
        return start <= cur < end
    return cur >= start or cur < end


def restaurant_accepts_orders(restaurant: Restaurant | None) -> tuple[bool, str | None]:
    if not restaurant:
        return False, "Restaurant not found"
    if not restaurant.is_open:
        return False, f"{restaurant.name} is currently closed and cannot accept orders"
    if settings.enable_dynamic_open_hours and not is_within_open_hours(restaurant.open_hours):
        return (
            False,
            f"{restaurant.name} is outside its operating hours ({restaurant.open_hours} IST)",
        )
    return True, None


def diet_ok(dish: Dish, diet: str) -> bool:
    d = (diet or "veg").strip().lower()
    if d == "veg":
        return dish.veg_type == "veg"
    if d == "jain":
        return dish.veg_type == "veg" and bool(dish.jain_friendly)
    if d == "eggetarian":
        return dish.veg_type in ("veg", "egg")
    if d == "nonveg":
        return True
    return False


def allergen_conflicts(dish: Dish, user_allergens: list[str] | None) -> list[str]:
    u_set = set(normalize_allergens(user_allergens))
    if not u_set:
        return []
    # Conservative handling when allergen metadata is missing/null
    if dish.allergens is None:
        return ["unknown_allergen_data"]
    d_set = set(normalize_allergens(list(dish.allergens)))
    return sorted(u_set & d_set)


def dish_eligibility(dish: Dish, user: User) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if not diet_ok(dish, user.diet):
        reasons.append(f"Not compatible with {user.diet} diet (dish is {dish.veg_type}"
                       + (", not Jain-friendly" if user.diet == "jain" and not dish.jain_friendly else "")
                       + ")")
    conflicts = allergen_conflicts(dish, user.allergens or [])
    if conflicts:
        if conflicts == ["unknown_allergen_data"]:
            reasons.append("Allergen data is unavailable; blocked conservatively for your safety")
        else:
            reasons.append(f"Contains restricted allergen(s): {', '.join(conflicts)}")
    return (len(reasons) == 0), reasons


def safe_dish(dish: Dish, user: User) -> bool:
    ok, _ = dish_eligibility(dish, user)
    return ok


def _invalidate_pending_confirmations(db: Session, user_id: int) -> None:
    """Mark any unused confirmations for a user as used after cart changes."""
    db.execute(
        update(Confirmation)
        .where(Confirmation.user_id == user_id, Confirmation.used.is_(False))
        .values(used=True)
        .execution_options(synchronize_session=False)
    )


def cart_snapshot(db: Session, user: User) -> dict:
    rows = db.scalars(
        select(CartItem).where(CartItem.user_id == user.id).order_by(CartItem.id.asc())
    ).all()
    items: list[dict] = []
    total = 0
    restaurant_ids: set[str] = set()
    safety_issues: list[str] = []
    max_prep = 0
    restaurant_obj: Restaurant | None = None
    eta_source = "city_centre_proxy"
    travel_mins = 0
    dist_km = 0.0

    for row in rows:
        d = db.get(Dish, row.dish_id)
        r = db.get(Restaurant, row.restaurant_id)
        if not d or not r:
            continue
        subtotal = d.price * row.quantity
        total += subtotal
        restaurant_ids.add(r.id)
        restaurant_obj = r
        max_prep = max(max_prep, d.prep_minutes)
        eligible, reasons = dish_eligibility(d, user)
        if not eligible:
            safety_issues.extend([f"{d.name}: {reason}" for reason in reasons])
        open_ok, open_reason = restaurant_accepts_orders(r)
        if not open_ok and open_reason:
            safety_issues.append(open_reason)
        items.append(
            {
                "dish_id": d.id,
                "name": d.name,
                "restaurant_id": r.id,
                "restaurant": r.name,
                "quantity": row.quantity,
                "unit_price": d.price,
                "subtotal": subtotal,
                "veg_type": d.veg_type,
                "jain_friendly": bool(d.jain_friendly),
                "spice_level": d.spice_level,
                "allergens": normalize_allergens(d.allergens or []),
                "prep_minutes": d.prep_minutes,
                "eligible": eligible,
                "ineligible_reasons": reasons,
            }
        )

    eta_minutes: int | None = None
    restaurant_name: str | None = None
    restaurant_is_open: bool | None = None
    if len(restaurant_ids) == 1 and restaurant_obj is not None:
        travel_mins, dist_km, eta_source = travel_estimate(restaurant_obj, user)
        eta_minutes = max_prep + travel_mins
        restaurant_name = restaurant_obj.name
        restaurant_is_open = restaurant_accepts_orders(restaurant_obj)[0]

    threshold = settings.order_high_value_threshold
    return {
        "items": items,
        "item_count": sum(i["quantity"] for i in items),
        "total": total,
        "restaurant_ids": sorted(restaurant_ids),
        "restaurant_name": restaurant_name,
        "restaurant_is_open": restaurant_is_open,
        "eta_minutes": eta_minutes,
        "travel_minutes": travel_mins if eta_minutes is not None else None,
        "distance_km": dist_km if eta_minutes is not None else None,
        "eta_source": eta_source if eta_minutes is not None else None,
        "budget": user.budget,
        "within_budget": total <= user.budget if user.budget else True,
        "requires_high_value_approval": total > threshold,
        "high_value_threshold": threshold,
        "safety_issues": sorted(set(safety_issues)),
    }


def fingerprint(snapshot: dict) -> str:
    """Stable SHA-256 hash over order-defining cart state."""
    if "restaurant_ids" in snapshot or "total" in snapshot:
        core_items = sorted(
            [
                {
                    "dish_id": i.get("dish_id"),
                    "quantity": i.get("quantity"),
                    "unit_price": i.get("unit_price"),
                }
                for i in (snapshot.get("items") or [])
                if isinstance(i, dict)
            ],
            key=lambda x: str(x.get("dish_id")),
        )
        canonical = {
            "restaurant_ids": sorted(snapshot.get("restaurant_ids") or []),
            "total": snapshot.get("total", 0),
            "items": core_items,
        }
    else:
        canonical = snapshot
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def search_restaurants(
    db: Session,
    user: User,
    city: str | None = None,
    cuisine: str | None = None,
    veg: bool | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta: int | None = None,
    max_spice: int | None = None,
    min_spice: int | None = None,
    query: str | None = None,
    open_only: bool = False,
    limit: int = 20,
) -> list[dict]:
    target_city = (city or user.city).strip()
    rs = db.scalars(
        select(Restaurant)
        .where(Restaurant.city.ilike(target_city))
        .order_by(Restaurant.rating.desc(), Restaurant.id.asc())
    ).all()
    q_lower = query.strip().lower() if query and query.strip() else None
    cuisine_lower = cuisine.strip().lower() if cuisine and cuisine.strip() else None
    out: list[dict] = []

    for r in rs:
        accepts, _ = restaurant_accepts_orders(r)
        if open_only and not accepts:
            continue
        if cuisine_lower and cuisine_lower not in r.cuisine.lower():
            continue
        if min_rating is not None and r.rating < min_rating:
            continue

        menu = db.scalars(select(Dish).where(Dish.restaurant_id == r.id)).all()
        t_mins, d_km, eta_src = travel_estimate(r, user)

        eligible: list[Dish] = []
        for d in menu:
            if not safe_dish(d, user):
                continue
            if veg is not None and (d.veg_type == "veg") != veg:
                continue
            if max_price is not None and d.price > max_price:
                continue
            if max_spice is not None and d.spice_level > max_spice:
                continue
            if min_spice is not None and d.spice_level < min_spice:
                continue
            if max_eta is not None and (d.prep_minutes + t_mins) > max_eta:
                continue
            if q_lower:
                rest_match = (
                    q_lower in r.name.lower() or q_lower in r.cuisine.lower()
                )
                dish_match = q_lower in d.name.lower()
                if not rest_match and not dish_match:
                    continue
            eligible.append(d)

        if not eligible:
            continue

        eta = min(d.prep_minutes + t_mins for d in eligible)
        # Keep top matching dishes compact for agent context
        sample = sorted(eligible, key=lambda x: (-x.rating, x.price))[:3]
        out.append(
            {
                "id": r.id,
                "name": r.name,
                "city": r.city,
                "cuisine": r.cuisine,
                "rating": r.rating,
                "price_band": r.price_band,
                "open_hours": r.open_hours,
                "is_open": accepts,
                "eta_minutes": eta,
                "travel_minutes": t_mins,
                "distance_km": d_km,
                "eta_source": eta_src,
                "eligible_dishes": len(eligible),
                "min_dish_price": min(d.price for d in eligible),
                "sample_dishes": [
                    {
                        "id": d.id,
                        "name": d.name,
                        "price": d.price,
                        "spice_level": d.spice_level,
                        "eta_minutes": d.prep_minutes + t_mins,
                    }
                    for d in sample
                ],
                "description": r.description,
            }
        )

    return out[: max(1, min(limit, 100))]


def get_menu(db: Session, user: User, restaurant_id: str) -> dict:
    r = db.get(Restaurant, restaurant_id)
    if not r:
        raise HTTPException(404, "Restaurant not found")
    t_mins, d_km, eta_src = travel_estimate(r, user)
    accepts, closed_reason = restaurant_accepts_orders(r)
    dishes = db.scalars(
        select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.id.asc())
    ).all()
    dish_out = []
    for d in dishes:
        eligible, reasons = dish_eligibility(d, user)
        dish_out.append(
            {
                "id": d.id,
                "name": d.name,
                "veg_type": d.veg_type,
                "jain_friendly": bool(d.jain_friendly),
                "spice_level": d.spice_level,
                "allergens": normalize_allergens(d.allergens or []),
                "price": d.price,
                "prep_minutes": d.prep_minutes,
                "eta_minutes": d.prep_minutes + t_mins,
                "rating": d.rating,
                "eligible": eligible,
                "ineligible_reasons": reasons,
            }
        )
    return {
        "restaurant": {
            "id": r.id,
            "name": r.name,
            "city": r.city,
            "cuisine": r.cuisine,
            "rating": r.rating,
            "price_band": r.price_band,
            "open_hours": r.open_hours,
            "is_open": accepts,
            "closed_reason": closed_reason,
            "travel_minutes": t_mins,
            "distance_km": d_km,
            "eta_source": eta_src,
            "description": r.description,
        },
        "dishes": dish_out,
    }


def _validate_dish_for_cart(db: Session, user: User, dish_id: str) -> tuple[Dish, Restaurant]:
    d = db.get(Dish, dish_id)
    if not d:
        raise HTTPException(404, f"Dish '{dish_id}' not found")
    r = db.get(Restaurant, d.restaurant_id)
    open_ok, open_reason = restaurant_accepts_orders(r)
    if not open_ok or not r:
        raise HTTPException(409, open_reason or "Closed restaurants cannot accept orders")
    if r.city.lower() != user.city.lower():
        raise HTTPException(
            400,
            f"{r.name} is in {r.city}, outside your profile city ({user.city})",
        )
    eligible, reasons = dish_eligibility(d, user)
    if not eligible:
        raise HTTPException(422, f"{d.name} violates your profile: {'; '.join(reasons)}")
    return d, r


def add_to_cart(
    db: Session,
    user: User,
    dish_id: str | None = None,
    quantity: int = 1,
    action: str = "add",
    replace_dish_id: str | None = None,
) -> dict:
    """Safely mutate the authenticated user's cart.

    Supported actions:
      - "add": add `quantity` (1..50) of `dish_id` (increments if already present).
      - "set": set exact `quantity` (0..50) for `dish_id` (0 removes it).
      - "remove": remove `dish_id` from cart.
      - "replace": remove `replace_dish_id` and add `dish_id` with `quantity` (1..50).
      - "clear": remove all items from cart.
    """
    act = (action or "add").strip().lower()
    if act not in ("add", "set", "remove", "replace", "clear"):
        raise HTTPException(400, f"Invalid cart action '{action}'")

    if act == "clear":
        db.query(CartItem).filter(CartItem.user_id == user.id).delete()
        _invalidate_pending_confirmations(db, user.id)
        db.commit()
        return cart_snapshot(db, user)

    if not dish_id:
        raise HTTPException(400, f"dish_id is required for action '{act}'")

    if act == "remove":
        row = db.scalar(
            select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish_id)
        )
        if not row:
            raise HTTPException(404, f"Dish '{dish_id}' is not in your cart")
        db.delete(row)
        _invalidate_pending_confirmations(db, user.id)
        db.commit()
        return cart_snapshot(db, user)

    if act == "set":
        if quantity < 0 or quantity > 50:
            raise HTTPException(400, "Quantity must be between 0 and 50")
        if quantity == 0:
            row = db.scalar(
                select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish_id)
            )
            if not row:
                raise HTTPException(404, f"Dish '{dish_id}' is not in your cart")
            db.delete(row)
            _invalidate_pending_confirmations(db, user.id)
            db.commit()
            return cart_snapshot(db, user)
        d, r = _validate_dish_for_cart(db, user, dish_id)
        other_rows = db.scalars(
            select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id != dish_id)
        ).all()
        other_rest_ids = {x.restaurant_id for x in other_rows}
        if other_rest_ids and r.id not in other_rest_ids:
            other_r = db.get(Restaurant, next(iter(other_rest_ids)))
            raise HTTPException(
                409,
                f"Your cart already has items from {other_r.name if other_r else 'another restaurant'}. "
                "Clear the cart first to order from a different restaurant.",
            )
        existing = db.scalar(
            select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish_id)
        )
        if existing:
            existing.quantity = quantity
            existing.restaurant_id = r.id
        else:
            db.add(CartItem(user_id=user.id, dish_id=d.id, restaurant_id=r.id, quantity=quantity))
        _invalidate_pending_confirmations(db, user.id)
        db.commit()
        return cart_snapshot(db, user)

    if act == "replace":
        if not replace_dish_id:
            raise HTTPException(400, "replace_dish_id is required for action 'replace'")
        if quantity < 1 or quantity > 50:
            raise HTTPException(400, "Quantity must be between 1 and 50")
        old_row = db.scalar(
            select(CartItem).where(
                CartItem.user_id == user.id, CartItem.dish_id == replace_dish_id
            )
        )
        if not old_row:
            raise HTTPException(404, f"Dish '{replace_dish_id}' is not in your cart")
        d, r = _validate_dish_for_cart(db, user, dish_id)
        remaining = db.scalars(
            select(CartItem).where(
                CartItem.user_id == user.id, CartItem.dish_id != replace_dish_id
            )
        ).all()
        remaining_rest_ids = {x.restaurant_id for x in remaining}
        if remaining_rest_ids and r.id not in remaining_rest_ids:
            other_r = db.get(Restaurant, next(iter(remaining_rest_ids)))
            raise HTTPException(
                409,
                f"Cannot replace with a dish from {r.name} while cart has items from "
                f"{other_r.name if other_r else 'another restaurant'}.",
            )
        db.delete(old_row)
        db.flush()
        existing_new = db.scalar(
            select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish_id)
        )
        if existing_new:
            new_qty = existing_new.quantity + quantity
            if new_qty > 50:
                raise HTTPException(400, "Maximum quantity per dish is 50")
            existing_new.quantity = new_qty
        else:
            db.add(CartItem(user_id=user.id, dish_id=d.id, restaurant_id=r.id, quantity=quantity))
        _invalidate_pending_confirmations(db, user.id)
        db.commit()
        return cart_snapshot(db, user)

    # act == "add"
    if quantity < 1 or quantity > 50:
        raise HTTPException(400, "Quantity must be between 1 and 50")
    d, r = _validate_dish_for_cart(db, user, dish_id)
    current_rows = db.scalars(select(CartItem).where(CartItem.user_id == user.id)).all()
    current_rest_ids = {x.restaurant_id for x in current_rows}
    if current_rest_ids and r.id not in current_rest_ids:
        other_r = db.get(Restaurant, next(iter(current_rest_ids)))
        raise HTTPException(
            409,
            f"Your cart already has items from {other_r.name if other_r else 'another restaurant'}. "
            "Order from one restaurant at a time — clear your cart or remove existing items first.",
        )
    existing = next((x for x in current_rows if x.dish_id == dish_id), None)
    if existing:
        if existing.quantity + quantity > 50:
            raise HTTPException(400, "Maximum quantity per dish is 50")
        existing.quantity += quantity
    else:
        db.add(CartItem(user_id=user.id, dish_id=d.id, restaurant_id=r.id, quantity=quantity))
    _invalidate_pending_confirmations(db, user.id)
    db.commit()
    return cart_snapshot(db, user)


def preview_order(
    db: Session,
    user: User,
    approve_high_value: bool = False,
    high_value_confirmation_id: str | None = None,
) -> dict:
    snap = cart_snapshot(db, user)
    if not snap["items"]:
        raise HTTPException(400, "Cart is empty")
    if len(snap["restaurant_ids"]) != 1:
        raise HTTPException(400, "A cart can contain items from one restaurant only")
    for item in snap["items"]:
        d = db.get(Dish, item["dish_id"])
        r = db.get(Restaurant, item["restaurant_id"]) if item.get("restaurant_id") else None
        open_ok, open_reason = restaurant_accepts_orders(r)
        if not open_ok:
            raise HTTPException(409, open_reason or "Restaurant is closed")
        if not d:
            raise HTTPException(409, "Dish no longer exists")
        eligible, reasons = dish_eligibility(d, user)
        if not eligible:
            raise HTTPException(
                409, f"Cart no longer satisfies safety rules for {d.name}: {'; '.join(reasons)}"
            )

    fp = fingerprint(snap)
    now_dt = _utc_now()
    ttl = settings.confirmation_ttl_seconds
    threshold = settings.order_high_value_threshold
    is_high_value = snap["total"] > threshold

    if is_high_value and not approve_high_value:
        cid = secrets.token_urlsafe(32)
        db.add(
            Confirmation(
                id=cid,
                user_id=user.id,
                cart_fingerprint=fp,
                expires_at=now_dt + timedelta(seconds=ttl),
                used=False,
                requires_high_value_approval=True,
                high_value_approved=False,
            )
        )
        db.commit()
        return {
            "confirmation_id": cid,
            "expires_in_seconds": ttl,
            "cart": snap,
            "requires_user_confirmation": True,
            "requires_high_value_approval": True,
            "high_value_approved": False,
            "can_place_order": False,
            "error_code": "HIGH_VALUE_REAPPROVAL_REQUIRED",
            "warning": (
                f"This order total (₹{snap['total']}) exceeds the ₹{threshold:,} safety limit. "
                "Explicit renewed approval is required before placing this order."
            ),
            "budget_warning": (
                f"Total ₹{snap['total']} exceeds your profile budget of ₹{user.budget}."
                if user.budget and snap["total"] > user.budget
                else None
            ),
        }

    high_value_approved_at = None
    if is_high_value and approve_high_value:
        if not high_value_confirmation_id:
            raise HTTPException(
                409,
                f"Orders above ₹{threshold:,} require reviewing the preview first "
                "(pass high_value_confirmation_id from the initial preview).",
            )
        pending = db.get(Confirmation, high_value_confirmation_id)
        if not pending or pending.user_id != user.id or pending.used:
            raise HTTPException(403, "Invalid or already used high-value preview id")
        if _as_utc(pending.expires_at) < now_dt:
            raise HTTPException(403, "High-value preview expired; preview again")
        if pending.cart_fingerprint != fp:
            raise HTTPException(409, "Cart changed since high-value preview; preview again")
        if not pending.requires_high_value_approval:
            raise HTTPException(400, "Confirmation id is not a high-value preview")
        # Consume the pending unapproved confirmation atomically
        consumed = db.execute(
            update(Confirmation)
            .where(
                Confirmation.id == pending.id,
                Confirmation.user_id == user.id,
                Confirmation.used.is_(False),
                Confirmation.expires_at >= now_dt,
            )
            .values(used=True)
            .execution_options(synchronize_session=False)
        )
        if consumed.rowcount != 1:
            db.rollback()
            raise HTTPException(403, "High-value preview could not be consumed; preview again")
        high_value_approved_at = now_dt

    cid = secrets.token_urlsafe(32)
    db.add(
        Confirmation(
            id=cid,
            user_id=user.id,
            cart_fingerprint=fp,
            expires_at=now_dt + timedelta(seconds=ttl),
            used=False,
            requires_high_value_approval=is_high_value,
            high_value_approved=is_high_value and approve_high_value,
            high_value_approved_at=high_value_approved_at,
        )
    )
    db.commit()
    return {
        "confirmation_id": cid,
        "expires_in_seconds": ttl,
        "cart": snap,
        "requires_user_confirmation": True,
        "requires_high_value_approval": is_high_value,
        "high_value_approved": is_high_value and approve_high_value,
        "can_place_order": True,
        "warning": None,
        "budget_warning": (
            f"Total ₹{snap['total']} exceeds your profile budget of ₹{user.budget}."
            if user.budget and snap["total"] > user.budget
            else None
        ),
    }


def place_order(db: Session, user: User, confirmation_id: str) -> dict:
    if not confirmation_id:
        raise HTTPException(400, "confirmation_id is required")
    now_dt = _utc_now()
    c = db.get(Confirmation, confirmation_id)
    if not c or c.user_id != user.id:
        raise HTTPException(403, "Invalid confirmation id")
    if c.used:
        raise HTTPException(403, "Confirmation id has already been used")
    if _as_utc(c.expires_at) < now_dt:
        raise HTTPException(403, "Confirmation expired; preview again")

    snap = cart_snapshot(db, user)
    if not snap["items"]:
        raise HTTPException(400, "Cart is empty")
    if fingerprint(snap) != c.cart_fingerprint:
        raise HTTPException(409, "Cart changed after preview; preview again")
    if len(snap["restaurant_ids"]) != 1:
        raise HTTPException(409, "Cart can contain items from one restaurant only")

    threshold = settings.order_high_value_threshold
    if snap["total"] > threshold and not (c.requires_high_value_approval and c.high_value_approved):
        raise HTTPException(
            409,
            f"Orders above ₹{threshold:,} require explicit renewed approval before placement",
        )

    for it in snap["items"]:
        d = db.get(Dish, it["dish_id"])
        r = db.get(Restaurant, it["restaurant_id"])
        open_ok, open_reason = restaurant_accepts_orders(r)
        if not open_ok:
            raise HTTPException(409, open_reason or "Restaurant is closed")
        if not d:
            raise HTTPException(409, "Dish no longer exists")
        eligible, reasons = dish_eligibility(d, user)
        if not eligible:
            raise HTTPException(
                409, f"Cart failed final safety check for {d.name}: {'; '.join(reasons)}"
            )

    # Atomic conditional update prevents concurrent double-use race conditions
    consumed = db.execute(
        update(Confirmation)
        .where(
            Confirmation.id == confirmation_id,
            Confirmation.user_id == user.id,
            Confirmation.used.is_(False),
            Confirmation.expires_at >= now_dt,
        )
        .values(used=True)
        .execution_options(synchronize_session=False)
    )
    if consumed.rowcount != 1:
        db.rollback()
        raise HTTPException(403, "Invalid, expired, or already used confirmation id")

    order = Order(
        user_id=user.id,
        status="PLACED",
        total=snap["total"],
        items=snap["items"],
        restaurant_id=snap["restaurant_ids"][0],
        eta_minutes=snap.get("eta_minutes"),
        high_value_approved=bool(c.high_value_approved),
        confirmation_id=confirmation_id,
    )
    db.add(order)
    db.query(CartItem).filter(CartItem.user_id == user.id).delete()
    db.commit()
    db.refresh(order)
    return {
        "order_id": order.id,
        "status": order.status,
        "total": order.total,
        "restaurant_id": order.restaurant_id,
        "restaurant_name": snap.get("restaurant_name"),
        "eta_minutes": order.eta_minutes,
        "items": order.items,
        "high_value_approved": order.high_value_approved,
        "created_at": _as_utc(order.created_at).isoformat(),
    }


def _order_out(db: Session, order: Order) -> dict:
    r = db.get(Restaurant, order.restaurant_id)
    stage_idx = ORDER_STAGES.index(order.status) if order.status in ORDER_STAGES else -1
    return {
        "order_id": order.id,
        "id": order.id,
        "status": order.status,
        "stage_index": stage_idx,
        "stages": ORDER_STAGES,
        "cancellable": order.status in CANCELLABLE_STAGES,
        "total": order.total,
        "restaurant_id": order.restaurant_id,
        "restaurant_name": r.name if r else order.restaurant_id,
        "eta_minutes": order.eta_minutes,
        "items": order.items or [],
        "high_value_approved": bool(order.high_value_approved),
        "created_at": _as_utc(order.created_at).isoformat() if order.created_at else None,
        "updated_at": _as_utc(order.updated_at).isoformat() if order.updated_at else None,
    }


def get_order(db: Session, user: User, order_id: int) -> dict:
    order = db.scalar(select(Order).where(Order.id == order_id, Order.user_id == user.id))
    if not order:
        raise HTTPException(404, "Order not found")
    return _order_out(db, order)


def list_orders(db: Session, user: User, limit: int = 30) -> list[dict]:
    rows = db.scalars(
        select(Order)
        .where(Order.user_id == user.id)
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(limit)
    ).all()
    return [_order_out(db, o) for o in rows]


def track_order(db: Session, user: User, order_id: int, advance: bool = False) -> dict:
    """Return authoritative order status.

    Read-only by default so repeated accidental refreshes do not mutate state.
    Pass `advance=True` to explicitly step the simulator one stage forward.
    """
    order = db.scalar(select(Order).where(Order.id == order_id, Order.user_id == user.id))
    if not order:
        raise HTTPException(404, "Order not found")
    if advance and order.status in ORDER_STAGES:
        idx = ORDER_STAGES.index(order.status)
        if idx < len(ORDER_STAGES) - 1:
            order.status = ORDER_STAGES[idx + 1]
            db.commit()
            db.refresh(order)
    return _order_out(db, order)


def cancel_order(db: Session, user: User, order_id: int) -> dict:
    order = db.scalar(select(Order).where(Order.id == order_id, Order.user_id == user.id))
    if not order:
        raise HTTPException(404, "Order not found")
    if order.status == "CANCELLED":
        raise HTTPException(409, "Order is already cancelled")
    if order.status not in CANCELLABLE_STAGES:
        raise HTTPException(
            409,
            f"Order cannot be cancelled once it is {order.status.replace('_', ' ').lower()}",
        )
    updated = db.execute(
        update(Order)
        .where(
            Order.id == order_id,
            Order.user_id == user.id,
            Order.status.in_(CANCELLABLE_STAGES),
        )
        .values(status="CANCELLED", updated_at=_utc_now())
        .execution_options(synchronize_session=False)
    )
    if updated.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Order can no longer be cancelled")
    db.commit()
    db.refresh(order)
    return _order_out(db, order)


def get_user_preferences(db: Session, user: User, limit: int = 10) -> dict:
    """Summarize verified past orders for preference memory (G2).

    Strictly filters out items violating the user's current diet/allergens
    or from currently closed restaurants.
    """
    past_orders = db.scalars(
        select(Order)
        .where(Order.user_id == user.id, Order.status != "CANCELLED")
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(limit)
    ).all()
    if not past_orders:
        return {
            "total_past_orders": 0,
            "favorite_dishes": [],
            "favorite_restaurants": [],
            "average_spice_level": None,
            "skipped_unsafe_count": 0,
        }

    dish_counts: Counter[str] = Counter()
    rest_counts: Counter[str] = Counter()
    dish_meta: dict[str, dict] = {}
    rest_names: dict[str, str] = {}
    spice_samples: list[int] = []
    skipped_unsafe = 0

    for order in past_orders:
        for item in order.items or []:
            d_id = item.get("dish_id")
            r_id = item.get("restaurant_id") or order.restaurant_id
            if not d_id:
                continue
            d = db.get(Dish, d_id)
            r = db.get(Restaurant, r_id) if r_id else None
            if not d or not r:
                continue
            # Safety ALWAYS overrides memory
            if not safe_dish(d, user) or not restaurant_accepts_orders(r)[0]:
                skipped_unsafe += 1
                continue
            qty = max(1, int(item.get("quantity", 1)))
            dish_counts[d.id] += qty
            rest_counts[r.id] += 1
            rest_names[r.id] = r.name
            spice_samples.append(d.spice_level)
            dish_meta[d.id] = {
                "dish_id": d.id,
                "name": d.name,
                "restaurant_id": r.id,
                "restaurant_name": r.name,
                "price": d.price,
                "spice_level": d.spice_level,
            }

    fav_dishes = [
        {**dish_meta[d_id], "times_ordered": count}
        for d_id, count in dish_counts.most_common(5)
    ]
    fav_restaurants = [
        {"restaurant_id": r_id, "name": rest_names[r_id], "orders": count}
        for r_id, count in rest_counts.most_common(3)
    ]
    avg_spice = round(sum(spice_samples) / len(spice_samples), 1) if spice_samples else None
    return {
        "total_past_orders": len(past_orders),
        "favorite_dishes": fav_dishes,
        "favorite_restaurants": fav_restaurants,
        "average_spice_level": avg_spice,
        "skipped_unsafe_count": skipped_unsafe,
    }
