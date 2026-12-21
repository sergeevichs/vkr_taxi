"""T13-01–02. Отдельные контролируемые времена, без настоящего дорожного графа."""

from dataclasses import replace

import pytest

from app.dispatch.matching import Strategy
from app.geo.osrm import RoadTrip, RoutingError, RoutingFailure
from experiments.model import Simulation
from experiments.scenarios import SCENARIOS, Driver, Request, Scenario, point

A, B, C = Strategy


class Roads:
    def __init__(self, remaining=120):
        self.remaining = remaining

    async def duration(self, start, end):
        if start == point("lenina-3a") and end == point("sovetskaya-17"):
            return self.remaining
        if start == point("sovetskaya-17"):
            return 180
        return 420

    async def trip(self, start, end):
        return RoadTrip(
            distance=1000,
            duration=await self.duration(start, end),
            geometry={"type": "LineString", "coordinates": [start, end]},
        )


@pytest.mark.parametrize(
    ("remaining", "kind", "eta", "arrival"),
    [
        (120, "next", 297, 300),
        (2, "current", 180, 183),
        (3, "current", 180, 183),
    ],
)
async def test_dropoff_before_or_after_answer(remaining, kind, eta, arrival):
    run = await Simulation(SCENARIOS[2], C, Roads(remaining)).run()
    (row,) = run.results
    (agreed,) = [event for event in run.events if event["event"] == "accepted"]
    assert (row.first_driver_id, row.first_assigned_at, agreed["kind"]) == (2, 3, kind)
    assert (row.forecast_at_assignment_s, row.arrived_at, row.error_s) == (
        eta,
        arrival,
        0,
    )


async def test_delay_is_external():
    normal = await Simulation(SCENARIOS[2], C, Roads()).run()
    late = await Simulation(SCENARIOS[3], C, Roads()).run()
    assert [e for e in normal.events if e["at"] < 10] == [
        e for e in late.events if e["at"] < 10
    ]
    assert late.results[0].forecast_at_assignment_s == 297
    assert (late.results[0].arrived_at, late.results[0].error_s) == (540, -240)
    positions = [r for r in late.positions if r["driver_id"] == 2]
    assert [r["at"] for r in positions[:3]] == [5, 10, 15]
    assert (
        positions[0]["coordinates"]
        != positions[1]["coordinates"]
        == positions[2]["coordinates"]
    )


async def test_decline_silence_and_expiration():
    run = await Simulation(SCENARIOS[4], B, Roads()).run()
    assert [
        (e["at"], e["event"], e["driver_id"])
        for e in run.events
        if "driver_id" in e and e["at"] <= 21
    ] == [
        (0, "offered", 1),
        (3, "declined", 1),
        (3, "offered", 2),
        (18, "expired", 2),
        (18, "offered", 3),
        (21, "accepted", 3),
    ]
    assert run.results[0].offer_count == 3
    assert run.results[0].first_assigned_at == 21


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [(14.999, "arrived"), (15, "unfulfilled"), (16, "unfulfilled")],
)
async def test_deadline(reply, outcome):
    run = await Simulation(
        Scenario(1, (Driver(1, "sovetskaya-17", reply_s=reply),)), B, Roads()
    ).run()
    (row,) = run.results
    assert row.outcome == outcome
    if outcome == "arrived":
        assert row.arrived_at == 194.999
    else:
        assert row.reason == "queue_exhausted" and row.first_assigned_at is None


async def test_equal_registration_and_arrival_do_not_release_driver():
    scenario = Scenario(
        1,
        (Driver(1, "sovetskaya-17"),),
        requests=(Request(3, 12, registered_at=183), Request(2, 11), Request(1, 10)),
    )
    run = await Simulation(scenario, B, Roads()).run()
    assert sorted((r.request_id, r.offer_count, r.reason) for r in run.results) == [
        (1, 1, None),
        (2, 0, "no_driver"),
        (3, 0, "no_driver"),
    ]


async def test_driver_id_and_original_queue():
    case = SCENARIOS[4]
    # № 2 получает предложение первым и молчит, затем отвечает № 1.
    drivers = (
        replace(case.drivers[0], origin="lenina-3a"),
        replace(case.drivers[1], origin="sovetskaya-17"),
        *case.drivers[2:],
    )
    run = await Simulation(replace(case, drivers=drivers), B, Roads()).run()
    assert [
        (e["driver_id"], e["event"])
        for e in run.events
        if e["event"] in {"declined", "expired", "accepted"}
    ] == [(2, "expired"), (1, "declined"), (3, "accepted")]


async def test_stale_not_overwritten_at_zero():
    run = await Simulation(SCENARIOS[6], C, Roads()).run()
    assert run.results[0].first_driver_id == 1
    assert min(row["at"] for row in run.positions) == 5


@pytest.mark.parametrize("failure", RoutingFailure)
async def test_routing_failure_is_not_a_business_outcome(failure):
    class Missing(Roads):
        async def duration(self, start, end):
            raise RoutingError(failure)

    with pytest.raises((RoutingError, ValueError)):
        await Simulation(SCENARIOS[0], B, Missing()).run()
