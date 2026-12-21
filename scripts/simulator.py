"""Передача модельной позиции одному допущенному водителю через обычный API."""

import argparse
import asyncio
import math
import ssl
import sys
import time
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path
from uuid import uuid4

import httpx

from app.core.policy import SYNC_INTERVAL_S
from app.drivers.schemas import DriverState, PositionResult
from app.geo.catalog import get_catalog
from app.geo.movement import along_route
from app.geo.osrm import Osrm, RoadTrip, RoutingError, open_router
from app.geo.schemas import Coordinates
from app.orders.rules import DispatcherReason, OrderStatus

API = "/api/v1"


class SimulationError(Exception):
    """Только безопасные для показа сообщения."""


class Driver:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.tokens = {}

    async def request(self, method: str, path: str, *, key: str | None = None, **body):
        headers = {}
        if key:
            headers["Idempotency-Key"] = key
        for attempt in range(2):
            if self.tokens and path != "/auth/refresh":
                headers["Authorization"] = f"Bearer {self.tokens['access_token']}"
            try:
                response = await self.client.request(
                    method, API + path, headers=headers, json=body or None
                )
            except httpx.TransportError:
                if key and not attempt:
                    continue
                raise
            if (
                response.status_code == 401
                and "Authorization" in headers
                and not attempt
            ):
                self.tokens = await self.request(
                    "POST", "/auth/refresh", refresh_token=self.tokens["refresh_token"]
                )
                continue
            if response.status_code == 204:
                return None
            if not response.is_success:
                if response.status_code >= 500:
                    raise SimulationError(
                        "API временно недоступен. Проверьте состояние смены."
                    )
                raise SimulationError(response.json()["error"]["message"])
            return response.json()
        raise SimulationError("Не удалось проверить сессию.")

    async def login(self):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise SimulationError("Для входа нужен интерактивный терминал.")
        phone = input("Тестовый телефон водителя — ")
        challenge = await self.request("POST", "/auth/otp/request", phone=phone)
        number = challenge["challenge_id"]
        print(f"Получите в терминале сервера код для выдачи № {number}.")
        result = await self.request(
            "POST",
            "/auth/otp/verify",
            challenge_id=number,
            code=getpass("Код входа — "),
        )
        self.tokens = result["tokens"]
        if result["account"]["driver_review_status"] != "approved":
            raise SimulationError("Сначала получите допуск водителя.")

    async def state(self) -> DriverState:
        return DriverState.model_validate(await self.request("GET", "/driver/state"))

    async def open(self, *, claim: bool) -> int:
        state = await self.state()
        if claim:
            if state.position_source != "simulator" or not state.can_claim_position:
                raise SimulationError("Передача модельного источника пока недоступна.")
            return state.shift_no
        if state.shift_state != "closed":
            raise SimulationError(
                "Смена уже открыта. Для явного переноса источника проверьте М25 и параметр --claim."
            )
        if state.selected_vehicle_id is None:
            raise SimulationError("Сначала выберите автомобиль в приложении водителя.")
        result = await self.request(
            "POST",
            "/driver/shift/open",
            key=str(uuid4()),
            position_source="simulator",
            expected_vehicle_id=state.selected_vehicle_id,
            expected_shift_no=state.shift_no,
        )
        return result["shift_no"]

    async def position(
        self, state: DriverState, point: Coordinates, *, claim: bool
    ) -> PositionResult:
        lon, lat = point
        result = await self.request(
            "PUT",
            "/driver/position",
            shift_no=state.shift_no,
            source="simulator",
            message_no=(state.last_message_no or 0) + 1,
            measured_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            latitude=lat,
            longitude=lon,
            accuracy_m=10.0,
            claim_source=claim,
        )
        return PositionResult.model_validate(result)


