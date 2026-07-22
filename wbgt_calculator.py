"""Estimate WBGT from station weather data.

This tool reads hourly station CSV files from the repo's ``data/`` tree and
writes WBGT products into ``WBGT/`` using the same station/year layout.

The implementation follows Liljegren et al. (2008), *"Modeling the Wet Bulb
Globe Temperature Using Standard Meteorological Measurements"*.
That paper's model is built around the standard outdoor WBGT relationship:

- outdoor ``WBGT = 0.7 * Tw + 0.2 * Tg + 0.1 * Ta``
- ``Tw`` is solved iteratively from the wick energy balance
- ``Tg`` is solved iteratively from the globe energy balance

The model needs solar geometry, so station latitude and longitude are resolved
from the local station list snapshot in ``weather_station_list/data/`` by
default.
"""

from __future__ import annotations

import argparse
import logging
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional

import numpy as np
import pandas as pd


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

logger = logging.getLogger(__name__)


HOUR_FILE_RE = re.compile(r"^(?P<station>[^_]+)_(?P<year>\d{4})\.csv$")
MISSING_VALUE = -99.8
# Missing-value codes in the legacy station columns are field-specific.  In
# particular, the solar and sunshine sentinels are not below the generic
# cutoff, so they must be removed by column name before any WBGT calculations.
COLUMN_SENTINELS = {
    "StnPres": -9999.5,
    "Tx": -99.5,
    "Td": -99.9,
    "RH": -9999.5,
    "WS": -99.5,
    "WD": -999.5,
    "Precp": -999.5,
    "SunShine": -9.5,
    "GloblRad": -9.95,
    "EvapA": -999.5,
    "TxSoil5cm": -99.5,
    "TxSoil10cm": -99.5,
    "TxSoil20cm": -99.5,
    "TxSoil30cm": -99.5,
    "TxSoil50cm": -99.5,
    "TxSoil100cm": -99.5,
}

# Retain the legacy safeguard for other large negative missing-value codes
# (for example -99.8 and -9999.7) that occur in equivalent structured fields.
SENTINEL_CUTOFF = -90.0

DEFAULT_TZ_OFFSET_HOURS = 8
PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DATA_ROOT = PROJECT_ROOT / "data" / "standardized"
DEFAULT_STATION_METADATA_PATH = PROJECT_ROOT / "weather_station_list" / "data" / "weather_sta_list_2026-07-06.csv"

SIGMA = 5.670374419e-8
SOLAR_CONSTANT = 1367.0
WICK_DIAMETER_M = 0.007
WICK_LENGTH_M = 0.0254
GLOBE_DIAMETER_M = 0.0508

WICK_EMISSIVITY = 0.95
WICK_ALBEDO = 0.4
GLOBE_EMISSIVITY = 0.95
GLOBE_ALBEDO = 0.05
SURFACE_ALBEDO = 0.45

RELAXATION = 0.1
CONVERGENCE_TOL_C = 0.02
MAX_ITERATIONS = 100

CYLINDER_B = 0.281
CYLINDER_A = 0.56
CYLINDER_C = 0.4


@dataclass(frozen=True)
class StationFile:
    station_id: str
    year: int
    path: Path


@dataclass(frozen=True)
class StationCoordinate:
    station_id: str
    latitude: float
    longitude: float


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Estimate WBGT from hourly station CSV files.")
<<<<<<< HEAD
    parser.add_argument(
        "--data-root",
        default=str(DEFAULT_DATA_ROOT),
        help=f"Root folder containing standardized station CSV files (default: {DEFAULT_DATA_ROOT}).",
    )
=======
    parser.add_argument("--data-root", default="data", help="Root folder that contains station CSV files.")
>>>>>>> 08db9bb399d6d14037064df427da57f0cc2b8bb9
    parser.add_argument("--output-root", default="WBGT", help="Folder for WBGT outputs.")
    parser.add_argument(
        "--station-metadata",
        default=str(DEFAULT_STATION_METADATA_PATH),
        help=(
            "Local CSV or JSON with station coordinates. Defaults to "
            f"{DEFAULT_STATION_METADATA_PATH}. Expected columns include station_id/站號, "
            "latitude/緯度, and longitude/經度."
        ),
    )
    parser.add_argument("--latitude", type=float, default=None, help="Fallback station latitude in degrees.")
    parser.add_argument("--longitude", type=float, default=None, help="Fallback station longitude in degrees.")
    parser.add_argument("--station", action="append", dest="stations", help="Limit processing to one or more station IDs.")
    parser.add_argument("--start-year", type=int, default=None, help="Process files from this year onward.")
    parser.add_argument("--end-year", type=int, default=None, help="Process files up to this year.")
    parser.add_argument("--limit", type=int, default=None, help="Process at most N files.")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing output files.")
    parser.add_argument(
        "--timezone-offset-hours",
        type=float,
        default=DEFAULT_TZ_OFFSET_HOURS,
        help="Local timezone offset from UTC used for solar-geometry calculations.",
    )
    return parser.parse_args()


def iter_station_files(data_root: Path) -> Iterator[StationFile]:
    for station_dir in sorted(data_root.iterdir()):
        if not station_dir.is_dir():
            continue
        for path in sorted(station_dir.glob("*.csv")):
            match = HOUR_FILE_RE.match(path.name)
            if not match:
                continue
            yield StationFile(
                station_id=match.group("station"),
                year=int(match.group("year")),
                path=path,
            )


