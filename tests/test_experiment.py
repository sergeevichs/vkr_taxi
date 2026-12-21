"""T13-01–03. Ручные расчёты V05 независимы от маршрутизатора и симулятора."""

import json
from dataclasses import replace

import pytest

from app.dispatch.matching import Strategy
from app.geo.osrm import RoutingError, RoutingFailure
from experiments import v05
from experiments.metrics import Result, summarize

A, B, C = Strategy
KEYS = {(1, 1, s) for s in Strategy}


def arrival(strategy, forecast, arrived):
    return Result(
        1,
        1,
        strategy,
        0,
        first_driver_id=1,
        first_assigned_at=3,
        arriving_driver_id=1,
        arriving_assignment_id=1,
        arriving_assigned_at=3,
        forecast_at_assignment_s=forecast,
        arrived_at=arrived,
        outcome="arrived",
        offer_count=1,
    )


@pytest.mark.parametrize(
    ("forecast", "arrived", "error", "difference"),
    [
        (300, 303, 0, -120),
        (300, 543, -240, 120),
        (300, 423, -120, 0),
        (297, 300, 0, -123),
        (297, 540, -240, 117),
    ],
)
def test_manual_examples(forecast, arrived, error, difference):
    rows = [arrival(A, None, 423), arrival(B, 420, 423), arrival(C, forecast, arrived)]
    assert rows[-1].error_s == error
    report = summarize(rows, KEYS)
    assert report["pairs"]["В−Б"]["mean_delta_s"] == difference
    assert report["strategies"][A]["forecasts"] == 0
    assert report["strategies"][A]["mean_error_s"] is None


def test_replacement_and_no_arrival():
    replaced = replace(
        arrival(A, 120, 175),
        arriving_driver_id=2,
        arriving_assignment_id=2,
        arriving_assigned_at=40,
        offer_count=2,
    )
    assert (replaced.to_assignment_s, replaced.wait_s, replaced.error_s) == (
        3,
        175,
        -15,
    )
    none = Result(1, 1, B, 0, outcome="unfulfilled", reason="no_driver")
    failed = replace(
        none,
        strategy=C,
        first_driver_id=1,
        first_assigned_at=3,
        offer_count=1,
        reason="breakdown",
    )
    assert none.to_assignment_s is None
    assert failed.to_assignment_s == 3
    assert failed.wait_s is failed.error_s is None
    report = summarize([replaced, none, failed], KEYS)
    assert report["strategies"][A]["replacements"] == 1
    assert report["strategies"][B]["assignment_rate"] == 0
    assert report["strategies"][C]["assignment_rate"] == 1
    assert report["strategies"][C]["without_arrival"] == 1
    for pair in report["pairs"].values():
        assert pair["count"] == 0 and pair["mean_delta_s"] is None


def test_paired_only_and_actual_zero():
    both = replace(arrival(B, 0, 3), registered_at=3)
    earlier = replace(arrival(C, 2, 5), registered_at=3)
    assert both.wait_s == both.to_assignment_s == both.error_s == 0
    rows = [
        replace(arrival(A, 10, 13), registered_at=3),
        both,
        earlier,
        replace(arrival(A, 4, 7), request_id=2),
        replace(arrival(B, 20, 23), request_id=2),
        Result(1, 2, C, 0, outcome="unfulfilled", reason="no_driver"),
    ]
    report = summarize(rows, KEYS | {(1, 2, s) for s in Strategy})
    assert report["strategies"][C]["assignment_rate"] == 0.5
    assert report["strategies"][C]["mean_wait_s"] == 2
    assert report["pairs"]["В−Б"]["count"] == 1
    assert report["pairs"]["В−Б"]["mean_delta_s"] == 2
    assert report["pairs"]["Б−А"]["count"] == 2
    assert report["pairs"]["Б−А"]["mean_delta_s"] == 3


@pytest.mark.parametrize("strategies", [(A, B), (A, B, B), (A, B, C, C)])
def test_bad_keys(strategies):
    with pytest.raises(ValueError):
        summarize([arrival(s, 1, 4) for s in strategies], KEYS)


@pytest.mark.parametrize(
    "changes",
    [
        {"registered_at": 1},
        {"outcome": "invalid"},
        {"arrived_at": None},
        {"forecast_at_assignment_s": float("nan")},
        {"arriving_driver_id": None},
        {"first_assigned_at": 5},
        {"offer_count": 0},
    ],
)
def test_invalid_observations(changes):
    with pytest.raises(ValueError):
        summarize(
            [arrival(A, 1, 4), arrival(B, 1, 4), replace(arrival(C, 1, 4), **changes)],
            KEYS,
        )


async def test_invalid_run_is_separate_and_cannot_be_overwritten(monkeypatch, tmp_path):
    output = tmp_path / "excluded"

    async def unavailable():
        assert (output / "inputs.json").is_file()
        raise RoutingError(RoutingFailure.UNAVAILABLE)

    monkeypatch.setattr(v05, "check", unavailable)
    with pytest.raises(RoutingError):
        await v05.experiment(output)
    with pytest.raises(FileExistsError):
        await v05.experiment(output)
    details = json.loads((output / "invalid.json").read_text(encoding="utf-8"))
    assert details["stage"] == "graph" and details["status"] == "invalid"
    assert not (output / "summary.json").exists()
