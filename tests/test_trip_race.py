"""T07-01,02,04–06. V04, матрица двух порядков фиксации."""

import asyncio
from datetime import timedelta
from functools import partial
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import event, select

from app.db.commands import IdempotencyRecord
from app.dispatch.answers import Accepted, Declined
from app.dispatch.models import DriverOffer
from app.dispatch.offers import expire_offer
from app.dispatch.search import Step, search_step
from app.drivers.models import DriverProfile
from app.notifications.models import OutboxEvent
from app.orders.execution import Action
from app.orders.models import Assignment, Order, OrderEvent
from tests.order_helpers import fake_router
from tests.transaction_helpers import (
    action,
    book,
    breakdown,
    close,
    driver_ref,
    offer,
    pair,
    respond,
    trip,
)

pytestmark = pytest.mark.usefixtures("demo_auth", "clock")


@pytest_asyncio.fixture
async def driver(independent_sessions):
    async with independent_sessions.begin() as s:
        return await driver_ref(s, 3)


async def events(observer, oid):
    rows = (
        await observer.execute(
            select(OrderEvent.sequence, OrderEvent.event_type)
            .where(OrderEvent.order_id == oid)
            .order_by(OrderEvent.sequence)
        )
    ).all()
    assert [seq for seq, _ in rows] == list(
        range(1, (await observer.get(Order, oid)).version + 1)
    )
    signals = (
        await observer.execute(
            select(OutboxEvent.sequence, OutboxEvent.recipient_id).where(
                OutboxEvent.order_id == oid
            )
        )
    ).all()
    assert len(signals) == len(set(signals))
    assert {seq for seq, _ in rows} == {seq for seq, _ in signals}
    return [event for _, event in rows]


@pytest.mark.parametrize("second_driver", [True, False])
async def test_two_orders_one_driver(independent_sessions, race, driver, second_driver):
    run, observer = race
    factory = independent_sessions
    if second_driver:
        async with factory.begin() as s:
            await driver_ref(s, 4)
    orders = [(await book(factory, i))[0] for i in (1, 2)]
    async with factory() as s:
        for oid in orders:
            assert await search_step(s, oid, fake_router()) == Step.BUILT
    results = await run(
        *(partial(search_step, order_id=oid, roads=fake_router()) for oid in orders)
    )
    assert results.count(Step.OFFERED) == 1
    winner = results.index(Step.OFFERED)
    loser = orders[1 - winner]
    assert (await observer.scalars(select(DriverOffer.order_id))).all() == [
        orders[winner]
    ]
    async with factory() as s:
        if results[1 - winner] == Step.STALE:
            assert await search_step(s, loser, fake_router()) == Step.SKIPPED
        else:
            assert results[1 - winner] == Step.SKIPPED
        assert await search_step(s, loser, fake_router()) == (
            Step.OFFERED if second_driver else Step.UNFULFILLED
        )
    offers = (
        await observer.scalars(select(DriverOffer).order_by(DriverOffer.id))
    ).all()
    assert [o.position for o in offers] == ([1, 2] if second_driver else [1])
    assert len({o.driver_id for o in offers}) == len(offers)
    assert await events(observer, loser) == [
        "created",
        "offer_sent" if second_driver else "unfulfilled",
    ]


async def test_two_workers_one_order(independent_sessions, race, driver):
    run, observer = race
    async with independent_sessions.begin() as s:
        await driver_ref(s, 4)
    oid, _ = await book(independent_sessions, 1)
    step = partial(search_step, order_id=oid, roads=fake_router())
    async with independent_sessions() as s:
        assert await step(s) == Step.BUILT
    results = await run(step, step)
    assert results.count(Step.OFFERED) == 1
    assert Step.STALE in results or Step.WAITING in results
    assert (await observer.scalars(select(DriverOffer.position))).all() == [1]
    assert (await observer.get(Order, oid)).last_position == 1
    assert await events(observer, oid) == ["created", "offer_sent"]


@pytest.mark.parametrize("op", ["repeat", "another_key", "decline"])
async def test_two_answers(independent_sessions, race, driver, op):
    run, observer = race
    oid, _, offer_id = await offer(independent_sessions, 1)
    key = uuid4()
    results = await run(
        respond(driver, offer_id, key=key),
        respond(
            driver,
            offer_id,
            key=key if op == "repeat" else None,
            accept=op != "decline",
        ),
    )
    if op == "repeat":
        assert results[0] == results[1] and isinstance(results[0], Accepted)
    else:
        assert results.count("offer_closed") == 1
    assignment = await observer.scalar(select(Assignment))
    status = (await observer.get(DriverOffer, offer_id)).outcome
    if isinstance(results[1], Declined):
        assert op == "decline" and assignment is None and status == "declined"
        last = "offer_declined"
    else:
        assert status == "accepted" and assignment.accepted_offer_id == offer_id
        assert (await observer.scalars(select(Assignment.id))).all() == [assignment.id]
        last = "assigned"
    assert await events(observer, oid) == ["created", "offer_sent", last]