def should_process(item: StationFile, args: argparse.Namespace) -> bool:
    requested_station_ids = getattr(args, "requested_station_ids", None)
    if requested_station_ids and item.station_id not in requested_station_ids:
        return False

    official_station_ids = getattr(args, "official_station_ids", None)
    if official_station_ids and item.station_id not in official_station_ids:
        return False
    if args.start_year is not None and item.year < args.start_year:
        return False
    if args.end_year is not None and item.year > args.end_year:
        return False
    return True


def first_existing_column(df: pd.DataFrame, candidates: Iterable[str]) -> Optional[str]:
    for name in candidates:
        if name in df.columns:
            return name
    return None


def numeric_series(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    sentinel = COLUMN_SENTINELS.get(str(series.name))
    if sentinel is not None:
        values = values.mask(np.isclose(values, sentinel, rtol=0.0, atol=1e-9))
    return values.where(values > SENTINEL_CUTOFF)


def replace_station_sentinels(df: pd.DataFrame) -> pd.DataFrame:
    """Return station data with documented field-specific sentinels as NaN."""
    cleaned = df.copy()
    for column, sentinel in COLUMN_SENTINELS.items():
        if column not in cleaned.columns:
            continue
        numeric = pd.to_numeric(cleaned[column], errors="coerce")
        sentinel_rows = np.isclose(numeric, sentinel, rtol=0.0, atol=1e-9)
        cleaned[column] = numeric.mask(sentinel_rows)
    return cleaned


def normalize_cloud_amount(series: pd.Series) -> pd.Series:
    values = numeric_series(series)
    if values.dropna().empty:
        return values
    max_value = values.max(skipna=True)
    if pd.isna(max_value):
        return values
    if max_value <= 1:
        return values.clip(0.0, 1.0)
    if max_value <= 10:
        return (values / 10.0).clip(0.0, 1.0)
    if max_value <= 100:
        return (values / 100.0).clip(0.0, 1.0)
    return pd.Series(np.nan, index=values.index, dtype="float64")


def wet_bulb_stull(temp_c: pd.Series, rh_pct: pd.Series) -> pd.Series:
    t = temp_c.astype("float64")
    rh = rh_pct.astype("float64")

    return (
        t * np.arctan(0.151977 * np.sqrt(rh + 8.313659))
        + np.arctan(t + rh)
        - np.arctan(rh - 1.676331)
        + 0.00391838 * np.power(rh, 1.5) * np.arctan(0.023101 * rh)
        - 4.686035
    )


def saturation_vapor_pressure_hpa(temp_c: float) -> float:
    """Buck (1981) saturation vapor pressure over water in hPa."""
    return 6.1121 * math.exp((18.678 - temp_c / 234.5) * (temp_c / (257.14 + temp_c)))


def latent_heat_vaporization_j_kg(temp_c: float) -> float:
    """Approximate latent heat of vaporization in J/kg."""
    return 2.501e6 - 2361.0 * temp_c


def actual_vapor_pressure_hpa(air_temp_c: float, dew_point_c: Optional[float], rh_pct: Optional[float]) -> Optional[float]:
    if dew_point_c is not None and np.isfinite(dew_point_c):
        return saturation_vapor_pressure_hpa(float(dew_point_c))
    if rh_pct is not None and np.isfinite(rh_pct) and np.isfinite(air_temp_c):
        return float(np.clip(rh_pct, 0.0, 100.0)) / 100.0 * saturation_vapor_pressure_hpa(air_temp_c)
    return None


def air_properties(temp_c: float, pressure_hpa: float) -> dict[str, float]:
    """Return basic air properties at the specified temperature and pressure."""
    # C to Kelvin
    temp_k = temp_c + 273.15
    # hpa to pa
    pressure_pa = max(pressure_hpa, 1.0) * 100.0
    # idea gas function to calculate air density
    rho = pressure_pa / (287.058 * temp_k)
    # dynamic viscosity of the air -> sutherland's law
    mu = 1.458e-6 * temp_k**1.5 / (temp_k + 110.4)
    # ari termal conductivity 
    k = 0.0241 * (temp_k / 273.15) ** 0.9
    # water vapor thermal diffusivity function 
    diffusivity = 2.26e-5 * (temp_k / 273.15) ** 1.81 * (1013.25 / max(pressure_hpa, 1.0))
    # derive from the ratio of heat capacity of diatomic gas such as oxygen and nitrogen, this is heat capacity under constant pressure
    cp = 1005.0
    # Prandtl number
    pr = cp * mu / k
    # Schmidt number
    sc = mu / (rho * diffusivity)
    return {
        "temp_k": temp_k,
        "rho": rho,
        "mu": mu,
        "k": k,
        "cp": cp,
        "pr": pr,
        "sc": sc,
        "diffusivity": diffusivity,
    }


def solar_geometry(timestamp: pd.Timestamp, latitude_deg: float, longitude_deg: float, tz_offset_hours: float) -> tuple[float, float]:
    """Compute solar zenith angle and earth-sun distance correction.

    The Liljegren model needs the sun position to separate diffuse radiation
    from direct beam radiation. This helper converts a local timestamp into a
    day-of-year angle, then uses the standard solar-position approximation to
    estimate:

    - solar zenith angle: how far the sun is from overhead
    - earth-sun distance factor: seasonal scaling of the solar constant
    """
    if pd.isna(timestamp):
        return float("nan"), float("nan")

    ts = pd.Timestamp(timestamp).to_pydatetime()
    local_tz = timezone(timedelta(hours=tz_offset_hours))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=local_tz)
    else:
        ts = ts.astimezone(local_tz)

    day_of_year = ts.timetuple().tm_yday
    minutes = ts.hour * 60.0 + ts.minute + ts.second / 60.0 + ts.microsecond / 60_000_000.0
    gamma = 2.0 * math.pi / 365.0 * (day_of_year - 1 + (minutes / 60.0 - 12.0) / 24.0)

    eq_time = (
        229.18
        * (
            0.000075
            + 0.001868 * math.cos(gamma)
            - 0.032077 * math.sin(gamma)
            - 0.014615 * math.cos(2.0 * gamma)
            - 0.040849 * math.sin(2.0 * gamma)
        )
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2.0 * gamma)
        + 0.000907 * math.sin(2.0 * gamma)
        - 0.002697 * math.cos(3.0 * gamma)
        + 0.00148 * math.sin(3.0 * gamma)
    )
    time_offset = eq_time + 4.0 * longitude_deg - 60.0 * tz_offset_hours
    true_solar_time = (minutes + time_offset) % 1440.0
    hour_angle_deg = true_solar_time / 4.0 - 180.0
    hour_angle = math.radians(hour_angle_deg)
    latitude = math.radians(latitude_deg)

    cos_zenith = (
        math.sin(latitude) * math.sin(decl)
        + math.cos(latitude) * math.cos(decl) * math.cos(hour_angle)
    )
    cos_zenith = max(-1.0, min(1.0, cos_zenith))
    zenith = math.acos(cos_zenith)

    earth_sun_distance_factor = (
        1.00011
        + 0.034221 * math.cos(gamma)
        + 0.00128 * math.sin(gamma)
        + 0.000719 * math.cos(2.0 * gamma)
        + 0.000077 * math.sin(2.0 * gamma)
    )
    return zenith, earth_sun_distance_factor


