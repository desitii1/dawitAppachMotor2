from datetime import UTC, datetime
from decimal import Decimal
from html import escape

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database.models import (
    AuditLog,
    Lottery,
    LotteryNumber,
    LotteryStatus,
    NumberStatus,
    Payment,
    PaymentStatus,
    Submission,
    SubmissionNumber,
    SubmissionStatus,
    User,
)

MAX_LOTTERY_NUMBERS = 10000


def utc_now() -> datetime:
    """Return naive UTC datetime compatible with TIMESTAMP WITHOUT TIME ZONE columns."""
    return datetime.now(UTC).replace(tzinfo=None)


def format_number(number: int, width: int) -> str:
    return str(number).zfill(width)


def display_number(number: str) -> str:
    return str(int(number)) if number.isdigit() else number


def format_money(amount) -> str:
    value = Decimal(str(amount)).quantize(Decimal("0.01"))
    text = f"{value:.2f}"
    return text[:-3] if text.endswith(".00") else text


def mask_phone(phone: str) -> str:
    phone = phone.strip()
    if len(phone) <= 2:
        return "xx"
    return phone[:-2] + "xx"


def customer_number_line(number: str, status: str, phone: str | None) -> str:
    label = display_number(number)
    if status == NumberStatus.SOLD.value:
        return f"{label}-{mask_phone(phone)}🔴" if phone else f"{label}-SOLD🔴"
    if status == NumberStatus.BLOCKED.value:
        return f"{label}-BLOCKED"
    return label


def number_width(lottery: Lottery) -> int:
    return max(len(str(lottery.start_number)), len(str(lottery.end_number)))


async def get_active_lottery(session: AsyncSession) -> Lottery | None:
    result = await session.execute(
        select(Lottery).where(Lottery.status == LotteryStatus.OPEN.value)
    )
    return result.scalar_one_or_none()


async def _audit(session: AsyncSession, actor_id: int | None, action: str, details: str) -> None:
    if actor_id is None:
        return
    session.add(AuditLog(actor_telegram_id=actor_id, action=action, details=details))


async def create_lottery(
    session: AsyncSession,
    name: str,
    ticket_price: Decimal,
    start_number: int,
    end_number: int,
    actor_id: int | None = None,
) -> Lottery:
    if not name.strip():
        raise ValueError("Lottery name is required.")
    if ticket_price <= 0:
        raise ValueError("Ticket price must be greater than zero.")
    if start_number < 0 or end_number < start_number:
        raise ValueError("The ending number must be greater than or equal to the starting number.")
    count = end_number - start_number + 1
    if count > MAX_LOTTERY_NUMBERS:
        raise ValueError(f"A lottery can contain at most {MAX_LOTTERY_NUMBERS} numbers.")

    now = utc_now()
    await session.execute(
        update(Lottery)
        .where(Lottery.status == LotteryStatus.OPEN.value)
        .values(status=LotteryStatus.CLOSED.value, closed_at=now)
    )
    lottery = Lottery(
        name=name.strip(),
        ticket_price=ticket_price,
        start_number=start_number,
        end_number=end_number,
        status=LotteryStatus.CLOSED.value,
    )
    session.add(lottery)
    await session.flush()

    width = number_width(lottery)
    session.add_all(
        LotteryNumber(
            lottery_id=lottery.id,
            number=format_number(value, width),
            status=NumberStatus.AVAILABLE.value,
        )
        for value in range(start_number, end_number + 1)
    )
    await _audit(session, actor_id, "LOTTERY_CREATED", f"lottery={lottery.id} name={lottery.name}")
    await session.commit()
    await session.refresh(lottery)
    return lottery


async def open_lottery(session: AsyncSession, lottery_id: int, actor_id: int | None = None) -> Lottery | None:
    lottery = await session.get(Lottery, lottery_id)
    if lottery is None:
        return None
    now = utc_now()
    await session.execute(
        update(Lottery)
        .where(Lottery.status == LotteryStatus.OPEN.value)
        .values(status=LotteryStatus.CLOSED.value, closed_at=now)
    )
    lottery.status = LotteryStatus.OPEN.value
    lottery.opened_at = now
    lottery.closed_at = None
    await _audit(session, actor_id, "LOTTERY_OPENED", f"lottery={lottery.id}")
    await session.commit()
    await session.refresh(lottery)
    return lottery


