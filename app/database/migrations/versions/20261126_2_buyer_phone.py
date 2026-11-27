"""store the buyer phone on each sold number

Revision ID: 20261126_2
Revises: 20261126_1
"""
from alembic import op
import sqlalchemy as sa

revision = "20261126_2"
down_revision = "20261126_1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("lottery_numbers", sa.Column("buyer_phone", sa.String(30)))


def downgrade() -> None:
    op.drop_column("lottery_numbers", "buyer_phone")
