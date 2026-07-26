#!/usr/bin/env python3
"""Build research-ready station metadata for the 2001-2025 WBGT archives."""

from __future__ import annotations

import csv
import io
import json
import shutil
import struct
import zipfile
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
from pyproj import Transformer
from rasterio.windows import Window


ROOT = Path(__file__).resolve().parents[1]
DATA_DIRS = {"agri": ROOT / "data" / "agri", "manned": ROOT / "data" / "manned"}
OUTPUT_DIR = ROOT / "stationMetaData"
MAIN_ISLAND_BOUNDARY = ROOT / "TaiwanVillageBoundary" / "noIsland" / "noIsland.shp"
MAIN_ISLAND_DEM = ROOT / "DEM_TaiwanPenghu" / "dem_20m.tif"
ALL_STATION_FILE = Path("/tmp/cwa_all_station_state.html")
ALL_STATION_URL = "https://hdps.cwa.gov.tw/static/state.html"
START_YEAR = 2001
END_YEAR = 2025
TROPIC_LATITUDE = 23.5
COAST_TOLERANCE_METRES = 2_000


def read_inventory() -> tuple[pd.DataFrame, list[dict[str, str]]]:
    """Read station identities from each archive's compact DataState.csv."""
    rows: list[dict[str, object]] = []
    errors: list[dict[str, str]] = []
    for source, directory in DATA_DIRS.items():
        for path in sorted(directory.glob("*/*.zip")):
            try:
                year = int(path.parent.name)
            except ValueError:
                continue
            if not START_YEAR <= year <= END_YEAR:
                continue
            try:
                with zipfile.ZipFile(path) as archive:
                    raw = archive.read("DataState.csv").decode("utf-8-sig")
                reader = csv.DictReader(io.StringIO(raw))
                station_names: dict[str, str] = {}
                for record in reader:
                    station_id = (record.get("測站代碼") or "").strip()
                    station_name = (record.get("測站名稱") or "").strip()
                    if station_id:
                        station_names[station_id] = station_name
                for station_id, station_name in station_names.items():
                    rows.append(
                        {
                            "station_id": station_id,
                            "observed_station_name": station_name,
                            "source_dataset": source,
                            "year": year,
                            "archive": str(path.relative_to(ROOT)),
                        }
                    )
            except Exception as exc:
                errors.append({"archive": str(path.relative_to(ROOT)), "error": str(exc)})
    return pd.DataFrame(rows), errors


class StationTableParser(HTMLParser):
    """Small dependency-free parser for CWA's static station table."""

    def __init__(self) -> None:
        super().__init__()
        self.current_cell: list[str] | None = None
        self.headers: list[str] = []
        self.rows: list[list[str]] = []
        self.current_row: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"th", "td"}:
            self.current_cell = []

    def handle_data(self, data: str) -> None:
        if self.current_cell is not None:
            self.current_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"th", "td"} and self.current_cell is not None:
            value = "".join(self.current_cell).strip()
            if tag == "th":
                self.headers.append(value)
            else:
                self.current_row.append(value)
            self.current_cell = None
        elif tag == "tr" and self.current_row:
            self.rows.append(self.current_row)
            self.current_row = []


