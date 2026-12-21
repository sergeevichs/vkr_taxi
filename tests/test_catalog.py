"""G17, V04, V06. Справочник стенда и отдельные тестовые контуры."""

import json
import re
from pathlib import Path

import pytest

from app.core.errors import ServiceError
from app.geo.catalog import Catalog, get_catalog
from tests.auth_helpers import API, check_error, headers, login

PLACES = f"{API}/places"


@pytest.mark.parametrize(
    "query,expected",
    [
        ("музей", ["sobornaya-13b", "sobornaya-7-8"]),
        ("Соборная пл. 13Б", ["sobornaya-13b"]),
        ("Соборная площадь тринадцать б", ["sobornaya-13b"]),
        ("Соборная площадь 13", ["sobornaya-13"]),
        ("  г.   Касимов,  пл. СОБОРНАЯ, д. 13 б ", ["sobornaya-13b"]),
        ("Соборная площадь 7/8", ["sobornaya-7-8"]),
        ("Соборная пл. 7 / 8", ["sobornaya-7-8"]),
        ("Соборная площадь 1", []),
        ("Московская 4", []),
        ("Касимов школа 4", ["moskovskaya-67"]),
        ("музей 13Б", ["sobornaya-13b"]),
        ("Соборная площадь тринадцать", ["sobornaya-13"]),
        ("Соборная площадь 7", []),
        ("Соборная площадь 8", []),
        ("у автовокзала", ["sovetskaya-134"]),
        ("Советская 134", ["sovetskaya-134"]),
        ("Касимов, Ленина, 3", ["lenina-3"]),
        ("ул. Ленина, д. 3А", ["lenina-3a"]),
        ("Елатьма, Ленина, 3", []),
        ("г. Рязань, Советская 134", []),
        ("несуществующий адрес", []),
        ("березка", ["kokoreva-26a"]),
        ("бЕРЁЗ", ["kokoreva-26a"]),
        ("СОВ 17", ["sovetskaya-17"]),
    ],
)
def test_search(query, expected):
    assert [item.id for item in get_catalog().search(query)] == expected


def test_catalog_is_complete_and_has_distinct_targets():
    catalog = get_catalog()
    assert 20 <= len(catalog.places) <= 30
    assert len({place.point.coordinates for place in catalog.places.values()}) == len(
        catalog.places
    )
    for place in catalog.places.values():
        assert catalog.contains(place.point)
        assert place.display_address.startswith("Касимов, ")
        assert catalog.search(place.display_address)[0].id == place.id
    groups = [
        ["lenina-3", "sovetskaya-18", "moskovskaya-67", "naberezhnaya-35"],
        ["sobornaya-7-8", "lenina-3a", "severnaya-1-7", "kokoreva-26a"],
        ["sobornaya-13b", "sovetskaya-134", "libknekhta-6", "zagorodnaya-13"],
    ]
    targets = {item for group in groups for item in group}
    assert len(targets) == 12 and targets <= catalog.places.keys()


def synthetic(tmp_path: Path, *, multi=False):
    outer = [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]]
    hole = [[1, 1], [1, 2], [2, 2], [2, 1], [1, 1]]
    island = [[5, 0], [6, 0], [6, 1], [5, 1], [5, 0]]
    geometry = {"type": "Polygon", "coordinates": [outer, hole]}
    if multi:
        geometry = {"type": "MultiPolygon", "coordinates": [[outer, hole], [island]]}
    places = [
        ("a", [0, 0]),
        ("b", [0, 2]),
        ("c", [2, 1.5]),
        ("d", [1.5, 1.5]),
        ("e", [5.5, 0.5]),
        ("f", [0, 0]),
        ("g", [7, 0]),
        ("h", [3, 3]),
    ]
    records = [
        {
            "id": i,
            "type": "Feature",
            "properties": {
                "display_address": "Тестовый адрес " + i,
                "aliases": ["Музей", "Музей истории"] if i == "b" else ["Музей города"],
                "source": "https://example.org/fixture",
                "checked_at": "2026-01-01",
            },
            "geometry": {"type": "Point", "coordinates": coords},
        }
        for i, coords in places
    ]
    (tmp_path / "service_area.geojson").write_text(
        json.dumps({"type": "Feature", "properties": {}, "geometry": geometry})
    )
    (tmp_path / "addresses.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": records})
    )
    return Catalog.load(tmp_path)


