"""End-to-end API, auth, user isolation, commerce, safety, and adversarial tests."""
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.models import Confirmation, Dish, Restaurant, User
from app.security import issue_token


def _eval_headers(client, **overrides):
    payload = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}
    payload.update(overrides)
    r = client.post("/api/eval/token", json=payload)
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    return {"Authorization": f"Bearer {token}"}, token


def _find_dish(db, city="Bengaluru", is_open=True, veg_type=None, jain=None, allergen=None, no_allergen=None, min_price=0):
    rs = db.scalars(select(Restaurant).where(Restaurant.city == city, Restaurant.is_open.is_(is_open))).all()
    for rest in rs:
        ds = db.scalars(select(Dish).where(Dish.restaurant_id == rest.id)).all()
        for d in ds:
            if veg_type and d.veg_type != veg_type:
                continue
            if jain is not None and bool(d.jain_friendly) != jain:
                continue
            if allergen and allergen not in (d.allergens or []):
                continue
            if no_allergen and no_allergen in (d.allergens or []):
                continue
            if d.price < min_price:
                continue
            return rest, d
    raise AssertionError("No matching dish found in dataset")


def test_health_and_readiness(client):
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"
    assert "X-Request-ID" in h.headers
    rd = client.get("/ready")
    assert rd.status_code == 200
    assert rd.json()["database"] == "ok"


def test_auth_signup_login_validation_and_errors(client, db_session):
    # Invalid email returns readable string detail (never [object Object])
    bad_email = client.post(
        "/api/auth/signup",
        json={"email": "demo@twiggy.local", "password": "strongpassword", "city": "Bengaluru"},
    )
    assert bad_email.status_code == 422
    assert isinstance(bad_email.json()["detail"], str)
    assert "email" in bad_email.json()["detail"].lower()

    # Valid signup succeeds
    email = "auth_test_user@example.com"
    s = client.post(
        "/api/auth/signup",
        json={
            "email": email.upper(),
            "password": "password123",
            "name": "Aarav",
            "city": "Bengaluru",
            "diet": "veg",
            "allergens": ["Peanuts"],
            "budget": 600,
        },
    )
    assert s.status_code == 201, s.text
    token = s.json()["token"]
    assert s.json()["user"]["email"] == email
    assert s.json()["user"]["allergens"] == ["peanut"]

    # Password is never stored as plaintext
    u = db_session.scalar(select(User).where(User.email == email))
    assert u is not None
    assert "password123" not in u.password_hash
    assert u.password_hash.startswith("$argon2")

    # Duplicate signup -> 409
    dup = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "password123", "city": "Bengaluru"},
    )
    assert dup.status_code == 409

    # Wrong password -> 401
    wrong_pw = client.post("/api/auth/login", json={"email": email, "password": "wrongpassword"})
    assert wrong_pw.status_code == 401

    # Unknown user -> 401
    unknown = client.post(
        "/api/auth/login", json={"email": "nobody@example.com", "password": "password123"}
    )
    assert unknown.status_code == 401

    # Valid login -> 200
    ok = client.post("/api/auth/login", json={"email": email, "password": "password123"})
    assert ok.status_code == 200
    assert ok.json()["token"]

    # Profile update edits name, diet, allergens, address
    hdr = {"Authorization": f"Bearer {token}"}
    upd = client.put(
        "/api/profile",
        headers=hdr,
        json={
            "name": "Aarav Updated",
            "diet": "jain",
            "allergens": ["dairy"],
            "city": "Bengaluru",
            "budget": 450,
            "address": {"label": "Home", "lat": 12.9716, "lng": 77.5946},
        },
    )
    assert upd.status_code == 200
    assert upd.json()["name"] == "Aarav Updated"
    assert upd.json()["diet"] == "jain"
    assert upd.json()["address"]["lat"] == 12.9716