def load_cwa_metadata() -> pd.DataFrame:
    """Load CWA's official combined table (including agricultural stations)."""
    if not ALL_STATION_FILE.exists():
        raise FileNotFoundError(
            f"Missing {ALL_STATION_FILE}. Download it from {ALL_STATION_URL}"
        )
    parser = StationTableParser()
    parser.feed(ALL_STATION_FILE.read_text(encoding="utf-8"))
    # The page also contains smaller secondary tables; the first 13 headers and
    # all 13-cell rows belong to the complete station-status table.
    headers = parser.headers[:13]
    records = [row for row in parser.rows if len(row) == len(headers)]
    metadata = pd.DataFrame(records, columns=headers).rename(
        columns={
            "站號": "station_id",
            "站名": "station_name",
            "站種": "catalog_type",
            "海拔高度(m)": "elevation_m",
            "經度": "longitude",
            "緯度": "latitude",
            "城市": "city_county",
            "地址": "location",
            "資料起始日期": "station_start_date",
            "撤站日期": "station_end_date",
            "備註": "notes",
            "原站號": "original_station_id",
            "新站號": "new_station_id",
        }
    )
    metadata["station_name_en"] = ""
    metadata["station_status"] = np.where(
        metadata["station_end_date"].eq(""), "active", "closed"
    )
    metadata["catalog_updated"] = ""
    for column in ("station_id", "original_station_id", "new_station_id"):
        if column not in metadata:
            metadata[column] = ""
        metadata[column] = metadata[column].fillna("").astype(str).str.strip()
    for column in ("elevation_m", "longitude", "latitude"):
        metadata[column] = pd.to_numeric(metadata[column], errors="coerce")
    return metadata


def metadata_lookup(metadata: pd.DataFrame) -> tuple[dict[str, pd.Series], dict[str, str]]:
    """Index exact IDs and aliases recorded in CWA's ID-change fields."""
    exact: dict[str, pd.Series] = {}
    alias_to_id: dict[str, str] = {}
    for _, row in metadata.iterrows():
        station_id = row["station_id"]
        if station_id and station_id not in exact:
            exact[station_id] = row
        for column in ("original_station_id", "new_station_id"):
            alias = row.get(column, "")
            if alias and alias not in exact:
                alias_to_id.setdefault(alias, station_id)
    return exact, alias_to_id


def summarize_inventory(inventory: pd.DataFrame) -> pd.DataFrame:
    grouped = inventory.groupby("station_id", sort=True)
    summary = grouped.agg(
        observed_station_name=("observed_station_name", "last"),
        first_data_year=("year", "min"),
        last_data_year=("year", "max"),
        years_available=("year", "nunique"),
        archive_count=("archive", "nunique"),
    )
    summary["source_dataset"] = grouped["source_dataset"].agg(
        lambda values: "|".join(sorted(set(values)))
    )
    return summary.reset_index()


def attach_metadata(stations: pd.DataFrame, metadata: pd.DataFrame) -> pd.DataFrame:
    exact, aliases = metadata_lookup(metadata)
    output_rows = []
    metadata_columns = [
        "station_name",
        "station_name_en",
        "elevation_m",
        "longitude",
        "latitude",
        "city_county",
        "location",
        "station_start_date",
        "station_end_date",
        "station_status",
        "notes",
        "original_station_id",
        "new_station_id",
        "catalog_type",
        "catalog_updated",
    ]
    for _, station in stations.iterrows():
        station_id = station["station_id"]
        matched_id = station_id if station_id in exact else aliases.get(station_id, "")
        row = station.to_dict()
        row["metadata_matched_id"] = matched_id
        row["metadata_match"] = bool(matched_id)
        if matched_id:
            match = exact[matched_id]
            row.update({column: match.get(column, "") for column in metadata_columns})
        else:
            row.update({column: np.nan for column in metadata_columns})
        output_rows.append(row)
    return pd.DataFrame(output_rows)


def read_polygon_rings(path: Path) -> list[tuple[tuple[float, float, float, float], list[tuple[float, float]]]]:
    """Read polygon rings from an ESRI shapefile without optional GIS packages."""
    rings = []
    with path.open("rb") as source:
        source.seek(100)
        while header := source.read(8):
            if len(header) < 8:
                break
            _, content_words = struct.unpack(">2i", header)
            content = source.read(content_words * 2)
            if len(content) < 44 or struct.unpack("<i", content[:4])[0] != 5:
                continue
            bbox = struct.unpack("<4d", content[4:36])
            part_count, point_count = struct.unpack("<2i", content[36:44])
            part_offset = 44
            starts = list(struct.unpack(f"<{part_count}i", content[part_offset : part_offset + 4 * part_count]))
            point_offset = part_offset + 4 * part_count
            points = [
                struct.unpack("<2d", content[point_offset + i * 16 : point_offset + (i + 1) * 16])
                for i in range(point_count)
            ]
            starts.append(point_count)
            for start, end in zip(starts, starts[1:]):
                rings.append((bbox, points[start:end]))
    return rings


