from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.policy import OFFER_TTL, QUOTE_TTL, is_expired
from app.dispatch.rules import can_offer_pickup
from app.drivers.rules import has_contact, position_status
from app.geo.distance import distance_m
from app.orders.pricing import fare_rub
from app.orders.rules import arrival_verified, no_show_available_at

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("meters", "price"),
    [
        ("0", 100),
        ("24.999", 100),
        ("25", 101),
        ("4500", 190),
        ("4524.99", 190),
        ("4525", 191),
    ],
)
def test_fare_only_uses_passenger_distance(meters: str, price: int) -> None:
    assert fare_rub(Decimal(meters)) == price


@pytest.mark.parametrize("meters", ["-1", "NaN", "Infinity"])
def test_no_fare_for_invalid_distance(meters: str) -> None:
    with pytest.raises(ValueError):
        fare_rub(Decimal(meters))


@pytest.mark.parametrize(("ttl", "seconds"), [(QUOTE_TTL, 120), (OFFER_TTL, 15)])
def test_original_deadline_is_exclusive(ttl: timedelta, seconds: int) -> None:
    deadline = NOW + ttl
    boundary = NOW + timedelta(seconds=seconds)
    assert not is_expired(boundary - timedelta(milliseconds=1), deadline)
    assert is_expired(boundary, deadline)
    assert is_expired(boundary + timedelta(milliseconds=1), deadline)


@pytest.mark.parametrize(
    ("seconds", "permitted"),
    [
        (None, False),
        (0, True),
        (1799.9, True),
        (1800, False),
        (1800.1, False),
        (-1, False),
        (float("nan"), False),
    ],
)
def test_pickup_cutoff_before_rounding(seconds: float | None, permitted: bool) -> None:
    assert can_offer_pickup(seconds) is permitted


@pytest.mark.parametrize(
    ("age", "accuracy", "expected"),
    [
        (None, None, "missing"),
        (0, 0, "usable"),
        (30, 50, "usable"),
        (30.001, 50, "stale"),
        (-0.001, 10, "stale"),
        (31, 80, "stale"),
        (2, 50.1, "inaccurate"),
        (2, -1, "inaccurate"),
        (5, float("nan"), "inaccurate"),
    ],
)
def test_position_quality(
    age: float | None, accuracy: float | None, expected: str
) -> None:
    measured_at = None if age is None else NOW - timedelta(seconds=age)
    assert position_status(NOW, measured_at, accuracy) == expected


@pytest.mark.parametrize(
    ("age", "connected"),
    [(None, False), (-1, False), (0, True), (30, True), (30.001, False)],
)
def test_contact_is_independent_of_position(age: float | None, connected: bool) -> None:
    last_seen = None if age is None else NOW - timedelta(seconds=age)
    assert has_contact(NOW, last_seen) is connected


@pytest.mark.parametrize(
    ("distance", "usable", "expected"),
    [
        (0, True, True),
        (200, True, True),
        (200.1, True, False),
        (0, False, False),
        (None, True, False),
        (-1, True, False),
    ],
)
def test_arrival_radius(distance: float | None, usable: bool, expected: bool) -> None:
    assert arrival_verified(distance, usable=usable) is expected


def test_arc_distance_and_arrival() -> None:
    assert distance_m(0, 0, 0, 0) == 0
    assert distance_m(60, 0, 60, 1) == pytest.approx(55_597, abs=1)
    assert distance_m(0, 179.5, 0, -179.5) == pytest.approx(111_195, abs=1)
    assert arrival_verified(distance_m(55, 41, 55.00179, 41), usable=True)
    assert not arrival_verified(distance_m(55, 41, 55.00180, 41), usable=True)


@pytest.mark.parametrize("lat,lon", [(91, 0), (0, -181), (float("nan"), 0)])
def test_bad_coordinates(lat: float, lon: float) -> None:
    with pytest.raises(ValueError):
        distance_m(lat, lon, 0, 0)


def test_no_show_timer_is_per_assignment() -> None:
    assert no_show_available_at(None) is None
    assert no_show_available_at(NOW + timedelta(minutes=6)) == NOW + timedelta(
        minutes=11
    )
