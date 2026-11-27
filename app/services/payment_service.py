from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import (
    AuditLog,
    LotteryNumber,
    NumberStatus,
    Payment,
    PaymentStatus,
    Submission,
    SubmissionNumber,
    SubmissionStatus,
)
from app.services.lottery_service import display_number, format_money, utc_now


class SoldConflict(Exception):
    def __init__(self, numbers: list[str]):
        self.numbers = numbers


class ApprovalAborted(Exception):
    pass


OPEN_REVIEW = (
    SubmissionStatus.PENDING_APPROVAL.value,
    SubmissionStatus.CONFLICT.value,
)


GROUP_INVITE_URL = "https://t.me/+gRvFJWUgCKxkNWJk"


def approval_customer_message(lottery_name: str, numbers: str, amount) -> str:
    return (
        "Your payment has been approved!\n\n"
        f"Lottery: {lottery_name} Numbers: {numbers} Amount: {format_money(amount)} ETB\n\n"
        "Thank you for participating!\n\n"
        f"Join our group: {GROUP_INVITE_URL}"
    )


def conflict_customer_message() -> str:
    return (
        "Your payment requires additional review.\n\n"
        "One or more selected numbers have already been purchased by another customer.\n\n"
        "Our administrator will contact you."
    )


def rejection_customer_message() -> str:
    return "Your payment was rejected. Our administrator will contact you."


def _conflict_message(numbers: list[LotteryNumber]) -> str:
    reasons = []
    for number in numbers:
        label = display_number(number.number)
        if number.status == NumberStatus.SOLD.value:
            reasons.append(f"{label} sold")
        else:
            reasons.append(f"{label} {number.status.lower()}")
    return "Conflict: " + ", ".join(reasons)


async def _load_submission(session: AsyncSession, submission_id: int, lock: bool) -> Submission | None:
    statement = select(Submission).where(Submission.id == submission_id)
    if lock:
        statement = statement.with_for_update()
    return await session.scalar(statement)


async def _current_decision(session: AsyncSession, submission_id: int) -> tuple[bool, str]:
    submission = await session.get(Submission, submission_id)
    if submission is None:
        return False, "Submission was not found."
    if submission.status == SubmissionStatus.APPROVED.value:
        return True, "This payment was already approved."
    if submission.status == SubmissionStatus.REJECTED.value:
        return False, "This payment was already rejected."
    if submission.status == SubmissionStatus.CONFLICT.value:
        return False, "This payment is already under review."
    return False, "This submission is not awaiting approval."


