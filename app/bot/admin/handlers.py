import asyncio
import logging
from decimal import Decimal, InvalidOperation
from html import escape

from aiogram import F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app.bot.setup import bot
from app.config import settings
from app.database.connection import SessionFactory
from app.database.models import (
    Lottery,
    LotteryNumber,
    NumberStatus,
    Submission,
    SubmissionNumber,
    SubmissionStatus,
    User,
)
from app.services.lottery_service import (
    buyer_phone_for,
    chunk_text,
    close_lottery,
    create_lottery,
    display_number,
    find_lottery_number,
    format_money,
    get_active_lottery,
    number_payment_reference,
    numbers_by_status,
    open_lottery,
    render_customer_board,
    sales_report,
    set_number_blocked,
    update_lottery_number,
)
from app.services.payment_service import (
    approval_customer_message,
    approve_payment,
    conflict_customer_message,
    reject_payment,
    rejection_customer_message,
)

logger = logging.getLogger(__name__)
router = Router(name="admin")

MEMBER_STATUSES = {
    ChatMemberStatus.CREATOR,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.RESTRICTED,
}


async def is_authorized(message_or_callback) -> bool:
    if isinstance(message_or_callback, CallbackQuery):
        if message_or_callback.message is None or message_or_callback.from_user is None:
            return False
        chat = message_or_callback.message.chat
        user = message_or_callback.from_user
    else:
        chat = message_or_callback.chat
        user = message_or_callback.from_user
    if user is None or chat.id != settings.admin_group_id:
        return False
    if user.id == settings.owner_telegram_id:
        return True
    try:
        member = await bot.get_chat_member(chat.id, user.id)
    except Exception:
        logger.exception("Could not verify administrator membership")
        return False
    return member.status in MEMBER_STATUSES


def _submission_text(submission: Submission) -> str:
    numbers = ", ".join(display_number(item.lottery_number.number) for item in submission.selected_numbers)
    return (
        f"<b>{escape(submission.reference)}</b>\n"
        f"Status: {submission.status}\n"
        f"Customer: {escape(submission.user.full_name or 'Unknown')}\n"
        f"Phone: {escape(submission.phone_number or '-')}\n"
        f"Numbers: {escape(numbers)}\n"
        f"Amount: {format_money(submission.total_amount)} ETB"
    )


async def _load_submission(session, submission_id: int) -> Submission | None:
    return await session.scalar(
        select(Submission)
        .where(Submission.id == submission_id)
        .options(
            selectinload(Submission.user),
            selectinload(Submission.lottery),
            selectinload(Submission.selected_numbers).selectinload(SubmissionNumber.lottery_number),
        )
    )


async def _notify(telegram_id: int, text: str) -> None:
    try:
        await bot.send_message(telegram_id, text)
    except Exception:
        logger.exception("Could not notify customer %s", telegram_id)


async def _update_admin_message(callback: CallbackQuery, summary: str) -> None:
    if callback.message is None:
        return
    base = callback.message.caption or callback.message.text or ""
    text = base if summary in base else f"{base}\n\n{summary}"
    text = text[:1024]
    try:
        if callback.message.photo or callback.message.document:
            await callback.message.edit_caption(caption=text, reply_markup=None)
        else:
            await callback.message.edit_text(text, reply_markup=None)
    except Exception:
        logger.exception("Could not update the administrator message")


@router.message(Command("dashboard"))
async def dashboard(message: Message) -> None:
    if not await is_authorized(message):
        return
    async with SessionFactory() as session:
        lottery = await get_active_lottery(session)
        if lottery is None:
            await message.answer("There is no open lottery. Use /newlottery to create one.")
            return
        text = await sales_report(session, lottery)
    await message.answer("<b>Lottery dashboard</b>\n" + text)


@router.message(Command("newlottery"))
async def new_lottery(message: Message) -> None:
    if not await is_authorized(message):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Usage: /newlottery Name|50|1|100")
        return
    try:
        name, price, start, end = [value.strip() for value in parts[1].split("|")]
        async with SessionFactory() as session:
            lottery = await create_lottery(
                session,
                name,
                Decimal(price),
                int(start),
                int(end),
                actor_id=message.from_user.id if message.from_user else None,
            )
    except (ValueError, InvalidOperation):
        await message.answer("Invalid lottery format. Usage: /newlottery Name|50|1|100")
        return
    except Exception:
        logger.exception("Could not create lottery")
        await message.answer("The lottery could not be created. Check that no other lottery is being opened.")
        return
    await message.answer(f"Created lottery '{lottery.name}'. Use /open {lottery.id} to open sales.")


