"""V04 А с PostgreSQL и реальным графом. Время и перемещения заданы тестом."""

from datetime import timedelta

from sqlalchemy import select

from app.dispatch.models import DriverOffer
from app.main import app
from app.notifications.models import OutboxEvent
from app.orders.models import Assignment, Order, OrderEvent
from tests.auth_helpers import headers
from tests.dispatch_helpers import accepted, arrive, complete, locate, start, state
from tests.order_helpers import ORDERS


async def test_two_trips_on_graph(client, test_session_factory, crew, clock):
    factory = test_session_factory
    async with app.router.lifespan_context(app):
        router = app.state.osrm
        await locate(client, crew.driver, clock, "sovetskaya-17")
        first, current = await accepted(client, factory, router, crew)
        clock.now += timedelta(seconds=82)
        await locate(client, crew.driver, clock)
        await arrive(client, crew, current)
        await start(client, crew, current)
        second, following = await accepted(client, factory, router, crew, crew.second)
        assert current != following and first != second
        snapshot = await state(client, crew.driver)
        assert snapshot["current"]["status"] == "in_trip"
        assert snapshot["next"]["status"] == "waiting"
        assert snapshot["next"]["assignment_id"] == following
        clock.now += timedelta(seconds=141)
        await locate(client, crew.driver, clock, "sovetskaya-134")
        assert (await complete(client, crew, current)).json()["version"] == 6
        snapshot = await state(client, crew.driver)
        assert (
            snapshot["current"]["assignment_id"] == following
            and snapshot["next"] is None
        )
        clock.now += timedelta(seconds=179)
        await locate(client, crew.driver, clock)
        await arrive(client, crew, following)
        await start(client, crew, following)
        clock.now += timedelta(seconds=141)
        await locate(client, crew.driver, clock, "sovetskaya-134")
        assert (await complete(client, crew, following)).json()["version"] == 7
        assert (await state(client, crew.driver))["current"] is None

        for oid, token, job in (
            (first, crew.first, current),
            (second, crew.second, following),
        ):
            trip = (await client.get(f"{ORDERS}/{oid}", headers=headers(token))).json()
            assert trip["assignment"]["assignment_id"] == job
            assert trip["status"] == "completed" and trip["price_rub"] == 136
            assert len(trip["route_geometry"]["coordinates"]) == 37

    async with factory() as s:
        jobs = (await s.scalars(select(Assignment).order_by(Assignment.id))).all()
        assert [j.id for j in jobs] == [current, following]
        assert [float(j.initial_eta_s) for j in jobs] == [81.9, 318.3]
        assert jobs[1].latest_eta_s is None
        offers = (await s.scalars(select(DriverOffer).order_by(DriverOffer.id))).all()
        assert [o.outcome for o in offers] == ["accepted", "accepted"]
        assert [o.via_dropoff for o in offers] == [False, True]
        events = (await s.scalars(select(OrderEvent).order_by(OrderEvent.id))).all()
        signals = (await s.scalars(select(OutboxEvent))).all()
        assert len(signals) == 22
        for oid, job, count in ((first, current, 6), (second, following, 7)):
            order = await s.get(Order, oid)
            history = [event for event in events if event.order_id == oid]
            assert order.version == count
            assert [event.sequence for event in history] == list(range(1, count + 1))
            assert [
                event.assignment_id
                for event in history
                if event.event_type == "assigned"
            ] == [job]
            print(
                f"Заказ {oid}, назначение {job}, события (id, версия, тип)",
                [(e.id, e.sequence, e.event_type) for e in history],
            )
