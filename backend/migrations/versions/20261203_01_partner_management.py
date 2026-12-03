"""Add partner referrals, subscription commissions and payouts.

Revision ID: 20261203_01
"""

from alembic import op
from sqlalchemy import Column, Index, Integer, String, inspect

from app.db import Base, User

revision = "20261203_01"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)

    user_columns = {column["name"] for column in inspect(bind).get_columns("users")}
    if "role" not in user_columns:
        op.add_column(
            "users",
            Column(
                "role",
                String(20),
                nullable=False,
                server_default="user",
            ),
        )
    if "referred_by_partner_id" not in user_columns:
        op.add_column(
            "users",
            Column("referred_by_partner_id", Integer(), nullable=True),
        )
    Index("ix_users_referred_by_partner_id", User.referred_by_partner_id).create(
        bind, checkfirst=True
    )


def downgrade() -> None:
    bind = op.get_bind()
    for table_name in (
        "partner_commissions",
        "partner_payouts",
        "subscription_payments",
        "partners",
    ):
        if inspect(bind).has_table(table_name):
            op.drop_table(table_name)

    user_columns = {column["name"] for column in inspect(bind).get_columns("users")}
    if "referred_by_partner_id" in user_columns:
        op.drop_column("users", "referred_by_partner_id")
    if "role" in user_columns:
        op.drop_column("users", "role")
