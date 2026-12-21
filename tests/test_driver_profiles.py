"""T06-02. Владелец, повтор и независимый допуск водителя и машины."""

from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db.commands import IdempotencyRecord
from app.drivers.models import DriverProfile, Vehicle
from tests.auth_helpers import API, check_error, headers, login
from tests.driver_helpers import CAR, DRIVER, PICK, SUBMIT, VEHICLES

pytestmark = pytest.mark.usefixtures("demo_auth")


async def test_profile_application_and_replay(client, test_session_factory, session):
    result = await login(client, test_session_factory)
    token = result["tokens"]["access_token"]
    request = headers(token)
    assert (await client.get(f"{DRIVER}/profile", headers=request)).json() == {
        "profile": None
    }
    check_error(await client.get(VEHICLES, headers=request), 403, "role_forbidden")
    check_error(
        await client.post(SUBMIT, headers=request, json={"name": "  "}),
        422,
        "invalid_input",
    )
    check_error(
        await client.post(SUBMIT, headers=request, json={"name": "А" * 101}),
        422,
        "invalid_input",
    )

    success = await client.post(SUBMIT, headers=request, json={"name": " Анна "})
    assert success.status_code == 200
    profile = success.json()
    assert profile == {
        "driver_id": profile["driver_id"],
        "name": "Анна",
        "selected_vehicle_id": None,
        "review_status": "pending",
        "submission_no": 1,
        "rejection_reason": None,
    }
    assert (await client.get(f"{DRIVER}/profile", headers=request)).json() == {
        "profile": profile
    }
    assert (
        await client.post(SUBMIT, headers=request, json={"name": "Анна"})
    ).json() == profile
    check_error(
        await client.post(SUBMIT, headers=request, json={"name": "Иван"}),
        409,
        "idempotency_conflict",
    )
    check_error(
        await client.post(SUBMIT, headers=headers(token), json={"name": "Иван"}),
        409,
        "review_conflict",
    )
    me = (await client.get(f"{API}/me", headers=request)).json()
    assert me["name"] == "Анна" and me["driver_profile_id"] == profile["driver_id"]
    assert me["driver_review_status"] == "pending"
    assert await session.scalar(select(func.count()).select_from(DriverProfile)) == 1
    assert (
        await session.scalar(select(func.count()).select_from(IdempotencyRecord)) == 1
    )


async def test_vehicle_owner_and_number(client, test_session_factory, session):
    first, second = [
        (await login(client, test_session_factory, number))["tokens"]["access_token"]
        for number in (1, 2)
    ]
    key = str(uuid4())
    for name, token in (("Иван", first), ("Ольга", second)):
        response = await client.post(
            SUBMIT, headers=headers(token, key=key), json={"name": name}
        )
        assert response.status_code == 200 and response.json()["name"] == name

    same = headers(first, key=key)
    created = await client.post(VEHICLES, headers=same, json=CAR)
    assert created.status_code == 201
    car = created.json()
    assert car == {
        **CAR,
        "plate": "А001АА62",
        "vehicle_id": car["vehicle_id"],
        "is_serviceable": True,
        "review_status": "pending",
        "submission_no": 1,
        "rejection_reason": None,
    }
    again = await client.post(VEHICLES, headers=same, json={**CAR, "plate": "А001АА62"})
    assert again.status_code == 201 and again.json() == car
    check_error(
        await client.post(VEHICLES, headers=same, json={**CAR, "make": "Тест"}),
        409,
        "idempotency_conflict",
    )
    for token in (first, second):
        check_error(
            await client.post(
                VEHICLES, headers=headers(token), json={**CAR, "plate": "А001АА62"}
            ),
            409,
            "vehicle_unavailable",
        )
    assert (await client.get(VEHICLES, headers=headers(first))).json() == {
        "items": [car]
    }
    assert (await client.get(VEHICLES, headers=headers(second))).json() == {"items": []}
    for path in (car["vehicle_id"], 2147483647):
        check_error(
            await client.post(
                f"{VEHICLES}/{path}/resubmit", headers=headers(second), json=CAR
            ),
            404,
            "not_found",
        )
        check_error(
            await client.put(PICK, headers=headers(second), json={"vehicle_id": path}),
            404,
            "not_found",
        )
    check_error(
        await client.post(
            f"{VEHICLES}/{car['vehicle_id']}/resubmit", headers=headers(first), json=CAR
        ),
        409,
        "review_conflict",
    )
    assert await session.scalar(select(func.count()).select_from(Vehicle)) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"plate": "А001АА"},
        {"plate": "Ж001АА62"},
        {"plate": "А001АА6"},
        {"plate": "00000"},
        {"make": " "},
        {"model": "\0"},
        {"color": None},
        {"driver_id": 1},
        {"review_status": "approved"},
        {"is_serviceable": True},
    ],
)
async def test_invalid_vehicle_fields(client, test_session_factory, changes):
    token = (await login(client, test_session_factory))["tokens"]["access_token"]
    check_error(
        await client.post(VEHICLES, headers=headers(token), json={**CAR, **changes}),
        422,
        "invalid_input",
    )
