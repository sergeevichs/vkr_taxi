"""М26–М27. Одно решение и исходный срок при разных инициаторах."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.dispatch.models import DriverOffer
from app.dispatch.search import Step
from app.drivers.models import DriverPosition
from app.notifications.models import OutboxEvent
from app.orders.models import Assignment, Order, OrderEvent
from tests.auth_helpers import check_error, headers
from tests.dispatch_helpers import respond, sent, state, step
from tests.driver_helpers import AVAILABILITY, CLOSE
from tests.order_helpers import ACTIVE, cancel

pytestmark = pytest.mark.usefixtures("demo_auth", "clock", "roads")


@pytest.mark.parametrize("decision", ["accept", "decline"])
@pytest.mark.parametrize("seconds", [14.999, 15, 15.1])
async def test_answer_at_deadline(
    client, test_session_factory, crew, roads, clock, decision, seconds
):
    oid, offer_id = await sent(client, test_session_factory, roads, crew)
    key = str(uuid4())
    check_error(await respond(client, crew.first, offer_id, decision), 404, "not_found")
    roads.duration.reset_mock()
    clock.now += timedelta(seconds=seconds)
    response = await respond(client, crew.driver, offer_id, decision, key=key)
    if seconds < 15:
        assert response.status_code == 200, response.text
        assert (
            await respond(client, crew.driver, offer_id, decision, key=key)
        ).json() == response.json()
        for other in ("accept", "decline"):
            check_error(
                await respond(client, crew.driver, offer_id, other), 409, "offer_closed"
            )
        if decision == "accept":
            assert response.json()["kind"] == "current"
            assert response.json()["status"] == "en_route"
            passenger = (await client.get(ACTIVE, headers=headers(crew.first))).json()
            job = passenger["order"]["assignment"]
            assert job["assignment_id"] == response.json()["assignment_id"]
            assert job["eta_updated_at"] == "2026-01-01T00:00:00Z"
            assert job["pickup_eta_s"] == 120 and job["driver_name"] == "Анна"
        else:
            assert response.json() == {"offer_id": offer_id, "outcome": "declined"}
    else:
        check_error(response, 409, "offer_expired")
        check_error(
            await respond(client, crew.driver, offer_id, decision, key=key),
            409,
            "offer_expired",
        )
    roads.duration.assert_not_awaited()
    async with test_session_factory() as s:
        offer = await s.get(DriverOffer, offer_id)
        assert offer.closed_at == clock.now
        assert offer.outcome == (
            "expired"
            if seconds >= 15
            else ("accepted" if decision == "accept" else "declined")
        )
        job = await s.scalar(select(Assignment))
        assert (job is not None) == (decision == "accept" and seconds < 15)
        assert (await s.get(Order, oid)).version == 3
        assert list(
            await s.scalars(select(OrderEvent.sequence).order_by(OrderEvent.sequence))
        ) == [1, 2, 3]
        if job:
            assert job.assigned_at == job.current_since == clock.now
            assert job.initial_eta_as_of == job.eta_updated_at == offer.sent_at
            assert job.initial_eta_s == job.latest_eta_s == 120
            assert job.accepted_offer_id == offer.id
    assert (await state(client, crew.driver))["offer"] is None


@pytest.mark.parametrize(
    "action", ["revoke", "close", "cancel", "lost", "late_cancel", "late_close"]
)
async def test_lost_eligibility_and_withdrawal(
    client, test_session_factory, crew, roads, clock, action
):
    oid, offer_id = await sent(client, test_session_factory, roads, crew)
    auth = headers(crew.driver)
    if action.startswith("late"):
        clock.now += timedelta(seconds=15)
    if action == "lost":
        async with test_session_factory.begin() as s:
            (await s.get(DriverPosition, crew.driver_id)).accuracy_m = 80
    elif action == "revoke":
        await client.put(
            AVAILABILITY, headers=auth, json={"shift_no": 1, "accepts_offers": False}
        )
    elif action.endswith("cancel"):
        assert (await cancel(client, crew.first, oid)).status_code == 200
    else:
        assert (
            await client.post(CLOSE, headers=auth, json={"shift_no": 1})
        ).status_code == 200
    expected = "expired" if action.startswith("late") else "revoked"
    result = await respond(client, crew.driver, offer_id)
    check_error(
        result, 409, "offer_expired" if expected == "expired" else "offer_closed"
    )
    async with test_session_factory() as s:
        assert (await s.get(DriverOffer, offer_id)).outcome == expected
        order = await s.get(Order, oid)
        assert order.version == 3
        last = (
            await s.scalars(select(OrderEvent).where(OrderEvent.sequence == 3))
        ).one()
        assert last.offer_id == offer_id
        signals = list(
            await s.scalars(select(OutboxEvent).where(OutboxEvent.sequence == 3))
        )
        if action.endswith("cancel"):
            assert last.event_type == "cancelled" and len(signals) == 2
            assert last.evidence == {"offer_outcome": expected}
            for signal in signals:
                assert signal.payload["event_id"] == last.id
                if signal.recipient_id == order.passenger_id:
                    assert (
                        signal.payload["type"] == "order.changed"
                        and "offer_id" not in signal.payload
                    )
                else:
                    assert (
                        signal.payload["type"] == "offer.changed"
                        and signal.payload["offer_id"] == offer_id
                    )
        else:
            assert last.event_type == "offer_" + expected and len(signals) == 1
    if not action.endswith("cancel"):
        assert await step(test_session_factory, oid, roads) == Step.UNFULFILLED
