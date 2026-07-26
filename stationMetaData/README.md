# WBGT station metadata analysis

This directory contains the station-screening result for the `data/agri` and
`data/manned` archives from 2001 through 2025.

## Research inclusion rule

A station is included in `research_station_list.csv` when:

1. its ID (or an official old/new ID alias) matches the CWA station catalog; and
2. its WGS84 coordinate falls inside the project's main-island-only boundary
   (`TaiwanVillageBoundary/noIsland/noIsland.shp`) and on/within 2 km of valid
   land in the main DEM (`DEM_TaiwanPenghu/dem_20m.tif`).

Stations on Penghu, Kinmen, Matsu, Green Island, Orchid Island, Xiaoliuqiu, and
other offshore islands are therefore highlighted in `excluded_stations.csv` and
omitted from the research list.

Latitude is classified as **subtropical** above 23.5°N and **tropical** at or
below 23.5°N. Elevation groups are:

- `lowland_<100m`
- `hill_100-499m`
- `mid_500-999m`
- `high_1000-1999m`
- `alpine_>=2000m`

These are analytical bins, not official CWA categories.

## Outputs

- `research_station_list.csv`: stations recommended for the main-island study
- `excluded_stations.csv`: excluded stations with an explicit reason
- `all_stations_analyzed.csv`: combined audit table
- `station_year_availability.csv`: station/source/year presence
- `summary_by_city_county.csv`: main-island counts by county/city
- `summary_by_elevation.csv`: main-island counts by elevation group
- `summary_by_latitude_zone.csv`: main-island counts by latitude zone
- `summary_city_elevation_latitude.csv`: combined grouping
- `archive_read_errors.csv`: archives that could not be inventoried
- `analysis_counts.json`: headline counts
- `cwa_all_station_metadata_source.html`: official metadata snapshot used
- `charts/`: PNG and SVG statistical charts

The official source is the Taiwan Central Weather Administration's
[`測站站況資料`](https://hdps.cwa.gov.tw/static/state.html), which combines CWA,
agricultural, and cooperating stations. A source-page snapshot is retained with
the outputs.

## Reproduction

Run from the project root:

```bash
.venv/bin/python stationMetaData/analyze_station_metadata.py
.venv/bin/python stationMetaData/plot_station_statistics.py
```

The script expects the official source snapshot at
`/tmp/cwa_all_station_state.html`; its source URL is declared near the top of
the script.
