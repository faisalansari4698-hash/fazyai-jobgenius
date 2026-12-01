from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import DateTime, String, create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(128))
    privacy_accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def _database_url() -> str:
    url = os.getenv("DATABASE_URL")
    if url:
        if url.startswith("postgres://"):
            return "postgresql+psycopg://" + url.removeprefix("postgres://")
        if url.startswith("postgresql://"):
            return "postgresql+psycopg://" + url.removeprefix("postgresql://")
        return url

    if os.getenv("APP_ENV") == "production":
        raise RuntimeError("DATABASE_URL must be configured for production.")

    path = Path(os.getenv("JOBGENIUS_DB_PATH", ".local/jobgenius.db"))
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{path.as_posix()}"


def create_database_engine():
    url = _database_url()
    options: dict[str, object] = {"pool_pre_ping": True}
    if url.startswith("sqlite:"):
        options["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **options)


def create_session_factory(engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def create_schema(engine) -> None:
    Base.metadata.create_all(engine)


def register_user(
    session_factory: sessionmaker[Session],
    *,
    email: str,
    password_hash: str,
    privacy_accepted_at: datetime,
) -> User:
    user = User(
        email=email,
        password_hash=password_hash,
        privacy_accepted_at=privacy_accepted_at,
        created_at=datetime.now(timezone.utc),
    )
    with session_factory() as session:
        session.add(user)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return_existing = session.scalar(
                select(User).where(User.email == email)
            )
            if return_existing is not None:
                raise ValueError("An account with this email already exists.") from None
            raise
        session.refresh(user)
        return user


def get_user_by_email(
    session_factory: sessionmaker[Session],
    email: str,
) -> User | None:
    with session_factory() as session:
        return session.scalar(select(User).where(User.email == email))


def get_user_by_id(
    session_factory: sessionmaker[Session],
    user_id: int,
) -> User | None:
    with session_factory() as session:
        return session.get(User, user_id)


def delete_user(session_factory: sessionmaker[Session], user_id: int) -> None:
    with session_factory() as session:
        user = session.get(User, user_id)
        if user is not None:
            session.delete(user)
            session.commit()
