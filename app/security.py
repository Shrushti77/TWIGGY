"""Password hashing, JWT issuance, and shared bearer-token authentication."""
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.models import User

pwd = CryptContext(schemes=["argon2"], deprecated="auto")
bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return pwd.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    if not hashed or not password:
        return False
    try:
        return pwd.verify(password, hashed)
    except Exception:
        return False


def issue_token(user_id: int, expires_delta: timedelta | None = None) -> str:
    now = datetime.now(UTC)
    exp = now + (expires_delta or timedelta(minutes=settings.jwt_expire_minutes))
    payload = {
        "sub": str(user_id),
        "iat": int(now.timestamp()),
        "exp": exp,
        "jti": secrets.token_hex(8),
    }
    return jwt.encode(payload, settings.app_secret_key, algorithm="HS256")


def decode_token_user_id(token: str) -> int:
    if not token:
        raise HTTPException(
            status_code=401,
            detail="Bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        payload = jwt.decode(token, settings.app_secret_key, algorithms=["HS256"])
        uid = int(payload["sub"])
    except (JWTError, ValueError, KeyError, TypeError):
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return uid


def resolve_user_from_token(token: str, db: Session) -> User:
    uid = decode_token_user_id(token)
    user = db.get(User, uid)
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Unknown user",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def extract_bearer_token(auth_header: str | None) -> str | None:
    if not auth_header:
        return None
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    if not creds:
        raise HTTPException(
            status_code=401,
            detail="Bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return resolve_user_from_token(creds.credentials, db)
