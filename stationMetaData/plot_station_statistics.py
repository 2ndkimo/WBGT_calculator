#!/usr/bin/env python3
"""Create charts describing the WBGT research-station distribution."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("MPLCONFIGDIR", "/tmp/wbgt-matplotlib")

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "stationMetaData" / "research_station_list.csv"
OUTPUT_DIR = ROOT / "stationMetaData" / "charts"

COLORS = {
    "blue": "#2878B5",
    "orange": "#E07A32",
    "green": "#3A9D5D",
    "purple": "#7656A5",
    "gold": "#D6A62E",
    "gray": "#718096",
}
ELEVATION_ORDER = [
    "lowland_<100m",
    "hill_100-499m",
    "mid_500-999m",
    "high_1000-1999m",
    "alpine_>=2000m",
]
ELEVATION_LABELS = [
    "Lowland\n<100 m",
    "Hill\n100–499 m",
    "Mid\n500–999 m",
    "High\n1,000–1,999 m",
    "Alpine\n≥2,000 m",
]
COUNTY_ENGLISH = {
    "基隆市": "Keelung",
    "臺北市": "Taipei",
    "新北市": "New Taipei",
    "桃園市": "Taoyuan",
    "新竹縣": "Hsinchu County",
    "苗栗縣": "Miaoli",
    "臺中市": "Taichung",
    "彰化縣": "Changhua",
    "南投縣": "Nantou",
    "雲林縣": "Yunlin",
    "嘉義市": "Chiayi City",
    "嘉義縣": "Chiayi County",
    "臺南市": "Tainan",
    "高雄市": "Kaohsiung",
    "屏東縣": "Pingtung",
    "宜蘭縣": "Yilan",
    "花蓮縣": "Hualien",
    "臺東縣": "Taitung",
}


def finish(figure: plt.Figure, stem: str) -> None:
    figure.tight_layout()
    figure.savefig(OUTPUT_DIR / f"{stem}.png", dpi=220, bbox_inches="tight")
    figure.savefig(OUTPUT_DIR / f"{stem}.svg", bbox_inches="tight")
    plt.close(figure)


def plot_counties(stations: pd.DataFrame) -> None:
    counts = stations.groupby("city_county")["station_id"].nunique().sort_values()
    counts.index = counts.index.map(lambda value: COUNTY_ENGLISH.get(value, value))
    figure, axis = plt.subplots(figsize=(11, 8))
    bars = axis.barh(
        counts.index,
        counts.values,
        color=COLORS["blue"],
        edgecolor="#174A70",
        linewidth=0.7,
    )
    axis.bar_label(bars, padding=4, fontsize=9)
    axis.set_title("Research stations by county/city", pad=14, weight="bold")
    axis.set_xlabel("Number of stations")
    axis.set_ylabel("")
    axis.set_xlim(0, counts.max() * 1.15)
    axis.grid(axis="y", visible=False)
    finish(figure, "01_stations_by_city_county")


def plot_latitude_elevation(stations: pd.DataFrame) -> None:
    table = (
        pd.crosstab(stations["latitude_zone"], stations["elevation_group"])
        .reindex(index=["subtropical", "tropical"], columns=ELEVATION_ORDER, fill_value=0)
    )
    figure, axis = plt.subplots(figsize=(11, 7))
    x = np.arange(len(ELEVATION_ORDER))
    width = 0.36
    colors = [COLORS["blue"], COLORS["orange"]]
    for offset, (zone, values) in enumerate(table.iterrows()):
        bars = axis.bar(
            x + (offset - 0.5) * width,
            values,
            width,
            label=f"{zone.title()} ({values.sum()})",
            color=colors[offset],
            edgecolor="white",
        )
        axis.bar_label(bars, padding=3, fontsize=9)
    axis.set_xticks(x, ELEVATION_LABELS)
    axis.set_ylabel("Number of stations")
    axis.set_title("Elevation coverage by latitude zone", pad=14, weight="bold")
    axis.legend(frameon=False)
    axis.grid(axis="x", visible=False)
    axis.set_ylim(0, table.to_numpy().max() * 1.18)
    finish(figure, "02_latitude_zone_by_elevation")


def plot_source_composition(stations: pd.DataFrame) -> None:
    source_counts = stations.groupby("source_dataset")["station_id"].nunique()
    source_elevation = (
        pd.crosstab(stations["source_dataset"], stations["elevation_group"])
        .reindex(index=["manned", "agri"], columns=ELEVATION_ORDER, fill_value=0)
    )

    figure, axes = plt.subplots(1, 2, figsize=(14, 6), gridspec_kw={"width_ratios": [0.8, 1.5]})
    axes[0].pie(
        source_counts.reindex(["manned", "agri"]),
        labels=["Manned", "Agricultural"],
        autopct=lambda percent: f"{percent:.1f}%\n({round(percent * source_counts.sum() / 100)})",
        colors=[COLORS["blue"], COLORS["green"]],
        startangle=90,
        wedgeprops={"edgecolor": "white", "linewidth": 1.5},
        textprops={"fontsize": 10},
    )
    axes[0].set_title("Station source", weight="bold")

    left = np.zeros(len(source_elevation))
    elevation_colors = [
        COLORS["blue"],
        COLORS["green"],
        COLORS["gold"],
        COLORS["orange"],
        COLORS["purple"],
    ]
    for group, label, color in zip(ELEVATION_ORDER, ELEVATION_LABELS, elevation_colors):
        values = source_elevation[group].to_numpy()
        bars = axes[1].barh(
            ["Manned", "Agricultural"],
            values,
            left=left,
            label=label.replace("\n", " "),
            color=color,
            edgecolor="white",
        )
        for bar, value in zip(bars, values):
            if value >= 4:
                axes[1].text(
                    bar.get_x() + bar.get_width() / 2,
                    bar.get_y() + bar.get_height() / 2,
                    str(value),
                    ha="center",
                    va="center",
                    color="white",
                    fontsize=9,
                    weight="bold",
                )
        left += values
    axes[1].set_title("Elevation composition by source", weight="bold")
    axes[1].set_xlabel("Number of stations")
    axes[1].grid(axis="y", visible=False)
    axes[1].legend(loc="upper center", bbox_to_anchor=(0.5, -0.14), ncol=3, frameon=False)
    figure.suptitle("Manned and agricultural station networks", fontsize=15, weight="bold")
    finish(figure, "03_station_source_composition")


def plot_record_length(stations: pd.DataFrame) -> None:
    thresholds = [1, 5, 10, 15, 20, 25]
    counts = [(stations["years_available"] >= threshold).sum() for threshold in thresholds]
    by_source = stations.groupby("source_dataset")["years_available"]

    figure, axes = plt.subplots(1, 2, figsize=(14, 6))
    bars = axes[0].bar(
        [f"≥{value}" for value in thresholds],
        counts,
        color=[COLORS["blue"], COLORS["green"], COLORS["gold"], COLORS["orange"], COLORS["purple"], COLORS["gray"]],
        edgecolor="white",
    )
    axes[0].bar_label(bars, padding=3)
    axes[0].set_title("Stations meeting record-length thresholds", weight="bold")
    axes[0].set_xlabel("Years represented during 2001–2025")
    axes[0].set_ylabel("Number of stations")
    axes[0].set_ylim(0, max(counts) * 1.12)
    axes[0].grid(axis="x", visible=False)

    values = [by_source.get_group("manned"), by_source.get_group("agri")]
    box = axes[1].boxplot(
        values,
        tick_labels=["Manned", "Agricultural"],
        patch_artist=True,
        widths=0.55,
        medianprops={"color": "white", "linewidth": 2},
    )
    for patch, color in zip(box["boxes"], [COLORS["blue"], COLORS["green"]]):
        patch.set_facecolor(color)
    for source_index, source_values in enumerate(values, start=1):
        jitter = np.linspace(-0.12, 0.12, len(source_values))
        axes[1].scatter(
            source_index + jitter,
            np.sort(source_values),
            s=11,
            color="#243447",
            alpha=0.45,
            zorder=3,
        )
    axes[1].set_title("Record length by station source", weight="bold")
    axes[1].set_ylabel("Years represented")
    axes[1].set_ylim(0, 26)
    axes[1].grid(axis="x", visible=False)
    figure.suptitle("Temporal coverage of the research network", fontsize=15, weight="bold")
    finish(figure, "04_record_length_coverage")


def main() -> None:
    stations = pd.read_csv(INPUT, dtype={"station_id": str})
    OUTPUT_DIR.mkdir(exist_ok=True)
    plt.style.use("seaborn-v0_8-whitegrid")
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "axes.spines.top": False,
            "axes.spines.right": False,
            "figure.facecolor": "white",
        }
    )
    plot_counties(stations)
    plot_latitude_elevation(stations)
    plot_source_composition(stations)
    plot_record_length(stations)
    print(f"Created 4 charts in {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
