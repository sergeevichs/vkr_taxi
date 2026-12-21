"""Воспроизводимый опыт V05 на закреплённом графе. База приложения не используется."""

import argparse
import asyncio
import csv
import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path

from app.core.config import PROJECT_ROOT
from app.core.policy import OFFER_TTL, SYNC_INTERVAL_S
from app.dispatch.matching import Strategy, ranked_candidates
from app.dispatch.rules import DIRECT_SPEED_KMH, MAX_PICKUP_S
from app.geo.osrm import Osrm, RoutingError, open_router
from experiments.metrics import summarize
from experiments.model import Run, Simulation
from experiments.scenarios import SCENARIOS, ZERO, point
from scripts.check_graph import check

CONTROL = PROJECT_ROOT / "data/routes-check.json"
DIRECT, FREE, BUSY = Strategy
ORDERS = {"forward": tuple(Strategy), "reverse": tuple(reversed(Strategy))}


def code_version():
    # Версию определяют исходники и зависимости, включая локальные изменения.
    digest = hashlib.sha256()
    for pattern in (
        "app/**/*.py",
        "experiments/*.py",
        "scripts/check_graph.py",
        "uv.lock",
        "data/osrm/Dockerfile",
    ):
        for path in sorted(PROJECT_ROOT.glob(pattern)):
            digest.update(path.relative_to(PROJECT_ROOT).as_posix().encode() + b"\0")
            digest.update(path.read_text(encoding="utf-8").encode() + b"\0")
    return digest.hexdigest()


def snapshot():
    graph = json.loads(CONTROL.read_text(encoding="utf-8"))
    scenarios = []
    places = set()
    for case in SCENARIOS:
        data = asdict(case)
        for driver, entry in zip(case.drivers, data["drivers"], strict=True):
            facts = driver.facts()
            entry.update(vehicle_id=facts.vehicle_id, user_id=facts.user_id)
            entry["response"] = "accept" if entry.pop("accepts") else "decline"
            if driver.reply_s is None:
                entry["response"] = "silent"
            places.add(driver.origin)
            if driver.dropoff:
                places.add(driver.dropoff)
        for req in case.requests:
            places.update((req.pickup, req.destination))
        scenarios.append(data)
    return {
        "protocol": "V05.1",
        "strategy_order": ORDERS,
        "code_sha256": code_version(),
        "graph": {
            k: graph[k]
            for k in (
                "catalog_version",
                "pbf_sha256",
                "base_image",
                "profile",
                "algorithm",
            )
        },
        "units": {"time": "s", "distance": "m", "coordinates": "longitude, latitude"},
        "gps_interval_s": SYNC_INTERVAL_S,
        "offer_ttl_s": OFFER_TTL.total_seconds(),
        "direct_speed_kmh": DIRECT_SPEED_KMH,
        "max_pickup_s": MAX_PICKUP_S,
        "points": {key: point(key) for key in sorted(places)},
        "scenarios": scenarios,
    }


async def conditions(roads: Osrm) -> dict:
    """Сверка до наблюдения. Контрольные оценки не передаются модели."""
    orders = {}
    for case in SCENARIOS:
        request = case.requests[0]
        fleet = [d.facts() for d in case.drivers]
        estimates = {}
        for strategy in Strategy:
            ranked = await ranked_candidates(
                fleet,
                request.passenger_id,
                ZERO,
                point(request.pickup),
                roads.duration,
                strategy,
            )
            estimates[strategy] = {
                item.candidate.driver_id: float(item.eta_s) for item in ranked
            }
        orders[case.scenario_id] = estimates

    for number, direct_order, road_order in (
        (1, [1, 2, 3, 4], [1, 2, 3, 4]),
        (2, [1, 2, 3], [2, 3, 1]),
        (5, [1, 2, 3, 4], [1, 2, 3, 4]),
    ):
        estimates = orders[number]
        if (
            list(estimates[DIRECT]) != direct_order
            or list(estimates[FREE]) != road_order
            or estimates[FREE] != estimates[BUSY]
            or estimates[DIRECT][1] >= estimates[DIRECT][2]
            or estimates[FREE][road_order[0]] >= estimates[FREE][road_order[1]]
        ):
            raise ValueError(f"Изменились условия выбора в сценарии {number}")

    normal, late = SCENARIOS[2:4]
    if normal != replace(late, scenario_id=3, delay=None) or orders[3] != orders[4]:
        raise ValueError("Разные входы до задержки в сценариях 3 и 4")
    free, busy, _ = normal.drivers
    remaining = await roads.duration(point(busy.origin), point(busy.dropoff))
    # Движение до высадки началось в нулевой момент. Свободный выезжает только после ответа.
    gain = (
        free.reply_s + orders[3][FREE][free.driver_id] - orders[3][BUSY][busy.driver_id]
    )
    if not (
        list(orders[3][BUSY]) == [2, 1]
        and busy.reply_s < late.delay.at_s < remaining
        and 0 < gain < late.delay.duration_s
    ):
        raise ValueError("Нарушены условия высадки или выигрыша до задержки")

    quality = SCENARIOS[6]
    corrected = [
        replace(d.facts(), measured_at=ZERO, accuracy_m=10) for d in quality.drivers
    ]
    req = quality.requests[0]
    control = await ranked_candidates(
        corrected, req.passenger_id, ZERO, point(req.pickup), roads.duration, BUSY
    )
    faster = {r.candidate.driver_id: float(r.eta_s) for r in control}
    if list(faster) != [2, 3, 1] or any(
        list(order) != [1] for n in (6, 7) for order in orders[n].values()
    ):
        raise ValueError("Нарушены условия занятости или качества измерений")
    return {
        "initial_eta_s": orders,
        "time_to_dropoff_s": remaining,
        "gain_without_delay_s": round(gain, 6),
        "corrected_gps_control_eta_s": faster,
    }


