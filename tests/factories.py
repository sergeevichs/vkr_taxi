"""Штатные строки для изолированных испытаний PostgreSQL."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import AuthSession
from app.dispatch.models import DriverOffer
from app.drivers.models import DriverPosition, DriverProfile, Vehicle
from app.orders.models import Assignment, Order, TripQuote
from app.users.models import User

MOMENT = datetime(2026, 1, 1, tzinfo=UTC)
TRIP = dict(
    pickup_address="Тестовая точка А",
    pickup_lat=55.0,
    pickup_lon=41.0,
    dropoff_address="Тестовая точка Б",
    dropoff_lat=55.01,
    dropoff_lon=41.01,
    distance_m=Decimal("4500"),
    duration_s=Decimal("500.3"),
    price_rub=190,
    tariff_version="1",
)


async def add_user(
    session: AsyncSession, number: int, *, dispatcher: bool = False
) -> User:
    user = User(
        name=f"Пользователь {number}",
        phone=f"+7{number:010d}",
        account_type="dispatcher" if dispatcher else "personal",
    )
    session.add(user)
    await session.flush()
    return user


async def add_vehicle(
    session: AsyncSession, driver: DriverProfile, number: int
) -> Vehicle:
    vehicle = Vehicle(
        driver_id=driver.id,
        plate=f"А{number:03d}АА62",
        make="Марка",
        model="Модель",
        color="Белый",
    )
    session.add(vehicle)
    await session.flush()
    return vehicle


async def add_driver(
    session: AsyncSession, number: int
) -> tuple[DriverProfile, Vehicle]:
    user = await add_user(session, number)
    driver = DriverProfile(user_id=user.id)
    session.add(driver)
    await session.flush()
    vehicle = await add_vehicle(session, driver, number)
    return driver, vehicle


async def add_session(session: AsyncSession, user_id: int) -> AuthSession:
    auth = AuthSession(
        user_id=user_id,
        refresh_token_hash=uuid4().hex,
        created_at=MOMENT,
        expires_at=MOMENT + timedelta(days=7),
    )
    session.add(auth)
    await session.flush()
    return auth


async def add_quote(session: AsyncSession, passenger_id: int) -> TripQuote:
    quote = TripQuote(
        passenger_id=passenger_id,
        **TRIP,
        created_at=MOMENT,
        expires_at=MOMENT + timedelta(seconds=120),
        pickup_eta_s=0,
        route_geometry={
            "type": "LineString",
            "coordinates": [[41, 55], [41.01, 55.01]],
        },
    )
    session.add(quote)
    await session.flush()
    return quote


async def add_order(
    session: AsyncSession, passenger_id: int, status: str = "searching"
) -> Order:
    quote = await add_quote(session, passenger_id)
    order = Order(
        passenger_id=passenger_id,
        quote_id=quote.id,
        created_at=MOMENT,
        status=status,
        **TRIP,
    )
    if status in ("in_trip", "interrupted", "completed"):
        order.trip_started_at = MOMENT
    if status in ("cancelled", "completed", "interrupted", "unfulfilled"):
        order.finished_at = MOMENT
        order.finish_reason = status
    session.add(order)
    await session.flush()
    return order


async def add_offer(
    session: AsyncSession,
    order_id: int,
    vehicle: Vehicle,
    *,
    outcome: str = "pending",
    position: int = 1,
    round_no: int = 1,
    sent_at: datetime = MOMENT,
) -> DriverOffer:
    offer = DriverOffer(
        order_id=order_id,
        driver_id=vehicle.driver_id,
        vehicle_id=vehicle.id,
        round_no=round_no,
        position=position,
        pickup_eta_s=200,
        via_dropoff=False,
        sent_at=sent_at,
        expires_at=sent_at + timedelta(seconds=15),
        outcome=outcome,
        closed_at=None if outcome == "pending" else sent_at,
    )
    session.add(offer)
    await session.flush()
    return offer


async def add_assignment(
    session: AsyncSession, offer: DriverOffer, kind: str = "current"
) -> Assignment:
    assignment = Assignment(
        accepted_offer_id=offer.id,
        order_id=offer.order_id,
        driver_id=offer.driver_id,
        vehicle_id=offer.vehicle_id,
        kind=kind,
        driver_name="Водитель",
        plate="А001АА62",
        make="Марка",
        model="Модель",
        color="Белый",
        assigned_at=offer.sent_at,
        current_since=offer.sent_at if kind == "current" else None,
    )
    session.add(assignment)
    await session.flush()
    return assignment


async def add_on_shift(
    session: AsyncSession,
    number: int,
    *,
    now: datetime = MOMENT,
    origin: tuple[float, float] = (41.0, 55.0),
):
    """Одобренная машина с пригодной точкой. Возвращает также сессию отправителя."""
    reviewer = await add_user(session, number + 5000, dispatcher=True)
    driver, vehicle = await add_driver(session, number)
    auth = await add_session(session, driver.user_id)
    auth.created_at = now
    auth.expires_at = now + timedelta(days=7)
    for record in (driver, vehicle):
        record.review_status = "approved"
        record.reviewed_by = reviewer.id
        record.reviewed_at = now
    driver.selected_vehicle_id = vehicle.id
    driver.shift_no = 1
    driver.shift_state = "open"
    driver.position_source = "device"
    driver.position_session_id = auth.id
    driver.shift_opened_at = now
    driver.last_seen_at = now
    driver.accepts_offers = True
    position = DriverPosition(
        driver_id=driver.id,
        shift_no=1,
        source="device",
        message_no=1,
        measured_at=now,
        received_at=now,
        longitude=origin[0],
        latitude=origin[1],
        accuracy_m=Decimal(10),
    )
    session.add(position)
    await session.flush()
    return driver, vehicle, position, auth
