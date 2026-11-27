import enum
import secrets
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class LotteryStatus(str, enum.Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"


class NumberStatus(str, enum.Enum):
    AVAILABLE = "AVAILABLE"
    SOLD = "SOLD"
    BLOCKED = "BLOCKED"


class SubmissionStatus(str, enum.Enum):
    PENDING_PAYMENT = "PENDING_PAYMENT"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CONFLICT = "CONFLICT"


class PaymentStatus(str, enum.Enum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_telegram_id: Mapped[int] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(String(100))
    details: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    telegram_username: Mapped[str | None] = mapped_column(String(100))
    full_name: Mapped[str | None] = mapped_column(String(255))
    phone_number: Mapped[str | None] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))

    submissions: Mapped[list["Submission"]] = relationship(back_populates="user")


class Lottery(Base):
    __tablename__ = "lotteries"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    ticket_price: Mapped[float] = mapped_column(Numeric(12, 2))
    start_number: Mapped[int] = mapped_column(Integer)
    end_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default=LotteryStatus.CLOSED.value)
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    opened_at: Mapped[datetime | None]
    closed_at: Mapped[datetime | None]

    numbers: Mapped[list["LotteryNumber"]] = relationship(back_populates="lottery")
    submissions: Mapped[list["Submission"]] = relationship(back_populates="lottery")

    __table_args__ = (
        CheckConstraint("start_number <= end_number", name="ck_lottery_number_range"),
        Index(
            "uq_one_open_lottery",
            "status",
            unique=True,
            postgresql_where=text("status = 'OPEN'"),
            sqlite_where=text("status = 'OPEN'"),
        ),
    )


class LotteryNumber(Base):
    __tablename__ = "lottery_numbers"

    id: Mapped[int] = mapped_column(primary_key=True)
    lottery_id: Mapped[int] = mapped_column(ForeignKey("lotteries.id", ondelete="CASCADE"), index=True)
    number: Mapped[str] = mapped_column(String(20), index=True)
    status: Mapped[str] = mapped_column(String(20), default=NumberStatus.AVAILABLE.value)
    sold_to_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    buyer_phone: Mapped[str | None] = mapped_column(String(30))
    sold_at: Mapped[datetime | None]

    lottery: Mapped["Lottery"] = relationship(back_populates="numbers")
    sold_to_user: Mapped["User | None"] = relationship(foreign_keys=[sold_to_user_id])
    submission_numbers: Mapped[list["SubmissionNumber"]] = relationship(back_populates="lottery_number")

    __table_args__ = (UniqueConstraint("lottery_id", "number", name="uq_lottery_number"),)


class Submission(Base):
    __tablename__ = "submissions"

    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(32), unique=True, default=lambda: secrets.token_hex(12))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    lottery_id: Mapped[int] = mapped_column(ForeignKey("lotteries.id"), index=True)
    phone_number: Mapped[str | None] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(30), default=SubmissionStatus.PENDING_PAYMENT.value)
    total_amount: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    reviewed_at: Mapped[datetime | None]

    user: Mapped["User"] = relationship(back_populates="submissions")
    lottery: Mapped["Lottery"] = relationship(back_populates="submissions")
    selected_numbers: Mapped[list["SubmissionNumber"]] = relationship(
        back_populates="submission", cascade="all, delete-orphan"
    )
    payment: Mapped["Payment | None"] = relationship(back_populates="submission", uselist=False)


class SubmissionNumber(Base):
    __tablename__ = "submission_numbers"

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("submissions.id", ondelete="CASCADE"), index=True)
    lottery_number_id: Mapped[int] = mapped_column(ForeignKey("lottery_numbers.id"), index=True)

    submission: Mapped["Submission"] = relationship(back_populates="selected_numbers")
    lottery_number: Mapped["LotteryNumber"] = relationship(back_populates="submission_numbers")

    __table_args__ = (UniqueConstraint("submission_id", "lottery_number_id", name="uq_submission_number"),)


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("submissions.id"), unique=True, index=True)
    payment_method: Mapped[str | None] = mapped_column(String(100))
    transaction_reference: Mapped[str | None] = mapped_column(String(255))
    amount: Mapped[float] = mapped_column(Numeric(12, 2))
    receipt_file_id: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(30), default=PaymentStatus.PENDING_APPROVAL.value)
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    approved_at: Mapped[datetime | None]

    submission: Mapped["Submission"] = relationship(back_populates="payment")
