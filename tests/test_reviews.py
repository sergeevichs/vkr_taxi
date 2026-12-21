"""Д05–Д08. T10-06. Решение относится к конкретной подаче и версии."""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.auth.service import dispatcher_logout
from app.core.errors import ServiceError
from app.db.commands import IdempotencyRecord
from app.dispatcher.reviews import (
    ReviewDecision,
    ReviewQuery,
    Serviceability,
    apply_decision,
    list_reviews,
)
from app.drivers.models import DriverProfile, Vehicle
from tests.auth_helpers import API, check_error, dispatcher_login, headers
from tests.driver_helpers import CAR, PICK, SUBMIT, VEHICLES, applicant, decide

pytestmark = pytest.mark.usefixtures("demo_auth")


@pytest.mark.parametrize("reason", [None, "", "   ", "\0"])
def test_reason_required(reason):
    with pytest.raises(ValidationError):
        ReviewDecision(submission_no=1, decision="reject", reason=reason)


@pytest.mark.parametrize("kind", ["driver", "vehicle"])
async def test_rejection_resubmission_and_stale_tabs(
    client, test_session_factory, kind
):
    factory = test_session_factory
    dispatcher = await dispatcher_login(factory)
    token, driver_id, vehicle_id = await applicant(client, factory)
    target = driver_id if kind == "driver" else vehicle_id
    key = uuid4()
    rejected = await decide(
        factory, dispatcher, kind, target, reason="  Исправьте данные  ", key=key
    )
    assert rejected.location == f"/dispatcher/reviews?kind={kind}"
    assert rejected.outcome == "rejected"
    with pytest.raises(ServiceError, match="review_conflict"):
        await decide(factory, dispatcher, kind, target)
    with pytest.raises(ServiceError, match="idempotency_conflict"):
        await decide(factory, dispatcher, kind, target, key=key)
    async with factory() as session:
        query = ReviewQuery(kind=kind, status="rejected")
        page = await list_reviews(session, dispatcher, query)
        (item,) = page.items
        assert item.application.rejection_reason == "Исправьте данные"
        assert item.reviewed_by is not None and item.reviewed_at is not None
        assert item.phone == "+70000000001" and item.name == "Анна"
        assert page.next_cursor is None
        assert not (
            await list_reviews(
                session, dispatcher, ReviewQuery(kind=kind, status="approved")
            )
        ).items

    if kind == "driver":
        path, body = SUBMIT, {"name": "Ирина"}
    else:
        await decide(factory, dispatcher, "driver", driver_id)
        check_error(
            await client.put(
                PICK, headers=headers(token), json={"vehicle_id": vehicle_id}
            ),
            409,
            "vehicle_unavailable",
        )
        path, body = f"{VEHICLES}/{target}/resubmit", {**CAR, "color": "Синий"}
    response = await client.post(path, headers=headers(token), json=body)
    assert response.status_code == 200
    app = response.json()
    assert app[f"{kind}_id"] == target
    assert (app["submission_no"], app["review_status"], app["rejection_reason"]) == (
        2,
        "pending",
        None,
    )
    assert not {"reviewed_by", "reviewed_at", "service_version"} & set(app)
    with pytest.raises(ServiceError, match="review_conflict"):
        await decide(factory, dispatcher, kind, target)
    assert (
        await decide(
            factory, dispatcher, kind, target, reason="Исправьте данные", key=key
        )
        == rejected
    )
    async with factory() as session:
        model = DriverProfile if kind == "driver" else Vehicle
        row = await session.get(model, target)
        assert row.review_status == "pending" and row.submission_no == 2
        assert row.reviewed_by is None and row.reviewed_at is None
        saved = await session.scalar(
            select(IdempotencyRecord).where(IdempotencyRecord.request_key == key)
        )
        assert saved.response_status == 303 and dispatcher not in str(
            saved.response_body
        )
    await decide(factory, dispatcher, kind, target, number=2)
    if kind == "driver":
        assert (await client.get(f"{API}/me", headers=headers(token))).json()[
            "name"
        ] == "Ирина"
        check_error(
            await client.post(SUBMIT, headers=headers(token), json={"name": "Иван"}),
            409,
            "review_conflict",
        )
    else:
        (vehicle,) = (await client.get(VEHICLES, headers=headers(token))).json()[
            "items"
        ]
        assert vehicle["color"] == "Синий" and vehicle["review_status"] == "approved"


async def test_service_versions_and_dispatcher_access(client, test_session_factory):
    factory = test_session_factory
    dispatcher = await dispatcher_login(factory)
    token, driver, car = await applicant(client, factory)
    query = ReviewQuery(kind="vehicle", status="approved")
    saved_key = uuid4()
    async with factory() as session:

        async def change(version, flag, key=None):
            data = Serviceability(expected_service_version=version, is_serviceable=flag)
            return await apply_decision(
                session, dispatcher, key or uuid4(), query, car, data
            )

        with pytest.raises(ServiceError, match="session_invalid"):
            await list_reviews(session, token, query)
        with pytest.raises(ServiceError, match="vehicle_unavailable"):
            await change(1, False)
        await decide(factory, dispatcher, "vehicle", car)
        check_error(
            await client.put(PICK, headers=headers(token), json={"vehicle_id": car}),
            403,
            "role_forbidden",
        )
        await decide(factory, dispatcher, "driver", driver)
        await change(1, True)
        saved = await change(1, False, saved_key)
        assert saved.location == "/dispatcher/reviews?kind=vehicle&status=approved"
        check_error(
            await client.put(PICK, headers=headers(token), json={"vehicle_id": car}),
            409,
            "vehicle_unavailable",
        )
        await change(2, True)
        await change(3, False)
        with pytest.raises(ServiceError, match="stale_decision"):
            await change(2, True)
        assert await change(1, False, saved_key) == saved
        (item,) = (await list_reviews(session, dispatcher, query)).items
        assert item.service_version == 4 and not item.application.is_serviceable
        assert item.application.review_status == "approved"
        await dispatcher_logout(session, dispatcher)
        with pytest.raises(ServiceError, match="session_invalid"):
            await change(1, False, saved_key)


async def test_inactive_person_is_not_approved(client, test_session_factory):
    dispatcher = await dispatcher_login(test_session_factory)
    token, driver, car = await applicant(client, test_session_factory)
    assert (
        await client.post(f"{API}/me/deactivate", headers=headers(token))
    ).status_code == 204
    for kind, target in (("driver", driver), ("vehicle", car)):
        with pytest.raises(ServiceError, match="account_inactive"):
            await decide(test_session_factory, dispatcher, kind, target)


async def test_review_pagination(test_session_factory):
    from tests.factories import add_driver

    token = await dispatcher_login(test_session_factory, number=1)
    async with test_session_factory() as session:
        async with session.begin():
            for i in range(2, 24):
                await add_driver(session, i)
        for kind in ("driver", "vehicle"):
            first = await list_reviews(session, token, ReviewQuery(kind=kind))
            second = await list_reviews(
                session, token, ReviewQuery(kind=kind, cursor=first.next_cursor)
            )
            assert len(first.items) == 20 and len(second.items) == 2
            assert len({item.phone for item in first.items + second.items}) == 22
            assert second.next_cursor is None
    for cursor in ("", "0", "9999999999999999", "-1", "abc"):
        with pytest.raises(ValidationError):
            ReviewQuery(kind="driver", cursor=cursor)
