"""initial schema

Revision ID: 20261126_1
Revises:
"""
from alembic import op
import sqlalchemy as sa

revision = "20261126_1"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("telegram_username", sa.String(100)),
        sa.Column("full_name", sa.String(255)),
        sa.Column("phone_number", sa.String(30)),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("telegram_id"),
    )
    op.create_index("ix_users_telegram_id", "users", ["telegram_id"])

    op.create_table("lotteries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("ticket_price", sa.Numeric(12, 2), nullable=False),
        sa.Column("start_number", sa.Integer(), nullable=False),
        sa.Column("end_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("opened_at", sa.DateTime()),
        sa.Column("closed_at", sa.DateTime()),
        sa.CheckConstraint("start_number <= end_number", name="ck_lottery_number_range"),
    )
    op.create_index("uq_one_open_lottery", "lotteries", ["status"], unique=True, postgresql_where=sa.text("status = 'OPEN'"))

    op.create_table("lottery_numbers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("lottery_id", sa.Integer(), sa.ForeignKey("lotteries.id", ondelete="CASCADE"), nullable=False),
        sa.Column("number", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("sold_to_user_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("sold_at", sa.DateTime()),
        sa.UniqueConstraint("lottery_id", "number", name="uq_lottery_number"),
    )
    op.create_index("ix_lottery_numbers_lottery_id", "lottery_numbers", ["lottery_id"])
    op.create_index("ix_lottery_numbers_number", "lottery_numbers", ["number"])

    op.create_table("submissions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reference", sa.String(32), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("lottery_id", sa.Integer(), sa.ForeignKey("lotteries.id"), nullable=False),
        sa.Column("phone_number", sa.String(30)),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("total_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("reviewed_at", sa.DateTime()),
        sa.UniqueConstraint("reference"),
    )
    op.create_index("ix_submissions_user_id", "submissions", ["user_id"])
    op.create_index("ix_submissions_lottery_id", "submissions", ["lottery_id"])

    op.create_table("submission_numbers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("submission_id", sa.Integer(), sa.ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lottery_number_id", sa.Integer(), sa.ForeignKey("lottery_numbers.id"), nullable=False),
        sa.UniqueConstraint("submission_id", "lottery_number_id", name="uq_submission_number"),
    )
    op.create_index("ix_submission_numbers_submission_id", "submission_numbers", ["submission_id"])
    op.create_index("ix_submission_numbers_lottery_number_id", "submission_numbers", ["lottery_number_id"])

    op.create_table("payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("submission_id", sa.Integer(), sa.ForeignKey("submissions.id"), nullable=False),
        sa.Column("payment_method", sa.String(100)),
        sa.Column("transaction_reference", sa.String(255)),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("receipt_file_id", sa.String(255), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("approved_at", sa.DateTime()),
        sa.UniqueConstraint("submission_id"),
    )
    op.create_index("ix_payments_submission_id", "payments", ["submission_id"])

    op.create_table("audit_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("actor_telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("details", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP")),
    )


def downgrade() -> None:
    op.drop_table("audit_logs")
    op.drop_table("payments")
    op.drop_table("submission_numbers")
    op.drop_table("submissions")
    op.drop_table("lottery_numbers")
    op.drop_table("lotteries")
    op.drop_table("users")
