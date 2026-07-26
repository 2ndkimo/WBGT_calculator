#!/usr/bin/env python3
"""Plot annual availability of weather stations on Taiwan's main island."""

from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd
import rasterio
from pyproj import Transformer


DATA_ROOT = Path("historical_weather/data")
METADATA = Path("weather_station_list/data/weather_sta_list_2026-07-06.csv")
TAIWAN_DEM = Path("DEM_TaiwanPenghu/dem_20m.tif")
OUTPUT_DIR = Path("charts")
START_YEAR = 2001
END_YEAR = 2025


def station_years() -> pd.DataFrame:
    """Return unique station/year pairs represented by hourly observation files."""
    records: list[tuple[str, int]] = []
    for path in DATA_ROOT.glob("*/*.csv"):
        stem = path.stem
        if stem.endswith(("_daily", "_monthly")):
            continue
        try:
            year = int(stem.rsplit("_", 1)[1])
        except (IndexError, ValueError):
            continue
        if START_YEAR <= year <= END_YEAR and path.stat().st_size > 0:
            records.append((path.parent.name, year))
    return pd.DataFrame(records, columns=["station_id", "year"]).drop_duplicates()


def main_island_station_ids() -> set[str]:
    """Identify stations whose coordinates fall on valid Taiwan DEM cells."""
    metadata = pd.read_csv(METADATA, dtype={"站號": str})
    with rasterio.open(TAIWAN_DEM) as dem:
        transformer = Transformer.from_crs("EPSG:4326", dem.crs, always_xy=True)
        coordinates = [
            transformer.transform(longitude, latitude)
            for longitude, latitude in zip(metadata["經度"], metadata["緯度"])
        ]
        samples = [sample[0] for sample in dem.sample(coordinates, masked=True)]

    on_main_island = [
        not bool(getattr(sample, "mask", False)) and float(sample) > -1_000
        for sample in samples
    ]
    return set(metadata.loc[on_main_island, "站號"])


def main() -> None:
    available = station_years()
    available = available.loc[available["station_id"].isin(main_island_station_ids())]
    counts = (
        available.groupby("year")["station_id"]
        .nunique()
        .reindex(range(START_YEAR, END_YEAR + 1), fill_value=0)
        .rename("available_stations")
    )

    OUTPUT_DIR.mkdir(exist_ok=True)
    counts.rename_axis("year").to_csv(OUTPUT_DIR / "taiwan_station_availability_2001_2025.csv")

    plt.style.use("seaborn-v0_8-whitegrid")
    figure, axis = plt.subplots(figsize=(16, 8))
    bars = axis.bar(
        counts.index.astype(str),
        counts.values,
        color="#2878B5",
        edgecolor="#174A70",
        linewidth=0.8,
        label="Available stations",
    )
    axis.set_title("Taiwan Island weather station from 2001 to 2025", fontsize=20, pad=18)
    axis.set_xlabel("Year", fontsize=13)
    axis.set_ylabel("Number of stations", fontsize=13)
    axis.legend(loc="upper left", frameon=True)
    axis.bar_label(bars, padding=3, fontsize=8, rotation=90)
    axis.tick_params(axis="x", rotation=45)
    axis.set_ylim(0, counts.max() * 1.13)
    axis.grid(axis="x", visible=False)
    figure.tight_layout()
    figure.savefig(OUTPUT_DIR / "taiwan_station_availability_2001_2025.png", dpi=200)
    figure.savefig(OUTPUT_DIR / "taiwan_station_availability_2001_2025.svg")
    plt.close(figure)


if __name__ == "__main__":
    main()
