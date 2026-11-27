import asyncio
import logging
from html import escape

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.bot.setup import bot
from app.config import settings
from app.database.connection import SessionFactory
from app.database.models import Payment, PaymentStatus, Submission, SubmissionNumber, SubmissionStatus
from app.services.lottery_service import chunk_text, display_number, get_active_lottery, render_customer_board
from app.services.submission_service import (
    create_number_submission,
    get_latest_submission,
    get_or_create_user,
    get_pending_submission,
    is_number_selection,
    save_phone,
)

logger = logging.getLogger(__name__)
GROUP_INVITE_URL = "https://t.me/+gRvFJWUgCKxkNWJk"
router = Router(name="customer")
router.message.filter(F.chat.type == ChatType.PRIVATE)


async def _send_board(message: Message, session, *, include_welcome: bool = True) -> None:
    board = await render_customer_board(session)
    if board is None:
        text = "Welcome to Dawit Appach Motor.\n\nThere is no open lottery at the moment." if include_welcome else "There is no open lottery at the moment."
    elif include_welcome:
        text = "Welcome to Dawit Appach Motor.\n\n" + board
    else:
        text = board
    parts = chunk_text(text)
    for index, part in enumerate(parts):
        await message.answer(part)
        if index + 1 < len(parts):
            await asyncio.sleep(0.2)


@router.message(CommandStart())
async def start(message: Message) -> None:
    if message.from_user is None:
        return
    await message.answer(
        f"Join our group for updates and announcements:\n{GROUP_INVITE_URL}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Join Group", url=GROUP_INVITE_URL),
        ]]),
    )
    async with SessionFactory() as session:
        await get_or_create_user(
            session,
            message.from_user.id,
            message.from_user.username,
            message.from_user.full_name,
        )
        await _send_board(message, session)


@router.message(F.contact)
async def handle_contact(message: Message) -> None:
    if message.from_user is None or message.contact is None:
        return
    async with SessionFactory() as session:
        user = await get_or_create_user(
            session,
            message.from_user.id,
            message.from_user.username,
            message.from_user.full_name,
        )
        pending = await get_pending_submission(session, user.id)
        if pending is None or pending.phone_number:
            await message.answer("Please select a number first." if pending is None else "Phone number saved. Please send your payment receipt screenshot or document.")
            return
        error = save_phone(pending, user, message.contact.phone_number)
        if error:
            await message.answer("Invalid phone number. Please share a valid Telegram contact.")
            return
        await session.commit()
    await message.answer("Phone number saved. Please send your payment receipt screenshot or document.")


@router.message(F.text & ~F.text.startswith("/"))
async def handle_customer_text(message: Message) -> None:
    if message.from_user is None or message.text is None:
        return
    text = message.text.strip()
    async with SessionFactory() as session:
        user = await get_or_create_user(
            session,
            message.from_user.id,
            message.from_user.username,
            message.from_user.full_name,
        )
        pending = await get_pending_submission(session, user.id)
        if pending is not None and pending.phone_number:
            await message.answer(
                "A payment submission is already in progress. Please send your receipt screenshot or document."
            )
            return

        lottery = await get_active_lottery(session)
        if lottery is not None and is_number_selection(text, lottery.start_number, lottery.end_number):
            submission, result_text = await create_number_submission(session, user, text)
            await message.answer(
                result_text if submission is None else result_text + "\n\nPlease share or send your phone number."
            )
            await _send_board(message, session, include_welcome=False)
            return

        if pending is not None and pending.phone_number is None:
            error = save_phone(pending, user, text)
            if error:
                await message.answer(error)
                return
            await session.commit()
            await message.answer("Phone number saved. Now send your payment receipt screenshot or document.")
            return

        _submission, result_text = await create_number_submission(session, user, text)
        await message.answer(result_text)


@router.message(F.photo | F.document)
async def handle_receipt(message: Message) -> None:
    if message.from_user is None:
        return
    async with SessionFactory() as session:
        user = await get_or_create_user(
            session,
            message.from_user.id,
            message.from_user.username,
            message.from_user.full_name,
        )
        pending = await get_pending_submission(session, user.id)
        if pending is None:
            latest = await get_latest_submission(session, user.id)
            if latest is not None and latest.status == SubmissionStatus.PENDING_APPROVAL.value:
                await message.answer("You have already submitted payment for this request.")
                return
            await message.answer("Please select numbers first.")
            return
        if pending.phone_number is None:
            await message.answer("Please send your phone number before the payment receipt.")
            return

        existing = await session.scalar(select(Payment).where(Payment.submission_id == pending.id))
        if existing is not None:
            await message.answer("You have already submitted payment for this request.")
            return

        file_id = message.photo[-1].file_id if message.photo else message.document.file_id
        payment = Payment(
            submission_id=pending.id,
            payment_method="Telegram receipt",
            amount=pending.total_amount,
            receipt_file_id=file_id,
            status=PaymentStatus.PENDING_APPROVAL.value,
        )
        pending.status = SubmissionStatus.PENDING_APPROVAL.value
        session.add(payment)
        await session.commit()

        pending = await session.scalar(
            select(Submission)
            .where(Submission.id == pending.id)
            .options(
                selectinload(Submission.user),
                selectinload(Submission.selected_numbers).selectinload(SubmissionNumber.lottery_number),
            )
        )
        numbers = ", ".join(display_number(item.lottery_number.number) for item in pending.selected_numbers)
        customer_name = escape(pending.user.full_name or "Unknown")
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="APPROVE PAYMENT", callback_data=f"approve:{pending.id}"),
            InlineKeyboardButton(text="REJECT PAYMENT", callback_data=f"reject:{pending.id}"),
        ], [
            InlineKeyboardButton(text="VIEW CUSTOMER", callback_data=f"customer:{user.id}"),
        ]])
        caption = (
            f"<b>NEW PAYMENT - {escape(pending.reference)}</b>\n"
            f"Customer: {customer_name}\n"
            f"Phone: {escape(pending.phone_number or '')}\n"
            f"Numbers: {escape(numbers)}\n"
            f"Amount: {pending.total_amount} ETB"
        )
        submission_id = pending.id

    await message.answer("Payment submitted successfully. It is awaiting administrator verification.")
    try:
        if message.photo:
            await bot.send_photo(
                chat_id=settings.admin_group_id,
                photo=file_id,
                caption=caption,
                reply_markup=keyboard,
            )
        else:
            await bot.send_document(
                chat_id=settings.admin_group_id,
                document=file_id,
                caption=caption,
                reply_markup=keyboard,
            )
    except Exception:
        logger.exception("Could not forward payment %s to the administrator group", submission_id)