async def close_lottery(session: AsyncSession, actor_id: int | None = None) -> Lottery | None:
    lottery = await get_active_lottery(session)
    if lottery is None:
        return None
    lottery.status = LotteryStatus.CLOSED.value
    lottery.closed_at = utc_now()
    await _audit(session, actor_id, "LOTTERY_CLOSED", f"lottery={lottery.id}")
    await session.commit()
    await session.refresh(lottery)
    return lottery


async def lottery_counts(session: AsyncSession, lottery_id: int) -> dict[str, int]:
    rows = await session.execute(
        select(LotteryNumber.status, func.count())
        .where(LotteryNumber.lottery_id == lottery_id)
        .group_by(LotteryNumber.status)
    )
    counts = {status.value: 0 for status in NumberStatus}
    for status, count in rows:
        counts[status] = count
    return counts


async def find_lottery_number(session: AsyncSession, lottery: Lottery, raw_number: str) -> LotteryNumber | None:
    text = raw_number.strip()
    if not text.isdigit():
        return None
    stored = format_number(int(text), number_width(lottery))
    return await session.scalar(
        select(LotteryNumber)
        .where(LotteryNumber.lottery_id == lottery.id, LotteryNumber.number == stored)
        .options(selectinload(LotteryNumber.sold_to_user))
    )


async def number_payment_reference(session: AsyncSession, lottery_number_id: int) -> str | None:
    return await session.scalar(
        select(Submission.reference)
        .join(SubmissionNumber, SubmissionNumber.submission_id == Submission.id)
        .where(
            SubmissionNumber.lottery_number_id == lottery_number_id,
            Submission.status == SubmissionStatus.APPROVED.value,
        )
        .order_by(Submission.reviewed_at.desc())
        .limit(1)
    )


def buyer_phone_for(number: LotteryNumber) -> str | None:
    if number.buyer_phone:
        return number.buyer_phone
    if number.sold_to_user is not None and number.sold_to_user.phone_number:
        return number.sold_to_user.phone_number
    return None


async def render_customer_board(session: AsyncSession) -> str | None:
    lottery = await get_active_lottery(session)
    if lottery is None:
        return None
    result = await session.execute(
        select(LotteryNumber)
        .where(LotteryNumber.lottery_id == lottery.id)
        .options(selectinload(LotteryNumber.sold_to_user))
        .order_by(LotteryNumber.number)
    )
    lines = [
        f"<b>{escape(lottery.name)}</b>",
        f"Ticket price: {format_money(lottery.ticket_price)} ETB",
        "",
    ]
    for item in result.scalars():
        lines.append(customer_number_line(item.number, item.status, buyer_phone_for(item)))
    lines.append("")
    lines.append("Send the number or numbers you choose, separated by commas. You can send them again to add more.")
    return "\n".join(lines)


def chunk_text(text: str, limit: int = 3500) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        piece = line if not current else f"{current}\n{line}"
        if len(piece) > limit and current:
            chunks.append(current)
            current = line
        else:
            current = piece
    if current:
        chunks.append(current)
    return chunks or [text[:limit]]


async def numbers_by_status(session: AsyncSession, lottery: Lottery, status: str) -> list[LotteryNumber]:
    result = await session.execute(
        select(LotteryNumber)
        .where(LotteryNumber.lottery_id == lottery.id, LotteryNumber.status == status)
        .options(selectinload(LotteryNumber.sold_to_user))
        .order_by(LotteryNumber.number)
    )
    return list(result.scalars())


