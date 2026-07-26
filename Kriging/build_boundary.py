"""
Derive Taiwan's main-island polygon from Natural Earth 10m land GeoJSON.

This is a maintainer utility.  The runtime pipeline uses the checked derived
GeoJSON committed under ``Kriging/data`` and never downloads boundary data.


Will use the official source Taiwan boundary, expected to deprecated.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Iterable


DEFAULT_REFERENCE_POINT = (120.95, 23.70)


def point_in_ring(x: float, y: float, ring: list[list[float]]) -> bool:
    """Return True when a point is inside a closed linear ring."""
    inside = False
    j = len(ring) - 1
    for i, (xi, yi, *_) in enumerate(ring):
        xj, yj, *_ = ring[j]
        if (yi > y) != (yj > y):
            crossing_x = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < crossing_x:
                inside = not inside
        j = i
    return inside


def point_in_polygon(x: float, y: float, polygon: list[list[list[float]]]) -> bool:
    return bool(polygon) and point_in_ring(x, y, polygon[0]) and not any(
        point_in_ring(x, y, hole) for hole in polygon[1:]
    )


def iter_polygons(geometry: dict) -> Iterable[list[list[list[float]]]]:
    kind = geometry.get("type")
    coordinates = geometry.get("coordinates", [])
    if kind == "Polygon":
        yield coordinates
    elif kind == "MultiPolygon":
        yield from coordinates


def derive_main_island(source: dict, reference_point=DEFAULT_REFERENCE_POINT) -> dict:
    """Extract the single Natural Earth land polygon containing central Taiwan."""
    x, y = reference_point
    matches = []
    for feature in source.get("features", []):
        for polygon in iter_polygons(feature.get("geometry", {})):
            if point_in_polygon(x, y, polygon):
                matches.append(polygon)
    if len(matches) != 1:
        raise ValueError(f"Expected one polygon containing {reference_point}, found {len(matches)}")

    polygon = matches[0]
    xs = [coord[0] for ring in polygon for coord in ring]
    ys = [coord[1] for ring in polygon for coord in ring]
    bounds = [min(xs), min(ys), max(xs), max(ys)]
    expected = [119.9, 21.7, 122.2, 25.5]
    if not (
        bounds[0] >= expected[0]
        and bounds[1] >= expected[1]
        and bounds[2] <= expected[2]
        and bounds[3] <= expected[3]
    ):
        raise ValueError(f"Derived polygon has unexpected bounds: {bounds}")

    return {
        "type": "FeatureCollection",
        "name": "taiwan_main_island_natural_earth_10m_land",
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "name": "Taiwan main island",
                    "selection": f"Natural Earth land polygon containing {x},{y}",
                },
                "geometry": {"type": "Polygon", "coordinates": polygon},
            }
        ],
    }


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Natural Earth ne_10m_land.geojson")
    parser.add_argument("output", type=Path, help="Derived main-island GeoJSON")
    parser.add_argument("--expected-source-sha256", help="Fail if the downloaded source differs")
    args = parser.parse_args()

    actual_hash = sha256(args.source)
    if args.expected_source_sha256 and actual_hash.lower() != args.expected_source_sha256.lower():
        raise SystemExit(
            f"Source SHA-256 mismatch: expected {args.expected_source_sha256}, got {actual_hash}"
        )
    with args.source.open(encoding="utf-8") as stream:
        derived = derive_main_island(json.load(stream))
    derived["features"][0]["properties"]["source_sha256"] = actual_hash
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(derived, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.output} ({sha256(args.output)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