@pytest.mark.parametrize("multi", [False, True])
def test_holes_vertices_boundaries_and_pair(tmp_path, multi):
    catalog = synthetic(tmp_path, multi=multi)
    assert [catalog.contains(p.point) for p in catalog.places.values()] == [
        True,
        True,
        False,
        False,
        multi,
        True,
        False,
        True,
    ]
    assert [item.id for item in catalog.resolve("a", "h", catalog.version)] == [
        "a",
        "h",
    ]
    for first, last, code in (
        ("a", "a", "same_place"),
        ("a", "f", "same_place"),
        ("g", "a", "outside_area"),
        ("b", "d", "outside_area"),
        ("c", "h", "outside_area"),
        ("a", "missing", "place_unknown"),
    ):
        with pytest.raises(ServiceError, match=code):
            catalog.resolve(first, last, catalog.version)
    with pytest.raises(ServiceError, match="catalog_changed"):
        catalog.resolve("a", "b", "obsolete")
    assert [item.id for item in catalog.search("музей")] == [
        "b",
        "a",
        "c",
        "d",
        "e",
        "f",
        "g",
        "h",
    ]


def test_catalog_version_and_integrity(tmp_path):
    catalog = synthetic(tmp_path)
    path = tmp_path / "addresses.geojson"
    doc = json.loads(path.read_text())
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False))
    assert Catalog.load(tmp_path).version == catalog.version
    doc["features"][0]["properties"]["aliases"].append("Дополнение")
    path.write_text(json.dumps(doc))
    assert Catalog.load(tmp_path).version != catalog.version
    doc["features"].append(doc["features"][0])
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        Catalog.load(tmp_path)


@pytest.mark.usefixtures("demo_auth")
async def test_v06_cards_via_m07(client, test_session_factory):
    instructions = Path(__file__).parents[1] / "data" / "README.md"
    cards = re.findall(
        r"^\| ([ЦЛОТ]\d) \| (.+?) \| `([a-z0-9-]+)` \|$",
        instructions.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    assert len(cards) == len({key for _, _, key in cards}) == 14
    assert {task for task, _, _ in cards} == {
        *(f"{group}{n}" for group in "ЦЛО" for n in range(1, 5)),
        "Т1",
        "Т2",
    }
    token = (await login(client, test_session_factory))["tokens"]["access_token"]
    for task, query, expected in cards:
        response = await client.get(PLACES, params={"q": query}, headers=headers(token))
        assert response.status_code == 200
        data = response.json()
        assert data["catalog_version"] == get_catalog().version
        assert [p["id"] for p in data["items"]] == [expected], task


@pytest.mark.usefixtures("demo_auth")
async def test_m07(client, test_session_factory):
    check_error(await client.get(PLACES, params={"q": "музей"}), 401, "session_invalid")
    token = (await login(client, test_session_factory))["tokens"]["access_token"]
    access = headers(token)
    for params in (
        {},
        {"q": "   "},
        {"q": "."},
        {"q": "музей", "role": "dispatcher"},
        [("q", "а"), ("q", "б")],
    ):
        check_error(
            await client.get(PLACES, headers=access, params=params),
            422,
            "invalid_input",
        )
    response = await client.get(PLACES, headers=access, params={"q": "музей"})
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {"catalog_version", "items"}
    assert data["catalog_version"] == get_catalog().version
    assert [p["display_address"] for p in data["items"]] == [
        "Касимов, Соборная площадь, 13Б",
        "Касимов, Соборная площадь, 7/8",
    ]
    for place in data["items"]:
        assert set(place) == {"id", "display_address", "point"}
        assert place["point"]["type"] == "Point"
        lon, lat = place["point"]["coordinates"]
        assert 41 < lon < 42 and 54 < lat < 55
    assert (await client.get(PLACES, headers=access, params={"q": "Елатьма"})).json()[
        "items"
    ] == []
