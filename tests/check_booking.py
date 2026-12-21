"""Явный серверный прогон с PostgreSQL и работающим OSRM из Compose."""

import pytest
from sqlalchemy import select

from app.main import app
from app.orders.models import Order
from tests.auth_helpers import API, headers
from tests.factories import add_on_shift
from tests.order_helpers import ORDERS, QUOTES, cancel, confirm, coords, passenger


@pytest.mark.usefixtures("clock", "demo_auth")
async def test_real_route_snapshot(client, session, test_session_factory):
    async with app.router.lifespan_context(app):
        token = await passenger(client, test_session_factory)
        auth = headers(token)
        async with session.begin():
            await add_on_shift(session, 3, origin=coords("sovetskaya-17"))
        selected = []
        for query, index in (("музей", 0), ("у автовокзала", 0)):
            places = (
                await client.get(f"{API}/places", params={"q": query}, headers=auth)
            ).json()
            selected.append(places["items"][index]["id"])
        assert selected == ["sobornaya-13b", "sovetskaya-134"]
        data = {
            "catalog_version": places["catalog_version"],
            "pickup_id": selected[0],
            "dropoff_id": selected[1],
        }
        response = await client.post(QUOTES, json=data, headers=auth)
        assert response.status_code == 201
        quote = response.json()
        assert (
            quote["price_rub"],
            quote["distance_m"],
            quote["duration_s"],
            quote["pickup_eta_s"],
        ) == (136, 1800, 140.2, 81.9)
        assert len(quote["route_geometry"]["coordinates"]) == 37
        created = await confirm(client, token, quote["quote_id"])
        assert created.status_code == 201
        oid = created.json()["order_id"]
        assert (await cancel(client, token, oid)).status_code == 200
        details = (await client.get(f"{ORDERS}/{oid}", headers=auth)).json()
        assert (
            details["status"] == "cancelled"
            and details["route_geometry"] == quote["route_geometry"]
        )
        order = await session.scalar(select(Order))
        assert order.price_rub == 136 and order.version == 2
