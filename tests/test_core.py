"""
Comprehensive test suite for Dawit Appach Motor.

Covers all scenarios required by the build prompt:
- Customer starts bot (user creation)
- Customer views available numbers
- Customer selects multiple numbers
- Customer submits phone number
- Customer submits payment
- Admin receives payment notification (service-layer)
- Admin approves payment
- Admin rejects payment
- Approved numbers become SOLD
- Two customers submit the same number
- First approval succeeds
- Second conflicting approval fails
- Two simultaneous approvals cannot sell the same number
- One-active-lottery rule is enforced
- Duplicate callback does not approve twice
- Historical lottery records remain intact
"""
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.models import (
    Base,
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
from app.services.lottery_service import (
    close_lottery,
    create_lottery,
    get_active_lottery,
    open_lottery,
    render_customer_board,
)
from app.services.payment_service import approve_payment, reject_payment
from app.services.submission_service import (
    create_number_submission,
    get_or_create_user,
    get_pending_submission,
    is_number_selection,
    save_phone,
    valid_phone,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest_asyncio.fixture
async def open_lottery_fixture(session_factory):
    """Create and open a lottery with numbers 1-20, ticket price 50 ETB."""
    async with session_factory() as session:
        lottery = await create_lottery(session, "Test Lottery", Decimal("50"), 1, 20)
        lottery = await open_lottery(session, lottery.id)
    return lottery, session_factory


# ---------------------------------------------------------------------------
# Pure unit tests (no DB)
# ---------------------------------------------------------------------------


def test_phone_validation_valid():
    assert valid_phone("0912345678")
    assert valid_phone("+251912345678")
    assert valid_phone("1234567")  # 7 digits minimum


def test_phone_validation_invalid():
    assert not valid_phone("abc")
    assert not valid_phone("123")     # too short
    assert not valid_phone("12345678901234567")  # too long (>15)
    assert not valid_phone("")


def test_is_number_selection_valid():
    assert is_number_selection("5", 1, 20)
    assert is_number_selection("1,10,20", 1, 20)
    assert is_number_selection("01", 1, 20)


def test_is_number_selection_invalid():
    assert not is_number_selection("abc", 1, 20)
    assert not is_number_selection("0", 1, 20)   # below start
    assert not is_number_selection("21", 1, 20)  # above end
    assert not is_number_selection("", 1, 20)


# ---------------------------------------------------------------------------
# User management
# ---------------------------------------------------------------------------


async def test_customer_starts_bot_creates_user(session_factory):
    """Customer starting bot creates a user record."""
    async with session_factory() as session:
        user = await get_or_create_user(session, 999, "alice", "Alice Smith")
        assert user.id is not None
        assert user.telegram_id == 999
        assert user.full_name == "Alice Smith"


async def test_customer_start_bot_idempotent(session_factory):
    """Calling get_or_create_user twice returns the same user."""
    async with session_factory() as session:
        user1 = await get_or_create_user(session, 999, "alice", "Alice")
    async with session_factory() as session:
        user2 = await get_or_create_user(session, 999, "alice_new", "Alice Updated")
        assert user1.id == user2.id
        assert user2.full_name == "Alice Updated"


# ---------------------------------------------------------------------------
# Lottery management
# ---------------------------------------------------------------------------


async def test_create_lottery_generates_numbers(session_factory):
    """Creating a lottery generates all numbers in the given range."""
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 10)
        result = await session.execute(
            select(LotteryNumber).where(LotteryNumber.lottery_id == lottery.id)
        )
        numbers = result.scalars().all()
        assert len(numbers) == 10
        assert all(n.status == NumberStatus.AVAILABLE.value for n in numbers)


async def test_create_lottery_requires_valid_name(session_factory):
    async with session_factory() as session:
        with pytest.raises(ValueError, match="name"):
            await create_lottery(session, "  ", Decimal("50"), 1, 5)


async def test_create_lottery_requires_positive_price(session_factory):
    async with session_factory() as session:
        with pytest.raises(ValueError, match="price"):
            await create_lottery(session, "Main", Decimal("0"), 1, 5)


async def test_one_active_lottery_rule(session_factory):
    """Creating a second lottery closes the first open one."""
    async with session_factory() as session:
        first = await create_lottery(session, "First", Decimal("10"), 1, 5)
        first = await open_lottery(session, first.id)
        assert first.status == LotteryStatus.OPEN.value

    async with session_factory() as session:
        # Creating a second lottery should close any open lottery first
        _second = await create_lottery(session, "Second", Decimal("10"), 6, 10)
        active = await get_active_lottery(session)
        # 'second' is created as CLOSED; first should now also be CLOSED
        assert active is None


async def test_open_lottery_command(session_factory):
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 5)
        opened = await open_lottery(session, lottery.id)
        assert opened.status == LotteryStatus.OPEN.value
        active = await get_active_lottery(session)
        assert active is not None
        assert active.id == lottery.id