def direct_fraction(solar_wm2: float, zenith_rad: float, earth_sun_distance_factor: float) -> float:
    """Estimate what fraction of the incoming solar energy is direct beam.

    The paper's energy-balance equations treat direct sunlight differently from
    diffuse sky radiation. The calculation first normalizes the measured or
    inferred solar flux against the theoretical clear-sky maximum, then maps
    that ratio to a bounded direct-radiation fraction.
    """
    if not np.isfinite(solar_wm2) or solar_wm2 <= 0.0:
        return 0.0
    if not np.isfinite(zenith_rad) or zenith_rad > math.radians(89.5):
        return 0.0
    if not np.isfinite(earth_sun_distance_factor) or earth_sun_distance_factor <= 0.0:
        return 0.0

    cos_zenith = max(math.cos(zenith_rad), 1e-6)
    smax = SOLAR_CONSTANT * cos_zenith * earth_sun_distance_factor
    if smax <= 0.0:
        return 0.0
    s_star = solar_wm2 / smax
    if s_star <= 0.0:
        return 0.0
    return max(0.0, min(1.0, math.exp(3.0 - 1.34 * s_star - 1.65 / s_star)))


def convective_heat_transfer_cylinder(temp_c: float, wind_ms: float, pressure_hpa: float) -> float:
    """Convective heat-transfer coefficient for the wet wick.

    The wet-bulb sensor behaves like a ventilated cylinder. We approximate the
    convection term from Reynolds and Prandtl numbers using the cylinder
    correlation described by the paper's wick-energy formulation.
    """
    props = air_properties(temp_c, pressure_hpa)
    wind = max(float(wind_ms), 0.1)
    reynolds = props["rho"] * wind * WICK_DIAMETER_M / props["mu"]
    reynolds = max(reynolds, 1e-6)
    nusselt = CYLINDER_B * reynolds ** (1.0 - CYLINDER_C) * props["pr"] ** (1.0 - CYLINDER_A)
    return props["k"] / WICK_DIAMETER_M * nusselt


def convective_heat_transfer_sphere(temp_c: float, wind_ms: float, pressure_hpa: float) -> float:
    """Convective heat-transfer coefficient for the globe thermometer.

    The globe is treated as a sphere exchanging heat with the surrounding air.
    A higher wind speed increases the convective loss term, which lowers the
    solved globe temperature for the same radiation load.
    """
    props = air_properties(temp_c, pressure_hpa)
    wind = max(float(wind_ms), 0.1)
    reynolds = props["rho"] * wind * GLOBE_DIAMETER_M / props["mu"]
    reynolds = max(reynolds, 1e-6)
    nusselt = 2.0 + 0.6 * math.sqrt(reynolds) * props["pr"] ** (1.0 / 3.0)
    return props["k"] / GLOBE_DIAMETER_M * nusselt


