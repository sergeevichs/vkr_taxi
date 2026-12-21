"""Шаг очереди вызывается явно до P11. Время операций берётся из фикстуры clock."""

from dataclasses import dataclass

from app.dispatch.search import Step, search_step
from tests.auth_helpers import dispatcher_login, headers
from tests.driver_helpers import (
    AVAILABILITY,
    DRIVER,
    OPEN,
    POSITION,
    STATE,
    opening,
    point,
    ready_driver,
)
from tests.order_helpers import coords, passenger, register


async def step(factory, order_id, roads):
    async with factory() as s:
        return await search_step(s, order_id, roads)


async def issue(factory, order_id, roads):
    assert await step(factory, order_id, roads) == Step.BUILT
    assert await step(factory, order_id, roads) == Step.OFFERED


async def state(client, token):
    response = await client.get(STATE, headers=headers(token))
    assert response.status_code == 200, response.text
    return response.json()


async def respond(client, token, offer_id, action="accept", *, key=None):
    return await client.post(
        f"{DRIVER}/offers/{offer_id}/{action}", headers=headers(token, key=key)
    )


async def drive(client, token, assignment_id, action, *, key=None, body=None):
    return await client.post(
        f"{DRIVER}/assignments/{assignment_id}/{action}",
        headers=headers(token, key=key),
        **({"json": body} if body is not None else {}),
    )


async def locate(client, token, clock, place_id="sobornaya-13b", *, accuracy=10):
    last = (await state(client, token))["last_message_no"]
    lon, lat = coords(place_id)
    data = point(
        clock.now,
        longitude=lon,
        latitude=lat,
        message_no=(last or 0) + 1,
        accuracy_m=accuracy,
    )
    result = await client.put(POSITION, headers=headers(token), json=data)
    assert result.status_code == 200 and result.json()["accepted"], result.text


@dataclass
class Crew:
    driver: str
    driver_id: int
    vehicle_id: int
    dispatcher: str
    first: str
    second: str


async def setup_crew(client, factory, clock):
    dispatcher = await dispatcher_login(factory)
    first = await passenger(client, factory, 1)
    second = await passenger(client, factory, 2)
    driver, driver_id, car = await ready_driver(client, factory, dispatcher, 3)
    response = await client.post(OPEN, headers=headers(driver), json=opening(car))
    assert response.status_code == 200
    await locate(client, driver, clock)
    response = await client.put(
        AVAILABILITY,
        headers=headers(driver),
        json={"shift_no": 1, "accepts_offers": True},
    )
    assert response.status_code == 200
    return Crew(driver, driver_id, car, dispatcher, first, second)


async def sent(client, factory, roads, crew, token=None):
    oid = await register(client, token or crew.first)
    await issue(factory, oid, roads)
    offer = (await state(client, crew.driver))["offer"]
    assert offer["order_id"] == oid
    return oid, offer["offer_id"]


async def accepted(client, factory, roads, crew, token=None, *, key=None):
    oid, offer_id = await sent(client, factory, roads, crew, token)
    response = await respond(client, crew.driver, offer_id, key=key)
    assert response.status_code == 200, response.text
    return oid, response.json()["assignment_id"]


async def arrive(client, crew, job):
    result = await drive(client, crew.driver, job, "arrive")
    assert result.status_code == 200 and result.json()["result"] == "arrived", (
        result.text
    )


async def start(client, crew, job):
    result = await drive(
        client, crew.driver, job, "start", body={"destination_confirmed": True}
    )
    assert result.status_code == 200 and result.json()["status"] == "in_trip", (
        result.text
    )


async def underway(client, factory, roads, crew):
    oid, job = await accepted(client, factory, roads, crew)
    await arrive(client, crew, job)
    await start(client, crew, job)
    return oid, job


async def complete(client, crew, job, *, key=None):
    return await drive(
        client, crew.driver, job, "complete", key=key, body={"cash_received": True}
    )