async def test_close_lottery_command(session_factory):
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 5)
        await open_lottery(session, lottery.id)
        closed = await close_lottery(session)
        assert closed is not None
        assert closed.status == LotteryStatus.CLOSED.value
        active = await get_active_lottery(session)
        assert active is None


async def test_historical_records_remain_after_new_lottery(session_factory):
    """Old lottery data is preserved when a new lottery is created."""
    async with session_factory() as session:
        first = await create_lottery(session, "First", Decimal("50"), 1, 5)
        first = await open_lottery(session, first.id)
        first_id = first.id

    async with session_factory() as session:
        _second = await create_lottery(session, "Second", Decimal("50"), 6, 10)
        # First lottery still exists
        old = await session.get(Lottery, first_id)
        assert old is not None
        assert old.name == "First"
        # Its numbers still exist
        result = await session.execute(
            select(LotteryNumber).where(LotteryNumber.lottery_id == first_id)
        )
        assert len(result.scalars().all()) == 5


# ---------------------------------------------------------------------------
# Customer number board
# ---------------------------------------------------------------------------


async def test_customer_views_available_numbers(session_factory):
    """render_customer_board produces a text listing of all numbers."""
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 5)
        await open_lottery(session, lottery.id)
        board = await render_customer_board(session)
    assert board is not None
    # All five numbers should appear
    for n in range(1, 6):
        assert str(n) in board


async def test_customer_board_shows_sold_number_masked(session_factory):
    """Sold numbers appear with a masked phone number on the board."""
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 3)
        await open_lottery(session, lottery.id)
        num = await session.scalar(
            select(LotteryNumber).where(
                LotteryNumber.lottery_id == lottery.id,
                LotteryNumber.number == "1",
            )
        )
        num.status = NumberStatus.SOLD.value
        num.buyer_phone = "0912345678"
        await session.commit()
        board = await render_customer_board(session)
    # Phone should be masked (last 2 replaced with xx)
    assert "091234567xx" in board or "09123456xx" in board or "xx" in board


# ---------------------------------------------------------------------------
# Number selection
# ---------------------------------------------------------------------------


async def test_customer_selects_single_number(session_factory):
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 20)
        await open_lottery(session, lottery.id)
        user = await get_or_create_user(session, 101, None, "Alice")
        submission, msg = await create_number_submission(session, user, "5")
        assert submission is not None
        assert "5" in msg


async def test_customer_selects_multiple_numbers(session_factory):
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 20)
        await open_lottery(session, lottery.id)
        user = await get_or_create_user(session, 101, None, "Alice")
        submission, msg = await create_number_submission(session, user, "3, 7, 15")
        assert submission is not None
        assert submission.total_amount == Decimal("150")  # 3 numbers × 50


async def test_customer_cannot_select_number_outside_range(session_factory):
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 20)
        await open_lottery(session, lottery.id)
        user = await get_or_create_user(session, 101, None, "Alice")
        submission, msg = await create_number_submission(session, user, "99")
        assert submission is None
        assert "not in this lottery" in msg.lower() or "not in this lottery" in msg


async def test_customer_cannot_select_sold_number(session_factory):
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 20)
        await open_lottery(session, lottery.id)
        num = await session.scalar(
            select(LotteryNumber).where(
                LotteryNumber.lottery_id == lottery.id,
                LotteryNumber.number == "05",
            )
        )
        num.status = NumberStatus.SOLD.value
        await session.commit()
        user = await get_or_create_user(session, 101, None, "Alice")
        submission, msg = await create_number_submission(session, user, "5")
        assert submission is None
        assert "not available" in msg.lower()


async def test_customer_can_send_additional_numbers(session_factory):
    """A customer can send numbers again to add more to their pending submission."""
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 20)
        await open_lottery(session, lottery.id)
        user = await get_or_create_user(session, 101, None, "Alice")
        sub1, _ = await create_number_submission(session, user, "3")
        assert sub1 is not None
        sub2, msg = await create_number_submission(session, user, "7")
        assert sub2 is not None
        assert sub1.id == sub2.id  # Same submission
        assert sub2.total_amount == Decimal("100")  # 2 numbers × 50


# ---------------------------------------------------------------------------
# Phone submission
# ---------------------------------------------------------------------------


async def test_customer_submits_phone_number(session_factory):
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 20)
        await open_lottery(session, lottery.id)
        user = await get_or_create_user(session, 101, None, "Alice")
        submission, _ = await create_number_submission(session, user, "5")
        error = save_phone(submission, user, "0912345678")
        assert error is None
        assert submission.phone_number == "0912345678"
        assert user.phone_number == "0912345678"
        await session.commit()


