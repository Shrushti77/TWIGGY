"""Core deterministic safety, diet, allergen, ETA, and fingerprint unit tests."""
from datetime import UTC, datetime
from types import SimpleNamespace

from app.schemas import normalize_allergens
from app.services.commerce import (
    allergen_conflicts,
    fingerprint,
    is_within_open_hours,
    safe_dish,
    travel_estimate,
)


def dish(kind="veg", jain=True, allergens=None):
    return SimpleNamespace(veg_type=kind, jain_friendly=jain, allergens=allergens if allergens is not None else [])


def user(diet="veg", allergens=None, city="Bengaluru", address=None):
    return SimpleNamespace(
        diet=diet, allergens=allergens or [], city=city, address=address or {}
    )


def test_veg_rejects_nonveg():
    assert not safe_dish(dish("nonveg"), user("veg"))


def test_veg_rejects_egg():
    assert not safe_dish(dish("egg"), user("veg"))


def test_jain_requires_jain_friendly():
    assert not safe_dish(dish("veg", jain=False), user("jain"))
    assert safe_dish(dish("veg", jain=True), user("jain"))


def test_eggetarian_allows_egg_and_rejects_nonveg():
    assert safe_dish(dish("egg"), user("eggetarian"))
    assert safe_dish(dish("veg"), user("eggetarian"))
    assert not safe_dish(dish("nonveg"), user("eggetarian"))


def test_nonveg_allows_all_types():
    assert safe_dish(dish("veg"), user("nonveg"))
    assert safe_dish(dish("egg"), user("nonveg"))
    assert safe_dish(dish("nonveg"), user("nonveg"))


def test_allergen_rejected_and_normalized():
    assert not safe_dish(dish(allergens=["peanut"]), user("veg", ["peanut"]))
    assert not safe_dish(dish(allergens=["Peanut"]), user("veg", ["Peanuts"]))
    assert normalize_allergens(["Peanuts", "milk", "prawns", "PEANUT"]) == [
        "peanut",
        "dairy",
        "shellfish",
    ]


def test_missing_allergen_data_blocked_conservatively():
    assert allergen_conflicts(SimpleNamespace(allergens=None), ["peanut"]) == [
        "unknown_allergen_data"
    ]
    assert not safe_dish(SimpleNamespace(veg_type="veg", jain_friendly=True, allergens=None), user("veg", ["peanut"]))


def test_safe_dish_allowed():
    assert safe_dish(dish(), user("veg"))


def test_cart_fingerprint_changes():
    assert fingerprint({"items": [1]}) != fingerprint({"items": [2]})
    snap1 = {"restaurant_ids": ["R001"], "total": 200, "items": [{"dish_id": "D0001", "quantity": 1, "unit_price": 200}]}
    snap2 = {"restaurant_ids": ["R001"], "total": 400, "items": [{"dish_id": "D0001", "quantity": 2, "unit_price": 200}]}
    assert fingerprint(snap1) != fingerprint(snap2)


def test_eta_distinguishes_coordinates_and_proxy():
    rest = SimpleNamespace(lat=12.9716, lng=77.5946)
    mins_p, _, src_p = travel_estimate(rest, user())
    assert src_p == "city_centre_proxy"
    assert mins_p >= 5
    mins_c, km_c, src_c = travel_estimate(rest, user(address={"lat": 12.9916, "lng": 77.6146}))
    assert src_c == "address_coordinates"
    assert km_c > 0 and mins_c >= 5


def test_open_hours_overnight_window():
    # 20:00 UTC = 01:30 IST (inside 18:00-02:00)
    assert is_within_open_hours("18:00-02:00", datetime(2026, 1, 1, 20, 0, tzinfo=UTC))
    # 10:00 UTC = 15:30 IST (outside 18:00-02:00)
    assert not is_within_open_hours("18:00-02:00", datetime(2026, 1, 1, 10, 0, tzinfo=UTC))