@pytest.mark.parametrize("cancel_first", [True, False])
@pytest.mark.parametrize("rollback", [True, False])
async def test_cancel_vs_start(
    independent_sessions, ordered, driver, cancel_first, rollback
):
    run, observer = ordered
    oid, withdraw, job = await trip(independent_sessions, driver, start=False)
    start = action(driver, job, Action.START)
    first, second = (withdraw, start) if cancel_first else (start, withdraw)
    leading, waiting = await run(first, second, rollback=rollback)
    assert leading.status == ("cancelled" if cancel_first else "in_trip")
    if rollback:
        assert waiting.status == ("in_trip" if cancel_first else "cancelled")
    else:
        assert waiting == (
            "assignment_inactive" if cancel_first else "transition_forbidden"
        )
    cancelled = cancel_first != rollback
    assert (await observer.get(Order, oid)).status == (
        "cancelled" if cancelled else "in_trip"
    )
    assert ((await observer.get(Assignment, job)).ended_at is not None) == cancelled
    assert await events(observer, oid) == [
        "created",
        "offer_sent",
        "assigned",
        "arrived",
        "cancelled" if cancelled else "trip_started",
    ]


@pytest.mark.parametrize("other", ["cancel", "close"])
@pytest.mark.parametrize("accept_first", [True, False])
async def test_answer_vs_withdrawal(
    independent_sessions, ordered, driver, other, accept_first
):
    run, observer = ordered
    oid, withdraw, offer_id = await offer(independent_sessions, 1)
    accept = respond(driver, offer_id)
    opponent = withdraw if other == "cancel" else close(driver)
    if accept_first:
        result, _ = await run(accept, opponent)
        assert result.kind == "current"
    else:
        _, result = await run(opponent, accept)
        assert result == "offer_closed"
    record = await observer.get(DriverOffer, offer_id)
    assert record.outcome == ("accepted" if accept_first else "revoked")
    job = await observer.scalar(select(Assignment))
    assert (job is not None) == accept_first
    order = await observer.get(Order, oid)
    if other == "cancel":
        assert order.status == "cancelled"
        assert not job or job.end_reason == "passenger_cancelled"
    else:
        assert (await observer.get(DriverProfile, record.driver_id)).shift_state == (
            "closing" if accept_first else "closed"
        )
        assert order.status == ("en_route" if accept_first else "searching")
    expected = ["created", "offer_sent"]
    if accept_first:
        expected.append("assigned")
    if other == "cancel":
        expected.append("cancelled")
    elif not accept_first:
        expected.append("offer_revoked")
    assert await events(observer, oid) == expected


@pytest.mark.parametrize("accept_first", [True, False])
async def test_dropoff_and_answer(independent_sessions, ordered, driver, accept_first):
    run, observer = ordered
    first, _, current = await trip(independent_sessions, driver)
    second, _, offer_id = await offer(independent_sessions, 2)
    accept = respond(driver, offer_id)
    finish = action(driver, current, Action.COMPLETE)
    if accept_first:
        result, done = await run(accept, finish)
    else:
        done, result = await run(finish, accept)
    assert done.status == "completed"
    assert result.kind == ("next" if accept_first else "current")
    job = await observer.get(Assignment, result.assignment_id)
    assert job.kind == "current" and job.ended_at is None
    assert job.accepted_offer_id == offer_id and job.order_id == second
    assert job.initial_eta_s == (240 if accept_first else None)
    assert job.latest_eta_s is None and job.eta_updated_at is None
    assert (
        await observer.scalars(
            select(Assignment.id).where(Assignment.ended_at.is_(None))
        )
    ).all() == [job.id]
    assert (await events(observer, first))[-1] == "completed"
    expected = ["created", "offer_sent", "assigned"]
    if accept_first:
        expected.append("pickup_started")
    assert await events(observer, second) == expected
    assert (await observer.get(Order, second)).status == "en_route"


@pytest.mark.parametrize("report_first", [True, False])
async def test_dropoff_and_breakdown(
    independent_sessions, ordered, driver, report_first
):
    run, observer = ordered
    first, current, second, following, _ = await pair(independent_sessions, driver)
    finish = action(driver, current, Action.COMPLETE)
    report = action(driver, current, Action.BREAKDOWN)
    if report_first:
        sent, result = await run(report, finish)
        assert sent.result == "review_requested" and result == "transition_forbidden"
    else:
        done, result = await run(finish, report)
        assert done.status == "completed" and result == "assignment_inactive"
    assert (await observer.get(Order, first)).status == (
        "in_trip" if report_first else "completed"
    )
    order = await observer.get(Order, second)
    assert order.dispatcher_reason == ("breakdown" if report_first else None)
    assert order.status == ("waiting" if report_first else "en_route")
    assert (await observer.get(Assignment, following)).kind == (
        "next" if report_first else "current"
    )
    assert (await events(observer, second))[-1] == (
        "review_requested" if report_first else "pickup_started"
    )


