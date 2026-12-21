from uuid import uuid4

from app.dispatcher.reviews import ReviewDecision, ReviewQuery, apply_decision
from tests.auth_helpers import API, headers, login

DRIVER = f"{API}/driver"
SUBMIT = f"{DRIVER}/profile/submit"
VEHICLES = f"{DRIVER}/vehicles"
PICK = f"{DRIVER}/selected-vehicle"
OPEN = f"{DRIVER}/shift/open"
CLOSE = f"{DRIVER}/shift/close"
AVAILABILITY = f"{DRIVER}/shift/availability"
STATE = f"{DRIVER}/state"
POSITION = f"{DRIVER}/position"
HEARTBEAT = f"{DRIVER}/heartbeat"
CAR = {"plate": "a 001 aa 62", "make": "Марка", "model": "Модель", "color": "Белый"}


async def decide(factory, dispatcher, kind, target, *, number=1, reason=None, key=None):
    decision = ReviewDecision(
        submission_no=number,
        decision="approve" if reason is None else "reject",
        reason=reason,
    )
    async with factory() as session:
        return await apply_decision(
            session,
            dispatcher,
            key or uuid4(),
            ReviewQuery(kind=kind),
            target,
            decision,
        )


async def applicant(client, factory, number=1):
    result = await login(client, factory, number)
    token = result["tokens"]["access_token"]
    response = await client.post(SUBMIT, headers=headers(token), json={"name": "Анна"})
    assert response.status_code == 200
    profile = response.json()
    response = await client.post(
        VEHICLES, headers=headers(token), json={**CAR, "plate": f"А{number:03d}АА62"}
    )
    assert response.status_code == 201
    return token, profile["driver_id"], response.json()["vehicle_id"]


async def ready_driver(client, factory, dispatcher, number=1):
    token, driver_id, vehicle_id = await applicant(client, factory, number)
    await decide(factory, dispatcher, "driver", driver_id)
    await decide(factory, dispatcher, "vehicle", vehicle_id)
    response = await client.put(
        PICK, headers=headers(token), json={"vehicle_id": vehicle_id}
    )
    assert response.status_code == 200
    return token, driver_id, vehicle_id


def opening(vehicle_id, shift_no=0, source="device"):
    return {
        "position_source": source,
        "expected_vehicle_id": vehicle_id,
        "expected_shift_no": shift_no,
    }


def point(measured_at, **changes):
    return {
        "shift_no": 1,
        "source": "device",
        "message_no": 1,
        "accuracy_m": 15,
        "latitude": 55.0,
        "longitude": 41.0,
        "measured_at": measured_at.isoformat().replace("+00:00", "Z"),
        **changes,
    }
