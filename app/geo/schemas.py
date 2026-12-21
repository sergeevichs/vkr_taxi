"""Общие адреса и геометрия GeoJSON. Долгота предшествует широте."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StrictFloat

type Coordinates = tuple[
    Annotated[StrictFloat, Field(ge=-180, le=180)],
    Annotated[StrictFloat, Field(ge=-90, le=90)],
]


class Point(BaseModel):
    type: Literal["Point"] = "Point"
    coordinates: Coordinates


class LineString(BaseModel):
    type: Literal["LineString"]
    coordinates: list[Coordinates] = Field(min_length=2)


class TripPlace(BaseModel):
    display_address: str
    point: Point


class Place(TripPlace):
    id: str


class SearchResult(BaseModel):
    catalog_version: str
    items: list[Place]
