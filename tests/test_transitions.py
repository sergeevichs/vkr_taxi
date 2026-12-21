from datetime import UTC, datetime, timedelta
from itertools import product

import pytest

from app.orders.rules import (
    ACTIVE_STATUSES,
    INITIAL_STATUS,
    AssignmentKind,
    DispatcherReason,
    OrderActor,
    OrderStatus,
    can_transition,
    driver_actions,
    passenger_actions,
)

# Независимая матрица V04. Знак «-» закрывает переход для всех исполнителей.
STATES = (
    "searching",
    "waiting",
    "en_route",
    "arrived",
    "in_trip",
    "completed",
    "cancelled",
    "unfulfilled",
    "interrupted",
)
MATRIX = {
    #               search wait route arrived trip done cancel failed interrupt
    "searching": ("-", "D", "D", "-", "-", "-", "P", "W", "-"),
    "waiting": ("S", "-", "D", "-", "-", "-", "P", "S", "-"),
    "en_route": ("S", "-", "-", "DS", "-", "-", "P", "S", "-"),
    "arrived": ("S", "-", "-", "-", "D", "-", "PDS", "S", "-"),
    "in_trip": ("-", "-", "-", "-", "-", "D", "-", "-", "S"),
    "completed": ("-", "-", "-", "-", "-", "-", "-", "-", "-"),
    "cancelled": ("-", "-", "-", "-", "-", "-", "-", "-", "-"),
    "unfulfilled": ("-", "-", "-", "-", "-", "-", "-", "-", "-"),
    "interrupted": ("-", "-", "-", "-", "-", "-", "-", "-", "-"),
}
ACTORS = {"P": "passenger", "D": "driver", "S": "dispatcher", "W": "worker"}
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_new_order_and_complete_status_catalog() -> None:
    assert INITIAL_STATUS == "searching"
    assert set(OrderStatus) == set(STATES)
    assert set(OrderActor) == set(ACTORS.values())
    assert ACTIVE_STATUSES == set(STATES[:5])
    assert sum(cell != "-" for row in MATRIX.values() for cell in row) == 18


@pytest.mark.parametrize(("source", "target"), list(product(STATES, repeat=2)))
def test_transition_and_executor(source: str, target: str) -> None:
    allowed = MATRIX[source][STATES.index(target)]
    for code, role in ACTORS.items():
        assert can_transition(
            OrderStatus(source), OrderStatus(target), OrderActor(role)
        ) == (code in allowed)


@pytest.mark.parametrize("status", STATES)
def test_passenger_cancellation(status: str) -> None:
    expected = (
        ("cancel",) if status in ("searching", "waiting", "en_route", "arrived") else ()
    )
    assert passenger_actions(OrderStatus(status), own_order=True) == expected
    assert passenger_actions(OrderStatus(status), own_order=False) == ()


@pytest.mark.parametrize(
    ("status", "kind", "question", "elapsed", "actions"),
    [
        ("waiting", "next", None, None, ()),
        ("en_route", None, None, None, ()),
        ("en_route", "current", None, None, ("arrive", "breakdown")),
        ("en_route", "current", "arrival_check", None, ("breakdown",)),
        ("arrived", "current", None, 299.999, ("start", "breakdown")),
        ("arrived", "current", None, 300, ("start", "no_show", "breakdown")),
        ("arrived", "current", "no_show_check", 310, ("breakdown",)),
        ("in_trip", "current", None, 301, ("complete", "breakdown")),
        ("in_trip", "current", "breakdown", 301, ()),
        ("completed", "current", None, 500, ()),
    ],
)
def test_actions_for_own_active_assignment(
    status, kind, question, elapsed, actions
) -> None:
    arrived_at = None if elapsed is None else NOW - timedelta(seconds=elapsed)
    assert (
        driver_actions(
            OrderStatus(status),
            kind=AssignmentKind(kind) if kind else None,
            now=NOW,
            arrived_at=arrived_at,
            question=DispatcherReason(question) if question else None,
        )
        == actions
    )