@router.message(Command("lottery"))
async def lottery_info(message: Message) -> None:
    if not await is_authorized(message):
        return
    async with SessionFactory() as session:
        lottery = await get_active_lottery(session)
        if lottery is None:
            await message.answer("There is no open lottery.")
            return
        text = (
            f"<b>{escape(lottery.name)}</b>\n"
            f"Status: {lottery.status}\n"
            f"Ticket price: {format_money(lottery.ticket_price)} ETB\n"
            f"Range: {lottery.start_number}-{lottery.end_number}"
        )
    await message.answer(text)


@router.message(Command("open"))
async def open_lottery_command(message: Message) -> None:
    if not await is_authorized(message):
        return
    parts = (message.text or "").split()
    actor_id = message.from_user.id if message.from_user else None
    try:
        async with SessionFactory() as session:
            if len(parts) == 2:
                lottery = await open_lottery(session, int(parts[1]), actor_id=actor_id)
            else:
                lottery = await get_active_lottery(session)
                if lottery is None:
                    newest = await session.scalar(select(Lottery).order_by(Lottery.id.desc()).limit(1))
                    lottery = await open_lottery(session, newest.id, actor_id=actor_id) if newest else None
    except ValueError:
        await message.answer("Usage: /open [lottery id]")
        return
    await message.answer(f"Lottery opened: {lottery.name}" if lottery else "Lottery not found.")


@router.message(Command("close"))
async def close_lottery_command(message: Message) -> None:
    if not await is_authorized(message):
        return
    async with SessionFactory() as session:
        lottery = await close_lottery(session, actor_id=message.from_user.id if message.from_user else None)
    await message.answer("Lottery closed." if lottery else "There is no open lottery.")


@router.message(Command("payments"))
async def pending_payments(message: Message) -> None:
    if not await is_authorized(message):
        return
    async with SessionFactory() as session:
        result = await session.execute(
            select(Submission)
            .where(Submission.status.in_([
                SubmissionStatus.PENDING_APPROVAL.value,
                SubmissionStatus.CONFLICT.value,
            ]))
            .options(
                selectinload(Submission.selected_numbers).selectinload(SubmissionNumber.lottery_number),
                selectinload(Submission.user),
            )
            .order_by(Submission.id)
        )
        submissions = list(result.scalars())
    if not submissions:
        await message.answer("No pending payments.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"{item.status}: {item.reference} - {format_money(item.total_amount)} ETB",
            callback_data=f"viewpayment:{item.id}",
        )]
        for item in submissions[:40]
    ])
    await message.answer("Pending payments:", reply_markup=keyboard)


@router.message(Command("numbers"))
async def number_options(message: Message) -> None:
    if not await is_authorized(message):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2:
        async with SessionFactory() as session:
            lottery = await get_active_lottery(session)
            if lottery is None:
                await message.answer("There is no open lottery.")
                return
            number = await find_lottery_number(session, lottery, parts[1])
            if number is None:
                await message.answer("Number was not found in the open lottery.")
                return
            reference = await number_payment_reference(session, number.id)
            phone = buyer_phone_for(number) or "-"
            text = (
                f"Number {display_number(number.number)}\n"
                f"Status: {number.status}\n"
                f"Phone: {phone}\n"
                f"Payment reference: {reference or '-'}"
            )
            buttons = []
            if number.status == NumberStatus.AVAILABLE.value:
                buttons.append(InlineKeyboardButton(text="Block", callback_data=f"block:{number.id}"))
            elif number.status == NumberStatus.BLOCKED.value:
                buttons.append(InlineKeyboardButton(text="Release", callback_data=f"release:{number.id}"))
        markup = InlineKeyboardMarkup(inline_keyboard=[buttons]) if buttons else None
        await message.answer(text, reply_markup=markup)
        return

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="View all numbers", callback_data="numbers:all"),
        ],
        [
            InlineKeyboardButton(text="View sold numbers", callback_data="numbers:sold"),
            InlineKeyboardButton(text="View available numbers", callback_data="numbers:available"),
        ],
    ])
    await message.answer(
        "Number management:\n"
        "Search with /numbers 25\n"
        "Edit with /editnumber 25|0912345678|SOLD\n"
        "Statuses: AVAILABLE, SOLD, BLOCKED",
        reply_markup=keyboard,
    )