async def approve_payment(session: AsyncSession, submission_id: int, actor_id: int) -> tuple[bool, str]:
    """
    Approve a payment submission.

    Uses a single database transaction with row-level locking to prevent
    two simultaneous approvals from selling the same number.
    """
    async with session.begin():
        submission = await _load_submission(session, submission_id, lock=True)
        if submission is None:
            return False, "Submission was not found."

        payment = await session.scalar(
            select(Payment).where(Payment.submission_id == submission_id).with_for_update()
        )
        if payment is None:
            return False, "Payment was not found."

        if payment.status == PaymentStatus.APPROVED.value or submission.status == SubmissionStatus.APPROVED.value:
            return True, "This payment was already approved."
        if payment.status == PaymentStatus.REJECTED.value or submission.status == SubmissionStatus.REJECTED.value:
            return False, "This payment was already rejected."
        if submission.status not in OPEN_REVIEW:
            return False, "This submission is not awaiting approval."

        links = list((await session.execute(
            select(SubmissionNumber)
            .where(SubmissionNumber.submission_id == submission.id)
            .order_by(SubmissionNumber.lottery_number_id)
        )).scalars())
        number_ids = [item.lottery_number_id for item in links]
        if not number_ids:
            return False, "This submission has no numbers."

        numbers = list((await session.execute(
            select(LotteryNumber)
            .where(LotteryNumber.id.in_(number_ids))
            .with_for_update()
            .order_by(LotteryNumber.id)
        )).scalars())
        if len(numbers) != len(set(number_ids)):
            return False, "Some selected numbers no longer exist."

        unavailable = [number for number in numbers if number.status != NumberStatus.AVAILABLE.value]
        if unavailable:
            conflict_msg = _conflict_message(unavailable)
            if submission.status == SubmissionStatus.CONFLICT.value:
                return False, "This payment is already under review."
            # Mark the submission as CONFLICT using a conditional update (idempotent)
            result = await session.execute(
                update(Submission)
                .where(Submission.id == submission.id, Submission.status.in_(OPEN_REVIEW))
                .values(status=SubmissionStatus.CONFLICT.value, reviewed_at=utc_now())
                .returning(Submission.id)
            )
            if result.scalar_one_or_none() is None:
                # Another actor already changed the status — report current state
                await session.refresh(submission)
                return await _current_decision(session, submission_id)
            session.add(AuditLog(
                actor_telegram_id=actor_id,
                action="APPROVAL_CONFLICT",
                details=f"submission={submission_id} {conflict_msg}",
            ))
            return False, conflict_msg

        now = utc_now()
        # Try to atomically sell each number; fail fast if any is already taken
        for lottery_number in numbers:
            updated = await session.execute(
                update(LotteryNumber)
                .where(
                    LotteryNumber.id == lottery_number.id,
                    LotteryNumber.status == NumberStatus.AVAILABLE.value,
                )
                .values(
                    status=NumberStatus.SOLD.value,
                    sold_to_user_id=submission.user_id,
                    buyer_phone=submission.phone_number,
                    sold_at=now,
                )
                .returning(LotteryNumber.id)
            )
            if updated.scalar_one_or_none() is None:
                # Number was sold between our read and this update — mark conflict
                conflict_msg = f"Conflict: {display_number(lottery_number.number)} sold"
                await session.execute(
                    update(Submission)
                    .where(Submission.id == submission.id, Submission.status.in_(OPEN_REVIEW))
                    .values(status=SubmissionStatus.CONFLICT.value, reviewed_at=now)
                )
                session.add(AuditLog(
                    actor_telegram_id=actor_id,
                    action="APPROVAL_CONFLICT",
                    details=f"submission={submission_id} {conflict_msg}",
                ))
                return False, conflict_msg

        # All numbers sold — approve the submission and payment
        approved = await session.execute(
            update(Submission)
            .where(Submission.id == submission.id, Submission.status.in_(OPEN_REVIEW))
            .values(status=SubmissionStatus.APPROVED.value, reviewed_at=now)
            .returning(Submission.id)
        )
        if approved.scalar_one_or_none() is None:
            # Submission status changed concurrently — report current state
            await session.refresh(submission)
            return await _current_decision(session, submission_id)

        paid = await session.execute(
            update(Payment)
            .where(
                Payment.id == payment.id,
                Payment.status == PaymentStatus.PENDING_APPROVAL.value,
            )
            .values(status=PaymentStatus.APPROVED.value, approved_at=now)
            .returning(Payment.id)
        )
        if paid.scalar_one_or_none() is None:
            # Payment status changed concurrently
            await session.refresh(submission)
            return await _current_decision(session, submission_id)

        session.add(AuditLog(
            actor_telegram_id=actor_id,
            action="PAYMENT_APPROVED",
            details=f"submission={submission_id}",
        ))
        return True, "Payment approved."


async def reject_payment(session: AsyncSession, submission_id: int, actor_id: int) -> tuple[bool, str]:
    async with session.begin():
        submission = await _load_submission(session, submission_id, lock=True)
        if submission is None:
            return False, "Submission was not found."
        payment = await session.scalar(
            select(Payment).where(Payment.submission_id == submission_id).with_for_update()
        )
        if payment is None:
            return False, "Payment was not found."
        if payment.status == PaymentStatus.APPROVED.value or submission.status == SubmissionStatus.APPROVED.value:
            return False, "An approved payment cannot be rejected."
        if payment.status == PaymentStatus.REJECTED.value or submission.status == SubmissionStatus.REJECTED.value:
            return True, "This payment was already rejected."

        now = utc_now()
        rejected = await session.execute(
            update(Submission)
            .where(
                Submission.id == submission.id,
                Submission.status.in_((
                    SubmissionStatus.PENDING_PAYMENT.value,
                    SubmissionStatus.PENDING_APPROVAL.value,
                    SubmissionStatus.CONFLICT.value,
                )),
            )
            .values(status=SubmissionStatus.REJECTED.value, reviewed_at=now)
            .returning(Submission.id)
        )
        if rejected.scalar_one_or_none() is None:
            await session.refresh(submission)
            return await _current_decision(session, submission_id)
        await session.execute(
            update(Payment)
            .where(
                Payment.id == payment.id,
                Payment.status == PaymentStatus.PENDING_APPROVAL.value,
            )
            .values(status=PaymentStatus.REJECTED.value)
        )
        session.add(AuditLog(
            actor_telegram_id=actor_id,
            action="PAYMENT_REJECTED",
            details=f"submission={submission_id}",
        ))
        return True, "Payment rejected."
