import re
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database.models import (
    LotteryNumber,
    NumberStatus,
    Submission,
    SubmissionNumber,
    SubmissionStatus,
    User,
)
from app.services.lottery_service import display_number, format_money, format_number, get_active_lottery, number_width


PHONE_RE = re.compile(r"^\+?[0-9]{7,15}$")


def valid_phone(phone: str) -> bool:
    return bool(PHONE_RE.fullmatch(phone.strip()))


def is_number_selection(text: str, start_number: int, end_number: int) -> bool:
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if not parts:
        return False
    for item in parts:
        if not item.isdigit():
            return False
        value = int(item)
        if value < start_number or value > end_number:
            return False
    return True


async def get_or_create_user(session: AsyncSession, telegram_id: int, username: str | None, full_name: str | None) -> User:
    result = await session.execute(select(User).where(User.telegram_id == telegram_id))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(telegram_id=telegram_id, telegram_username=username, full_name=full_name)
        session.add(user)
        await session.commit()
        await session.refresh(user)
    else:
        user.telegram_username = username
        user.full_name = full_name
        await session.commit()
    return user


def _submission_loader():
    return (
        selectinload(Submission.selected_numbers).selectinload(SubmissionNumber.lottery_number),
        selectinload(Submission.user),
        selectinload(Submission.lottery),
    )


async def get_pending_submission(session: AsyncSession, user_id: int) -> Submission | None:
    result = await session.execute(
        select(Submission)
        .where(
            Submission.user_id == user_id,
            Submission.status == SubmissionStatus.PENDING_PAYMENT.value,
        )
        .options(*_submission_loader())
        .order_by(Submission.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def get_latest_submission(session: AsyncSession, user_id: int) -> Submission | None:
    result = await session.execute(
        select(Submission)
        .where(Submission.user_id == user_id)
        .options(*_submission_loader())
        .order_by(Submission.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def create_number_submission(
    session: AsyncSession,
    user: User,
    number_text: str,
) -> tuple[Submission | None, str]:
    lottery = await get_active_lottery(session)
    if lottery is None or lottery.status != "OPEN":
        return None, "በአሁኑ ጊዜ ክፍት እጣ የለም።"

    width = number_width(lottery)
    requested = [part.strip() for part in number_text.split(",") if part.strip()]
    if not requested:
        return None, "ቁጥሮችን በኮማ ለይተው ይላኩ (ምሳሌ: 25, 31)"

    normalized: list[str] = []
    for item in requested:
        if not item.isdigit():
            return None, f"'{item}' ትክክለኛ ቁጥር አይደለም።"
        value = int(item)
        if value < lottery.start_number or value > lottery.end_number:
            return None, f"ቁጥር {display_number(format_number(value, width))} በዚህ እጣ ውስጥ የለም።"
        normalized.append(format_number(value, width))
    if len(set(normalized)) != len(normalized):
        return None, "ተመሳሳይ ቁጥር አይድገሙ።"

    pending = await get_pending_submission(session, user.id)
    if pending is not None and pending.lottery_id == lottery.id:
        submission = pending
        existing_ids = {item.lottery_number_id for item in submission.selected_numbers}
        existing_labels = [item.lottery_number.number for item in submission.selected_numbers]
    else:
        submission = None
        existing_ids = set()
        existing_labels = []

    # --- Validate all selected numbers exist and are available BEFORE writing ---
    chosen: list[tuple[int, str]] = []
    for value in normalized:
        result = await session.execute(
            select(LotteryNumber).where(
                LotteryNumber.lottery_id == lottery.id,
                LotteryNumber.number == value,
            )
        )
        lottery_number = result.scalar_one_or_none()
        if lottery_number is None:
            return None, f"ቁጥር {display_number(value)} በዚህ እጣ ውስጥ የለም።"
        if lottery_number.status != NumberStatus.AVAILABLE.value:
            return None, f"ቁጥር {display_number(value)} ተይዟል።"
        if lottery_number.id in existing_ids:
            return None, (
                f"ቁጥር {display_number(value)} ቀድመው መርጠውታል። "
                "ሌላ ቁጥር ወይም ስልክዎን ይላኩ።"
            )
        chosen.append((lottery_number.id, lottery_number.number))
        existing_ids.add(lottery_number.id)

    # --- All valid: create submission if needed, then add number links ---
    if submission is None:
        submission = Submission(
            user_id=user.id,
            lottery_id=lottery.id,
            status=SubmissionStatus.PENDING_PAYMENT.value,
            total_amount=Decimal("0"),
        )
        session.add(submission)
        await session.flush()

    for number_id, _label in chosen:
        session.add(SubmissionNumber(submission_id=submission.id, lottery_number_id=number_id))

    labels = existing_labels + [label for _number_id, label in chosen]
    labels = sorted(set(labels))
    submission.total_amount = Decimal(str(lottery.ticket_price)) * len(labels)
    await session.commit()
    shown = ", ".join(display_number(label) for label in labels)
    return submission, f"የተመረጡ: {shown}\nጠቅላላ: {format_money(submission.total_amount)} ብር"



def save_phone(submission: Submission, user: User, phone: str) -> str | None:
    cleaned = phone.strip()
    if not valid_phone(cleaned):
        return "ትክክለኛ ስልክ ቁጥር ይላኩ (ምሳሌ: 0912345678)።"
    submission.phone_number = cleaned
    user.phone_number = cleaned
    return None
