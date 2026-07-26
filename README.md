# WBGT Calculator

Estimate outdoor WBGT from hourly station weather CSV files using the
Liljegren et al. (2008) model.

The script reads hourly station files, resolves station latitude/longitude from
the local station list, and writes hourly, daily, monthly, and manifest outputs.

## Setup

Use `uv` for the Python environment and dependencies:

```powershell
uv sync
```

Run the Liljegren outdoor calculator through `uv run`:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --help
```

## Station Metadata

By default, the script uses the local station list:

```text
weather_station_list/data/weather_sta_list_2026-07-06.csv
```

The script no longer downloads the station list from the CWA website. The local
CSV must include station ID and coordinates. The current file uses these
columns:

```text
站號, 緯度, 經度
```

To use a different local metadata file:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --station-metadata path\to\station_metadata.csv
```

## CODIS Input Parser

The downloaded CODIS files under `data/manned` are ZIP archives with coded
fields and a descriptive preamble. Convert them before running the calculator:

```powershell
uv run python codis_parser.py
uv run python calcultor/Lijegren2008/wbgt_calculator.py
```

The parser converts CODIS fields `PS01`, `TX01`, `TD01`, `RH01`, `WD01`, and
`GR01` to the calculator contract below. CODIS hour `24` becomes `00:00` on the
following day. Use `--station 466920` (repeatable) to parse selected stations,
or `--input-root`/`--output-root` to override the default locations.

## Input Layout

The default input root is `data/standardized`. Each station has its own folder,
and hourly CSV files are named like this:

The filename pattern is:

```text
<station_id>_<year>.csv
```

The hourly CSV index should be the timestamp column. Required weather fields:

```text
Tx, RH, GloblRad
```

Optional fields used when available:

```text
WS, Td, StnPres
```

## Basic Usage

Process all matching station/year CSV files:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py
```

Process a specific station:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --station 466920
```

Process multiple stations:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --station 466920 --station C0A520
```

Process a year range:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --start-year 2020 --end-year 2025
```

Process only the first few files as a smoke test:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --limit 5
```

Overwrite existing WBGT output files:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --overwrite
```

Use a different input or output folder:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --data-root historical_weather\data --output-root WBGT
```

If a station is missing from the metadata file, provide coordinates manually:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --station TEST001 --latitude 25.03 --longitude 121.56
```

## Outputs

The default output root is `WBGT`. For each processed station/year, the script
writes:

`wbgt_manifest.csv` records each processed file, status, output paths, and
summary WBGT values.

## Common Examples

Run one station for one year and overwrite existing output:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --station 466920 --start-year 2024 --end-year 2024 --overwrite
```

Run against the historical weather folder:

```powershell
uv run python calcultor/Lijegren2008/wbgt_calculator.py --data-root historical_weather\data --output-root WBGT --overwrite
```

Check that the local station metadata can be read:

```powershell
uv run python -c "import argparse; from pathlib import Path; from calcultor.Lijegren2008 import wbgt_calculator as w; args=argparse.Namespace(latitude=None, longitude=None, station_metadata=str(w.DEFAULT_STATION_METADATA_PATH)); df=w.load_station_metadata(args, Path('data'), Path('WBGT')); print(len(df)); print(df[['station_id','latitude','longitude']].head())"
```

## Stull 2011 shaded WBGT

The Stull calculator takes dry-bulb temperature in degrees Celsius and relative
humidity in percent:

```powershell
uv run python calcultor/stull2011/stull2011_wbgt_calculator.py 30 70
```

It prints the Stull (2011) wet-bulb estimate and shaded/indoor WBGT. Stull's
paper does not calculate globe temperature, so this is not a sun-exposed
outdoor WBGT model. Inputs are restricted to the paper's stated fit domain:
`-20` to `50` °C, `5` to `99` percent RH, at standard sea-level pressure.

## Reference

CODIS: https://codis.cwa.gov.tw/home

historical_weather: https://github.com/Raingel/historical_weather

