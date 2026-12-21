# /// script
# requires-python = ">=3.12"
# dependencies = ["osmium==4.4.0"]
# ///
"""Разовая подготовка небольшого PBF по областной выгрузке. См. data/README.md."""

import argparse
from pathlib import Path

import osmium as osm

# Для профиля автомобиля оставляем транспортные признаки, без примечаний и контактов.
KEYS = set(
    """access area barrier bridge construction covered crossing destination direction
    duration except ferry ford highway junction lanes layer living_street locked
    maxheight maxspeed maxweight maxwidth motorcar motor_vehicle name oneway railway
    ref restriction route seasonal service smoothness surface toll tracktype
    traffic_calming traffic_sign tunnel turn type vehicle width""".split()
)


def near_city(node) -> bool:
    return (
        node.location.valid()
        and 41.16 <= node.lon <= 41.60
        and 54.80 <= node.lat <= 55.08
    )


def fields(obj) -> dict:
    tags = {k: v for k, v in obj.tags if k.partition(":")[0] in KEYS}
    return {"id": obj.id, "version": obj.version, "tags": tags}


def extract(source: Path, destination: Path) -> None:
    ways = set()
    nodes = set()
    roads = (
        osm.FileProcessor(source)
        .with_locations()
        .with_filter(osm.filter.EntityFilter(osm.osm.WAY))
        .with_filter(osm.filter.KeyFilter("highway", "route"))
    )
    for way in roads:
        if "highway" not in way.tags and way.tags.get("route") != "ferry":
            continue
        if any(near_city(n) for n in way.nodes):
            ways.add(way.id)
            nodes.update(n.ref for n in way.nodes)
    if not ways:
        raise ValueError("Выгрузка не содержит дорог Касимова")

    included = {"w": ways, "n": nodes}
    restrictions = 0
    with osm.SimpleWriter(destination) as out:
        for obj in (
            osm.FileProcessor(source)
            .with_filter(osm.filter.EntityFilter(osm.osm.NODE))
            .with_filter(osm.filter.IdFilter(list(nodes)))
        ):
            out.add_node(osm.osm.mutable.Node(location=obj.location, **fields(obj)))
        for obj in (
            osm.FileProcessor(source)
            .with_filter(osm.filter.EntityFilter(osm.osm.WAY))
            .with_filter(osm.filter.IdFilter(list(ways)))
        ):
            out.add_way(osm.osm.mutable.Way(nodes=obj.nodes, **fields(obj)))
        for obj in osm.FileProcessor(source).with_filter(
            osm.filter.EntityFilter(osm.osm.RELATION)
        ):
            if obj.tags.get("type") == "restriction" and all(
                m.ref in included.get(m.type, ()) for m in obj.members
            ):
                restrictions += 1
                out.add_relation(
                    osm.osm.mutable.Relation(members=obj.members, **fields(obj))
                )
    print(f"Узлов {len(nodes)}, линий {len(ways)}, ограничений {restrictions}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    extract(args.source, args.destination)
