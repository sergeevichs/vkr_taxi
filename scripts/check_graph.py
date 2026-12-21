"""Проверка V07 на работающем локальном графе. JSON выводится только при успехе."""

import asyncio
import hashlib
import json
from itertools import permutations

from app.core.config import PROJECT_ROOT
from app.geo.catalog import get_catalog
from app.geo.distance import distance_m
from app.geo.osrm import RoutingError, open_router

MUSEUM = "sobornaya-13b"
STATION = "sovetskaya-134"


async def check() -> dict:
    catalog = get_catalog()
    root = PROJECT_ROOT / "data/osrm"
    digest = hashlib.sha256((root / "kasimov.osm.pbf").read_bytes()).hexdigest()
    if digest != (root / "kasimov.sha256").read_text().split()[0]:
        raise ValueError("Контрольная сумма дорог не совпала")
    image = (root / "Dockerfile").read_text().splitlines()[0].split("=", 1)[1]
    checked = 0
    samples = []
    access = {}
    async with open_router() as router:
        for start, end in permutations(catalog.places.values(), 2):
            a, b = start.point.coordinates, end.point.coordinates
            try:
                duration = await router.duration(a, b)
                trip = await router.trip(a, b)
            except RoutingError as exc:
                raise RuntimeError(f"{start.id} → {end.id}: {exc.failure}") from None
            if trip.duration != duration or duration <= 0 or trip.distance <= 0:
                raise ValueError(f"Проверить время и расстояние {start.id} → {end.id}")
            geometry = trip.geometry.coordinates
            for place, coords, snapped in (
                (start, a, geometry[0]),
                (end, b, geometry[-1]),
            ):
                delta = distance_m(coords[1], coords[0], snapped[1], snapped[0])
                access[place.id] = max(access.get(place.id, 0), round(delta, 3))
            if {start.id, end.id} == {MUSEUM, STATION}:
                samples.append(
                    {
                        "from": start.id,
                        "to": end.id,
                        "route": trip.model_dump(mode="json"),
                    }
                )
            checked += 1
    if len(samples) != 2:
        raise ValueError("Нет демонстрационной пары")
    return {
        "catalog_version": catalog.version,
        "pbf_sha256": digest,
        "base_image": image,
        "algorithm": "mld",
        "profile": "car.lua",
        "ordered_pairs": checked,
        "max_snap_distance_m": dict(sorted(access.items())),
        "samples": samples,
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(check()), indent=2, ensure_ascii=False))