def solve_natural_wet_bulb(
    air_temp_c: float,
    dew_point_c: Optional[float],
    rh_pct: Optional[float],
    wind_ms: float,
    pressure_hpa: float,
    solar_wm2: float,
    timestamp: pd.Timestamp,
    latitude_deg: float,
    longitude_deg: float,
    tz_offset_hours: float,
) -> float:
    """Solve the natural wet-bulb temperature by iterating the wick balance.

    This is the most important piece of the WBGT model. The wick temperature is
    not measured directly, so we start from a physically reasonable guess and
    repeatedly update it until the wick's radiative, convective, and evaporative
    terms balance.
    """
    if not np.isfinite(air_temp_c):
        return float("nan")

    # Use the best available humidity clue to seed the iteration:
    # dew point is strongest, RH is next best, and otherwise we fall back to
    # dry-bulb temperature so the solver starts from a bounded state.
    if dew_point_c is not None and np.isfinite(dew_point_c):
        tw_prev = float(dew_point_c)
    elif rh_pct is not None and np.isfinite(rh_pct):
        tw_prev = float(wet_bulb_stull(pd.Series([air_temp_c]), pd.Series([rh_pct])).iloc[0])
    else:
        tw_prev = float(air_temp_c)

    air_temp_k = air_temp_c + 273.15
    zenith_rad, earth_sun_distance_factor = solar_geometry(timestamp, latitude_deg, longitude_deg, tz_offset_hours)
    # Split the incoming solar load into direct and diffuse pieces so the wick
    # absorbs sunlight the way the paper's geometry term describes.
    f_dir = direct_fraction(solar_wm2, zenith_rad, earth_sun_distance_factor)
    direct_term = 0.0
    if f_dir > 0.0 and np.isfinite(zenith_rad):
        direct_term = f_dir * (math.tan(zenith_rad)/math.pi + WICK_DIAMETER_M / (4.0 * WICK_LENGTH_M))
    alpha_term = (1.0 - WICK_ALBEDO) * (
        (1.0 - f_dir) * (1.0 + WICK_DIAMETER_M / (4.0 * WICK_LENGTH_M))
        + direct_term
        + SURFACE_ALBEDO
    ) # equation 12

    ea_hpa = actual_vapor_pressure_hpa(air_temp_c, dew_point_c, rh_pct)
    if ea_hpa is None or not np.isfinite(ea_hpa):
        return float("nan")

    for _ in range(MAX_ITERATIONS):
        # Recompute thermodynamic properties at the current temperature guess.
        # The heat-transfer coefficient and the latent-heat term both depend on
        # temperature, so this has to be solved as a fixed-point iteration.
        props = air_properties((tw_prev + air_temp_c) / 2.0, pressure_hpa)
        h = convective_heat_transfer_cylinder((tw_prev + air_temp_c) / 2.0, wind_ms, pressure_hpa)
        ew_hpa = saturation_vapor_pressure_hpa(tw_prev)
        latent = (
            latent_heat_vaporization_j_kg((tw_prev + air_temp_c) / 2.0)
            * 0.01801528 # mole number of water in kg
            * (props["pr"]/props["sc"]) ** CYLINDER_A
            * (ew_hpa - ea_hpa)
            / (props["cp"] * 0.02896546 * max(pressure_hpa - ew_hpa, 1e-6)) # 0.02896546 standard dry air mole mass in kg
        )

        epsilon_a = 0.575 * max(ea_hpa, 1e-6) ** 0.143 # emissivity of atomsphere
        fnet_per_area = (
            SIGMA * WICK_EMISSIVITY * (0.5 * (1.0 + epsilon_a) * air_temp_k**4 - (tw_prev + 273.15) ** 4)
            + alpha_term * solar_wm2
        )
        tw_new = air_temp_c + fnet_per_area / max(h, 1e-6) - latent
        # Under-relaxation keeps the nonlinear solve stable when solar load or
        # humidity makes the fixed point stiff.
        tw_next = RELAXATION * tw_new + (1.0 - RELAXATION) * tw_prev
        if abs(tw_new - tw_prev) < CONVERGENCE_TOL_C:
            return tw_next
        tw_prev = tw_next

    return tw_prev


def solve_globe_temperature(
    air_temp_c: float,
    ea_hpa: float,
    wind_ms: float,
    pressure_hpa: float,
    solar_wm2: float,
    timestamp: pd.Timestamp,
    latitude_deg: float,
    longitude_deg: float,
    tz_offset_hours: float,
) -> float:
    """Solve the black-globe temperature from the globe energy balance.

    The globe acts as a heated sphere. Solar absorption warms it, convection
    cools it, and longwave exchange with the atmosphere pulls it toward the air
    temperature. The iteration stops when the temperature update is smaller
    than the convergence tolerance.
    """
    if not np.isfinite(air_temp_c):
        return float("nan")

    tg_prev = float(air_temp_c)
    air_temp_k = air_temp_c + 273.15
    zenith_rad, earth_sun_distance_factor = solar_geometry(timestamp, latitude_deg, longitude_deg, tz_offset_hours)
    f_dir = direct_fraction(solar_wm2, zenith_rad, earth_sun_distance_factor)
    cos_zenith = math.cos(zenith_rad) if np.isfinite(zenith_rad) else 0.0
    cos_zenith = max(cos_zenith, 1e-6)

    for _ in range(MAX_ITERATIONS):
        # The globe temperature is sensitive to both radiation and wind speed,
        # so we update the convection coefficient on every pass.
        h = convective_heat_transfer_sphere((tg_prev + air_temp_c) / 2.0, wind_ms, pressure_hpa)
        epsilon_a = 0.575 * max(ea_hpa, 1e-6) ** 0.143
        tg_new_k4 = (
            0.5 * (1.0 + epsilon_a) * air_temp_k**4
            - (h / (GLOBE_EMISSIVITY * SIGMA)) * (tg_prev - air_temp_c)
            + solar_wm2 / (2.0 * GLOBE_EMISSIVITY * SIGMA)
            * ((1.0 - GLOBE_ALBEDO) * ((1.0 - f_dir) + (f_dir / (2.0 * cos_zenith)) + SURFACE_ALBEDO))
        )
        tg_new_k4 = max(tg_new_k4, 1.0)
        tg_new = tg_new_k4 ** 0.25 - 273.15
        # Relaxation prevents oscillation around the fixed point.
        tg_next = RELAXATION * tg_new + (1.0 - RELAXATION) * tg_prev
        if abs(tg_new - tg_prev) < CONVERGENCE_TOL_C:
            return tg_next
        tg_prev = tg_next

    return tg_prev