@router.message(Command("editnumber"))
async def edit_number(message: Message) -> None:
    if not await is_authorized(message):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Usage: /editnumber 25|0912345678|SOLD")
        return
    fields = [value.strip() for value in parts[1].split("|")]
    if len(fields) not in (2, 3):
        await message.answer("Usage: /editnumber 25|AVAILABLE or /editnumber 25|0912345678|SOLD")
        return
    raw_number = fields[0]
    phone = None
    status = None
    if len(fields) == 2:
        if fields[1].upper() in {item.value for item in NumberStatus}:
            status = fields[1].upper()
        else:
            phone = fields[1]
    else:
        phone, status = fields[1], fields[2].upper()
    async with SessionFactory() as session:
        lottery = await get_active_lottery(session)
        if lottery is None:
            await message.answer("There is no open lottery.")
            return
        _ok, text = await update_lottery_number(
            session,
            lottery,
            raw_number,
            status,
            phone,
            message.from_user.id,
        )
    await message.answer(text)


@router.message(Command("customers"))
async def customers(message: Message) -> None:
    if not await is_authorized(message):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Usage: /customers <phone or submission reference>")
        return
    query = parts[1].strip()
    async with SessionFactory() as session:
        result = await session.execute(
            select(Submission)
            .join(User, User.id == Submission.user_id)
            .where(or_(
                Submission.reference == query,
                Submission.phone_number.contains(query),
                User.phone_number.contains(query),
                User.full_name.contains(query),
            ))
            .options(
                selectinload(Submission.user),
                selectinload(Submission.selected_numbers).selectinload(SubmissionNumber.lottery_number),
            )
            .order_by(Submission.id.desc())
            .limit(10)
        )
        found = list(result.scalars())
    if not found:
        await message.answer("No matching customer submissions.")
        return
    await message.answer("\n\n".join(_submission_text(item) for item in found))


@router.message(Command("reports"))
async def reports(message: Message) -> None:
    if not await is_authorized(message):
        return
    async with SessionFactory() as session:
        lottery = await get_active_lottery(session)
        if lottery is None:
            lottery = await session.scalar(select(Lottery).order_by(Lottery.id.desc()).limit(1))
        if lottery is None:
            await message.answer("There are no lotteries yet.")
            return
        text = await sales_report(session, lottery)
    await message.answer("<b>Sales report</b>\n" + text)


@router.message(Command("help"))
async def help_command(message: Message) -> None:
    if not await is_authorized(message):
        return
    await message.answer(
        "/dashboard\n"
        "/newlottery Name|50|1|100\n"
        "/lottery\n"
        "/open [id]\n"
        "/close\n"
        "/numbers\n"
        "/numbers 25\n"
        "/editnumber 25|0912345678|SOLD\n"
        "/payments\n"
        "/customers 0912345678\n"
        "/reports\n"
        "/help"
    )


@router.callback_query(F.data.startswith((
    "approve:", "reject:", "customer:", "viewpayment:", "numbers:", "block:", "release:",
)))
async def handle_admin_callback(callback: CallbackQuery) -> None:
    if not await is_authorized(callback):
        await callback.answer("Unauthorized.", show_alert=True)
        return
    if callback.data is None or callback.from_user is None:
        await callback.answer("Invalid action.", show_alert=True)
        return

    action, raw_id = callback.data.split(":", 1)
    if action == "numbers":
        await _show_numbers(callback, raw_id)
        return
    if action == "customer":
        await _show_customer(callback, raw_id)
        return
    if action == "viewpayment":
        await _show_payment(callback, raw_id)
        return
    if action in ("block", "release"):
        await _block_or_release(callback, action, raw_id)
        return
    await _review_payment(callback, action, raw_id)


async def _show_numbers(callback: CallbackQuery, status_name: str) -> None:
    async with SessionFactory() as session:
        lottery = await get_active_lottery(session)
        if lottery is None:
            await callback.answer("There is no open lottery.", show_alert=True)
            return
        if status_name == "all":
            result = await session.execute(
                select(LotteryNumber)
                .where(LotteryNumber.lottery_id == lottery.id)
                .options(selectinload(LotteryNumber.sold_to_user))
                .order_by(LotteryNumber.number)
            )
            lines = []
            for item in result.scalars():
                label = display_number(item.number)
                if item.status == NumberStatus.SOLD.value:
                    lines.append(f"{label}-{buyer_phone_for(item) or 'unknown'}🔴")
                elif item.status == NumberStatus.BLOCKED.value:
                    lines.append(f"{label}-BLOCKED")
                else:
                    lines.append(label)
            header = f"{escape(lottery.name)} numbers"
        else:
            status = NumberStatus.SOLD.value if status_name == "sold" else NumberStatus.AVAILABLE.value
            numbers = await numbers_by_status(session, lottery, status)
            if status == NumberStatus.SOLD.value:
                lines = [
                    f"{display_number(item.number)}-{buyer_phone_for(item) or 'unknown'}🔴"
                    for item in numbers
                ]
            else:
                lines = [display_number(item.number) for item in numbers]
            header = f"{status} numbers"
    await callback.answer()
    text = f"{header}\n" + ("\n".join(lines) if lines else "None")
    parts = chunk_text(text)
    for index, part in enumerate(parts):
        await callback.message.answer(part)
        if index + 1 < len(parts):
            await asyncio.sleep(0.2)