class Movement:
    def __init__(self, start: Coordinates, speed: float):
        self.point = start
        self.speed = speed
        self.stage = None
        self.trip: RoadTrip | None = None
        self.since = 0.0
        self.paused_at: float | None = None

    @property
    def at_destination(self) -> bool:
        return (
            self.trip is not None
            and self.paused_at is None
            and self.point == self.trip.geometry.coordinates[-1]
        )

    async def sample(self, state: DriverState, roads: Osrm, now: float) -> Coordinates:
        job = state.current
        if job and job.dispatcher_reason == DispatcherReason.BREAKDOWN:
            if self.paused_at is None:
                self.paused_at = now
            return self.point
        if self.paused_at is not None:
            self.since += now - self.paused_at
            self.paused_at = None
        stage = (job.assignment_id, job.status) if job else None
        if stage != self.stage:
            trip = None
            if job and job.status == OrderStatus.EN_ROUTE:
                trip = await roads.trip(self.point, job.pickup.point.coordinates)
            elif job and job.status == OrderStatus.IN_TRIP:
                trip = RoadTrip(
                    distance=job.distance_m,
                    duration=job.duration_s,
                    geometry=job.route_geometry,
                )
            self.stage = stage
            self.trip = trip
            self.since = now
        if self.trip:
            elapsed = (now - self.since) * self.speed
            self.point = along_route(self.trip.geometry, elapsed, self.trip.duration)
        return self.point


async def transmit(driver: Driver, roads: Osrm, movement: Movement, *, claim: bool):
    number = await driver.open(claim=claim)
    print(
        f"Модельное движение ×{movement.speed:g}. Смена № {number}. Приём включается на экране водителя.",
        flush=True,
    )
    while True:
        started = time.monotonic()
        try:
            state = await driver.state()
            if state.shift_no != number or state.shift_state == "closed":
                print("Исходная смена завершена.")
                return
            if state.position_source != "simulator" or not (
                state.can_send_position or claim and state.can_claim_position
            ):
                raise SimulationError("Источник изменился. Передача остановлена.")
            claim = claim and not state.can_send_position
            try:
                point = await movement.sample(state, roads, time.monotonic())
            except RoutingError:
                if state.can_send_position:
                    await driver.request("POST", "/driver/heartbeat", shift_no=number)
                print("Маршрут подачи недоступен. Новое измерение не передано.")
            else:
                result = await driver.position(state, point, claim=claim)
                if result.accepted:
                    if claim and not (await driver.state()).can_send_position:
                        raise SimulationError("Передача источника не подтверждена.")
                    claim = False
                    print(
                        f"Модельное измерение № {result.last_message_no} принято.",
                        flush=True,
                    )
                    if movement.at_destination and state.current:
                        place = (
                            "подачи"
                            if state.current.status == OrderStatus.EN_ROUTE
                            else "высадки"
                        )
                        print(
                            f"Заказ № {state.current.order_id}. Достигнута точка {place}.",
                            flush=True,
                        )
                else:
                    print("Точка отклонена. Проверьте синхронизацию часов.")
        except httpx.TransportError:
            print("Нет связи с API. Сверяем смену на следующем шаге.")
        await asyncio.sleep(max(0, started + SYNC_INTERVAL_S - time.monotonic()))


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", required=True, help="Адрес HTTPS без пути")
    parser.add_argument(
        "--ca", type=Path, help="Публичный сертификат центра стенда в PEM"
    )
    parser.add_argument(
        "--start", required=True, help="ID начальной точки из справочника"
    )
    parser.add_argument(
        "--speed", type=float, default=1, help="Множитель скорости движения для показа"
    )
    parser.add_argument(
        "--claim",
        action="store_true",
        help="Явно возобновить доступную модельную смену",
    )
    args = parser.parse_args()
    base = httpx.URL(args.api)
    if (
        base.scheme != "https"
        or not base.host
        or base.userinfo
        or base.path != "/"
        or base.query
        or base.fragment
    ):
        parser.error("Нужен адрес HTTPS без пути и параметров")
    if not math.isfinite(args.speed) or args.speed < 1:
        parser.error("Множитель скорости должен быть конечным и не меньше 1")
    start = get_catalog().places.get(args.start)
    if start is None:
        parser.error("Выберите начальный ID из data/addresses.geojson")
    context = ssl.create_default_context(cafile=args.ca)
    async with (
        httpx.AsyncClient(
            base_url=base, verify=context, trust_env=False, timeout=10
        ) as client,
        open_router() as roads,
    ):
        driver = Driver(client)
        try:
            await driver.login()
            await transmit(
                driver,
                roads,
                Movement(start.point.coordinates, args.speed),
                claim=args.claim,
            )
        finally:
            if driver.tokens:
                try:
                    await driver.request("POST", "/auth/logout")
                except (httpx.TransportError, SimulationError):
                    print("Не удалось подтвердить выход. Проверьте сессию на стенде.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Источник остановлен. Состояние смены проверьте в приложении.")
    except SimulationError as exc:
        sys.exit(str(exc))
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError, EOFError):
        sys.exit("Проверьте адрес, сертификат и доступность стенда.")