async def update_lottery_number(
    session: AsyncSession,
    lottery: Lottery,
    raw_number: str,
    status: str | None,
    phone: str | None,
    actor_id: int,
) -> tuple[bool, str]:
    number = await find_lottery_number(session, lottery, raw_number)
    if number is None:
        return False, "Number was not found in the open lottery."

    allowed = {item.value for item in NumberStatus}
    if status is not None and status not in allowed:
        return False, "Status must be AVAILABLE, SOLD, or BLOCKED."
    if phone is not None and phone.strip() == "":
        return False, "Phone number cannot be empty."
    cleaned_phone = phone.strip() if phone else None

    if status is None and cleaned_phone:
        if number.status != NumberStatus.SOLD.value:
            return False, "A buyer phone can only be saved on a sold number. Usage: /editnumber 025|0912345678|SOLD"
        number.buyer_phone = cleaned_phone
        owner = await session.scalar(select(User).where(User.phone_number == cleaned_phone))
        if owner is not None:
            number.sold_to_user_id = owner.id
    elif (status or number.status) == NumberStatus.AVAILABLE.value:
        number.status = NumberStatus.AVAILABLE.value
        number.sold_to_user_id = None
        number.sold_at = None
        number.buyer_phone = None
    elif (status or number.status) == NumberStatus.BLOCKED.value:
        if number.status == NumberStatus.SOLD.value and status == NumberStatus.BLOCKED.value:
            return False, "A sold number cannot be blocked."
        number.status = NumberStatus.BLOCKED.value
    else:
        if not (cleaned_phone or buyer_phone_for(number)):
            return False, "A sold number needs a phone number. Usage: /editnumber 025|0912345678|SOLD"
        number.status = NumberStatus.SOLD.value
        number.sold_at = number.sold_at or utc_now()
        if cleaned_phone:
            number.buyer_phone = cleaned_phone
            owner = await session.scalar(select(User).where(User.phone_number == cleaned_phone))
            if owner is not None:
                number.sold_to_user_id = owner.id

    await _audit(
        session,
        actor_id,
        "NUMBER_UPDATED",
        f"number={number.number} status={number.status} phone={number.buyer_phone or ''}",
    )
    await session.commit()
    return True, f"Updated {display_number(number.number)} to {number.status}."


async def set_number_blocked(session: AsyncSession, lottery_number_id: int, blocked: bool, actor_id: int) -> tuple[bool, str]:
    number = await session.get(LotteryNumber, lottery_number_id)
    if number is None:
        return False, "Number was not found."
    if blocked:
        if number.status == NumberStatus.SOLD.value:
            return False, "A sold number cannot be blocked. Reject or edit it first."
        number.status = NumberStatus.BLOCKED.value
        action = "NUMBER_BLOCKED"
        message = f"Blocked {display_number(number.number)}."
    else:
        if number.status != NumberStatus.BLOCKED.value:
            return False, "Only a blocked number can be released."
        number.status = NumberStatus.AVAILABLE.value
        action = "NUMBER_RELEASED"
        message = f"Released {display_number(number.number)}."
    await _audit(session, actor_id, action, f"number={number.number}")
    await session.commit()
    return True, message


async def sales_report(session: AsyncSession, lottery: Lottery) -> str:
    counts = await lottery_counts(session, lottery.id)
    approved_amount = await session.scalar(
        select(func.coalesce(func.sum(Payment.amount), 0))
        .join(Submission, Submission.id == Payment.submission_id)
        .where(
            Submission.lottery_id == lottery.id,
            Payment.status == PaymentStatus.APPROVED.value,
        )
    )
    status_rows = await session.execute(
        select(Submission.status, func.count())
        .where(Submission.lottery_id == lottery.id)
        .group_by(Submission.status)
    )
    submission_counts = {status.value: 0 for status in SubmissionStatus}
    for status, count in status_rows:
        submission_counts[status] = count
    return (
        f"<b>{escape(lottery.name)}</b>\n"
        f"Status: {lottery.status}\n"
        f"Ticket price: {format_money(lottery.ticket_price)} ETB\n"
        f"Available: {counts[NumberStatus.AVAILABLE.value]}\n"
        f"Sold: {counts[NumberStatus.SOLD.value]}\n"
        f"Blocked: {counts[NumberStatus.BLOCKED.value]}\n"
        f"Approved amount: {format_money(approved_amount or 0)} ETB\n"
        f"Pending approval: {submission_counts[SubmissionStatus.PENDING_APPROVAL.value]}\n"
        f"Conflicts: {submission_counts[SubmissionStatus.CONFLICT.value]}\n"
        f"Rejected: {submission_counts[SubmissionStatus.REJECTED.value]}\n"
        f"Approved submissions: {submission_counts[SubmissionStatus.APPROVED.value]}"
    )
