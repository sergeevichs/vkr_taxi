"""G03, G06–G09. Допуск, чистая оценка и ранжирование S07."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from itertools import permutations
from unittest.mock import AsyncMock, call

import pytest

from app.dispatch.matching import (
    ActiveTrip,
    DriverFacts,
    Strategy,
    eligible,
    estimate_path,
    ranked_candidates,
    score,
)
from app.drivers.rules import ReviewStatus, ShiftState
from app.geo.osrm import RoutingError, RoutingFailure
from app.orders.rules import OrderStatus
from tests.factories import MOMENT

ORIGIN = (41.0, 55.0)
PICKUP = (41.01, 55.01)
DROPOFF = (41.02, 55.02)
FREE = DriverFacts(
    driver_id=1,
    user_id=101,
    vehicle_id=201,
    shift_no=1,
    origin=ORIGIN,
    active=True,
    driver_status=ReviewStatus.APPROVED,
    vehicle_status=ReviewStatus.APPROVED,
    serviceable=True,
    shift_state=ShiftState.OPEN,
    accepts_offers=True,
    last_seen_at=MOMENT,
    measured_at=MOMENT,
    accuracy_m=10,
)
TRIP = ActiveTrip(
    assignment_id=30, vehicle_id=202, status=OrderStatus.IN_TRIP, dropoff=DROPOFF
)
BUSY = replace(FREE, driver_id=2, user_id=102, vehicle_id=202, current=TRIP)
A = Strategy.DIRECT_FREE
B = Strategy.ROAD_FREE
C = Strategy.ROAD_WITH_BUSY


@pytest.mark.parametrize(
    "changes",
    [
        {"active": False},
        {"user_id": 99},
        {"driver_status": "rejected"},
        {"vehicle_status": "pending"},
        {"serviceable": False},
        {"shift_state": "closed"},
        {"shift_state": "closing"},
        {"accepts_offers": False},
        {"has_next": True},
        {"declined": True},
        {"measured_at": MOMENT - timedelta(seconds=30.001)},
        {"last_seen_at": MOMENT - timedelta(seconds=30.001)},
        {"last_seen_at": None},
        {"accuracy_m": 50.1},
        {"accuracy_m": 80},
        {"pending": (55, MOMENT + timedelta(seconds=1))},
    ],
)
def test_exclusions(changes):
    for driver in (FREE, BUSY):
        assert eligible(replace(driver, **changes), 99, MOMENT) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"vehicle_id": 555},
        {"status": "en_route"},
        {"status": "arrived"},
        {"status": "completed"},
        {"under_review": True},
    ],
)
def test_busy_must_be_in_trip_on_selected_vehicle(changes):
    assert eligible(replace(BUSY, current=replace(TRIP, **changes)), 99, MOMENT) is None


def test_inclusive_boundaries_own_offer_and_road_inputs():
    boundary = MOMENT - timedelta(seconds=30)
    driver = replace(
        BUSY,
        last_seen_at=boundary,
        measured_at=boundary,
        accuracy_m=50,
        pending=(66, MOMENT),
    )
    chosen = eligible(driver, 99, MOMENT)
    assert (
        chosen.driver_id == 2
        and chosen.dropoff == DROPOFF
        and chosen.assignment_id == 30
    )
    assert eligible(driver, 99, MOMENT, A) is None
    assert eligible(driver, 99, MOMENT, B) is None
    answering = replace(driver, pending=(66, MOMENT + timedelta(seconds=1)))
    assert eligible(answering, 99, MOMENT, answering_offer_id=66) == chosen
    assert eligible(answering, 99, MOMENT, answering_offer_id=67) is None
    assert (
        eligible(replace(driver, measured_at=MOMENT, accuracy_m=5), 99, MOMENT)
        == chosen
    )
    for changes in (
        {"shift_no": 2},
        {"origin": PICKUP},
        {"current": None},
        {"current": replace(TRIP, assignment_id=31)},
    ):
        assert eligible(replace(driver, **changes), 99, MOMENT) != chosen


def test_score_for_assignment_is_independent_of_new_offer_limit():
    assert score(A, direct_m=25000) == 3600
    assert score(C, first_s=120, via_dropoff=True, second_s=180) == 300
    assert score(C, first_s=117, via_dropoff=True, second_s=180) == 297
    assert score(C, first_s=900, via_dropoff=True, second_s=999) == 1899
    assert score(C, first_s=0) == 0
    assert score(C, first_s=0, via_dropoff=True) is None
    assert score(C, first_s=0.1, via_dropoff=True, second_s=0.2) == Decimal("0.3")
    assert score(B, first_s=None) is None
    assert score(B, first_s=15, via_dropoff=True, second_s=5) is None


async def test_real_strategy_paths_and_direct_without_router():
    duration = AsyncMock(side_effect=[120, 180, 51])
    assert await estimate_path(duration, ORIGIN, PICKUP, dropoff=DROPOFF) == 300
    assert await estimate_path(duration, ORIGIN, PICKUP, strategy=B) == 51
    assert await estimate_path(duration, PICKUP, PICKUP, strategy=A) == 0
    assert duration.await_args_list == [
        call(ORIGIN, DROPOFF),
        call(DROPOFF, PICKUP),
        call(ORIGIN, PICKUP),
    ]


@pytest.mark.parametrize("failure", list(RoutingFailure))
@pytest.mark.parametrize("failed_leg", [1, 2])
async def test_missing_road_and_incomplete_group(failure, failed_leg):
    async def duration(start, end):
        if (start, end) == (ORIGIN, PICKUP):
            return 90
        if start == (ORIGIN if failed_leg == 1 else DROPOFF):
            raise RoutingError(failure)
        return 10

    async def rank():
        return await ranked_candidates([FREE, BUSY], 99, MOMENT, PICKUP, duration)

    if failure in (RoutingFailure.NO_SEGMENT, RoutingFailure.NO_ROUTE):
        assert [x.candidate.driver_id for x in await rank()] == [1]
    else:
        with pytest.raises(RoutingError) as err:
            await rank()
        assert err.value.failure == failure


async def test_order_threshold_permutations_and_duplicates():
    def vehicle(i):
        return replace(
            FREE, driver_id=i, user_id=100 + i, vehicle_id=200 + i, origin=(41 + i, 55)
        )

    async def duration(start, end):
        return {42: 1799.9, 43: 1800, 44: 0, 45: 1799.9}[start[0]]

    fleet = [vehicle(i) for i in range(1, 5)]
    for rows in permutations(fleet):
        order = await ranked_candidates([*rows, rows[0]], 99, MOMENT, PICKUP, duration)
        assert [x.candidate.driver_id for x in order] == [3, 1, 4]
        assert [x.eta_s for x in order] == [0, Decimal("1799.9"), Decimal("1799.9")]
    assert await ranked_candidates([fleet[1]], 99, MOMENT, PICKUP, duration) == []
    direct = await ranked_candidates(
        [FREE, BUSY], 99, MOMENT, PICKUP, AsyncMock(side_effect=AssertionError), A
    )
    assert [x.candidate.driver_id for x in direct] == [1]


async def test_conflicting_snapshots_cannot_decide_the_same_driver_twice():
    with pytest.raises(ValueError):
        await ranked_candidates(
            [FREE, replace(FREE, vehicle_id=999)],
            99,
            MOMENT,
            PICKUP,
            AsyncMock(side_effect=AssertionError),
        )