async def _show_customer(callback: CallbackQuery, raw_id: str) -> None:
    try:
        user_id = int(raw_id)
    except ValueError:
        await callback.answer("Invalid customer.", show_alert=True)
        return
    async with SessionFactory() as session:
        user = await session.get(User, user_id)
        if user is None:
            await callback.answer("Customer was not found.", show_alert=True)
            return
        result = await session.execute(
            select(Submission)
            .where(Submission.user_id == user.id)
            .options(selectinload(Submission.selected_numbers).selectinload(SubmissionNumber.lottery_number))
            .order_by(Submission.id.desc())
            .limit(5)
        )
        submissions = list(result.scalars())
        lines = [
            f"<b>{escape(user.full_name or 'Unknown')}</b>",
            f"Telegram ID: {user.telegram_id}",
            f"Phone: {escape(user.phone_number or '-')}",
            "",
        ]
        for item in submissions:
            numbers = ", ".join(display_number(number.lottery_number.number) for number in item.selected_numbers)
            lines.append(f"{item.reference}: {item.status} {numbers} {format_money(item.total_amount)} ETB")
    await callback.answer()
    await callback.message.answer("\n".join(lines) or "No submissions.")


async def _show_payment(callback: CallbackQuery, raw_id: str) -> None:
    try:
        submission_id = int(raw_id)
    except ValueError:
        await callback.answer("Invalid payment.", show_alert=True)
        return
    async with SessionFactory() as session:
        submission = await _load_submission(session, submission_id)
    if submission is None:
        await callback.answer("Payment was not found.", show_alert=True)
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="APPROVE PAYMENT", callback_data=f"approve:{submission.id}"),
        InlineKeyboardButton(text="REJECT PAYMENT", callback_data=f"reject:{submission.id}"),
    ]])
    await callback.answer()
    await callback.message.answer(_submission_text(submission), reply_markup=keyboard)


async def _block_or_release(callback: CallbackQuery, action: str, raw_id: str) -> None:
    try:
        number_id = int(raw_id)
    except ValueError:
        await callback.answer("Invalid number.", show_alert=True)
        return
    async with SessionFactory() as session:
        _ok, text = await set_number_blocked(session, number_id, action == "block", callback.from_user.id)
    await callback.answer(text, show_alert=True)


async def _review_payment(callback: CallbackQuery, action: str, raw_id: str) -> None:
    try:
        submission_id = int(raw_id)
    except ValueError:
        await callback.answer("Invalid submission.", show_alert=True)
        return

    board_parts: list[str] = []
    async with SessionFactory() as session:
        if action == "approve":
            success, text = await approve_payment(session, submission_id, callback.from_user.id)
            if text == "Payment approved.":
                board = await render_customer_board(session)
                if board:
                    board_parts = chunk_text(board)
        else:
            success, text = await reject_payment(session, submission_id, callback.from_user.id)
        submission = await _load_submission(session, submission_id)

    await callback.answer(text, show_alert=True)
    if text in ("Payment approved.", "Payment rejected.") or text.startswith("Conflict:"):
        await _update_admin_message(callback, text)

    if submission is None or submission.user is None:
        return
    numbers = ", ".join(display_number(item.lottery_number.number) for item in submission.selected_numbers)
    if action == "approve" and text == "Payment approved.":
        await _notify(
            submission.user.telegram_id,
            approval_customer_message(submission.lottery.name, numbers, submission.total_amount),
        )
        for index, part in enumerate(board_parts):
            await _notify(submission.user.telegram_id, part)
            if index + 1 < len(board_parts):
                await asyncio.sleep(0.2)
    elif action == "approve" and text.startswith("Conflict:"):
        await _notify(submission.user.telegram_id, conflict_customer_message())
    elif action == "reject" and success and text == "Payment rejected.":
        await _notify(submission.user.telegram_id, rejection_customer_message())
