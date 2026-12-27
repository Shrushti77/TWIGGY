"""Pydantic request/response schemas with consistent normalization."""
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
CartAction = Literal["add", "set", "remove", "replace", "clear"]

ALLERGEN_ALIASES = {
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "tree nuts": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "nuts": "tree_nut",
    "milk": "dairy",
    "lactose": "dairy",
    "eggs": "egg",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "lobster": "shellfish",
    "wheat": "gluten",
    "soya": "soy",
}


def normalize_allergens(values: list[str] | None) -> list[str]:
    if not values:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip().lower()
        if not cleaned:
            continue
        canonical = ALLERGEN_ALIASES.get(cleaned, cleaned)
        if canonical not in seen:
            seen.add(canonical)
            out.append(canonical)
    return out


class ProfileIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    diet: Diet = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = Field(min_length=1, max_length=80)
    budget: int = Field(default=500, ge=1, le=100000)
    address: dict = Field(default_factory=dict)

    @field_validator("allergens", mode="before")
    @classmethod
    def _clean_allergens(cls, v):
        if isinstance(v, str):
            v = [x.strip() for x in v.split(",") if x.strip()]
        return normalize_allergens(v)

    @field_validator("city", mode="before")
    @classmethod
    def _clean_city(cls, v):
        return v.strip() if isinstance(v, str) else v


class SignupIn(ProfileIn):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(default="Twiggy User", min_length=1, max_length=120)

    @field_validator("email", mode="before")
    @classmethod
    def _clean_email(cls, v):
        return v.strip().lower() if isinstance(v, str) else v


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email", mode="before")
    @classmethod
    def _clean_email(cls, v):
        return v.strip().lower() if isinstance(v, str) else v


class CartAddIn(BaseModel):
    dish_id: str | None = None
    quantity: int = Field(default=1, ge=0, le=50)
    action: CartAction = "add"
    replace_dish_id: str | None = None


class CartUpdateIn(BaseModel):
    quantity: int = Field(ge=0, le=50)


class PreviewIn(BaseModel):
    approve_high_value: bool = False
    high_value_confirmation_id: str | None = None


class PlaceIn(BaseModel):
    confirmation_id: str = Field(min_length=1)


class SearchIn(BaseModel):
    city: str | None = None
    cuisine: str | None = None
    veg: bool | None = None
    max_price: int | None = Field(default=None, ge=0)
    min_rating: float | None = Field(default=None, ge=0, le=5)
    max_eta: int | None = Field(default=None, ge=1)
    max_spice: int | None = Field(default=None, ge=0, le=5)
    min_spice: int | None = Field(default=None, ge=0, le=5)
    query: str | None = None
    open_only: bool = False
    limit: int = Field(default=20, ge=1, le=100)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None