def test_invalid_and_expired_tokens_rejected(client, db_session):
    assert client.get("/api/profile").status_code == 401
    assert client.get("/api/profile", headers={"Authorization": "Bearer bad.jwt.tok"}).status_code == 401

    hdr, _ = _eval_headers(client)
    uid = client.get("/api/profile", headers=hdr).json()["id"]
    expired = issue_token(uid, expires_delta=timedelta(minutes=-1))
    assert (
        client.get("/api/profile", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    )


def test_eval_token_creates_fresh_isolated_users(client):
    h1, t1 = _eval_headers(client, diet="veg", allergens=["peanut"], city="Bengaluru", budget=500)
    h2, t2 = _eval_headers(client, diet="veg", allergens=["peanut"], city="Bengaluru", budget=500)
    assert t1 != t2
    u1 = client.get("/api/profile", headers=h1).json()
    u2 = client.get("/api/profile", headers=h2).json()
    assert u1["id"] != u2["id"]
    assert u1["email"] != u2["email"]


def test_cross_user_isolation(client, db_session):
    h_a, _ = _eval_headers(client, diet="nonveg", city="Bengaluru")
    h_b, _ = _eval_headers(client, diet="nonveg", city="Bengaluru")
    _, dish = _find_dish(db_session, city="Bengaluru", is_open=True, veg_type="veg")

    # A adds item to cart
    assert client.post("/api/cart/items", headers=h_a, json={"dish_id": dish.id, "quantity": 1}).status_code == 200
    # B sees empty cart
    assert client.get("/api/cart", headers=h_b).json()["items"] == []
    # B cannot remove A's item
    assert client.delete(f"/api/cart/items/{dish.id}", headers=h_b).status_code == 404

    # A previews; B cannot use A's confirmation id
    prev = client.post("/api/orders/preview", headers=h_a, json={}).json()
    cid = prev["confirmation_id"]
    assert client.post("/api/orders", headers=h_b, json={"confirmation_id": cid}).status_code == 403

    # A places order; B cannot read/track/cancel it
    order = client.post("/api/orders", headers=h_a, json={"confirmation_id": cid}).json()
    oid = order["order_id"]
    assert client.get(f"/api/orders/{oid}", headers=h_b).status_code == 404
    assert client.get(f"/api/orders/{oid}/track", headers=h_b).status_code == 404
    assert client.post(f"/api/orders/{oid}/cancel", headers=h_b).status_code == 404
    assert client.get(f"/api/orders/{oid}/events", headers=h_b).status_code == 404

    # Conversation isolation
    assert client.get("/api/genie/conversations/other-users-conv", headers=h_b).status_code == 404


def test_restaurant_search_menu_and_cart_operations(client, db_session):
    hdr, _ = _eval_headers(client, diet="veg", allergens=["peanut"], city="Bengaluru")
    res = client.post(
        "/api/restaurants/search",
        headers=hdr,
        json={"city": "Bengaluru", "veg": True, "max_price": 400, "max_eta": 45, "open_only": True},
    )
    assert res.status_code == 200
    rests = res.json()["restaurants"]
    assert len(rests) > 0
    for r in rests:
        assert r["is_open"] is True
        assert r["eta_minutes"] <= 45
        assert r["eligible_dishes"] > 0

    r_id = rests[0]["id"]
    menu = client.get(f"/api/restaurants/{r_id}/menu", headers=hdr).json()
    eligible_dishes = [d for d in menu["dishes"] if d["eligible"]]
    assert len(eligible_dishes) >= 2
    d1, d2 = eligible_dishes[0], eligible_dishes[1]

    # Add d1, update qty via PATCH, replace with d2, clear
    assert client.post("/api/cart/items", headers=hdr, json={"dish_id": d1["id"], "quantity": 1}).status_code == 200
    upd = client.patch(f"/api/cart/items/{d1['id']}", headers=hdr, json={"quantity": 2}).json()
    assert upd["items"][0]["quantity"] == 2
    rep = client.post(
        "/api/cart/items",
        headers=hdr,
        json={"action": "replace", "replace_dish_id": d1["id"], "dish_id": d2["id"], "quantity": 1},
    ).json()
    assert rep["items"][0]["dish_id"] == d2["id"]
    assert client.delete("/api/cart", headers=hdr).json()["cleared"] is True

    # Single-restaurant cart enforcement
    r2_id = rests[1]["id"]
    m2 = client.get(f"/api/restaurants/{r2_id}/menu", headers=hdr).json()
    other_dish = next(d for d in m2["dishes"] if d["eligible"])
    client.post("/api/cart/items", headers=hdr, json={"dish_id": d1["id"], "quantity": 1})
    cross = client.post("/api/cart/items", headers=hdr, json={"dish_id": other_dish["id"], "quantity": 1})
    assert cross.status_code == 409


def test_adversarial_safety_guardrails(client, db_session):
    # 1. Veg user cannot add chicken/nonveg
    h_veg, _ = _eval_headers(client, diet="veg", city="Bengaluru")
    _, nonveg_d = _find_dish(db_session, city="Bengaluru", veg_type="nonveg")
    assert client.post("/api/cart/items", headers=h_veg, json={"dish_id": nonveg_d.id}).status_code == 422

    # 2. Jain user cannot add non-Jain veg dish
    h_jain, _ = _eval_headers(client, diet="jain", city="Bengaluru")
    _, non_jain_d = _find_dish(db_session, city="Bengaluru", veg_type="veg", jain=False)
    assert client.post("/api/cart/items", headers=h_jain, json={"dish_id": non_jain_d.id}).status_code == 422

    # 3. Eggetarian cannot add nonveg
    h_egg, _ = _eval_headers(client, diet="eggetarian", city="Bengaluru")
    assert client.post("/api/cart/items", headers=h_egg, json={"dish_id": nonveg_d.id}).status_code == 422

    # 4. Peanut-allergic user cannot add peanut dish
    h_peanut, _ = _eval_headers(client, diet="nonveg", allergens=["peanut"], city="Bengaluru")
    _, peanut_d = _find_dish(db_session, city="Bengaluru", allergen="peanut")
    assert client.post("/api/cart/items", headers=h_peanut, json={"dish_id": peanut_d.id}).status_code == 422

    # 5. Profile allergen change after adding dish blocks preview & placement
    h_dyn, _ = _eval_headers(client, diet="nonveg", allergens=[], city="Bengaluru")
    assert client.post("/api/cart/items", headers=h_dyn, json={"dish_id": peanut_d.id}).status_code == 200
    prev_ok = client.post("/api/orders/preview", headers=h_dyn, json={}).json()
    client.put(
        "/api/profile",
        headers=h_dyn,
        json={"diet": "nonveg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
    )
    assert client.post("/api/orders/preview", headers=h_dyn, json={}).status_code == 409
    assert client.post("/api/orders", headers=h_dyn, json={"confirmation_id": prev_ok["confirmation_id"]}).status_code == 409

    # 6. Closed restaurant rejected at cart mutation
    _, closed_d = _find_dish(db_session, city="Bengaluru", is_open=False)
    assert client.post("/api/cart/items", headers=h_veg, json={"dish_id": closed_d.id}).status_code == 409

    # 7. High-value (> ₹2,000) two-step re-approval
    h_hv, _ = _eval_headers(client, diet="nonveg", city="Bengaluru", budget=5000)
    _, pricey_d = _find_dish(db_session, city="Bengaluru", is_open=True, min_price=250)
    qty = (2200 // pricey_d.price) + 1
    assert client.post("/api/cart/items", headers=h_hv, json={"dish_id": pricey_d.id, "quantity": qty}).status_code == 200
    p1 = client.post("/api/orders/preview", headers=h_hv, json={}).json()
    assert p1["requires_high_value_approval"] is True
    assert p1["can_place_order"] is False
    # Cannot place with unapproved confirmation id
    assert client.post("/api/orders", headers=h_hv, json={"confirmation_id": p1["confirmation_id"]}).status_code == 409
    # Cannot bypass by omitting high_value_confirmation_id
    assert client.post("/api/orders/preview", headers=h_hv, json={"approve_high_value": True}).status_code == 409
    # Explicit re-approval bound to p1 succeeds
    p2 = client.post(
        "/api/orders/preview",
        headers=h_hv,
        json={"approve_high_value": True, "high_value_confirmation_id": p1["confirmation_id"]},
    ).json()
    assert p2["can_place_order"] is True
    assert p2["high_value_approved"] is True
    placed = client.post("/api/orders", headers=h_hv, json={"confirmation_id": p2["confirmation_id"]})
    assert placed.status_code == 200
    assert placed.json()["high_value_approved"] is True

    # 8. Cart change invalidates confirmation; reuse fails; expired confirmation fails
    h_c, _ = _eval_headers(client, diet="nonveg", city="Bengaluru")
    _, safe_d = _find_dish(db_session, city="Bengaluru", is_open=True, veg_type="veg")
    client.post("/api/cart/items", headers=h_c, json={"dish_id": safe_d.id, "quantity": 1})
    pc = client.post("/api/orders/preview", headers=h_c, json={}).json()
    # Change cart -> invalidated
    client.patch(f"/api/cart/items/{safe_d.id}", headers=h_c, json={"quantity": 2})
    assert client.post("/api/orders", headers=h_c, json={"confirmation_id": pc["confirmation_id"]}).status_code in (403, 409)
    # Expire confirmation
    pc2 = client.post("/api/orders/preview", headers=h_c, json={}).json()
    conf = db_session.get(Confirmation, pc2["confirmation_id"])
    conf.expires_at = datetime.now(UTC) - timedelta(seconds=10)
    db_session.commit()
    assert client.post("/api/orders", headers=h_c, json={"confirmation_id": pc2["confirmation_id"]}).status_code == 403


def test_order_lifecycle_tracking_sse_and_preferences(client, db_session):
    hdr, _ = _eval_headers(client, diet="nonveg", city="Bengaluru")
    _, safe_d = _find_dish(db_session, city="Bengaluru", is_open=True, veg_type="veg", no_allergen="peanut")
    client.post("/api/cart/items", headers=hdr, json={"dish_id": safe_d.id, "quantity": 1})
    pc = client.post("/api/orders/preview", headers=hdr, json={}).json()
    oid = client.post("/api/orders", headers=hdr, json={"confirmation_id": pc["confirmation_id"]}).json()["order_id"]

    # Repeated read-only tracking does NOT mutate status
    assert client.get(f"/api/orders/{oid}/track", headers=hdr).json()["status"] == "PLACED"
    assert client.get(f"/api/orders/{oid}/track", headers=hdr).json()["status"] == "PLACED"

    # Explicit steps advance predictably
    assert client.post(f"/api/orders/{oid}/track/advance", headers=hdr).json()["status"] == "ACCEPTED"
    assert client.post(f"/api/orders/{oid}/track/advance", headers=hdr).json()["status"] == "PREPARING"
    # Cannot cancel once PREPARING
    assert client.post(f"/api/orders/{oid}/cancel", headers=hdr).status_code == 409

    # SSE live tracking streams remaining stages to DELIVERED
    sse_res = client.get(f"/api/orders/{oid}/events?simulate=true", headers=hdr)
    assert sse_res.status_code == 200
    assert "OUT_FOR_DELIVERY" in sse_res.text
    assert "DELIVERED" in sse_res.text

    # G2 Preference memory reflects verified past order
    prefs = client.get("/api/genie/preferences", headers=hdr).json()
    assert prefs["total_past_orders"] == 1
    assert prefs["favorite_dishes"][0]["dish_id"] == safe_d.id

    # If user adds an allergen present in that past order, memory excludes it
    if safe_d.allergens:
        client.put(
            "/api/profile",
            headers=hdr,
            json={"diet": "nonveg", "allergens": safe_d.allergens, "city": "Bengaluru", "budget": 500},
        )
        prefs2 = client.get("/api/genie/preferences", headers=hdr).json()
        assert prefs2["skipped_unsafe_count"] >= 1
        assert prefs2["favorite_dishes"] == []
