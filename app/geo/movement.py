"""Модельное движение по геометрии автомобильного маршрута."""

from itertools import pairwise
from math import isfinite

from app.geo.distance import distance_m
from app.geo.schemas import Coordinates, LineString


def along_route(line: LineString, elapsed: float, duration: float) -> Coordinates:
    """Равномерное продвижение по длине линии за дорожную длительность."""
    if not isfinite(duration) or duration < 0 or not isfinite(elapsed):
        raise ValueError("Проверьте время движения")
    points = line.coordinates
    if elapsed < 0:
        return points[0]
    if elapsed >= duration:
        return points[-1]
    lengths = [distance_m(a[1], a[0], b[1], b[0]) for a, b in pairwise(points)]
    remaining = sum(lengths) * elapsed / duration
    for (a, b), length in zip(pairwise(points), lengths, strict=True):
        if length and remaining <= length:
            fraction = remaining / length
            return (
                a[0] + (b[0] - a[0]) * fraction,
                a[1] + (b[1] - a[1]) * fraction,
            )
        remaining -= length
    return points[-1]