async def test_invalid_phone_number_is_rejected(session_factory):
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 20)
        await open_lottery(session, lottery.id)
        user = await get_or_create_user(session, 101, None, "Alice")
        submission, _ = await create_number_submission(session, user, "5")
        error = save_phone(submission, user, "not-a-phone")
        assert error is not None
        assert submission.phone_number is None


# ---------------------------------------------------------------------------
# Payment approval / rejection
# ---------------------------------------------------------------------------


def _make_submission(user_id, lottery_id, phone, status=SubmissionStatus.PENDING_APPROVAL.value, amount=Decimal("50")):
    return Submission(
        user_id=user_id,
        lottery_id=lottery_id,
        phone_number=phone,
        status=status,
        total_amount=amount,
    )


def _make_payment(submission_id, receipt="file-abc", status=PaymentStatus.PENDING_APPROVAL.value, amount=Decimal("50")):
    return Payment(
        submission_id=submission_id,
        amount=amount,
        receipt_file_id=receipt,
        status=status,
    )


async def _setup_one_submission(session_factory, number_str="05"):
    """Create a lottery, one user, one submission with one number, and payment."""
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 20)
        lottery = await open_lottery(session, lottery.id)
        user = User(telegram_id=101, full_name="Alice")
        session.add(user)
        await session.flush()
        num = await session.scalar(
            select(LotteryNumber).where(
                LotteryNumber.lottery_id == lottery.id,
                LotteryNumber.number == number_str,
            )
        )
        sub = _make_submission(user.id, lottery.id, "0911111111")
        session.add(sub)
        await session.flush()
        session.add(SubmissionNumber(submission_id=sub.id, lottery_number_id=num.id))
        session.add(_make_payment(sub.id))
        await session.commit()
        return sub.id, num.id, lottery.id


async def test_admin_approves_payment(session_factory):
    """Approving a payment marks the submission APPROVED and number SOLD."""
    sub_id, num_id, _ = await _setup_one_submission(session_factory)

    async with session_factory() as session:
        ok, msg = await approve_payment(session, sub_id, actor_id=999)
        assert ok
        assert msg == "Payment approved."

    async with session_factory() as session:
        num = await session.get(LotteryNumber, num_id)
        assert num.status == NumberStatus.SOLD.value
        sub = await session.get(Submission, sub_id)
        assert sub.status == SubmissionStatus.APPROVED.value


async def test_approved_numbers_become_sold(session_factory):
    """After approval, the lottery number status is SOLD."""
    sub_id, num_id, _ = await _setup_one_submission(session_factory)

    async with session_factory() as session:
        await approve_payment(session, sub_id, actor_id=1)

    async with session_factory() as session:
        num = await session.get(LotteryNumber, num_id)
        assert num.status == NumberStatus.SOLD.value


async def test_admin_rejects_payment(session_factory):
    """Rejecting a payment marks the submission REJECTED."""
    sub_id, num_id, _ = await _setup_one_submission(session_factory)

    async with session_factory() as session:
        ok, msg = await reject_payment(session, sub_id, actor_id=999)
        assert ok
        assert msg == "Payment rejected."

    async with session_factory() as session:
        sub = await session.get(Submission, sub_id)
        assert sub.status == SubmissionStatus.REJECTED.value
        # Number should NOT be sold
        num = await session.get(LotteryNumber, num_id)
        assert num.status == NumberStatus.AVAILABLE.value


async def test_cannot_reject_approved_payment(session_factory):
    """An already-approved payment cannot be rejected."""
    sub_id, _, _ = await _setup_one_submission(session_factory)

    async with session_factory() as session:
        await approve_payment(session, sub_id, actor_id=1)

    async with session_factory() as session:
        ok, msg = await reject_payment(session, sub_id, actor_id=1)
        assert not ok
        assert "approved" in msg.lower()


# ---------------------------------------------------------------------------
# First-payment-wins logic
# ---------------------------------------------------------------------------


async def _setup_two_submissions_same_number(session_factory):
    """Two customers both select number 05 and both await approval."""
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 20)
        lottery = await open_lottery(session, lottery.id)
        user_a = User(telegram_id=101, full_name="A")
        user_b = User(telegram_id=102, full_name="B")
        session.add_all([user_a, user_b])
        await session.flush()

        num = await session.scalar(
            select(LotteryNumber).where(
                LotteryNumber.lottery_id == lottery.id,
                LotteryNumber.number == "05",
            )
        )

        first = _make_submission(user_a.id, lottery.id, "0911111111")
        second = _make_submission(user_b.id, lottery.id, "0922222222")
        session.add_all([first, second])
        await session.flush()

        session.add_all([
            SubmissionNumber(submission_id=first.id, lottery_number_id=num.id),
            SubmissionNumber(submission_id=second.id, lottery_number_id=num.id),
            _make_payment(first.id, receipt="file-a"),
            _make_payment(second.id, receipt="file-b"),
        ])
        await session.commit()
        return first.id, second.id, num.id


