"""Общие входы HTTP и контролируемая дорога. Координаты взяты из справочника."""

from unittest.mock import AsyncMock

from app.geo.catalog import get_catalog
from app.geo.osrm import RoadTrip
from tests.auth_helpers import API, headers, login

QUOTES = f"{API}/quotes"
ORDERS = f"{API}/orders"
ACTIVE = f"{ORDERS}/active"


def places(**changes):
    return {
        "pickup_id": "sobornaya-13b",
        "dropoff_id": "sovetskaya-134",
        "catalog_version": get_catalog().version,
        **changes,
    }


def coords(place_id="sobornaya-13b"):
    return get_catalog().places[place_id].point.coordinates


def fake_router():
    router = AsyncMock()
    router.trip.return_value = RoadTrip(
        distance=4525,
        duration=332.3,
        geometry={
            "type": "LineString",
            "coordinates": [coords(), (41.8, 55.2), coords("sovetskaya-134")],
        },
    )
    router.duration.return_value = 120.0
    return router


async def passenger(client, factory, number=1):
    user = await login(client, factory, number)
    return user["tokens"]["access_token"]


async def quote(client, token, **changes):
    response = await client.post(QUOTES, headers=headers(token), json=places(**changes))
    assert response.status_code == 201, response.text
    return response.json()


async def confirm(client, token, quote_id, *, key=None, **changes):
    return await client.post(
        ORDERS, headers=headers(token, key=key), json={"quote_id": quote_id, **changes}
    )


async def register(client, token):
    data = await quote(client, token)
    assert data["availability"] == "available"
    response = await confirm(client, token, data["quote_id"])
    assert response.status_code == 201, response.text
    return response.json()["order_id"]


async def cancel(client, token, order_id, *, key=None):
    return await client.post(
        f"{ORDERS}/{order_id}/cancel", headers=headers(token, key=key)
    )