@pytest.mark.parametrize("cancel_first", [True, False])
async def test_next_cancel_and_dispatcher(
    independent_sessions, ordered, driver, cancel_first
):
    run, observer = ordered
    first, current, second, following, withdraw = await pair(
        independent_sessions, driver
    )
    confirm = await breakdown(independent_sessions, driver, first, current, following)
    if cancel_first:
        cancelled, result = await run(withdraw, confirm)
        assert result == "stale_decision"
    else:
        result, cancelled = await run(confirm, withdraw)
        assert result.outcome == "confirm_breakdown"
    assert cancelled.status == "cancelled"
    assert (await observer.get(Order, first)).status == (
        "in_trip" if cancel_first else "interrupted"
    )
    assert (await observer.get(Order, second)).status == "cancelled"
    job = await observer.get(Assignment, following)
    assert job.end_reason == ("passenger_cancelled" if cancel_first else "breakdown")
    expected = ["created", "offer_sent", "assigned", "review_requested"]
    if not cancel_first:
        expected.append("search_restarted")
    assert await events(observer, second) == [*expected, "cancelled"]


@pytest.mark.parametrize("accept", [True, False])
async def test_expired_after_lock_wait(
    independent_sessions, ordered, driver, clock, accept
):
    run, observer = ordered
    oid, _, offer_id = await offer(independent_sessions, 1)
    clock.now += timedelta(milliseconds=14999)

    async def hold(s):
        async with s.begin():
            await s.scalar(
                select(DriverProfile)
                .where(DriverProfile.user_id == driver.user_id)
                .with_for_update()
            )

    def elapsed():
        clock.now += timedelta(milliseconds=101)

    _, result = await run(
        hold, respond(driver, offer_id, accept=accept), before_release=elapsed
    )
    assert result == "offer_expired"
    record = await observer.get(DriverOffer, offer_id)
    assert record.outcome == "expired" and record.closed_at == clock.now
    assert await events(observer, oid) == ["created", "offer_sent", "offer_expired"]


@pytest.mark.parametrize("early", [True, False])
async def test_expiry_against_two_commands(
    independent_sessions, race, driver, clock, early
):
    run, observer = race
    oid, _, offer_id = await offer(independent_sessions, 1)
    if early:
        async with independent_sessions() as s:
            await close(driver)(s)
    clock.now += timedelta(seconds=15)
    async with independent_sessions() as s:
        (answer_result, closed), expired = await asyncio.gather(
            run(respond(driver, offer_id), close(driver)), expire_offer(s, offer_id)
        )
    assert answer_result == ("offer_closed" if early else "offer_expired")
    if early:
        assert closed == "shift_conflict" and expired is False
    else:
        assert closed.shift_state == "closed"
    outcome = "revoked" if early else "expired"
    assert (await observer.get(DriverOffer, offer_id)).outcome == outcome
    assert await events(observer, oid) == ["created", "offer_sent", "offer_" + outcome]


@pytest.mark.parametrize("stage", ["first_job", "before_commit"])
@pytest.mark.parametrize("operation", ["complete", "breakdown"])
async def test_two_orders_rollback(independent_sessions, driver, stage, operation):
    factory = independent_sessions
    first, current, second, following, _ = await pair(factory, driver)
    if operation == "complete":
        command = action(driver, current, Action.COMPLETE)
    else:
        command = await breakdown(factory, driver, first, current, following)

    async def snapshot():
        async with factory() as observer:
            return {
                model.__tablename__: (
                    await observer.execute(select(model.__table__).order_by(model.id))
                ).all()
                for model in (
                    DriverProfile,
                    Order,
                    DriverOffer,
                    Assignment,
                    OrderEvent,
                    OutboxEvent,
                    IdempotencyRecord,
                )
            }

    before = await snapshot()

    def interrupt(s, *_):
        if stage == "first_job":
            if s.get(Assignment, current, populate_existing=True).ended_at is None:
                return
            assert s.get(Assignment, following, populate_existing=True).kind == "next"
            assert s.get(Assignment, following).ended_at is None
        else:
            s.flush()
            assert (
                len(s.scalars(select(OutboxEvent.id)).all())
                == len(before["outbox_events"]) + 4
            )
            assert (
                len(s.scalars(select(IdempotencyRecord.id)).all())
                == len(before["idempotency_records"]) + 1
            )
        raise RuntimeError("Искусственный сбой")

    async with factory() as s:
        event.listen(
            s.sync_session,
            "after_flush_postexec" if stage == "first_job" else "before_commit",
            interrupt,
        )
        with pytest.raises(RuntimeError, match="Искусственный сбой"):
            await command(s)
    assert await snapshot() == before

    async with factory() as s:
        success = await command(s)
    async with factory() as restarted:
        assert await command(restarted) == success
    async with factory() as observer:
        assert (await events(observer, first))[-1] == (
            "completed" if operation == "complete" else "interrupted"
        )
        assert (await events(observer, second))[-1] == (
            "pickup_started" if operation == "complete" else "search_restarted"
        )
    after = await snapshot()
    assert len(after["order_events"]) == len(before["order_events"]) + 2
    assert len(after["outbox_events"]) == len(before["outbox_events"]) + 4
    assert len(after["idempotency_records"]) == len(before["idempotency_records"]) + 1