def load_station_metadata(args: argparse.Namespace, data_root: Path, output_root: Path) -> pd.DataFrame:
    if args.latitude is not None and args.longitude is not None:
        return pd.DataFrame(columns=["station_id", "latitude", "longitude"])

    if args.station_metadata:
        path = Path(args.station_metadata)
        if path.exists():
            df = load_station_metadata_file(path)
            cache_path = output_root / "station_metadata.csv"
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(cache_path, index=False, encoding="utf-8-sig")
            return df

    candidates: list[Path] = [
        DEFAULT_STATION_METADATA_PATH,
        PROJECT_ROOT / "weather_station_list" / "data" / "weather_sta_list.csv",
        PROJECT_ROOT / "stationList.csv",
        data_root / "station_metadata.csv",
        output_root / "station_metadata.csv",
    ]

    for path in candidates:
        if not path.exists():
            continue
        if path.name.lower() == "stationlist.csv":
            df = pd.read_csv(path, encoding="utf-8-sig", header=1)
        else:
            df = pd.read_csv(path, encoding="utf-8-sig")
        df = normalize_station_metadata(df)
        cache_path = output_root / "station_metadata.csv"
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(cache_path, index=False, encoding="utf-8-sig")
        return df

    raise FileNotFoundError(
        "No local station metadata file found. Provide --station-metadata or add "
        f"{DEFAULT_STATION_METADATA_PATH}."
    )