def point_in_ring(x: float, y: float, points: list[tuple[float, float]]) -> bool:
    inside = False
    previous_x, previous_y = points[-1]
    for current_x, current_y in points:
        if (current_y > y) != (previous_y > y):
            crossing_x = (previous_x - current_x) * (y - current_y) / (
                previous_y - current_y
            ) + current_x
            if x < crossing_x:
                inside = not inside
        previous_x, previous_y = current_x, current_y
    return inside


def on_main_island(
    longitude: float,
    latitude: float,
    transformer: Transformer,
    rings: list[tuple[tuple[float, float, float, float], list[tuple[float, float]]]],
) -> bool:
    if pd.isna(longitude) or pd.isna(latitude):
        return False
    x, y = transformer.transform(longitude, latitude)
    for (min_x, min_y, max_x, max_y), points in rings:
        if min_x <= x <= max_x and min_y <= y <= max_y and point_in_ring(x, y, points):
            return True
    return False


def near_main_dem(
    dem: rasterio.io.DatasetReader, transformer: Transformer, longitude: float, latitude: float
) -> bool:
    """Allow a small shoreline tolerance while excluding remote islands."""
    x, y = transformer.transform(longitude, latitude)
    row, col = dem.index(x, y)
    radius = max(1, int(round(COAST_TOLERANCE_METRES / abs(dem.transform.a))))
    row0, col0 = max(0, row - radius), max(0, col - radius)
    height = min(dem.height, row + radius + 1) - row0
    width = min(dem.width, col + radius + 1) - col0
    if height <= 0 or width <= 0:
        return False
    values = dem.read(1, window=Window(col0, row0, width, height), masked=True)
    return bool(np.any(~np.ma.getmaskarray(values)))


def classify(stations: pd.DataFrame) -> pd.DataFrame:
    boundary_crs = (MAIN_ISLAND_BOUNDARY.with_suffix(".prj")).read_text(encoding="utf-8")
    transformer = Transformer.from_crs("EPSG:4326", boundary_crs, always_xy=True)
    rings = read_polygon_rings(MAIN_ISLAND_BOUNDARY)
    boundary_matches = [
        on_main_island(lon, lat, transformer, rings)
        for lon, lat in zip(stations["longitude"], stations["latitude"])
    ]
    with rasterio.open(MAIN_ISLAND_DEM) as dem:
        dem_transformer = Transformer.from_crs("EPSG:4326", dem.crs, always_xy=True)
        dem_matches = [
            near_main_dem(dem, dem_transformer, lon, lat)
            for lon, lat in zip(stations["longitude"], stations["latitude"])
        ]
    stations["on_taiwan_main_island"] = np.logical_and(boundary_matches, dem_matches)

    stations["latitude_zone"] = np.select(
        [
            stations["latitude"].isna(),
            stations["latitude"] > TROPIC_LATITUDE,
        ],
        ["unknown", "subtropical"],
        default="tropical",
    )
    stations["elevation_group"] = pd.cut(
        stations["elevation_m"],
        bins=[-np.inf, 100, 500, 1000, 2000, np.inf],
        labels=[
            "lowland_<100m",
            "hill_100-499m",
            "mid_500-999m",
            "high_1000-1999m",
            "alpine_>=2000m",
        ],
        right=False,
    ).astype("string").fillna("unknown")
    stations["research_eligible"] = (
        stations["metadata_match"] & stations["on_taiwan_main_island"]
    )
    stations["exclusion_reason"] = np.select(
        [
            ~stations["metadata_match"],
            ~stations["on_taiwan_main_island"],
        ],
        [
            "official_metadata_not_matched",
            "outside_taiwan_main_island",
        ],
        default="",
    )
    return stations


