from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
from time import monotonic, time

from fastapi import Depends, HTTPException, Request, Response, status

from app.db import User, get_user_by_id


SESSION_COOKIE = "jobgenius_session"
SESSION_MAX_AGE_SECONDS = 8 * 60 * 60
PASSWORD_ITERATIONS = 600_000
PASSWORD_MIN_LENGTH = 6
PASSWORD_MAX_LENGTH = 15
_EMAIL_PATTERN = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(?:\.[^@\s.]+)+$")
_attempts: dict[str, list[float]] = {}


def _session_secret() -> bytes:
    secret = os.getenv("JOBGENIUS_SESSION_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError(
            "JOBGENIUS_SESSION_SECRET must be set to at least 32 characters."
        )
    return secret.encode("utf-8")


def validate_email(email: str) -> str:
    normalized = email.strip().lower()
    if len(normalized) > 254 or not _EMAIL_PATTERN.fullmatch(normalized):
        raise ValueError("Enter a valid email address.")
    return normalized


def hash_password(password: str) -> str:
    if len(password) < PASSWORD_MIN_LENGTH:
        raise ValueError(
            f"Password must contain at least {PASSWORD_MIN_LENGTH} characters."
        )
    if len(password) > PASSWORD_MAX_LENGTH:
        raise ValueError(
            f"Password must contain no more than {PASSWORD_MAX_LENGTH} characters."
        )
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    return "$".join(
        (
            "pbkdf2_sha256",
            str(PASSWORD_ITERATIONS),
            base64.urlsafe_b64encode(salt).decode("ascii"),
            base64.urlsafe_b64encode(digest).decode("ascii"),
        )
    )


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algorithm, iterations, salt_text, digest_text = stored_hash.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        salt = base64.urlsafe_b64decode(salt_text)
        expected = base64.urlsafe_b64decode(digest_text)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, int(iterations)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def create_session_token(user_id: int, now: int | None = None) -> str:
    issued_at = int(now if now is not None else time())
    payload = f"{user_id}.{issued_at}".encode("ascii")
    signature = hmac.new(_session_secret(), payload, hashlib.sha256).digest()
    return ".".join(
        (
            base64.urlsafe_b64encode(payload).decode("ascii").rstrip("="),
            base64.urlsafe_b64encode(signature).decode("ascii").rstrip("="),
        )
    )


def read_session_user_id(token: str | None, now: int | None = None) -> int | None:
    if not token:
        return None
    try:
        payload_text, signature_text = token.split(".", maxsplit=1)
        payload = base64.urlsafe_b64decode(payload_text + "=" * (-len(payload_text) % 4))
        provided_signature = base64.urlsafe_b64decode(
            signature_text + "=" * (-len(signature_text) % 4)
        )
        expected_signature = hmac.new(
            _session_secret(), payload, hashlib.sha256
        ).digest()
        if not hmac.compare_digest(provided_signature, expected_signature):
            return None
        user_text, issued_text = payload.decode("ascii").split(".", maxsplit=1)
        user_id = int(user_text)
        issued_at = int(issued_text)
        current_time = int(now if now is not None else time())
    except (ValueError, UnicodeDecodeError, TypeError):
        return None
    if user_id < 1 or issued_at > current_time:
        return None
    if current_time - issued_at > SESSION_MAX_AGE_SECONDS:
        return None
    return user_id


def set_session_cookie(response: Response, user_id: int) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=create_session_token(user_id),
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        secure=os.getenv("APP_ENV") == "production",
        samesite="strict",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE,
        httponly=True,
        secure=os.getenv("APP_ENV") == "production",
        samesite="strict",
        path="/",
    )


def rate_limit_auth(request: Request) -> None:
    client_ip = request.client.host if request.client else "unknown"
    current_time = monotonic()
    recent_attempts = [
        attempt for attempt in _attempts.get(client_ip, [])
        if current_time - attempt < 60
    ]
    if len(recent_attempts) >= 10:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many account attempts. Wait a minute and try again.",
        )
    recent_attempts.append(current_time)
    _attempts[client_ip] = recent_attempts


def get_current_user(request: Request) -> User:
    session_factory = request.app.state.session_factory
    user_id = read_session_user_id(request.cookies.get(SESSION_COOKIE))
    user = get_user_by_id(session_factory, user_id) if user_id else None
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in to continue.",
        )
    return user


def get_current_admin(user: User = Depends(get_current_user)) -> User:
    allowed_emails = {
        email.strip().lower()
        for email in os.getenv("JOBGENIUS_ADMIN_EMAILS", "").split(",")
        if email.strip()
    }
    if user.role != "admin" and user.email not in allowed_emails:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access is required.",
        )
    return user


def require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    if origin and host:
        from urllib.parse import urlsplit

        if urlsplit(origin).netloc.lower() != host.lower():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cross-origin requests are not allowed.",
            )