def load_station_metadata_file(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".json":
        return normalize_station_metadata(load_official_station_list(path))
    if path.name.lower() == "stationlist.csv":
        return normalize_station_metadata(pd.read_csv(path, encoding="utf-8-sig", header=1))
    return normalize_station_metadata(pd.read_csv(path, encoding="utf-8-sig"))


def load_official_station_list(path: Path) -> pd.DataFrame:
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    stations = (
        payload.get("cwaopendata", {})
        .get("resources", {})
        .get("resource", {})
        .get("data", {})
        .get("stationsStatus", {})
        .get("station", [])
    )
    if isinstance(stations, dict):
        stations = [stations]
    df = pd.json_normalize(stations)
    if df.empty:
        return df
    df["station_source_file"] = path.name
    if path.stem.endswith("001"):
        df["station_type"] = "human"
    elif path.stem.endswith("002"):
        df["station_type"] = "automatic"
    else:
        df["station_type"] = path.stem
    return df


def normalize_station_metadata(df: pd.DataFrame) -> pd.DataFrame:
    renamed = df.copy()
    rename_map = {
        "station_id": "station_id",
        "stationID": "station_id",
        "StationID": "station_id",
        "stationId": "station_id",
        "stationCode": "station_id",
        "stn_ID": "station_id",
        "站號": "station_id",
        "StationLatitude": "latitude",
        "latitude": "latitude",
        "Latitude": "latitude",
        "WGS84十分位緯度座標": "latitude",
        "緯度": "latitude",
        "lat": "latitude",
        "stationLatitude": "latitude",
        "StationLongitude": "longitude",
        "longitude": "longitude",
        "Longitude": "longitude",
        "WGS84十分位經度座標": "longitude",
        "經度": "longitude",
        "lon": "longitude",
        "lng": "longitude",
        "stationLongitude": "longitude",
        "StationName": "station_name",
        "站名": "station_name",
        "StationNameEN": "station_name_en",
        "英文站名": "station_name_en",
        "status": "station_status",
        "站種": "station_type",
        "StationStartDate": "station_start_date",
        "資料起始日期": "station_start_date",
        "StationEndDate": "station_end_date",
        "撤站日期": "station_end_date",
    }
    renamed = renamed.rename(columns={k: v for k, v in rename_map.items() if k in renamed.columns})
    if "station_id" not in renamed.columns:
        raise ValueError("Station metadata is missing a station ID column.")

    lat_col = first_existing_column(renamed, ["latitude"])
    lon_col = first_existing_column(renamed, ["longitude"])
    if lat_col is None or lon_col is None:
        raise ValueError("Station metadata is missing latitude/longitude columns.")

    keep_cols = ["station_id", lat_col, lon_col]
    for col in [
        "station_name",
        "station_name_en",
        "station_status",
        "station_start_date",
        "station_end_date",
        "station_type",
        "station_source_file",
    ]:
        if col in renamed.columns:
            keep_cols.append(col)

    out = renamed[keep_cols].copy()
    out["station_id"] = out["station_id"].astype(str)
    out["latitude"] = pd.to_numeric(out[lat_col], errors="coerce")
    out["longitude"] = pd.to_numeric(out[lon_col], errors="coerce")
    out = out.dropna(subset=["latitude", "longitude"]).drop_duplicates(subset=["station_id"], keep="first")
    if lat_col != "latitude" and lat_col in out.columns:
        out = out.drop(columns=[lat_col])
    if lon_col != "longitude" and lon_col in out.columns:
        out = out.drop(columns=[lon_col])
    return out


def resolve_station_coordinates(
    station_id: str,
    metadata: pd.DataFrame,
    args: argparse.Namespace,
    df: pd.DataFrame,
) -> tuple[float, float]:
    lat_col = first_existing_column(df, ["latitude", "Latitude", "station_latitude", "StationLatitude"])
    lon_col = first_existing_column(df, ["longitude", "Longitude", "station_longitude", "StationLongitude"])
    if lat_col is not None and lon_col is not None:
        lat_value = pd.to_numeric(df[lat_col], errors="coerce").dropna()
        lon_value = pd.to_numeric(df[lon_col], errors="coerce").dropna()
        if not lat_value.empty and not lon_value.empty:
            return float(lat_value.iloc[0]), float(lon_value.iloc[0])

    if args.latitude is not None and args.longitude is not None:
        return float(args.latitude), float(args.longitude)

    row = metadata.loc[metadata["station_id"] == str(station_id)]
    if not row.empty:
        return float(row.iloc[0]["latitude"]), float(row.iloc[0]["longitude"])

    raise ValueError(
        f"Missing station coordinates for {station_id}. Provide --station-metadata or --latitude/--longitude."
    )


def solar_to_wm2(df: pd.DataFrame) -> pd.Series:
    """Convert measured station shortwave radiation into an estimated solar flux.

    This research pipeline now prefers the station's measured radiation field
    (`GloblRad` or equivalent) and only uses proxy fields when no direct
    radiation measurement exists. Sunshine duration and cloud amount are not
    used here because they are proxies, not radiation measurements.
    """
    radiation_col = first_existing_column(
        df,
        [
            "GloblRad",
            "GlobalSolarRadiation.Accumulationf",
            "GlobalSolarRadiation.HourlyMaximumf",
        ],
    )
    if radiation_col is None:
        raise ValueError(
            "Missing measured solar radiation column. "
            "This WBGT pipeline requires `GloblRad` or `GlobalSolarRadiation.*` "
            "for research-grade solar forcing."
        )

    values = numeric_series(df[radiation_col])
    if values.dropna().empty:
        return values.astype("float64")

    # The raw station file stores hourly solar energy in MJ/m^2. Convert it to
    # W/m^2 by assuming each value represents one hour.
    solar_wm2 = (values * 277.7777777778).astype("float64")
    sample = solar_wm2.dropna().head(5).round(2).tolist()
    if sample:
        logger.info(
            "Solar radiation sanity check (%s): first values=%s, min=%.2f, max=%.2f",
            radiation_col,
            sample,
            float(solar_wm2.min(skipna=True)),
            float(solar_wm2.max(skipna=True)),
        )
    return solar_wm2


def compute_wbgt(
    df: pd.DataFrame,
    station_id: str,
    latitude_deg: float,
    longitude_deg: float,
    tz_offset_hours: float,
) -> pd.DataFrame:
    """Transform one hourly station table into WBGT-ready outputs.

    This function standardizes the raw station columns, derives solar radiation
    when needed, solves Tw and Tg for every timestamp, and then combines them
    into the final outdoor WBGT index.
    """
    df = replace_station_sentinels(df)
    temp_col = first_existing_column(df, ["Tx", "AirTemperature.Instantaneousf"])
    rh_col = first_existing_column(df, ["RH", "RelativeHumidity.Instantaneousf"])
    wind_col = first_existing_column(df, ["WS", "WindSpeed.Meanf"])
    dew_point_col = first_existing_column(df, ["Td", "DewPointTemperature.Instantaneousf"])
    pressure_col = first_existing_column(df, ["StnPres", "StationPressure.Instantaneousf"])

    if temp_col is None or rh_col is None:
        missing = []
        if temp_col is None:
            missing.append("temperature")
        if rh_col is None:
            missing.append("relative humidity")
        raise ValueError(f"Missing required input column(s): {', '.join(missing)}")

    out = pd.DataFrame(index=df.index.copy())
    out["air_temp_c"] = numeric_series(df[temp_col])
    out["relative_humidity_pct"] = numeric_series(df[rh_col]).clip(lower=0.0, upper=100.0)
    out["wind_speed_ms"] = numeric_series(df[wind_col]) if wind_col is not None else pd.Series(np.nan, index=df.index)
    out["dew_point_c"] = numeric_series(df[dew_point_col]) if dew_point_col is not None else pd.Series(np.nan, index=df.index)
    out["station_pressure_hpa"] = numeric_series(df[pressure_col]) if pressure_col is not None else pd.Series(np.nan, index=df.index)
    out["solar_radiation_wm2"] = solar_to_wm2(df)

    if out["station_pressure_hpa"].isna().all():
        out["station_pressure_hpa"] = 1013.25

    # Compute the three scalar outputs row by row because the paper's equations
    # depend on timestamp-specific sun position and weather conditions.
    wet_bulb_values = []
    globe_values = []
    wbgt_values = []
    for timestamp, row in out.iterrows():
        air_temp_c = float(row["air_temp_c"]) if np.isfinite(row["air_temp_c"]) else float("nan")
        rh_pct = float(row["relative_humidity_pct"]) if np.isfinite(row["relative_humidity_pct"]) else float("nan")
        wind_ms = float(row["wind_speed_ms"]) if np.isfinite(row["wind_speed_ms"]) else 0.0
        dew_point_c = float(row["dew_point_c"]) if np.isfinite(row["dew_point_c"]) else None
        pressure_hpa = float(row["station_pressure_hpa"]) if np.isfinite(row["station_pressure_hpa"]) else 1013.25
        solar_wm2 = float(row["solar_radiation_wm2"]) if np.isfinite(row["solar_radiation_wm2"]) else 0.0
        ea_hpa = actual_vapor_pressure_hpa(air_temp_c, dew_point_c, rh_pct)

        wet_bulb_c = solve_natural_wet_bulb(
            air_temp_c=air_temp_c,
            dew_point_c=dew_point_c,
            rh_pct=rh_pct,
            wind_ms=wind_ms,
            pressure_hpa=pressure_hpa,
            solar_wm2=solar_wm2,
            timestamp=timestamp,
            latitude_deg=latitude_deg,
            longitude_deg=longitude_deg,
            tz_offset_hours=tz_offset_hours,
        )
        globe_temp_c = solve_globe_temperature(
            air_temp_c=air_temp_c,
            ea_hpa=ea_hpa if ea_hpa is not None and np.isfinite(ea_hpa) else saturation_vapor_pressure_hpa(air_temp_c),
            wind_ms=wind_ms,
            pressure_hpa=pressure_hpa,
            solar_wm2=solar_wm2,
            timestamp=timestamp,
            latitude_deg=latitude_deg,
            longitude_deg=longitude_deg,
            tz_offset_hours=tz_offset_hours,
        )
        # Standard outdoor WBGT weighting from Liljegren et al. (2008):
        # the wet bulb dominates humidity stress, the globe captures radiation,
        # and the dry bulb provides the ambient air baseline.
        wbgt_c = 0.7 * wet_bulb_c + 0.2 * globe_temp_c + 0.1 * air_temp_c

        wet_bulb_values.append(wet_bulb_c)
        globe_values.append(globe_temp_c)
        wbgt_values.append(wbgt_c)

    out["wet_bulb_c"] = wet_bulb_values
    out["globe_temp_c"] = globe_values
    out["wbgt_c"] = wbgt_values

    # Keep a provenance tag in the output so downstream users can trace which
    # model produced the values.
    out["wbgt_method"] = "liljegren-2008-paper"
    return out


<<<<<<< HEAD
def read_hourly_csv(path: Path) -> pd.DataFrame:
    """Read an hourly CSV whose timestamp index may mix date and datetime text."""
    df = pd.read_csv(path, index_col=0)
    try:
        df.index = pd.DatetimeIndex(pd.to_datetime(df.index, format="mixed"), name=df.index.name)
    except ValueError as exc:
        raise ValueError(f"Invalid timestamp in {path}: {exc}") from exc
    return df.sort_index()


=======
>>>>>>> 08db9bb399d6d14037064df427da57f0cc2b8bb9
def output_paths(output_root: Path, station_id: str, year: int) -> dict[str, Path]:
    station_dir = output_root / station_id
    station_dir.mkdir(parents=True, exist_ok=True)
    return {
        "hourly": station_dir / f"{station_id}_{year}_wbgt.csv",
        "daily": station_dir / f"{station_id}_{year}_wbgt_daily.csv",
        "monthly": station_dir / f"{station_id}_{year}_wbgt_monthly.csv",
    }


def summarise_daily(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    daily = df.copy()
    daily["date"] = daily.index.date
    summary = daily.groupby("date", as_index=False).agg(
        wbgt_mean_c=("wbgt_c", "mean"),
        wbgt_max_c=("wbgt_c", "max"),
        wbgt_min_c=("wbgt_c", "min"),
        wet_bulb_mean_c=("wet_bulb_c", "mean"),
        globe_temp_mean_c=("globe_temp_c", "mean"),
        air_temp_mean_c=("air_temp_c", "mean"),
        rh_mean_pct=("relative_humidity_pct", "mean"),
        wind_mean_ms=("wind_speed_ms", "mean"),
        solar_mean_wm2=("solar_radiation_wm2", "mean"),
    )
    return summary


def summarise_monthly(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    monthly = df.copy()
    monthly["month"] = monthly.index.to_period("M").astype(str)
    summary = monthly.groupby("month", as_index=False).agg(
        wbgt_mean_c=("wbgt_c", "mean"),
        wbgt_max_c=("wbgt_c", "max"),
        wbgt_min_c=("wbgt_c", "min"),
        wet_bulb_mean_c=("wet_bulb_c", "mean"),
        globe_temp_mean_c=("globe_temp_c", "mean"),
        air_temp_mean_c=("air_temp_c", "mean"),
        rh_mean_pct=("relative_humidity_pct", "mean"),
        wind_mean_ms=("wind_speed_ms", "mean"),
        solar_mean_wm2=("solar_radiation_wm2", "mean"),
    )
    return summary


def process_file(item: StationFile, args: argparse.Namespace) -> dict[str, object]:
    out_paths = output_paths(Path(args.output_root), item.station_id, item.year)
    if not args.overwrite and out_paths["hourly"].exists():
        return {
            "station_id": item.station_id,
            "year": item.year,
            "source_file": str(item.path),
            "hourly_rows": 0,
            "status": "skipped",
        }

<<<<<<< HEAD
    # Midnight is sometimes serialized as YYYY-MM-DD while other hours include
    # HH:MM:SS, so pandas must parse the timestamp index as mixed ISO-like text.
    df = read_hourly_csv(item.path)
=======
    # Hourly inputs are indexed by timestamp in the source CSV.
    df = pd.read_csv(item.path, index_col=0, parse_dates=True)
    df = df.sort_index()
>>>>>>> 08db9bb399d6d14037064df427da57f0cc2b8bb9
    latitude_deg, longitude_deg = resolve_station_coordinates(item.station_id, args.station_metadata_df, args, df)  # type: ignore[attr-defined]
    wbgt = compute_wbgt(df, item.station_id, latitude_deg, longitude_deg, args.timezone_offset_hours)

    hourly_indexed = wbgt.copy()
    hourly_indexed["timestamp"] = pd.to_datetime(hourly_indexed.index)
    hourly_indexed = hourly_indexed.reset_index(drop=True)
    hourly_indexed = hourly_indexed.set_index("timestamp")

    wbgt_output = wbgt.reset_index().rename(columns={"index": "timestamp"})
    wbgt_output.insert(0, "station_id", item.station_id)
    wbgt_output.insert(1, "year", item.year)
    wbgt_output["source_file"] = item.path.name

    numeric_cols = wbgt_output.select_dtypes(include=["number"]).columns
    wbgt_output.loc[:, numeric_cols] = wbgt_output.loc[:, numeric_cols].fillna(MISSING_VALUE)

    hourly_path = out_paths["hourly"]
    wbgt_output.to_csv(hourly_path, index=False, encoding="utf-8-sig")

    daily = summarise_daily(hourly_indexed[[
        "wbgt_c",
        "wet_bulb_c",
        "globe_temp_c",
        "air_temp_c",
        "relative_humidity_pct",
        "wind_speed_ms",
        "solar_radiation_wm2",
    ]])
    if not daily.empty:
        daily_path = out_paths["daily"]
        daily.to_csv(daily_path, index=False, encoding="utf-8-sig")

    monthly = summarise_monthly(hourly_indexed[[
        "wbgt_c",
        "wet_bulb_c",
        "globe_temp_c",
        "air_temp_c",
        "relative_humidity_pct",
        "wind_speed_ms",
        "solar_radiation_wm2",
    ]])
    if not monthly.empty:
        monthly_path = out_paths["monthly"]
        monthly.to_csv(monthly_path, index=False, encoding="utf-8-sig")

    return {
        "station_id": item.station_id,
        "year": item.year,
        "source_file": str(item.path),
        "hourly_rows": len(wbgt),
        "status": "ok",
        "hourly_output": str(hourly_path),
        "daily_output": str(out_paths["daily"]) if not daily.empty else "",
        "monthly_output": str(out_paths["monthly"]) if not monthly.empty else "",
        "wbgt_mean_c": round(float(wbgt["wbgt_c"].mean()), 3) if not wbgt.empty else "",
        "wbgt_max_c": round(float(wbgt["wbgt_c"].max()), 3) if not wbgt.empty else "",
    }


def main() -> int:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args()
    data_root = Path(args.data_root)
    output_root = Path(args.output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    args.station_metadata_df = load_station_metadata(args, data_root, output_root)
    args.requested_station_ids = set(args.stations or [])
    args.official_station_ids = set(args.station_metadata_df["station_id"].astype(str)) if not args.station_metadata_df.empty else None

    items = [item for item in iter_station_files(data_root) if should_process(item, args)]
    if args.limit is not None:
        items = items[: args.limit]

    if not items:
        print("No hourly station files matched the requested filters.")
        return 0

    rows = []
    for idx, item in enumerate(items, start=1):
        print(f"[{idx}/{len(items)}] {item.station_id} {item.year} {item.path}")
        try:
            rows.append(process_file(item, args))
        except Exception as exc:  # noqa: BLE001
            rows.append(
                {
                    "station_id": item.station_id,
                    "year": item.year,
                    "source_file": str(item.path),
                    "hourly_rows": 0,
                    "status": f"error: {exc}",
                }
            )
            print(f"  failed: {exc}")

    manifest = pd.DataFrame(rows)
    manifest_path = output_root / "wbgt_manifest.csv"
    manifest.to_csv(manifest_path, index=False, encoding="utf-8-sig")
    print(f"Wrote manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
