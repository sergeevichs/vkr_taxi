"""Сценарии с фиксацией каждой команды в отдельной транзакции PostgreSQL."""

from functools import partial
from uuid import uuid4

from sqlalchemy import select

from app.auth.tokens import SessionRef
from app.dispatch.answers import answer
from app.dispatch.models import DriverOffer
from app.dispatch.search import Step, search_step
from app.dispatcher.resolution import Resolution, resolve_order
from app.drivers.schemas import ShiftNumber
from app.drivers.shifts import update_shift
from app.orders.execution import Action, Breakdown, CompleteTrip, StartTrip, execute
from app.orders.passenger import cancel
from app.orders.registration import register_order
from tests.auth_helpers import dispatcher_login
from tests.factories import add_on_shift, add_quote, add_session, add_user
from tests.order_helpers import fake_router


async def driver_ref(session, number):
    driver, _, _, auth = await add_on_shift(session, number)
    return SessionRef(driver.user_id, auth.id, auth.expires_at)


async def book(factory, number):
    async with factory.begin() as s:
        passenger = await add_user(s, number)
        auth = await add_session(s, passenger.id)
        ref = SessionRef(passenger.id, auth.id, auth.expires_at)
        quote = await add_quote(s, passenger.id)
    async with factory() as s:
        order = await register_order(s, ref, uuid4(), quote.id, fake_router())
    return order.order_id, partial(
        cancel, ref=ref, key=uuid4(), order_id=order.order_id
    )


async def offer(factory, number):
    oid, withdraw = await book(factory, number)
    async with factory() as s:
        assert await search_step(s, oid, fake_router()) == Step.BUILT
        assert await search_step(s, oid, fake_router()) == Step.OFFERED
        offer_id = await s.scalar(
            select(DriverOffer.id).where(DriverOffer.order_id == oid)
        )
    return oid, withdraw, offer_id


def respond(driver, offer_id, *, key=None, accept=True):
    return partial(
        answer, ref=driver, key=key or uuid4(), offer_id=offer_id, accept=accept
    )


def close(driver):
    return partial(update_shift, ref=driver, key=uuid4(), data=ShiftNumber(shift_no=1))


def action(driver, job, verb):
    data = {
        Action.START: StartTrip(destination_confirmed=True),
        Action.COMPLETE: CompleteTrip(cash_received=True),
        Action.BREAKDOWN: Breakdown(comment="Неисправность"),
    }.get(verb)
    return partial(
        execute, ref=driver, key=uuid4(), assignment_id=job, action=verb, data=data
    )


async def trip(factory, driver, *, start=True):
    oid, withdraw, offer_id = await offer(factory, 1)
    async with factory() as s:
        current = await respond(driver, offer_id)(s)
        assert current.kind == "current"
        job = current.assignment_id
        assert (await action(driver, job, Action.ARRIVE)(s)).status == "arrived"
        if start:
            assert (await action(driver, job, Action.START)(s)).status == "in_trip"
    return oid, withdraw, job


async def pair(factory, driver):
    first, _, current = await trip(factory, driver)
    second, withdraw, offer_id = await offer(factory, 2)
    async with factory() as s:
        following = await respond(driver, offer_id)(s)
        assert following.kind == "next"
    return first, current, second, following.assignment_id, withdraw


async def breakdown(factory, driver, oid, current, following, *, token=None):
    token = token or await dispatcher_login(factory)
    async with factory() as s:
        report = await action(driver, current, Action.BREAKDOWN)(s)
        assert report.result == "review_requested"
    data = Resolution(
        expected_version=report.version,
        assignment_id=current,
        expected_next_assignment_id=following,
        decision="confirm_breakdown",
        reason="Поломка подтверждена",
    )
    return partial(resolve_order, token=token, key=uuid4(), order_id=oid, data=data)
