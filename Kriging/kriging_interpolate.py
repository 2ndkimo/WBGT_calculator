"""
Build Taiwan WBGT elevation-regression Kriging climatologies.
Currently, the script only process monthly data. 
Expected to changed in the future.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import rasterio
from pykrige.ok import OrdinaryKriging
from pyproj import CRS, Transformer
from rasterio.features import geometry_mask
from rasterio.enums import Resampling
from rasterio.transform import Affine, from_origin
from rasterio.warp import reproject
from scipy.ndimage import distance_transform_edt


NODATA = -9999.0
STATION_COAST_TOLERANCE_M = 5000.0
VARIOGRAM_MODELS = ("spherical", "exponential", "gaussian")
# hard coded station list, need to fix
EXPECTED_MAIN_ISLAND_STATIONS = frozenset(
    {
        "466900", "466910", "466920", "466930", "466940", "466990",
        "467080", "467410", "467420", "467480", "467490", "467530",
        "467540", "467550", "467590", "467610", "467650", "467660",
    }
)
# hard coded station list, need to fix
EXPECTED_OFFSHORE_STATIONS = frozenset({"467300", "467350", "467620"})
SOURCE_STATIONS = EXPECTED_MAIN_ISLAND_STATIONS | EXPECTED_OFFSHORE_STATIONS
FILENAME_RE = re.compile(r"^(?P<station>[A-Za-z0-9]+)_(?P<year>\d{4})_wbgt_monthly\.csv$")
METRICS = {
    "mean": ("wbgt_mean_c", "Mean WBGT", "mean_value_c", "mean_valid_years"),
    "peak": ("wbgt_max_c", "Average yearly monthly maximum WBGT", "peak_value_c", "peak_valid_years"),
}


@dataclass(frozen=True)
class GridSpec:
    x: np.ndarray
    y: np.ndarray
    transform: Affine
    width: int
    height: int
    inside: np.ndarray
    geometry: dict
    bounds: tuple[float, float, float, float]


@dataclass(frozen=True)
class RegressionKrigingModel:
    residual_model: OrdinaryKriging
    intercept_c: float
    elevation_slope_c_per_m: float

    def trend(self, elevation_m: np.ndarray | float) -> np.ndarray:
        return self.intercept_c + self.elevation_slope_c_per_m * np.asarray(elevation_m)


def point_in_ring(x: float, y: float, ring: Sequence[Sequence[float]]) -> bool:
    inside = False
    j = len(ring) - 1
    for i, coordinate in enumerate(ring):
        xi, yi = coordinate[:2]
        xj, yj = ring[j][:2]
        if (yi > y) != (yj > y):
            if x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                inside = not inside
        j = i
    return inside


def geometry_contains_point(geometry: dict, x: float, y: float) -> bool:
    def polygon_contains(polygon: Sequence[Sequence[Sequence[float]]]) -> bool:
        return bool(polygon) and point_in_ring(x, y, polygon[0]) and not any(
            point_in_ring(x, y, hole) for hole in polygon[1:]
        )

    if geometry["type"] == "Polygon":
        return polygon_contains(geometry["coordinates"])
    if geometry["type"] == "MultiPolygon":
        return any(polygon_contains(polygon) for polygon in geometry["coordinates"])
    raise ValueError(f"Unsupported boundary geometry type: {geometry['type']}")


def distance_to_geometry_boundary(geometry: dict, x: float, y: float) -> float:
    """Return shortest planar distance from a point to polygon ring segments."""
    point = np.array([x, y], dtype=float)
    minimum = math.inf
    polygons = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
    for polygon in polygons:
        for ring in polygon:
            coordinates = np.asarray(ring, dtype=float)[:, :2]
            starts, ends = coordinates[:-1], coordinates[1:]
            segments = ends - starts
            lengths_squared = np.sum(segments * segments, axis=1)
            valid = lengths_squared > 0
            if not valid.any():
                continue
            fraction = np.clip(
                np.sum((point - starts[valid]) * segments[valid], axis=1) / lengths_squared[valid],
                0.0,
                1.0,
            )
            nearest = starts[valid] + fraction[:, None] * segments[valid]
            minimum = min(minimum, float(np.sqrt(np.sum((nearest - point) ** 2, axis=1)).min()))
    return minimum


def load_boundary(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        data = json.load(stream)
    if data.get("type") == "FeatureCollection":
        features = data.get("features", [])
        if len(features) != 1:
            raise ValueError(f"Boundary must contain exactly one feature, found {len(features)}")
        geometry = features[0]["geometry"]
    elif data.get("type") == "Feature":
        geometry = data["geometry"]
    else:
        geometry = data
    if geometry.get("type") not in {"Polygon", "MultiPolygon"}:
        raise ValueError("Boundary must be a Polygon or MultiPolygon")
    return geometry


def transform_geometry(geometry: dict, transformer: Transformer) -> dict:
    def transform_ring(ring):
        return [list(transformer.transform(point[0], point[1])) for point in ring]

    if geometry["type"] == "Polygon":
        coordinates = [transform_ring(ring) for ring in geometry["coordinates"]]
    else:
        coordinates = [
            [transform_ring(ring) for ring in polygon] for polygon in geometry["coordinates"]
        ]
    return {"type": geometry["type"], "coordinates": coordinates}


def iter_geometry_points(geometry: dict) -> Iterable[Sequence[float]]:
    polygons = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
    for polygon in polygons:
        for ring in polygon:
            yield from ring


def build_grid(geometry_wgs84: dict, crs: CRS, resolution_m: float) -> GridSpec:
    if resolution_m <= 0:
        raise ValueError("Resolution must be positive")
    transformer = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    geometry = transform_geometry(geometry_wgs84, transformer)
    points = list(iter_geometry_points(geometry))
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    west = math.floor(min(xs) / resolution_m) * resolution_m
    south = math.floor(min(ys) / resolution_m) * resolution_m
    east = math.ceil(max(xs) / resolution_m) * resolution_m
    north = math.ceil(max(ys) / resolution_m) * resolution_m
    width = int(round((east - west) / resolution_m))
    height = int(round((north - south) / resolution_m))
    transform = from_origin(west, north, resolution_m, resolution_m)
    x = west + (np.arange(width) + 0.5) * resolution_m
    y = north - (np.arange(height) + 0.5) * resolution_m
    inside = geometry_mask([geometry], (height, width), transform, invert=True, all_touched=False)
    if not inside.any():
        raise ValueError("Boundary mask contains no grid-cell centers")
    return GridSpec(x, y, transform, width, height, inside, geometry, (west, south, east, north))


def add_station_elevation(metadata: pd.DataFrame, dem_path: Path) -> pd.DataFrame:
    """Sample the supplied DEM at station coordinates."""
    with rasterio.open(dem_path) as dem:
        if dem.count != 1 or dem.crs is None:
            raise ValueError("DEM must contain one georeferenced elevation band")
        transformer = Transformer.from_crs("EPSG:4326", dem.crs, always_xy=True)
        x, y = transformer.transform(
            metadata["longitude"].to_numpy(), metadata["latitude"].to_numpy()
        )
        sampled = list(dem.sample(zip(x, y, strict=True), indexes=1, masked=True))
    elevations = np.array(
        [np.nan if np.ma.is_masked(value[0]) else float(value[0]) for value in sampled],
        dtype=float,
    )
    invalid_required = metadata["included"].to_numpy(dtype=bool) & ~np.isfinite(elevations)
    if invalid_required.any():
        invalid_ids = metadata.loc[invalid_required, "station_id"].tolist()
        raise ValueError(f"DEM has no valid elevation for stations: {invalid_ids}")
    result = metadata.copy()
    result["elevation_m"] = elevations
    return result


def resample_dem_to_grid(dem_path: Path, grid: GridSpec, crs: CRS) -> np.ndarray:
    """Aggregate the fine DEM onto the prediction grid in the requested CRS."""
    elevation = np.full((grid.height, grid.width), np.nan, dtype="float32")
    with rasterio.open(dem_path) as dem:
        if dem.count != 1 or dem.crs is None:
            raise ValueError("DEM must contain one georeferenced elevation band")
        reproject(
            source=rasterio.band(dem, 1),
            destination=elevation,
            src_transform=dem.transform,
            src_crs=dem.crs,
            src_nodata=dem.nodata,
            dst_transform=grid.transform,
            dst_crs=crs,
            dst_nodata=np.nan,
            resampling=Resampling.average,
        )
    invalid_inside = grid.inside & ~np.isfinite(elevation)
    if invalid_inside.any():
        valid = np.isfinite(elevation)
        distance_cells, nearest = distance_transform_edt(
            ~valid, return_distances=True, return_indices=True
        )
        cell_size_m = max(abs(grid.transform.a), abs(grid.transform.e))
        fillable = invalid_inside & (
            distance_cells * cell_size_m <= STATION_COAST_TOLERANCE_M
        )
        elevation[fillable] = elevation[tuple(index[fillable] for index in nearest)]
        invalid_inside = grid.inside & ~np.isfinite(elevation)
    if invalid_inside.any():
        raise ValueError(
            f"DEM has no valid elevation for {int(invalid_inside.sum())} inside-island grid cells"
        )
    return elevation


def parse_monthly_file(path: Path, start_year: int, end_year: int) -> pd.DataFrame:
    """Read one monthly file and reject rows not belonging to its filename year."""
    match = FILENAME_RE.match(path.name)
    if not match:
        raise ValueError(f"Unexpected monthly filename: {path.name}")
    station_id = match.group("station")
    filename_year = int(match.group("year"))
    columns = ["station_id", "filename_year", "year", "month", "wbgt_mean_c", "wbgt_max_c", "source_file"]
    if filename_year == 2026 or not start_year <= filename_year <= end_year:
        return pd.DataFrame(columns=columns)

    frame = pd.read_csv(path)
    required = {"month", "wbgt_mean_c", "wbgt_max_c"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"{path} is missing columns: {sorted(missing)}")
    parsed_month = pd.to_datetime(frame["month"], format="%Y-%m", errors="coerce")
    keep = parsed_month.dt.year.eq(filename_year)
    result = pd.DataFrame(
        {
            "station_id": station_id,
            "filename_year": filename_year,
            "year": parsed_month[keep].dt.year.astype(int),
            "month": parsed_month[keep].dt.month.astype(int),
            "wbgt_mean_c": pd.to_numeric(frame.loc[keep, "wbgt_mean_c"], errors="coerce"),
            "wbgt_max_c": pd.to_numeric(frame.loc[keep, "wbgt_max_c"], errors="coerce"),
            "source_file": str(path),
        }
    )
    return result.reset_index(drop=True)


def load_monthly_data(input_root: Path, start_year: int, end_year: int) -> tuple[pd.DataFrame, set[str]]:
    paths = sorted(input_root.glob("*/*_wbgt_monthly.csv"))
    if not paths:
        raise FileNotFoundError(f"No monthly WBGT files found below {input_root}")
    malformed = [path.name for path in paths if not FILENAME_RE.match(path.name)]
    if malformed:
        raise ValueError(f"Unexpected monthly filename: {malformed[0]}")
    paths = [
        path for path in paths
        if FILENAME_RE.match(path.name).group("station") in SOURCE_STATIONS
    ]
    if not paths:
        raise FileNotFoundError(f"No study-cohort monthly WBGT files found below {input_root}")
    station_ids = {FILENAME_RE.match(path.name).group("station") for path in paths}
    frames = [parse_monthly_file(path, start_year, end_year) for path in paths]
    nonempty = [frame for frame in frames if not frame.empty]
    if not nonempty:
        raise ValueError("No rows remain after filename-year and requested-period filtering")
    data = pd.concat(nonempty, ignore_index=True)
    duplicates = data.duplicated(["station_id", "year", "month"], keep=False)
    if duplicates.any():
        sample = data.loc[duplicates, ["station_id", "year", "month", "source_file"]].head()
        raise ValueError(f"Duplicate station/year/month records found:\n{sample.to_string(index=False)}")
    return data, station_ids


def load_station_metadata(path: Path, station_ids: set[str], boundary: dict) -> pd.DataFrame:
    metadata = pd.read_csv(path, encoding="utf-8-sig", dtype={"站號": str})
    required = {"站號", "站名", "英文站名", "經度", "緯度"}
    missing = required.difference(metadata.columns)
    if missing:
        raise ValueError(f"Station metadata is missing columns: {sorted(missing)}")
    metadata = metadata.loc[metadata["站號"].isin(station_ids)].copy()
    metadata = metadata.drop_duplicates("站號", keep="last")
    found = set(metadata["站號"])
    if missing_ids := station_ids.difference(found):
        raise ValueError(f"Station metadata missing for: {sorted(missing_ids)}")
    metadata["longitude"] = pd.to_numeric(metadata["經度"], errors="coerce")
    metadata["latitude"] = pd.to_numeric(metadata["緯度"], errors="coerce")
    if metadata[["longitude", "latitude"]].isna().any().any():
        raise ValueError("One or more source stations have invalid coordinates")
    projected_boundary = transform_geometry(
        boundary, Transformer.from_crs("EPSG:4326", "EPSG:3826", always_xy=True)
    )
    projected_points = Transformer.from_crs("EPSG:4326", "EPSG:3826", always_xy=True).transform(
        metadata["longitude"].to_numpy(), metadata["latitude"].to_numpy()
    )
    strictly_inside = [
        geometry_contains_point(boundary, lon, lat)
        for lon, lat in zip(metadata["longitude"], metadata["latitude"], strict=True)
    ]
    coast_distance = [
        distance_to_geometry_boundary(projected_boundary, x, y)
        for x, y in zip(projected_points[0], projected_points[1], strict=True)
    ]
    metadata["coast_distance_m"] = coast_distance
    metadata["included"] = np.asarray(strictly_inside) | (np.asarray(coast_distance) <= STATION_COAST_TOLERANCE_M)
    metadata["inclusion_status"] = np.select(
        [strictly_inside, metadata["included"]],
        ["main_island_point_in_polygon", "main_island_coastal_tolerance"],
        default="outside_main_island",
    )
    metadata = metadata.rename(columns={"站號": "station_id", "站名": "station_name", "英文站名": "station_name_en"})

    selected = frozenset(metadata.loc[metadata["included"], "station_id"])
    if selected != EXPECTED_MAIN_ISLAND_STATIONS:
        raise ValueError(
            "Main-island station set changed. "
            f"Expected {sorted(EXPECTED_MAIN_ISLAND_STATIONS)}, got {sorted(selected)}; "
            f"missing={sorted(EXPECTED_MAIN_ISLAND_STATIONS - selected)}, "
            f"unexpected={sorted(selected - EXPECTED_MAIN_ISLAND_STATIONS)}"
        )
    offshore_present = frozenset(metadata.loc[~metadata["included"], "station_id"])
    if not EXPECTED_OFFSHORE_STATIONS.issubset(offshore_present):
        raise ValueError(f"Expected offshore stations are missing: {sorted(EXPECTED_OFFSHORE_STATIONS - offshore_present)}")
    return metadata[["station_id", "station_name", "station_name_en", "longitude", "latitude", "included", "inclusion_status", "coast_distance_m"]].sort_values("station_id")


def build_climatology(data: pd.DataFrame, metadata: pd.DataFrame, min_years: int) -> pd.DataFrame:
    rows = []
    for station in metadata.itertuples(index=False):
        station_data = data.loc[data["station_id"].eq(station.station_id)]
        for month in range(1, 13):
            subset = station_data.loc[station_data["month"].eq(month)]
            mean_valid = subset["wbgt_mean_c"].dropna()
            peak_valid = subset["wbgt_max_c"].dropna()
            rows.append(
                {
                    "station_id": station.station_id,
                    "station_name": station.station_name,
                    "station_name_en": station.station_name_en,
                    "longitude": station.longitude,
                    "latitude": station.latitude,
                    "elevation_m": station.elevation_m,
                    "included": station.included,
                    "inclusion_status": station.inclusion_status,
                    "coast_distance_m": station.coast_distance_m,
                    "month": month,
                    "mean_value_c": mean_valid.mean() if len(mean_valid) >= min_years else np.nan,
                    "mean_valid_years": len(mean_valid),
                    "mean_meets_min_years": len(mean_valid) >= min_years,
                    "peak_value_c": peak_valid.mean() if len(peak_valid) >= min_years else np.nan,
                    "peak_valid_years": len(peak_valid),
                    "peak_meets_min_years": len(peak_valid) >= min_years,
                }
            )
    return pd.DataFrame(rows)


def fit_ordinary_kriging(x: np.ndarray, y: np.ndarray, z: np.ndarray, model: str) -> OrdinaryKriging:
    return OrdinaryKriging(
        x,
        y,
        z,
        variogram_model=model,
        coordinates_type="euclidean",
        exact_values=True,
        pseudo_inv=True,
        verbose=False,
        enable_plotting=False,
    )


def parameter_fields(ok: OrdinaryKriging | None) -> dict[str, float]:
    if ok is None:
        return {"partial_sill": np.nan, "sill": np.nan, "range": np.nan, "nugget": np.nan}
    parameters = np.asarray(ok.variogram_model_parameters, dtype=float).ravel()
    if len(parameters) != 3:
        return {"partial_sill": np.nan, "sill": np.nan, "range": np.nan, "nugget": np.nan}
    partial_sill, variogram_range, nugget = parameters
    return {
        "partial_sill": float(partial_sill),
        "sill": float(partial_sill + nugget),
        "range": float(variogram_range),
        "nugget": float(nugget),
    }


def evaluate_variogram(
    station_ids: Sequence[str], x: np.ndarray, y: np.ndarray, z: np.ndarray, model: str
) -> tuple[list[dict], dict, OrdinaryKriging | None]:
    folds: list[dict] = []
    for index, station_id in enumerate(station_ids):
        keep = np.arange(len(z)) != index
        ok = None
        try:
            ok = fit_ordinary_kriging(x[keep], y[keep], z[keep], model)
            prediction, variance = ok.execute("points", np.array([x[index]]), np.array([y[index]]))
            predicted = float(np.asarray(prediction).ravel()[0])
            predicted_variance = float(np.asarray(variance).ravel()[0])
            if not np.isfinite(predicted) or not np.isfinite(predicted_variance):
                raise ValueError("non-finite held-out prediction or variance")
            error = predicted - float(z[index])
            status, message = "success", ""
        except Exception as exc:  # diagnostic row is required instead of fallback
            predicted = predicted_variance = error = np.nan
            status, message = "failed", f"{type(exc).__name__}: {exc}"
        folds.append(
            {
                "candidate_model": model,
                "fold_station_id": station_id,
                "observed_c": float(z[index]),
                "predicted_c": predicted,
                "kriging_variance": predicted_variance,
                "error_c": error,
                "fold_status": status,
                "error_message": message,
                **parameter_fields(ok),
            }
        )

    successful_errors = np.array([row["error_c"] for row in folds if row["fold_status"] == "success"])
    full_model = None
    full_error = ""
    try:
        full_model = fit_ordinary_kriging(x, y, z, model)
    except Exception as exc:
        full_error = f"{type(exc).__name__}: {exc}"
    all_folds_succeeded = len(successful_errors) == len(station_ids)
    status = "success" if all_folds_succeeded and full_model is not None else "failed"
    summary = {
        "candidate_model": model,
        "model_status": status,
        "successful_folds": int(len(successful_errors)),
        "failed_folds": int(len(station_ids) - len(successful_errors)),
        "rmse_c": float(np.sqrt(np.mean(successful_errors**2))) if all_folds_succeeded else np.nan,
        "mae_c": float(np.mean(np.abs(successful_errors))) if all_folds_succeeded else np.nan,
        "bias_c": float(np.mean(successful_errors)) if all_folds_succeeded else np.nan,
        "error_message": full_error or "; ".join(row["error_message"] for row in folds if row["error_message"]),
        **parameter_fields(full_model),
    }
    return folds, summary, full_model


def select_variogram(
    station_ids: Sequence[str], x: np.ndarray, y: np.ndarray, z: np.ndarray
) -> tuple[OrdinaryKriging, dict, list[dict], list[dict]]:
    folds_all: list[dict] = []
    summaries: list[dict] = []
    fitted: dict[str, OrdinaryKriging] = {}
    for model in VARIOGRAM_MODELS:
        folds, summary, full_model = evaluate_variogram(station_ids, x, y, z, model)
        folds_all.extend(folds)
        summaries.append(summary)
        if summary["model_status"] == "success" and full_model is not None:
            fitted[model] = full_model
    successful = [row for row in summaries if row["model_status"] == "success"]
    if not successful:
        errors = " | ".join(f"{row['candidate_model']}: {row['error_message']}" for row in summaries)
        raise RuntimeError(f"All candidate variograms failed: {errors}")
    selected = min(successful, key=lambda row: (row["rmse_c"], VARIOGRAM_MODELS.index(row["candidate_model"])))
    selected_name = selected["candidate_model"]
    summary_by_model = {row["candidate_model"]: row for row in summaries}
    for row in folds_all:
        candidate = summary_by_model[row["candidate_model"]]
        row["candidate_rmse_c"] = candidate["rmse_c"]
        row["candidate_mae_c"] = candidate["mae_c"]
        row["candidate_bias_c"] = candidate["bias_c"]
        row["candidate_model_status"] = candidate["model_status"]
        row["selected_model"] = row["candidate_model"] == selected_name
    for row in summaries:
        row["fold_status"] = "all_success" if row["failed_folds"] == 0 else "one_or_more_failed"
        row["selected_model"] = row["candidate_model"] == selected_name
    return fitted[selected_name], selected, folds_all, summaries


def fit_elevation_trend(elevation_m: np.ndarray, z: np.ndarray) -> tuple[float, float]:
    elevation_m = np.asarray(elevation_m, dtype=float)
    z = np.asarray(z, dtype=float)
    if len(elevation_m) != len(z) or len(z) < 3:
        raise ValueError("Elevation trend requires at least three paired observations")
    if not np.isfinite(elevation_m).all() or not np.isfinite(z).all():
        raise ValueError("Elevation trend received non-finite values")
    centered = elevation_m - elevation_m.mean()
    denominator = float(centered @ centered)
    if denominator <= 0:
        raise ValueError("Station elevations have no variation")
    slope = float(centered @ (z - z.mean()) / denominator)
    intercept = float(z.mean() - slope * elevation_m.mean())
    return intercept, slope


def fit_regression_kriging(
    x: np.ndarray,
    y: np.ndarray,
    elevation_m: np.ndarray,
    z: np.ndarray,
    variogram_model: str,
) -> RegressionKrigingModel:
    intercept, slope = fit_elevation_trend(elevation_m, z)
    residuals = np.asarray(z, dtype=float) - (intercept + slope * np.asarray(elevation_m))
    residual_model = fit_ordinary_kriging(x, y, residuals, variogram_model)
    return RegressionKrigingModel(residual_model, intercept, slope)


def evaluate_elevation_variogram(
    station_ids: Sequence[str],
    x: np.ndarray,
    y: np.ndarray,
    elevation_m: np.ndarray,
    z: np.ndarray,
    model: str,
) -> tuple[list[dict], dict, RegressionKrigingModel | None]:
    """LOOCV a regression-Kriging candidate without leaking the held-out station."""
    folds: list[dict] = []
    for index, station_id in enumerate(station_ids):
        keep = np.arange(len(z)) != index
        fitted = None
        try:
            fitted = fit_regression_kriging(x[keep], y[keep], elevation_m[keep], z[keep], model)
            residual_prediction, variance = fitted.residual_model.execute(
                "points", np.array([x[index]]), np.array([y[index]])
            )
            trend_prediction = float(fitted.trend(elevation_m[index]))
            predicted_residual = float(np.asarray(residual_prediction).ravel()[0])
            predicted = trend_prediction + predicted_residual
            predicted_variance = float(np.asarray(variance).ravel()[0])
            if not np.isfinite(predicted) or not np.isfinite(predicted_variance):
                raise ValueError("non-finite held-out prediction or variance")
            error = predicted - float(z[index])
            status, message = "success", ""
        except Exception as exc:
            trend_prediction = predicted_residual = predicted = predicted_variance = error = np.nan
            status, message = "failed", f"{type(exc).__name__}: {exc}"
        folds.append(
            {
                "candidate_model": model,
                "fold_station_id": station_id,
                "elevation_m": float(elevation_m[index]),
                "observed_c": float(z[index]),
                "trend_predicted_c": trend_prediction,
                "residual_predicted_c": predicted_residual,
                "predicted_c": predicted,
                "kriging_variance": predicted_variance,
                "error_c": error,
                "fold_status": status,
                "error_message": message,
                "trend_intercept_c": fitted.intercept_c if fitted else np.nan,
                "elevation_slope_c_per_km": (
                    fitted.elevation_slope_c_per_m * 1000.0 if fitted else np.nan
                ),
                **parameter_fields(fitted.residual_model if fitted else None),
            }
        )

    successful_errors = np.array([row["error_c"] for row in folds if row["fold_status"] == "success"])
    full_model = None
    full_error = ""
    try:
        full_model = fit_regression_kriging(x, y, elevation_m, z, model)
    except Exception as exc:
        full_error = f"{type(exc).__name__}: {exc}"
    all_folds_succeeded = len(successful_errors) == len(station_ids)
    status = "success" if all_folds_succeeded and full_model is not None else "failed"
    summary = {
        "candidate_model": model,
        "model_status": status,
        "successful_folds": int(len(successful_errors)),
        "failed_folds": int(len(station_ids) - len(successful_errors)),
        "rmse_c": float(np.sqrt(np.mean(successful_errors**2))) if all_folds_succeeded else np.nan,
        "mae_c": float(np.mean(np.abs(successful_errors))) if all_folds_succeeded else np.nan,
        "bias_c": float(np.mean(successful_errors)) if all_folds_succeeded else np.nan,
        "error_message": full_error or "; ".join(row["error_message"] for row in folds if row["error_message"]),
        "trend_intercept_c": full_model.intercept_c if full_model else np.nan,
        "elevation_slope_c_per_km": (
            full_model.elevation_slope_c_per_m * 1000.0 if full_model else np.nan
        ),
        **parameter_fields(full_model.residual_model if full_model else None),
    }
    return folds, summary, full_model


def select_elevation_variogram(
    station_ids: Sequence[str],
    x: np.ndarray,
    y: np.ndarray,
    elevation_m: np.ndarray,
    z: np.ndarray,
) -> tuple[RegressionKrigingModel, dict, list[dict], list[dict]]:
    folds_all: list[dict] = []
    summaries: list[dict] = []
    fitted: dict[str, RegressionKrigingModel] = {}
    for model in VARIOGRAM_MODELS:
        folds, summary, full_model = evaluate_elevation_variogram(
            station_ids, x, y, elevation_m, z, model
        )
        folds_all.extend(folds)
        summaries.append(summary)
        if summary["model_status"] == "success" and full_model is not None:
            fitted[model] = full_model
    successful = [row for row in summaries if row["model_status"] == "success"]
    if not successful:
        errors = " | ".join(f"{row['candidate_model']}: {row['error_message']}" for row in summaries)
        raise RuntimeError(f"All candidate elevation variograms failed: {errors}")
    selected = min(
        successful,
        key=lambda row: (row["rmse_c"], VARIOGRAM_MODELS.index(row["candidate_model"])),
    )
    selected_name = selected["candidate_model"]
    summary_by_model = {row["candidate_model"]: row for row in summaries}
    for row in folds_all:
        candidate = summary_by_model[row["candidate_model"]]
        row["candidate_rmse_c"] = candidate["rmse_c"]
        row["candidate_mae_c"] = candidate["mae_c"]
        row["candidate_bias_c"] = candidate["bias_c"]
        row["candidate_model_status"] = candidate["model_status"]
        row["selected_model"] = row["candidate_model"] == selected_name
    for row in summaries:
        row["fold_status"] = "all_success" if row["failed_folds"] == 0 else "one_or_more_failed"
        row["selected_model"] = row["candidate_model"] == selected_name
    return fitted[selected_name], selected, folds_all, summaries


def predict_regression_kriging_grid(
    model: RegressionKrigingModel, grid: GridSpec, elevation_m: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    residual, variance = predict_grid(model.residual_model, grid)
    prediction = residual.astype(float)
    prediction[grid.inside] += model.trend(elevation_m[grid.inside])
    prediction[~grid.inside] = NODATA
    return prediction.astype("float32"), variance


def predict_grid(ok: OrdinaryKriging, grid: GridSpec) -> tuple[np.ndarray, np.ndarray]:
    xx, yy = np.meshgrid(grid.x, grid.y)
    prediction, variance = ok.execute("points", xx.ravel(), yy.ravel())
    prediction = np.ma.filled(prediction, np.nan).reshape(grid.height, grid.width).astype(float)
    variance = np.ma.filled(variance, np.nan).reshape(grid.height, grid.width).astype(float)
    if not np.isfinite(prediction[grid.inside]).all() or not np.isfinite(variance[grid.inside]).all():
        raise ValueError("Kriging returned non-finite prediction or variance inside Taiwan")
    min_variance = float(variance[grid.inside].min())
    if min_variance < -1e-5:
        raise ValueError(f"Kriging returned materially negative variance ({min_variance})")
    variance[grid.inside] = np.maximum(variance[grid.inside], 0.0)
    prediction[~grid.inside] = NODATA
    variance[~grid.inside] = NODATA
    return prediction.astype("float32"), variance.astype("float32")


def write_geotiff(
    path: Path,
    prediction: np.ndarray,
    variance: np.ndarray,
    grid: GridSpec,
    crs: CRS,
    tags: dict[str, str],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    profile = {
        "driver": "GTiff",
        "width": grid.width,
        "height": grid.height,
        "count": 2,
        "dtype": "float32",
        "crs": crs,
        "transform": grid.transform,
        "nodata": NODATA,
        "compress": "deflate",
        "predictor": 3,
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
    }
    with rasterio.open(path, "w", **profile) as dataset:
        dataset.write(prediction, 1)
        dataset.write(variance, 2)
        dataset.set_band_description(1, "predicted_wbgt_c")
        dataset.set_band_description(2, "residual_ordinary_kriging_variance_c2")
        dataset.update_tags(**tags)


def plot_geometry(ax, geometry: dict) -> None:
    polygons = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
    for polygon in polygons:
        for ring in polygon:
            ring_array = np.asarray(ring)
            ax.plot(ring_array[:, 0], ring_array[:, 1], color="black", linewidth=0.8)


def write_map(
    path: Path,
    prediction: np.ndarray,
    grid: GridSpec,
    station_x: np.ndarray,
    station_y: np.ndarray,
    metric_label: str,
    month: int,
    period: str,
    selected_model: str,
    rmse: float,
    elevation_slope_c_per_km: float,
    vmin: float,
    vmax: float,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    masked = np.ma.masked_equal(prediction, NODATA)
    west, south, east, north = grid.bounds
    fig, ax = plt.subplots(figsize=(7.2, 9.2), constrained_layout=True)
    image = ax.imshow(
        masked,
        extent=(west, east, south, north),
        origin="upper",
        cmap="turbo",
        vmin=vmin,
        vmax=vmax,
        interpolation="nearest",
    )
    plot_geometry(ax, grid.geometry)
    ax.scatter(station_x, station_y, s=26, c="white", edgecolors="black", linewidths=0.7, zorder=3)
    ax.set_aspect("equal")
    ax.set_xlabel("TWD97 / TM2 zone 121 Easting (m)")
    ax.set_ylabel("TWD97 / TM2 zone 121 Northing (m)")
    ax.set_title(
        f"Taiwan Main Island {metric_label}\n"
        f"Month {month:02d} | {period} | {selected_model.title()} | LOOCV RMSE {rmse:.2f} °C"
    )
    colorbar = fig.colorbar(image, ax=ax, shrink=0.82, pad=0.02)
    colorbar.set_label("WBGT (°C)")
    ax.text(
        0.01,
        0.01,
        f"Elevation regression + residual ordinary Kriging; elevation slope "
        f"{elevation_slope_c_per_km:.2f} °C/km.",
        transform=ax.transAxes,
        fontsize=8,
        bbox={"facecolor": "white", "alpha": 0.8, "edgecolor": "none"},
    )
    fig.savefig(path, dpi=180)
    plt.close(fig)


def ensure_output_is_writable(output_root: Path, overwrite: bool) -> None:
    if overwrite or not output_root.exists():
        return
    products = list(output_root.glob("*.csv")) + list(output_root.glob("rasters/*.tif")) + list(output_root.glob("maps/*.png"))
    if products:
        raise FileExistsError(f"Output products already exist under {output_root}; pass --overwrite to replace them")


def surface_station_data(
    climatology: pd.DataFrame, month: int, metric: str, transformer: Transformer
) -> tuple[pd.DataFrame, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    value_column = METRICS[metric][2]
    selected = climatology.loc[climatology["included"] & climatology["month"].eq(month)].copy()
    selected = selected.loc[selected[value_column].notna()].sort_values("station_id")
    if set(selected["station_id"]) != set(EXPECTED_MAIN_ISLAND_STATIONS):
        missing = sorted(EXPECTED_MAIN_ISLAND_STATIONS - set(selected["station_id"]))
        raise ValueError(f"Month {month:02d} {metric} lacks >= minimum-year values for: {missing}")
    x, y = transformer.transform(selected["longitude"].to_numpy(), selected["latitude"].to_numpy())
    return (
        selected,
        np.asarray(x),
        np.asarray(y),
        selected["elevation_m"].to_numpy(dtype=float),
        selected[value_column].to_numpy(dtype=float),
    )


def run_pipeline(args: argparse.Namespace) -> int:
    input_root = args.input_root.resolve()
    output_root = args.output_root.resolve()
    ensure_output_is_writable(output_root, args.overwrite)
    output_root.mkdir(parents=True, exist_ok=True)
    crs = CRS.from_user_input(args.target_crs)
    boundary = load_boundary(args.boundary)
    monthly, station_ids = load_monthly_data(input_root, args.start_year, args.end_year)
    metadata = load_station_metadata(args.station_metadata, station_ids, boundary)
    metadata = add_station_elevation(metadata, args.dem)
    climatology = build_climatology(monthly, metadata, args.min_years)
    climatology.to_csv(output_root / "station_climatology.csv", index=False, encoding="utf-8-sig")

    grid = build_grid(boundary, crs, args.resolution_m)
    grid_elevation = resample_dem_to_grid(args.dem, grid, crs)
    transformer = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    all_folds: list[dict] = []
    all_variograms: list[dict] = []
    statuses: list[dict] = []
    arrays: dict[tuple[str, int], np.ndarray] = {}
    map_metadata: dict[tuple[str, int], dict] = {}
    period = f"{args.start_year}-{args.end_year}"

    for metric, (_, metric_label, _, _) in METRICS.items():
        for month in range(1, 13):
            surface_id = f"wbgt_{metric}_month_{month:02d}"
            print(f"[{surface_id}] cross-validating variograms", flush=True)
            try:
                stations, x, y, elevation_m, z = surface_station_data(
                    climatology, month, metric, transformer
                )
                model, selected, folds, summaries = select_elevation_variogram(
                    stations["station_id"].tolist(), x, y, elevation_m, z
                )
                for row in folds:
                    row.update({"surface_id": surface_id, "metric": metric, "month": month})
                for row in summaries:
                    row.update({"surface_id": surface_id, "metric": metric, "month": month})
                all_folds.extend(folds)
                all_variograms.extend(summaries)
                prediction, variance = predict_regression_kriging_grid(
                    model, grid, grid_elevation
                )
                raster_path = output_root / "rasters" / f"{surface_id}.tif"
                write_geotiff(
                    raster_path,
                    prediction,
                    variance,
                    grid,
                    crs,
                    {
                        "surface_id": surface_id,
                        "metric": metric,
                        "calendar_month": str(month),
                        "period": period,
                        "variogram_model": selected["candidate_model"],
                        "interpolation_method": "elevation_regression_kriging",
                        "dem_source": str(args.dem.resolve()),
                        "elevation_slope_c_per_km": f"{selected['elevation_slope_c_per_km']:.8g}",
                        "loocv_rmse_c": f"{selected['rmse_c']:.8g}",
                        "station_count": str(len(stations)),
                        "minimum_valid_years": str(args.min_years),
                    },
                )
                arrays[(metric, month)] = prediction
                map_metadata[(metric, month)] = {
                    "station_x": x,
                    "station_y": y,
                    "selected_model": selected["candidate_model"],
                    "rmse": selected["rmse_c"],
                    "elevation_slope_c_per_km": selected["elevation_slope_c_per_km"],
                    "metric_label": metric_label,
                }
                statuses.append(
                    {
                        "surface_id": surface_id,
                        "metric": metric,
                        "month": month,
                        "status": "success",
                        "selected_model": selected["candidate_model"],
                        "loocv_rmse_c": selected["rmse_c"],
                        "station_count": len(stations),
                        "geotiff": str(raster_path),
                        "png": str(output_root / "maps" / f"{surface_id}.png"),
                        "error_message": "",
                    }
                )
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                print(f"[{surface_id}] FAILED: {message}", file=sys.stderr, flush=True)
                statuses.append(
                    {
                        "surface_id": surface_id,
                        "metric": metric,
                        "month": month,
                        "status": "failed",
                        "selected_model": "",
                        "loocv_rmse_c": np.nan,
                        "station_count": 0,
                        "geotiff": "",
                        "png": "",
                        "error_message": message,
                    }
                )
                if args.debug:
                    traceback.print_exc()

    pd.DataFrame(all_folds).to_csv(output_root / "cross_validation.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(all_variograms).to_csv(output_root / "variogram_models.csv", index=False, encoding="utf-8-sig")

    for metric in METRICS:
        metric_arrays = [array[array != NODATA] for (array_metric, _), array in arrays.items() if array_metric == metric]
        if not metric_arrays:
            continue
        combined = np.concatenate(metric_arrays)
        vmin, vmax = float(combined.min()), float(combined.max())
        for month in range(1, 13):
            key = (metric, month)
            if key not in arrays:
                continue
            metadata_for_map = map_metadata[key]
            write_map(
                output_root / "maps" / f"wbgt_{metric}_month_{month:02d}.png",
                arrays[key],
                grid,
                metadata_for_map["station_x"],
                metadata_for_map["station_y"],
                metadata_for_map["metric_label"],
                month,
                period,
                metadata_for_map["selected_model"],
                metadata_for_map["rmse"],
                metadata_for_map["elevation_slope_c_per_km"],
                vmin,
                vmax,
            )

    status_frame = pd.DataFrame(statuses)
    status_frame.to_csv(output_root / "surface_status.csv", index=False, encoding="utf-8-sig")
    failed = status_frame.loc[status_frame["status"].eq("failed")]
    print(
        f"Completed {len(status_frame) - len(failed)}/{len(status_frame)} surfaces; "
        f"results: {output_root}",
        flush=True,
    )
    return 1 if len(failed) else 0


def build_parser() -> argparse.ArgumentParser:
    project_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-root", type=Path, default=project_root / "output")
    parser.add_argument("--start-year", type=int, default=2001)
    parser.add_argument("--end-year", type=int, default=2025)
    parser.add_argument("--resolution-m", type=float, default=1000.0)
    parser.add_argument("--output-root", type=Path, default=project_root / "Kriging" / "results")
    parser.add_argument("--boundary", type=Path, default=project_root / "Kriging" / "data" / "taiwan_main_island.geojson")
    parser.add_argument("--station-metadata", type=Path, default=project_root / "weather_station_list" / "data" / "weather_sta_list_2026-07-06.csv")
    parser.add_argument(
        "--dem",
        type=Path,
        default=project_root / "DEM_TaiwanPenghu" / "dem_20m.tif",
        help="Elevation raster used for the regression trend",
    )
    parser.add_argument("--target-crs", default="EPSG:3826", help="Projected CRS accepted by PROJ")
    parser.add_argument("--min-years", type=int, default=20)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--debug", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.start_year > args.end_year:
        parser.error("--start-year must not exceed --end-year")
    if args.end_year >= 2026:
        print("Note: filename-year 2026 is always excluded by the data rule.", file=sys.stderr)
    if args.min_years < 1:
        parser.error("--min-years must be at least 1")
    return run_pipeline(args)


if __name__ == "__main__":
    raise SystemExit(main())
