"""Соответствие таблице М14–М32. Права и обязательность ключа на уровне HTTP."""

import pytest

from tests.auth_helpers import check_error, login
from tests.driver_helpers import DRIVER

# Метод, путь, статус успеха, требуется ли ключ команды.
OPERATIONS = (
    ("get", "profile", 200, False),
    ("post", "profile/submit", 200, True),
    ("get", "vehicles", 200, False),
    ("post", "vehicles", 201, True),
    ("post", "vehicles/{vehicle_id}/resubmit", 200, True),
    ("put", "selected-vehicle", 200, True),
    ("post", "shift/open", 200, True),
    ("put", "shift/availability", 200, True),
    ("post", "shift/close", 200, True),
    ("put", "position", 200, False),
    ("post", "heartbeat", 204, False),
    ("get", "state", 200, False),
    ("post", "offers/{offer_id}/accept", 200, True),
    ("post", "offers/{offer_id}/decline", 200, True),
    ("post", "assignments/{assignment_id}/arrive", 200, True),
    ("post", "assignments/{assignment_id}/start", 200, True),
    ("post", "assignments/{assignment_id}/complete", 200, True),
    ("post", "assignments/{assignment_id}/no-show", 200, True),
    ("post", "assignments/{assignment_id}/breakdown", 200, True),
)


@pytest.mark.usefixtures("demo_auth")
async def test_driver_contracts(client, test_session_factory):
    schema = (await client.get("/openapi.json")).json()
    token = (await login(client, test_session_factory))["tokens"]["access_token"]
    auth = {"Authorization": f"Bearer {token}"}
    for method, suffix, status, requires_key in OPERATIONS:
        path = f"{DRIVER}/{suffix}"
        operation = schema["paths"][path][method]
        assert operation["security"] == [{"HTTPBearer": []}]
        keys = [
            item
            for item in operation.get("parameters", [])
            if item["name"] == "Idempotency-Key"
        ]
        assert len(keys) == int(requires_key)
        if keys:
            assert keys[0]["required"] and keys[0]["schema"]["format"] == "uuid"
        assert str(status) in operation["responses"]
        if status == 204:
            assert "content" not in operation["responses"]["204"]
        error = operation["responses"]["422"]["content"]["application/json"]["schema"]
        assert error["$ref"].endswith("/ErrorResponse")
        no_body = method == "get" or suffix.rsplit("/", 1)[-1] in {
            "accept",
            "decline",
            "arrive",
            "no-show",
        }
        assert ("requestBody" not in operation) == no_body
        if not no_body:
            body = operation["requestBody"]["content"]["application/json"]["schema"][
                "$ref"
            ].split("/")[-1]
            assert (
                schema["components"]["schemas"][body]["additionalProperties"] is False
            )
        url = path.format(vehicle_id=1, offer_id=1, assignment_id=1)
        check_error(await client.request(method, url), 401, "session_invalid")
        if requires_key and no_body:
            check_error(
                await client.request(method, url, headers=auth), 422, "invalid_input"
            )
        check_error(
            await client.request(method, url + "?driver_id=1", headers=auth),
            422,
            "invalid_input",
        )

    models = schema["components"]["schemas"]
    assert models["Confirmed"]["const"] is True
    assert set(models["Accepted"]["properties"]) == {
        "order_id",
        "version",
        "status",
        "assignment_id",
        "kind",
    }
    assert set(models["Declined"]["properties"]) == {"offer_id", "outcome"}
    assert set(models["Report"]["properties"]) == {
        "order_id",
        "version",
        "status",
        "result",
    }
    assert set(models["VehicleInfo"]["properties"]) == {
        "vehicle_id",
        "plate",
        "make",
        "model",
        "color",
        "is_serviceable",
        "review_status",
        "rejection_reason",
        "submission_no",
    }
    assert set(models["DriverState"]["properties"]) == {
        "server_time",
        "shift_state",
        "shift_no",
        "position_source",
        "can_send_position",
        "can_claim_position",
        "selected_vehicle_id",
        "accepts_offers",
        "has_contact",
        "last_message_no",
        "position_status",
        "last_measured_at",
        "current",
        "next",
        "offer",
    }
    assert models["PositionUpdate"]["properties"]["claim_source"]["default"] is False
    check_error(
        await client.post(
            f"{DRIVER}/profile/submit", headers=auth, json={"name": "Анна"}
        ),
        422,
        "invalid_input",
    )
    check_error(
        await client.get(f"{DRIVER}/state", headers=auth), 403, "role_forbidden"
    )
