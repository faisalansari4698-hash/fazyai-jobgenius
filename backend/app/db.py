from __future__ import annotations

import os
import secrets
import socket
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import psycopg
from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    create_engine,
    inspect,
    make_url,
    select,
)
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
    role: Mapped[str] = mapped_column(String(20), default="user", server_default="user")
    referred_by_partner_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Partner(Base):
    __tablename__ = "partners"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    partner_type: Mapped[str] = mapped_column(String(30))
    organization_name: Mapped[str] = mapped_column(String(160))
    contact_name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    referral_code: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    commission_rate: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), default=Decimal("15.00")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SubscriptionPayment(Base):
    __tablename__ = "subscription_payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    external_reference: Mapped[str] = mapped_column(String(120), unique=True)
    amount_cents: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Payout(Base):
    __tablename__ = "partner_payouts"

    id: Mapped[int] = mapped_column(primary_key=True)
    partner_id: Mapped[int] = mapped_column(ForeignKey("partners.id"), index=True)
    amount_cents: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="requested", index=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    admin_note: Mapped[str | None] = mapped_column(String(500), nullable=True)


class Commission(Base):
    __tablename__ = "partner_commissions"

    id: Mapped[int] = mapped_column(primary_key=True)
    partner_id: Mapped[int] = mapped_column(ForeignKey("partners.id"), index=True)
    payment_id: Mapped[int] = mapped_column(
        ForeignKey("subscription_payments.id"), unique=True
    )
    payout_id: Mapped[int | None] = mapped_column(
        ForeignKey("partner_payouts.id"), nullable=True, index=True
    )
    rate: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    amount_cents: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="accrued", index=True)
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
    else:
        database_url = make_url(url)
        hostname = database_url.host
        if hostname is None:
            raise RuntimeError("DATABASE_URL must include a database hostname.")

        conninfo = database_url.set(drivername="postgresql").render_as_string(
            hide_password=False
        )

        def connect_over_ipv4():
            addresses = socket.getaddrinfo(
                hostname,
                database_url.port or 5432,
                family=socket.AF_INET,
                type=socket.SOCK_STREAM,
            )
            last_error = None
            for address in addresses:
                try:
                    return psycopg.connect(
                        conninfo,
                        hostaddr=address[4][0],
                    )
                except psycopg.OperationalError as error:
                    last_error = error
            if last_error is not None:
                raise last_error
            raise OSError(
                f"Database hostname {hostname!r} has no IPv4 addresses."
            )

        options["creator"] = connect_over_ipv4
    return create_engine(url, **options)


def create_session_factory(engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def create_schema(engine) -> None:
    Base.metadata.create_all(engine)
    user_columns = {column["name"] for column in inspect(engine).get_columns("users")}
    with engine.begin() as connection:
        if "role" not in user_columns:
            connection.exec_driver_sql(
                "ALTER TABLE users ADD COLUMN role VARCHAR(20) NOT NULL DEFAULT 'user'"
            )
        if "referred_by_partner_id" not in user_columns:
            connection.exec_driver_sql(
                "ALTER TABLE users ADD COLUMN referred_by_partner_id INTEGER"
            )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_users_referred_by_partner_id "
            "ON users (referred_by_partner_id)"
        )


def register_user(
    session_factory: sessionmaker[Session],
    *,
    email: str,
    password_hash: str,
    privacy_accepted_at: datetime,
    referral_code: str | None = None,
) -> User:
    referred_by_partner_id = None
    if referral_code:
        code = referral_code.strip().upper()
        with session_factory() as session:
            partner = session.scalar(
                select(Partner).where(
                    Partner.referral_code == code,
                    Partner.status == "approved",
                )
            )
        if partner is None:
            raise ValueError("The referral code is invalid or inactive.")
        referred_by_partner_id = partner.id

    user = User(
        email=email,
        password_hash=password_hash,
        privacy_accepted_at=privacy_accepted_at,
        created_at=datetime.now(timezone.utc),
        referred_by_partner_id=referred_by_partner_id,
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
            partner = session.scalar(select(Partner).where(Partner.user_id == user_id))
            if partner is not None:
                session.query(Commission).filter(
                    Commission.partner_id == partner.id
                ).delete(synchronize_session=False)
                session.query(Payout).filter(Payout.partner_id == partner.id).delete(
                    synchronize_session=False
                )
                session.query(User).filter(
                    User.referred_by_partner_id == partner.id
                ).update(
                    {User.referred_by_partner_id: None},
                    synchronize_session=False,
                )
                session.delete(partner)
            payment_ids = select(SubscriptionPayment.id).where(
                SubscriptionPayment.user_id == user_id
            )
            session.query(Commission).filter(
                Commission.payment_id.in_(payment_ids)
            ).delete(synchronize_session=False)
            session.query(SubscriptionPayment).filter(
                SubscriptionPayment.user_id == user_id
            ).delete(synchronize_session=False)
            session.delete(user)
            session.commit()


def calculate_commission_cents(amount_cents: int, rate: Decimal) -> int:
    if amount_cents < 0 or rate < Decimal("0"):
        raise ValueError("Amount and commission rate cannot be negative.")
    return int(
        (Decimal(amount_cents) * rate / Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )


def create_referral_code() -> str:
    return secrets.token_hex(5).upper()
