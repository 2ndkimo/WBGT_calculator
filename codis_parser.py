#!/usr/bin/env python3
"""Convert CWA CODIS hourly ZIP exports to the WBGT input contract.

Output layout::

    <output-root>/<station_id>/<station_id>_<year>.csv

Each CSV contains ``timestamp,StnPres,Tx,Td,RH,WS,GloblRad``.  Timestamps are
CODIS local civil time (UTC+08:00), stored without a timezone suffix because
the calculator applies its configured local offset during solar calculations.
"""

from __future__ import annotations

import argparse
import io
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Iterable

import pandas as pd


REPORT_MEMBER = "LotsDataReports.csv"
HEADER_RE = re.compile(r"^\s*#\s*stno\s*,", re.IGNORECASE)
STATION_RE = re.compile(r"^[A-Za-z0-9-]+$")
CODIS_TO_WBGT = {
    "PS01": "StnPres",
    "TX01": "Tx",
    "TD01": "Td",
    "RH01": "RH",
    "WD01": "WS",
    "GR01": "GloblRad",
}
OUTPUT_COLUMNS = ["timestamp", *CODIS_TO_WBGT.values()]


def parse_codis_timestamp(value: object) -> pd.Timestamp:
    """Parse CODIS ``yyyymmddhh``; hour 24 is next-day midnight."""
    text = str(value).strip()
    if not re.fullmatch(r"\d{10}", text):
        return pd.NaT
    hour = int(text[-2:])
    if hour > 24:
        return pd.NaT
    base = pd.to_datetime(text[:8], format="%Y%m%d", errors="coerce")
    if pd.isna(base):
        return pd.NaT
    return base + pd.Timedelta(hours=hour)


def _report_text(archive: Path) -> str:
    with zipfile.ZipFile(archive) as bundle:
        matches = [name for name in bundle.namelist() if Path(name).name.lower() == REPORT_MEMBER.lower()]
        if not matches:
            raise ValueError(f"{archive}: missing {REPORT_MEMBER}")
        return bundle.read(matches[0]).decode("utf-8-sig")


def parse_archive(archive: Path) -> pd.DataFrame:
    """Return one CODIS archive as canonical, calculator-ready rows."""
    text = _report_text(archive)
    lines = text.splitlines()
    try:
        header_index = next(i for i, line in enumerate(lines) if HEADER_RE.match(line.lstrip("\ufeff")))
    except StopIteration as exc:
        raise ValueError(f"{archive}: hourly CODIS header was not found") from exc

    header = lines[header_index].lstrip("\ufeff").replace("#", "", 1)
    csv_text = "\n".join([header, *lines[header_index + 1 :]])
    raw = pd.read_csv(
        io.StringIO(csv_text),
        dtype=str,
        skipinitialspace=True,
        na_values=["None", "none", "NULL", "null", ""],
        keep_default_na=True,
    )
    raw.columns = [str(column).strip() for column in raw.columns]
    required = {"stno", "yyyymmddhh", *CODIS_TO_WBGT}
    missing = sorted(required.difference(raw.columns))
    if missing:
        raise ValueError(f"{archive}: missing CODIS field(s): {', '.join(missing)}")

    out = pd.DataFrame()
    out["station_id"] = raw["stno"].astype("string").str.strip()
    out["timestamp"] = raw["yyyymmddhh"].map(parse_codis_timestamp)
    for source, target in CODIS_TO_WBGT.items():
        out[target] = pd.to_numeric(raw[source].str.strip(), errors="coerce")
    valid_station = out["station_id"].map(lambda value: bool(STATION_RE.fullmatch(str(value))))
    return out.loc[valid_station & out["timestamp"].notna()].reset_index(drop=True)


def iter_archives(input_root: Path) -> Iterable[Path]:
    if input_root.is_file():
        yield input_root
        return
    yield from sorted(input_root.rglob("*.zip"))


def convert_archives(input_root: Path, output_root: Path, stations: set[str] | None = None) -> dict[str, int]:
    """Convert all archives, atomically replacing each generated CSV file."""
    archives = list(iter_archives(input_root))
    if not archives:
        raise FileNotFoundError(f"No ZIP archives found under {input_root}")

    output_root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="codis-parser-", dir=output_root.parent) as temp_name:
        staging = Path(temp_name)
        row_count = 0
        for number, archive in enumerate(archives, 1):
            print(f"[{number}/{len(archives)}] {archive}")
            frame = parse_archive(archive)
            if stations:
                frame = frame.loc[frame["station_id"].isin(stations)]
            frame["year"] = frame["timestamp"].dt.year
            for (station_id, year), group in frame.groupby(["station_id", "year"], sort=False):
                destination = staging / str(station_id) / f"{station_id}_{int(year)}.csv"
                destination.parent.mkdir(parents=True, exist_ok=True)
                group[OUTPUT_COLUMNS].to_csv(
                    destination,
                    mode="a",
                    header=not destination.exists(),
                    index=False,
                    encoding="utf-8-sig" if not destination.exists() else "utf-8",
                )
                row_count += len(group)

        file_count = 0
        for path in staging.glob("*/*.csv"):
            frame = pd.read_csv(path, parse_dates=["timestamp"])
            frame = frame.sort_values("timestamp").drop_duplicates("timestamp", keep="last")
            frame.to_csv(path, index=False, encoding="utf-8-sig", date_format="%Y-%m-%d %H:%M:%S")
            file_count += 1

        output_root.mkdir(parents=True, exist_ok=True)
        for path in staging.glob("*/*.csv"):
            destination = output_root / path.parent.name / path.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            path.replace(destination)
    return {"archives": len(archives), "rows": row_count, "files": file_count}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Convert CODIS hourly ZIP files to standardized WBGT inputs.")
    parser.add_argument("--input-root", type=Path, default=Path("data/manned"), help="CODIS ZIP file or directory.")
    parser.add_argument("--output-root", type=Path, default=Path("data/standardized"), help="Calculator input directory.")
    parser.add_argument("--station", action="append", dest="stations", help="Only emit this station ID (repeatable).")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    result = convert_archives(args.input_root, args.output_root, set(args.stations or []) or None)
    print(f"Converted {result['archives']} archive(s), {result['rows']} row(s), {result['files']} file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