def write_json(path: Path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def write_csv(path: Path, rows):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def verify(runs: dict[tuple[int, Strategy], Run]):
    expected = {
        (c.scenario_id, r.request_id, s)
        for c in SCENARIOS
        for r in c.requests
        for s in Strategy
    }
    if len(runs) != 21 or len(expected) != 24:
        raise ValueError("Ожидались 21 запуск и 24 заявки V05")
    start = SCENARIOS[3].delay.at_s
    for strategy in Strategy:
        normal, late = (runs[i, strategy] for i in (3, 4))
        for a, b in ((normal.events, late.events), (normal.positions, late.positions)):
            if [x for x in a if x["at"] < start] != [x for x in b if x["at"] < start]:
                raise ValueError("Будущая задержка изменила решение или движение")
    if not any(
        e["event"] == "accepted"
        and e["kind"] == "next"
        and e["driver_id"] == 2
        and e["at"] < start
        for e in runs[4, BUSY].events
    ):
        raise ValueError("До задержки требуется согласие занятого водителя")
    rows = [row for run in runs.values() for row in run.results]
    return summarize(rows, expected)


def archive(path: Path, runs: dict[tuple[int, Strategy], Run]):
    path.mkdir()
    with (path / "decisions.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
        for (case, strategy), run in runs.items():
            for event in run.events:
                record = {"scenario_id": case, "strategy": strategy, **event}
                print(
                    json.dumps(record, ensure_ascii=False, allow_nan=False), file=stream
                )
    write_csv(
        path / "positions.csv",
        [
            dict(
                scenario_id=case,
                strategy=strategy,
                at=p["at"],
                driver_id=p["driver_id"],
                lon=p["coordinates"][0],
                lat=p["coordinates"][1],
            )
            for (case, strategy), run in runs.items()
            for p in run.positions
        ],
    )
    write_csv(
        path / "results.csv",
        [
            dict(
                asdict(r),
                to_assignment_s=r.to_assignment_s,
                wait_s=r.wait_s,
                error_s=r.error_s,
            )
            for run in runs.values()
            for r in run.results
        ],
    )


async def experiment(output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    stage = "inputs"
    try:
        write_json(output / "inputs.json", snapshot())
        stage = "graph"
        if await check() != json.loads(CONTROL.read_text(encoding="utf-8")):
            raise ValueError("Локальный граф отличается от контрольного")
        async with open_router() as roads:
            stage = "conditions"
            write_json(output / "conditions.json", await conditions(roads))
            original = None
            for name, order in ORDERS.items():
                runs = {}
                for strategy in order:
                    for case in SCENARIOS:
                        stage = f"{name}/{case.scenario_id}/{strategy}"
                        runs[case.scenario_id, strategy] = await Simulation(
                            case, strategy, roads
                        ).run()
                stage = f"{name}/validation"
                summary = verify(runs)
                archive(output / name, runs)
                if original is None:
                    original = runs
                elif runs != original:
                    raise ValueError("Решения или времена зависят от порядка запуска")
        stage = "summary"
        write_json(output / "summary.json", summary)
        return summary
    except Exception as exc:
        write_json(
            output / "invalid.json",
            {
                "status": "invalid",
                "stage": stage,
                "error": type(exc).__name__,
                "reason": str(exc),
            },
        )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Новый каталог результатов")
    args = parser.parse_args()
    try:
        report = asyncio.run(experiment(args.output))
    except FileExistsError:
        parser.error("Укажите новый каталог, предыдущий запуск сохранён")
    except (ValueError, RuntimeError, RoutingError) as exc:
        parser.error(f"Серия исключена из сравнения. {exc}")
    for strategy, values in report["strategies"].items():
        print(
            f"{strategy} — прибыли {values['arrivals']} из {values['requests']}, среднее ожидание {values['mean_wait_s']} с"
        )
    print(f"Две серии совпали. Сводка в {args.output / 'summary.json'}")


if __name__ == "__main__":
    main()