def write_summary(stations: pd.DataFrame, columns: list[str], filename: str) -> None:
    summary = (
        stations.groupby(columns, dropna=False)
        .agg(
            station_count=("station_id", "nunique"),
            median_elevation_m=("elevation_m", "median"),
            min_elevation_m=("elevation_m", "min"),
            max_elevation_m=("elevation_m", "max"),
        )
        .reset_index()
    )
    summary.to_csv(OUTPUT_DIR / filename, index=False, encoding="utf-8-sig")


def main() -> None:
    OUTPUT_DIR.mkdir(exist_ok=True)
    inventory, archive_errors = read_inventory()
    if inventory.empty:
        raise RuntimeError("No station records found in the supplied archives")
    metadata = load_cwa_metadata()
    stations = classify(attach_metadata(summarize_inventory(inventory), metadata))

    preferred_columns = [
        "station_id",
        "station_name",
        "observed_station_name",
        "station_name_en",
        "source_dataset",
        "city_county",
        "location",
        "longitude",
        "latitude",
        "elevation_m",
        "elevation_group",
        "latitude_zone",
        "on_taiwan_main_island",
        "research_eligible",
        "exclusion_reason",
        "first_data_year",
        "last_data_year",
        "years_available",
        "archive_count",
        "station_status",
        "station_start_date",
        "station_end_date",
        "catalog_type",
        "metadata_matched_id",
        "original_station_id",
        "new_station_id",
        "notes",
        "catalog_updated",
    ]
    stations = stations[preferred_columns].sort_values("station_id")
    research = stations.loc[stations["research_eligible"]].copy()
    excluded = stations.loc[~stations["research_eligible"]].copy()

    stations.to_csv(OUTPUT_DIR / "all_stations_analyzed.csv", index=False, encoding="utf-8-sig")
    research.to_csv(
        OUTPUT_DIR / "research_station_list.csv", index=False, encoding="utf-8-sig"
    )
    excluded.to_csv(
        OUTPUT_DIR / "excluded_stations.csv", index=False, encoding="utf-8-sig"
    )
    inventory.drop(columns="archive").drop_duplicates().to_csv(
        OUTPUT_DIR / "station_year_availability.csv", index=False, encoding="utf-8-sig"
    )
    pd.DataFrame(archive_errors, columns=["archive", "error"]).to_csv(
        OUTPUT_DIR / "archive_read_errors.csv", index=False, encoding="utf-8-sig"
    )
    write_summary(research, ["city_county"], "summary_by_city_county.csv")
    write_summary(research, ["elevation_group"], "summary_by_elevation.csv")
    write_summary(research, ["latitude_zone"], "summary_by_latitude_zone.csv")
    write_summary(
        research,
        ["city_county", "elevation_group", "latitude_zone"],
        "summary_city_elevation_latitude.csv",
    )

    shutil.copyfile(ALL_STATION_FILE, OUTPUT_DIR / "cwa_all_station_metadata_source.html")

    counts = {
        "unique_stations_in_archives": int(stations["station_id"].nunique()),
        "research_eligible_main_island": int(research["station_id"].nunique()),
        "excluded_total": int(excluded["station_id"].nunique()),
        "excluded_off_main_island": int(
            (stations["exclusion_reason"] == "outside_taiwan_main_island").sum()
        ),
        "excluded_metadata_unmatched": int(
            (stations["exclusion_reason"] == "official_metadata_not_matched").sum()
        ),
        "archive_read_errors": len(archive_errors),
    }
    (OUTPUT_DIR / "analysis_counts.json").write_text(
        json.dumps(counts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(counts, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
