"""V05. Контроль исходного порядка и независимая сверка двух серий на OSRM."""

import csv
import json
from dataclasses import replace
from datetime import timedelta

import pytest

from app.dispatch.matching import Strategy, ranked_candidates
from app.geo.osrm import open_router
from experiments.scenarios import SCENARIOS, ZERO, point
from experiments.v05 import experiment

# Ожидаемые решения заданы независимо от входов и результатов прогонов.
ORDERS = {
    1: ("1234", "1234", "1234"),
    2: ("123", "231", "231"),
    3: ("1", "1", "21"),
    4: ("1", "1", "21"),
    5: ("1234", "1234", "1234"),
    6: ("1", "1", "1"),
    7: ("1", "1", "1"),
}


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: str(s.scenario_id))
async def test_initial_choices(scenario):
    case = scenario.scenario_id
    expected = ORDERS[case]
    rows = [driver.facts() for driver in scenario.drivers]
    pickup = point(scenario.requests[0].pickup)
    async with open_router() as router:
        for strategy, order in zip(Strategy, expected, strict=True):
            result = await ranked_candidates(
                rows, 10, ZERO, pickup, router.duration, strategy
            )
            assert [r.candidate.driver_id for r in result] == list(map(int, order))
            assert (
                await ranked_candidates(
                    reversed(rows), 10, ZERO, pickup, router.duration, strategy
                )
                == result
            )
            print(f"{case} {strategy} {order} {result[0].eta_s:.2f} с")
            if case in (3, 4) and strategy == Strategy.ROAD_WITH_BUSY:
                assert 0 < result[1].eta_s - result[0].eta_s < 240
                assert (
                    await router.duration(rows[1].origin, rows[1].current.dropoff) > 3
                )
            if case == 6:
                second = [
                    replace(rows[0], pending=(11, ZERO + timedelta(seconds=15))),
                    rows[1],
                ]
                assert (
                    await ranked_candidates(
                        second, 11, ZERO, pickup, router.duration, strategy
                    )
                    == []
                )
            if case == 7 and strategy == Strategy.ROAD_WITH_BUSY:
                control = [
                    replace(row, measured_at=ZERO, accuracy_m=10) for row in rows
                ]
                available = await ranked_candidates(
                    control, 10, ZERO, pickup, router.duration, strategy
                )
                assert [r.candidate.driver_id for r in available] == [2, 3, 1]


async def test_two_series(tmp_path):
    output = tmp_path / "study"
    await experiment(output)
    stats = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert not (output / "invalid.json").exists()
    expected = {(str(i), "1", s) for s in "АБВ" for i in range(1, 8)}
    expected.update(("6", "2", s) for s in "АБВ")
    for folder, order in (("forward", "АБВ"), ("reverse", "ВБА")):
        with (output / folder / "results.csv").open(encoding="utf-8") as file:
            data = list(csv.DictReader(file))
        assert "".join(dict.fromkeys(r["strategy"] for r in data)) == order
        rows = {(r["scenario_id"], r["request_id"], r["strategy"]): r for r in data}
        assert len(data) == 24 and rows.keys() == expected
        winners = {"А": "1111311", "Б": "1211311", "В": "1222311"}
        for strategy in order:
            for case in range(1, 8):
                row = rows[str(case), "1", strategy]
                assert row["first_driver_id"] == winners[strategy][case - 1]
                assert float(row["first_assigned_at"]) == (21 if case == 5 else 3)
                assert row["outcome"] == "arrived"
            second = rows["6", "2", strategy]
            assert second["reason"] == "no_driver" and second["offer_count"] == "0"
            assert (
                second["arrived_at"]
                == second["first_assigned_at"]
                == second["wait_s"]
                == ""
            )
        assert float(rows["3", "1", "В"]["arrived_at"]) == 145.8
        assert float(rows["4", "1", "В"]["arrived_at"]) == 385.8
        assert float(rows["4", "1", "В"]["forecast_at_assignment_s"]) == 142.8
        assert float(rows["4", "1", "В"]["error_s"]) == -240
        assert float(rows["2", "1", "А"]["arrived_at"]) == 337.5
    for name in ("decisions.jsonl", "positions.csv", "results.csv"):
        assert sorted((output / "forward" / name).read_bytes().splitlines()) == sorted(
            (output / "reverse" / name).read_bytes().splitlines()
        )
    for strategy in "АБВ":
        entry = stats["strategies"][strategy]
        assert (
            entry["requests"],
            entry["assigned"],
            entry["arrivals"],
            entry["without_arrival"],
        ) == (8, 7, 7, 1)
    for comparison in stats["pairs"].values():
        assert comparison["count"] == 7
    assert stats["pairs"]["В−Б"]["mean_delta_s"] == pytest.approx(20.542857)
    assert stats["pairs"]["Б−А"]["mean_delta_s"] == pytest.approx(-22.342857)
