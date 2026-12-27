"""Isolated test environment using a temporary SQLite DB — never touches Supabase."""
import json
import os
import pathlib
import tempfile

import pytest

_TMP_DIR = tempfile.mkdtemp(prefix="twiggy_test_")
_TEST_DB_PATH = pathlib.Path(_TMP_DIR) / "test_twiggy.db"

os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH.as_posix()}"
os.environ["APP_SECRET_KEY"] = "test-secret-key-for-automated-tests-only-123456"
os.environ["APP_ENV"] = "test"
os.environ["RATE_LIMIT_PER_MINUTE"] = "0"
os.environ["TRACKING_SSE_STEP_SECONDS"] = "0.05"
os.environ["GEMINI_API_KEY"] = ""
os.environ["GEMINI_MODEL"] = ""

from fastapi.testclient import TestClient

from app.db import SessionLocal, engine, ensure_schema_migrations
from app.main import app
from app.models import Dish, Restaurant

DATA_DIR = pathlib.Path(__file__).resolve().parents[1] / "data"


def _seed_dataset():
    ensure_schema_migrations(engine)
    db = SessionLocal()
    try:
        if db.query(Restaurant).count() == 0:
            restaurants = json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
            dishes = json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
            db.add_all([Restaurant(**r) for r in restaurants])
            db.commit()
            db.add_all([Dish(**d) for d in dishes])
            db.commit()
    finally:
        db.close()


_seed_dataset()


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def db_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
