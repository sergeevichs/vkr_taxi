"""Малый версионируемый каталог. Поиск не зависит от способа ввода."""

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

from shapely import MultiPolygon, Polygon
from shapely.geometry import Point as MapPoint
from shapely.geometry import shape

from app.core.config import PROJECT_ROOT
from app.core.errors import ServiceError
from app.geo.schemas import Place, Point

_REPLACEMENTS = {
    "ул": "улица",
    "пл": "площадь",
    "пер": "переулок",
    "один": "1",
    "три": "3",
    "семь": "7",
    "восемь": "8",
    "тринадцать": "13",
    "дробь": "/",
}


def _words(text: str) -> tuple[str, ...]:
    words = re.findall(r"[^\W_]+|/", text.casefold().replace("ё", "е"))
    value = " ".join(_REPLACEMENTS.get(w, w) for w in words)
    value = re.sub(r"\b(?:г|город) (?=кас)", "", value)
    value = re.sub(r"\b(?:д|дом) (?=\d)", "", value)
    value = re.sub(r"(?<=\d) */ *(?=\d)", "/", value)
    value = re.sub(r"(?<=\d) (?=[а-я]\b)", "", value)
    return tuple(value.split())


def _matches(query: tuple[str, ...], words: tuple[str, ...]) -> bool:
    return all(
        word in words if word[0].isdigit() else any(w.startswith(word) for w in words)
        for word in query
    )


class Catalog:
    def __init__(
        self, version: str, area: Polygon | MultiPolygon, features: list[dict]
    ):
        self.version = version
        self.places: dict[str, Place] = {}
        self._polygons = (area,) if isinstance(area, Polygon) else tuple(area.geoms)
        self._names: dict[str, list[tuple[str, ...]]] = {}
        for feature in features:
            props = feature["properties"]
            place = Place(
                id=feature["id"],
                display_address=props["display_address"],
                point=feature["geometry"],
            )
            if (
                feature["type"] != "Feature"
                or feature["geometry"]["type"] != "Point"
                or not place.id.strip()
                or place.id in self.places
                or not place.display_address.strip()
                or not props["source"]
                or not props["checked_at"]
                or not isinstance(props["aliases"], list)
            ):
                raise ValueError("Некорректная запись каталога")
            self.places[place.id] = place
            self._names[place.id] = [
                _words(text) for text in (place.display_address, *props["aliases"])
            ]

    @classmethod
    def load(cls, root: Path) -> "Catalog":
        records = json.loads((root / "addresses.geojson").read_text(encoding="utf-8"))
        boundary = json.loads(
            (root / "service_area.geojson").read_text(encoding="utf-8")
        )
        content = json.dumps(
            [records, boundary], sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        version = hashlib.sha256(content.encode()).hexdigest()
        area = shape(boundary["geometry"])
        if (
            boundary["type"] != "Feature"
            or not isinstance(area, Polygon | MultiPolygon)
            or area.is_empty
            or not area.is_valid
        ):
            raise ValueError("Некорректная граница обслуживания")
        if records["type"] != "FeatureCollection" or not records["features"]:
            raise ValueError("Нет адресов")
        return cls(version, area, records["features"])

    def search(self, text: str) -> list[Place]:
        query = _words(text)
        if not query:
            raise ServiceError("invalid_input")
        numbers = [word for word in query if word[0].isdigit()]
        matches = []
        for place_id, names in self._names.items():
            address = names[0]
            exact = query in names
            # Номер в названии школы или корпуса не является номером дома.
            prefix = address if all(n in address for n in numbers) else address[:1]
            if exact or any(_matches(query, prefix + name) for name in names):
                place = self.places[place_id]
                matches.append((not exact, place.display_address, place.id))
        return [self.places[place_id] for _, _, place_id in sorted(matches)]

    def contains(self, point: Point) -> bool:
        location = MapPoint(point.coordinates)
        # contains исключает все контуры. Возвращаем только внешнюю границу.
        return any(
            poly.contains(location) or poly.exterior.covers(location)
            for poly in self._polygons
        )

    def resolve(
        self, pickup_id: str, dropoff_id: str, version: str
    ) -> tuple[Place, Place]:
        if version != self.version:
            raise ServiceError("catalog_changed")
        if pickup_id not in self.places or dropoff_id not in self.places:
            raise ServiceError("place_unknown")
        pickup, dropoff = self.places[pickup_id], self.places[dropoff_id]
        if pickup.point == dropoff.point:
            raise ServiceError("same_place")
        if not self.contains(pickup.point) or not self.contains(dropoff.point):
            raise ServiceError("outside_area")
        return pickup, dropoff


@lru_cache(maxsize=1)
def get_catalog() -> Catalog:
    return Catalog.load(PROJECT_ROOT / "data")
