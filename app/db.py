"""Database engine, session management, safe additive schema sync, and health check."""
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import settings

_is_sqlite = settings.database_url.startswith("sqlite")
connect_args = {"check_same_thread": False} if _is_sqlite else {}
engine_kwargs: dict = {"pool_pre_ping": True, "connect_args": connect_args}
if not _is_sqlite:
    engine_kwargs.update(
        pool_size=5,
        max_overflow=10,
        pool_recycle=1800,
    )

engine = create_engine(settings.database_url, **engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema_migrations(target_engine: Engine | None = None) -> None:
    """Create missing tables and safely add new nullable/defaulted columns.

    Preserves all existing rows in Supabase PostgreSQL without dropping tables.
    """
    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)

    inspector = inspect(eng)
    dialect = eng.dialect.name
    bool_false = "FALSE" if dialect == "postgresql" else "0"
    json_type = "JSON"

    additive_columns: list[tuple[str, str, str]] = [
        ("confirmations", "requires_high_value_approval", f"BOOLEAN NOT NULL DEFAULT {bool_false}"),
        ("confirmations", "high_value_approved", f"BOOLEAN NOT NULL DEFAULT {bool_false}"),
        ("confirmations", "high_value_approved_at", "TIMESTAMP NULL"),
        ("orders", "eta_minutes", "INTEGER NULL"),
        ("orders", "high_value_approved", f"BOOLEAN NOT NULL DEFAULT {bool_false}"),
        ("orders", "confirmation_id", "VARCHAR(64) NULL"),
        ("conversations", "title", "VARCHAR(160) NULL"),
        ("conversations", "last_tool_trace", f"{json_type} NULL"),
    ]

    with eng.begin() as conn:
        existing_tables = set(inspector.get_table_names())
        for table, column, ddl in additive_columns:
            if table not in existing_tables:
                continue
            cols = {c["name"] for c in inspector.get_columns(table)}
            if column not in cols:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))


def check_db_health(db) -> bool:
    try:
        db.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
