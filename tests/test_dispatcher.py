"""Д01–Д11. Отправляем значения из отрисованных форм через HTTP."""

from datetime import timedelta
from html.parser import HTMLParser

import pytest
from sqlalchemy import select

from app.auth.service import console_code
from app.dispatch.search import Step
from app.dispatcher.forms import LOGIN, SESSION
from app.drivers.models import Vehicle
from app.geo.osrm import RoutingError, RoutingFailure
from app.orders.models import Order, OrderEvent
from tests.auth_helpers import dispatcher_login, headers, request_login
from tests.dispatch_helpers import accepted, drive, locate, state, step, underway
from tests.driver_helpers import HEARTBEAT, applicant
from tests.factories import add_order, add_user
from tests.order_helpers import cancel, register

pytestmark = pytest.mark.usefixtures("demo_auth", "clock")
ORDERS = "/dispatcher/orders"
REVIEWS = "/dispatcher/reviews"
LOGIN_URL = "/dispatcher/login"


class Forms(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.fields = {}
        self.action = None
        self.links = []
        self.feed(response.text)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form":
            self.action = values["action"]
            self.fields[self.action] = {}
        if tag == "input" and values.get("type") == "hidden":
            self.fields[self.action][values["name"]] = values["value"]
        if tag == "a":
            self.links.append(values["href"])


async def read(browser, url):
    response = await browser.get(url)
    assert (
        response.status_code == 200 and response.headers["cache-control"] == "no-store"
    )
    assert "text/html" in response.headers["content-type"]
    return response


@pytest.fixture
async def browser(client):
    client.base_url = "https://testserver"
    return client


@pytest.fixture
async def desk(browser, crew):
    browser.cookies.set(SESSION, crew.dispatcher)
    return browser


async def test_login_browser_binding_otp_scope_and_logout(
    browser, test_session_factory, clock
):
    factory = test_session_factory
    async with factory.begin() as s:
        await add_user(s, 10, dispatcher=True)
    for url in (ORDERS, REVIEWS, f"{ORDERS}/1"):
        response = await browser.get(url)
        assert response.status_code == 401 and "Служебный вход" in response.text
    form_url = LOGIN_URL + "/request"
    verify = LOGIN_URL + "/verify"
    login = await read(browser, LOGIN_URL)
    initial = browser.cookies[LOGIN]
    cookie = login.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Secure" in cookie
    issue = {**Forms(login).fields[form_url], "phone": "+70000000010"}
    assert (
        await browser.post(form_url, data={"phone": issue["phone"]})
    ).status_code == 403
    browser.cookies.clear()
    assert (await browser.post(form_url, data=issue)).status_code == 403
    login = await read(browser, LOGIN_URL)
    assert browser.cookies[LOGIN] != initial
    issue.update(Forms(login).fields[form_url])
    response = await browser.post(form_url, data=issue)
    assert response.status_code == 200 and "МСК" in response.text
    data = Forms(response).fields[verify]
    async with factory() as s:
        code = await console_code(s, int(data["challenge_id"]))
    assert code not in response.text
    retry = await browser.post(form_url, data=issue)
    assert retry.status_code == 429 and retry.headers["retry-after"] == "60"
    mobile = await request_login(browser, factory, 1)
    assert (await browser.post(verify, data={**data, **mobile})).status_code == 401
    assert (await browser.post(verify, data={**data, "code": "bad"})).status_code == 401
    assert (
        await browser.post(verify, data={**data, "code": code, "name": "Подмена"})
    ).status_code == 422
    response = await browser.post(verify, data={**data, "code": code})
    assert response.status_code == 303 and response.headers["location"] == ORDERS
    token = browser.cookies[SESSION]
    assert token != initial and LOGIN not in browser.cookies
    assert (
        "HttpOnly" in response.headers["set-cookie"]
        and "Secure" in response.headers["set-cookie"]
    )
    home = await read(browser, ORDERS)
    assert token not in home.text and code not in home.text
    url = "/dispatcher/logout"
    logout = Forms(home).fields[url]
    assert logout["csrf_token"] != issue["csrf_token"]
    assert (
        await browser.post(url, data={"csrf_token": issue["csrf_token"]})
    ).status_code == 403
    assert (await browser.post(url, data=logout)).status_code == 303
    assert SESSION not in browser.cookies
    browser.cookies.set(SESSION, token)
    assert (await browser.get(ORDERS)).status_code == 401


async def test_review_tabs_correction_service_version_and_replay(
    browser, test_session_factory
):
    factory = test_session_factory
    browser.cookies.set(SESSION, await dispatcher_login(factory))
    _, driver, car = await applicant(browser, factory)
    url = f"/dispatcher/drivers/{driver}/review?kind=driver&status=pending"
    listing = REVIEWS + "?kind=driver&status=pending"
    a = Forms(await read(browser, listing)).fields[url]
    b = Forms(await read(browser, listing)).fields[url]
    assert a["request_key"] != b["request_key"]
    for fields, expected in [
        ({**a, "csrf_token": ""}, 403),
        ({**a, "actor_id": "10"}, 422),
        ({**a, "request_key": "bad"}, 422),
    ]:
        assert (
            await browser.post(url, data={**fields, "decision": "approve"})
        ).status_code == expected
    bad = await browser.post(
        url, data={**a, "decision": "unknown", "reason": "Проверить <сведения>"}
    )
    assert bad.status_code == 422 and "Проверить &lt;сведения&gt;" in bad.text
    for _ in range(2):
        result = await browser.post(url, data={**a, "decision": "approve"})
        assert result.status_code == 303 and result.headers["location"] == listing
    assert (
        await browser.post(
            url, data={**b, "decision": "reject", "reason": "Старая вкладка"}
        )
    ).status_code == 409
    assert (
        await browser.post(url, data={**a, "decision": "approve", "csrf_token": ""})
    ).status_code == 403
    listing = REVIEWS + "?kind=vehicle"
    url = f"/dispatcher/vehicles/{car}/review?kind=vehicle"
    fields = Forms(await read(browser, listing)).fields[url]
    assert (
        await browser.post(url, data={**fields, "decision": "reject"})
    ).status_code == 422
    assert (
        await browser.post(url, data={**fields, "decision": "approve"})
    ).status_code == 303
    update = f"/dispatcher/vehicles/{car}/serviceability?kind=vehicle"
    old = Forms(await read(browser, listing)).fields[update]
    for value in ("false", "true"):
        fields = Forms(await read(browser, listing)).fields[update]
        assert (
            await browser.post(update, data={**fields, "is_serviceable": value})
        ).status_code == 303
    conflict = await browser.post(update, data={**old, "is_serviceable": "false"})
    assert conflict.status_code == 409 and "stale_decision" in conflict.text
    assert (
        int(Forms(conflict).fields[update]["expected_service_version"])
        == int(old["expected_service_version"]) + 2
    )
    browser.cookies.clear()
    assert (
        await browser.post(url, data={**a, "decision": "approve"})
    ).status_code == 401


async def test_order_filters_cursor_and_invalid_return(desk, test_session_factory):
    async with test_session_factory.begin() as s:
        user = await add_user(s, 7)
        items = [await add_order(s, user.id, "completed") for _ in range(21)]
    url = ORDERS + "?status=completed&needs_review=false"
    listing = Forms(await read(desk, url))
    assert (
        f"{ORDERS}/{items[-1].id}?status=completed&needs_review=false" in listing.links
    )
    next_page = next(link for link in listing.links if "cursor=" in link)
    async with test_session_factory.begin() as s:
        await add_order(s, user.id, "completed")
    links = Forms(await read(desk, next_page)).links
    assert any(link.startswith(f"{ORDERS}/{items[0].id}?") for link in links)
    assert not any(link.startswith(f"{ORDERS}/{items[-1].id}?") for link in links)
    for invalid in (
        "?cursor=x",
        "?order_id=0",
        "?needs_review=maybe",
        "?return_to=https://example.org",
        "?status=completed&status=waiting",
    ):
        assert (await desk.get(ORDERS + invalid)).status_code == 422
    assert (await desk.get(ORDERS + "/2147483648")).status_code == 422
    assert (await desk.get(ORDERS + "/1234")).status_code == 404


def resolution(page, oid, choice, **changes):
    url, fields = next(
        (url, fields)
        for url, fields in Forms(page).fields.items()
        if url.startswith(f"{ORDERS}/{oid}/resolve")
    )
    return url, {
        **fields,
        "decision": choice,
        "reason": "Проверено диспетчером",
        **changes,
    }


async def test_arrival_history_and_no_show(
    desk, test_session_factory, roads, crew, clock
):
    oid, job = await accepted(desk, test_session_factory, roads, crew)
    await locate(desk, crew.driver, clock, accuracy=80)
    await drive(desk, crew.driver, job, "arrive")
    clock.now += timedelta(seconds=5)
    await locate(desk, crew.driver, clock)
    filter_ = "?status=en_route&needs_review=true"
    url = f"{ORDERS}/{oid}" + filter_
    assert url in Forms(await read(desk, ORDERS + filter_)).links
    view = await read(desk, url)
    assert ORDERS + filter_ in Forms(view).links
    assert "На момент сообщения" in view.text and "Сейчас" in view.text
    assert "80.0 м" in view.text and "10.0 м" in view.text
    action, form = resolution(view, oid, "confirm_arrival")
    assert (await desk.post(action, data={**form, "reason": "  "})).status_code == 422
    for _ in range(2):
        response = await desk.post(action, data=form)
        assert response.status_code == 303 and response.headers["location"] == url
    assert (
        await desk.post(action, data={**form, "csrf_token": "bad"})
    ).status_code == 403
    assert "Подтвердить прибытие" not in (await read(desk, url)).text
    clock.now += timedelta(seconds=300)
    await drive(desk, crew.driver, job, "no-show")
    view = await read(desk, url)
    action, form = resolution(view, oid, "confirm_no_show")
    assert "Подтвердить неявку" in view.text
    assert (await desk.post(action, data=form)).status_code == 303
    card = await read(desk, url)
    assert "Отменён" in card.text and "/resolve" not in card.text
    assert "Проверено диспетчером" in card.text


@pytest.mark.parametrize("decision", ["confirm_breakdown", "reject_report"])
async def test_two_tabs_next_cancelled_and_output_escape(
    desk, test_session_factory, crew, roads, decision
):
    a, current = await underway(desk, test_session_factory, roads, crew)
    b, following = await accepted(desk, test_session_factory, roads, crew, crew.second)
    comment = "<сведения>" + "проверка" * 80
    await drive(desk, crew.driver, current, "breakdown", body={"comment": comment})
    url = f"{ORDERS}/{a}"
    view = await read(desk, url)
    assert "&lt;сведения&gt;" in view.text and comment not in view.text
    linked = await read(desk, f"{ORDERS}/{b}")
    assert "/resolve" not in linked.text and url in Forms(linked).links
    action, fields = resolution(view, a, decision)
    assert fields["expected_next_assignment_id"] == str(following)
    assert (
        await desk.post(
            action,
            data={
                k: v for k, v in fields.items() if k != "expected_next_assignment_id"
            },
        )
    ).status_code == 422
    await cancel(desk, crew.second, b)
    conflict = await desk.post(action, data=fields)
    assert conflict.status_code == 409 and "stale_decision" in conflict.text
    _, again = resolution(conflict, a, decision)
    assert (
        again["expected_next_assignment_id"] == ""
        and again["request_key"] != fields["request_key"]
    )
    assert (await desk.post(action, data=again)).status_code == 303
    async with test_session_factory() as s:
        assert (await s.get(Order, b)).status == "cancelled"
        assert (await s.get(Order, a)).status == (
            "interrupted" if decision == "confirm_breakdown" else "in_trip"
        )


async def test_cancel_during_breakdown_and_separate_vehicle_check(
    desk, test_session_factory, crew, roads
):
    oid, job = await accepted(desk, test_session_factory, roads, crew)
    await drive(desk, crew.driver, job, "breakdown", body={})
    card = f"{ORDERS}/{oid}"
    url, data = resolution(await read(desk, card), oid, "confirm_breakdown")
    listing = REVIEWS + "?kind=vehicle"
    assert "/serviceability" not in (await read(desk, listing)).text
    await cancel(desk, crew.first, oid)
    assert (await desk.post(url, data=data)).status_code == 409
    assert "/resolve" not in (await read(desk, card)).text
    view = await read(desk, listing)
    assert "Неисправна" in view.text
    update = f"/dispatcher/vehicles/{crew.vehicle_id}/serviceability?kind=vehicle"
    fields = Forms(view).fields[update]
    assert (
        await desk.post(update, data={**fields, "is_serviceable": "true"})
    ).status_code == 303
    async with test_session_factory() as s:
        assert (await s.get(Vehicle, crew.vehicle_id)).is_serviceable
        assert (await s.get(Order, oid)).status == "cancelled"


async def test_two_outages_same_version(desk, test_session_factory, crew, roads, clock):
    oid, _ = await accepted(desk, test_session_factory, roads, crew)
    page = f"{ORDERS}/{oid}"
    queue = ORDERS + "?needs_review=true"
    clock.now += timedelta(seconds=30)
    assert page + "?needs_review=true" not in Forms(await read(desk, queue)).links
    clock.now += timedelta(microseconds=1)
    assert "Нет связи" in (await read(desk, queue)).text
    action, data = resolution(await read(desk, page), oid, "confirm_unavailable")
    assert (
        await desk.post(HEARTBEAT, headers=headers(crew.driver), json={"shift_no": 1})
    ).status_code == 204
    assert (await desk.post(action, data=data)).status_code == 409
    clock.now += timedelta(seconds=31)
    response = await desk.post(action, data=data)
    assert response.status_code == 409
    _, fresh = resolution(response, oid, "confirm_unavailable")
    assert data["expected_version"] == fresh["expected_version"]
    assert fresh["expected_last_seen_at"].endswith(".000001Z")
    assert (await desk.post(action, data=fresh)).status_code == 303
    assert (await state(desk, crew.driver))["shift_state"] == "closed"


async def test_resume_after_recovery(desk, test_session_factory, crew, roads):
    oid = await register(desk, crew.first)
    roads.duration.side_effect = RoutingError(RoutingFailure.INVALID)
    assert await step(test_session_factory, oid, roads) == Step.REVIEW
    url = f"{ORDERS}/{oid}"
    card = await read(desk, url)
    assert "Позиция 0" in card.text and "Некорректный ответ OSRM" in card.text
    action, data = resolution(card, oid, "resume_search")
    assert "assignment_id" not in data
    roads.duration.side_effect = None
    assert (await desk.post(action, data=data)).status_code == 303
    assert await step(test_session_factory, oid, roads) == Step.BUILT
    assert await step(test_session_factory, oid, roads) == Step.OFFERED
    assert (await desk.post(action, data=data)).status_code == 303
    async with test_session_factory() as s:
        assert list(
            await s.scalars(select(OrderEvent.sequence).order_by(OrderEvent.sequence))
        ) == [1, 2, 3, 4]