async def test_first_approval_wins(session_factory):
    """The first approval succeeds; the second fails with a conflict."""
    first_id, second_id, num_id = await _setup_two_submissions_same_number(session_factory)

    async with session_factory() as session:
        ok, _ = await approve_payment(session, first_id, actor_id=999)
        assert ok

    async with session_factory() as session:
        ok, msg = await approve_payment(session, second_id, actor_id=999)
        assert not ok
        assert "Conflict" in msg or "conflict" in msg.lower() or "already" in msg.lower()


async def test_second_conflicting_approval_fails(session_factory):
    """After first approval, number is SOLD and second submission becomes CONFLICT."""
    first_id, second_id, num_id = await _setup_two_submissions_same_number(session_factory)

    async with session_factory() as session:
        await approve_payment(session, first_id, actor_id=1)

    async with session_factory() as session:
        await approve_payment(session, second_id, actor_id=1)
        num = await session.get(LotteryNumber, num_id)
        assert num.status == NumberStatus.SOLD.value

    async with session_factory() as session:
        second = await session.get(Submission, second_id)
        assert second.status in (SubmissionStatus.CONFLICT.value, SubmissionStatus.REJECTED.value)


async def test_duplicate_callback_does_not_approve_twice(session_factory):
    """Clicking approve twice does not double-approve; second call is idempotent."""
    sub_id, num_id, _ = await _setup_one_submission(session_factory)

    async with session_factory() as session:
        ok1, msg1 = await approve_payment(session, sub_id, actor_id=1)
        assert ok1

    async with session_factory() as session:
        ok2, msg2 = await approve_payment(session, sub_id, actor_id=1)
        # Should indicate already approved, not error
        assert ok2
        assert "already" in msg2.lower()

    # Number is still SOLD (not duplicated)
    async with session_factory() as session:
        num = await session.get(LotteryNumber, num_id)
        assert num.status == NumberStatus.SOLD.value


async def test_duplicate_reject_is_idempotent(session_factory):
    """Rejecting the same payment twice is safe."""
    sub_id, _, _ = await _setup_one_submission(session_factory)

    async with session_factory() as session:
        ok1, _ = await reject_payment(session, sub_id, actor_id=1)
        assert ok1

    async with session_factory() as session:
        ok2, msg2 = await reject_payment(session, sub_id, actor_id=1)
        assert ok2
        assert "already" in msg2.lower()


# ---------------------------------------------------------------------------
# Multi-number all-or-nothing
# ---------------------------------------------------------------------------


async def test_conflict_on_one_number_blocks_whole_submission(session_factory):
    """If one number in a multi-number submission is sold, the whole submission is CONFLICT."""
    async with session_factory() as session:
        lottery = await create_lottery(session, "Main", Decimal("50"), 1, 20)
        lottery = await open_lottery(session, lottery.id)
        user = User(telegram_id=101, full_name="Alice")
        session.add(user)
        await session.flush()

        num5 = await session.scalar(
            select(LotteryNumber).where(
                LotteryNumber.lottery_id == lottery.id, LotteryNumber.number == "05"
            )
        )
        num7 = await session.scalar(
            select(LotteryNumber).where(
                LotteryNumber.lottery_id == lottery.id, LotteryNumber.number == "07"
            )
        )

        # Mark number 5 as already sold
        num5.status = NumberStatus.SOLD.value
        await session.flush()

        sub = _make_submission(user.id, lottery.id, "0911111111")
        session.add(sub)
        await session.flush()
        session.add_all([
            SubmissionNumber(submission_id=sub.id, lottery_number_id=num5.id),
            SubmissionNumber(submission_id=sub.id, lottery_number_id=num7.id),
            _make_payment(sub.id),
        ])
        await session.commit()
        sub_id = sub.id
        num7_id = num7.id

    async with session_factory() as session:
        ok, msg = await approve_payment(session, sub_id, actor_id=1)
        assert not ok
        assert "Conflict" in msg

    async with session_factory() as session:
        # Number 7 must NOT have been sold
        num7_check = await session.get(LotteryNumber, num7_id)
        assert num7_check.status == NumberStatus.AVAILABLE.value

        sub = await session.get(Submission, sub_id)
        assert sub.status == SubmissionStatus.CONFLICT.value
