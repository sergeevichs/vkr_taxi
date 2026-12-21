"""Наблюдения S14 и парное сравнение по одним и тем же заявкам."""

from dataclasses import dataclass
from math import isfinite
from statistics import fmean

from app.dispatch.matching import Strategy

type Key = tuple[int, int, Strategy]


@dataclass(frozen=True)
class Result:
    scenario_id: int
    request_id: int
    strategy: Strategy
    registered_at: float
    outcome: str
    reason: str | None = None
    offer_count: int = 0
    first_driver_id: int | None = None
    first_assigned_at: float | None = None
    arriving_driver_id: int | None = None
    arriving_assignment_id: int | None = None
    arriving_assigned_at: float | None = None
    forecast_at_assignment_s: float | None = None
    arrived_at: float | None = None

    @property
    def key(self) -> Key:
        return self.scenario_id, self.request_id, self.strategy

    @property
    def to_assignment_s(self):
        if self.first_assigned_at is not None:
            return round(self.first_assigned_at - self.registered_at, 6)

    @property
    def wait_s(self):
        if self.arrived_at is not None:
            return round(self.arrived_at - self.registered_at, 6)

    @property
    def error_s(self):
        if self.arrived_at is not None and self.forecast_at_assignment_s is not None:
            return round(
                self.arriving_assigned_at
                + self.forecast_at_assignment_s
                - self.arrived_at,
                6,
            )

    def validate(self):
        assigned = self.first_assigned_at is not None
        arrived = self.arrived_at is not None
        times = [
            self.registered_at,
            self.first_assigned_at,
            self.arriving_assigned_at,
            self.arrived_at,
        ]
        known = [t for t in times if t is not None]
        if any(t < 0 or not isfinite(t) for t in known) or known != sorted(known):
            raise ValueError(f"Неверная хронология {self.key}")
        if assigned != (self.first_driver_id is not None) or self.offer_count < int(
            assigned
        ):
            raise ValueError(f"Нет подтверждения первого назначения {self.key}")
        details = (
            self.arriving_driver_id,
            self.arriving_assignment_id,
            self.arriving_assigned_at,
        )
        if any((value is not None) != arrived for value in details):
            raise ValueError(f"Не совпадают сведения о прибывшей машине {self.key}")
        if arrived:
            if not assigned or self.outcome != "arrived" or self.reason:
                raise ValueError(f"Несогласованное прибытие {self.key}")
        elif self.outcome != "unfulfilled" or not self.reason:
            raise ValueError(f"Нет причины отсутствия машины {self.key}")
        eta = self.forecast_at_assignment_s
        if eta is not None and (not arrived or not isfinite(eta) or eta < 0):
            raise ValueError(f"Неверная оценка подачи {self.key}")


def mean(values):
    return round(fmean(values), 6) if values else None


def summarize(rows: list[Result], expected: set[Key]) -> dict:
    by_key = {row.key: row for row in rows}
    if len(by_key) != len(rows) or by_key.keys() != expected:
        raise ValueError("Повтор, пропуск или лишний ключ результата")
    registrations = {}
    for row in rows:
        row.validate()
        request = row.scenario_id, row.request_id
        if registrations.setdefault(request, row.registered_at) != row.registered_at:
            raise ValueError(f"Разное время регистрации заявки {request}")
    stats = {}
    waits = {}
    for strategy in Strategy:
        subset = [r for r in rows if r.strategy == strategy]
        assigned = [r.to_assignment_s for r in subset if r.to_assignment_s is not None]
        arrivals = [r for r in subset if r.arrived_at is not None]
        errors = [r.error_s for r in arrivals if r.error_s is not None]
        waits[strategy] = {(r.scenario_id, r.request_id): r.wait_s for r in arrivals}
        stats[strategy] = {
            "requests": len(subset),
            "assigned": len(assigned),
            "assignment_rate": len(assigned) / len(subset) if subset else None,
            "arrivals": len(arrivals),
            "without_arrival": len(subset) - len(arrivals),
            "replacements": sum(
                r.first_driver_id != r.arriving_driver_id for r in arrivals
            ),
            "mean_to_assignment_s": mean(assigned),
            "mean_wait_s": mean(list(waits[strategy].values())),
            "forecasts": len(errors),
            "mean_error_s": mean(errors),
            "mean_absolute_error_s": mean([abs(value) for value in errors]),
        }
    pairs = {}
    direct, free, busy = Strategy
    for left, right in ((busy, free), (free, direct), (busy, direct)):
        common = sorted(waits[left].keys() & waits[right].keys())
        differences = [
            {
                "scenario_id": s,
                "request_id": q,
                "delta_s": round(waits[left][s, q] - waits[right][s, q], 6),
            }
            for s, q in common
        ]
        pairs[f"{left}−{right}"] = {
            "count": len(common),
            "mean_delta_s": mean([item["delta_s"] for item in differences]),
            "differences": differences,
        }
    return {"strategies": stats, "pairs": pairs}
