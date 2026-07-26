"""Benchmark leakage-free regression-Kriging at one station over multiple years.

For every year/month/metric case, the requested target station is held out. The
remaining stations are used in an inner leave-one-station-out cross-validation
to select a variogram. The selected model is then fit to all remaining stations
and evaluated once at the untouched target station.
"""

from __future__ import annotations

import argparse
import json
import platform
import time
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd
from pyproj import Transformer

try:
    from Kriging.kriging_interpolate import (
        METRICS,
        VARIOGRAM_MODELS,
        add_station_elevation,
        fit_regression_kriging,
        load_boundary,
        load_monthly_data,
        load_station_metadata,
        select_elevation_variogram,
    )
except ModuleNotFoundError:  # Support ``python Kriging/loocv_station_benchmark.py``.
    from kriging_interpolate import (  # type: ignore[no-redef]
        METRICS,
        VARIOGRAM_MODELS,
        add_station_elevation,
        fit_regression_kriging,
        load_boundary,
        load_monthly_data,
        load_station_metadata,
        select_elevation_variogram,
    )


def _metrics(errors: pd.Series) -> dict[str, float]:
    values = errors.to_numpy(dtype=float)
    return {
        "rmse_c": float(np.sqrt(np.mean(values**2))),
        "mae_c": float(np.mean(np.abs(values))),
        "bias_c": float(np.mean(values)),
    }


def run_benchmark(args: argparse.Namespace) -> dict:
    if args.start_year > args.end_year:
        raise ValueError("--start-year must not exceed --end-year")
    requested_years = args.end_year - args.start_year + 1
    if requested_years != 10:
        raise ValueError(
            f"This benchmark must cover exactly 10 years; received {requested_years}"
        )

    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    boundary = load_boundary(args.boundary)
    data, station_ids = load_monthly_data(args.input_root, args.start_year, args.end_year)
    metadata = load_station_metadata(args.station_metadata, station_ids, boundary)
    metadata = add_station_elevation(metadata, args.dem)
    included = metadata.loc[metadata["included"]].copy().sort_values("station_id")
    if args.station not in set(included["station_id"]):
        raise ValueError(f"Target station {args.station} is not an included main-island station")

    transformer = Transformer.from_crs("EPSG:4326", args.target_crs, always_xy=True)
    x, y = transformer.transform(included["longitude"].to_numpy(), included["latitude"].to_numpy())
    included["x"] = x
    included["y"] = y
    indexed = data.set_index(["station_id", "year", "month"])
    predictions: list[dict] = []
    candidates: list[dict] = []
    wall_start = time.perf_counter()

    for year in range(args.start_year, args.end_year + 1):
        for month in range(1, 13):
            for metric, (value_column, metric_label, _, _) in METRICS.items():
                case = included.copy()
                case["observed_c"] = [
                    indexed.at[(station_id, year, month), value_column]
                    if (station_id, year, month) in indexed.index else np.nan
                    for station_id in case["station_id"]
                ]
                case["observed_c"] = pd.to_numeric(case["observed_c"], errors="coerce")
                target = case.loc[case["station_id"].eq(args.station)]
                training = case.loc[
                    ~case["station_id"].eq(args.station) & case["observed_c"].notna()
                ]
                if len(target) != 1 or not np.isfinite(float(target.iloc[0]["observed_c"])):
                    raise ValueError(f"Missing target value for {args.station}, {year}-{month:02d}, {metric}")
                if len(training) < args.min_training_stations:
                    raise ValueError(
                        f"Only {len(training)} training stations for {year}-{month:02d} {metric}"
                    )

                inner_start = time.perf_counter()
                _, selected, _, summaries = select_elevation_variogram(
                    training["station_id"].tolist(),
                    training["x"].to_numpy(dtype=float),
                    training["y"].to_numpy(dtype=float),
                    training["elevation_m"].to_numpy(dtype=float),
                    training["observed_c"].to_numpy(dtype=float),
                )
                inner_seconds = time.perf_counter() - inner_start

                target_row = target.iloc[0]
                kriging_start = time.perf_counter()
                model = fit_regression_kriging(
                    training["x"].to_numpy(dtype=float),
                    training["y"].to_numpy(dtype=float),
                    training["elevation_m"].to_numpy(dtype=float),
                    training["observed_c"].to_numpy(dtype=float),
                    selected["candidate_model"],
                )
                residual, variance = model.residual_model.execute(
                    "points",
                    np.array([float(target_row["x"])]),
                    np.array([float(target_row["y"])]),
                )
                trend = float(model.trend(float(target_row["elevation_m"])))
                residual_value = float(np.asarray(residual).ravel()[0])
                predicted = trend + residual_value
                variance_value = float(np.asarray(variance).ravel()[0])
                kriging_seconds = time.perf_counter() - kriging_start
                observed = float(target_row["observed_c"])

                common = {
                    "target_station_id": args.station,
                    "year": year,
                    "month": month,
                    "metric": metric,
                    "metric_label": metric_label,
                    "training_station_count": len(training),
                }
                predictions.append(
                    {
                        **common,
                        "selected_model": selected["candidate_model"],
                        "observed_c": observed,
                        "trend_predicted_c": trend,
                        "residual_predicted_c": residual_value,
                        "predicted_c": predicted,
                        "kriging_variance_c2": variance_value,
                        "error_c": predicted - observed,
                        "inner_loocv_seconds": inner_seconds,
                        "kriging_fit_predict_seconds": kriging_seconds,
                    }
                )
                for summary in summaries:
                    candidates.append(
                        {
                            **common,
                            "candidate_model": summary["candidate_model"],
                            "selected_model": summary["selected_model"],
                            "inner_loocv_rmse_c": summary["rmse_c"],
                            "inner_loocv_mae_c": summary["mae_c"],
                            "inner_loocv_bias_c": summary["bias_c"],
                            "successful_folds": summary["successful_folds"],
                            "failed_folds": summary["failed_folds"],
                            "model_status": summary["model_status"],
                        }
                    )

    wall_seconds = time.perf_counter() - wall_start
    prediction_frame = pd.DataFrame(predictions)
    candidate_frame = pd.DataFrame(candidates)
    prediction_frame.to_csv(output_root / "target_predictions.csv", index=False)
    candidate_frame.to_csv(output_root / "inner_loocv_candidates.csv", index=False)

    overall = _metrics(prediction_frame["error_c"])
    by_metric = {
        metric: _metrics(group["error_c"])
        for metric, group in prediction_frame.groupby("metric", sort=True)
    }
    benchmark_station_years = requested_years
    target_station_years = args.scale_stations * args.scale_years
    linear_factor = target_station_years / benchmark_station_years
    summary = {
        "method": "nested leave-one-station-out elevation-regression Kriging",
        "target_station_id": args.station,
        "period": f"{args.start_year}-{args.end_year}",
        "years": requested_years,
        "cases": len(prediction_frame),
        "metrics": sorted(prediction_frame["metric"].unique()),
        "candidate_variograms": list(VARIOGRAM_MODELS),
        "training_station_count_min": int(prediction_frame["training_station_count"].min()),
        "training_station_count_max": int(prediction_frame["training_station_count"].max()),
        "successful_target_predictions": int(np.isfinite(prediction_frame["predicted_c"]).sum()),
        "overall_accuracy": overall,
        "accuracy_by_metric": by_metric,
        "timing_seconds": {
            "wall_total": wall_seconds,
            "inner_loocv_total": float(prediction_frame["inner_loocv_seconds"].sum()),
            "kriging_fit_predict_total": float(prediction_frame["kriging_fit_predict_seconds"].sum()),
            "mean_per_case": wall_seconds / len(prediction_frame),
        },
        "linear_scale_estimate": {
            "target_stations": args.scale_stations,
            "target_years": args.scale_years,
            "station_year_factor": linear_factor,
            "estimated_seconds": wall_seconds * linear_factor,
            "assumption": (
                "Independent station-year workloads with the same 12 months, two metrics, "
                "candidate models, training-station count, hardware, and no parallel speedup."
            ),
            "excludes": "Raster-grid generation and I/O; scaling training stations changes Kriging complexity.",
        },
        "runtime": {
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
    }
    (output_root / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def build_parser() -> argparse.ArgumentParser:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--station", default="466920", help="Target station held out from every model")
    parser.add_argument("--start-year", type=int, default=2016)
    parser.add_argument("--end-year", type=int, default=2025)
    parser.add_argument("--input-root", type=Path, default=root / "output")
    parser.add_argument("--boundary", type=Path, default=root / "Kriging/data/taiwan_main_island.geojson")
    parser.add_argument(
        "--station-metadata",
        type=Path,
        default=root / "weather_station_list/data/weather_sta_list_2026-07-06.csv",
    )
    parser.add_argument("--dem", type=Path, default=root / "DEM_TaiwanPenghu/dem_20m.tif")
    parser.add_argument("--target-crs", default="EPSG:3826")
    parser.add_argument("--min-training-stations", type=int, default=12)
    parser.add_argument("--output-root", type=Path, default=root / "Kriging/loocv_benchmark")
    parser.add_argument("--scale-stations", type=int, default=200)
    parser.add_argument("--scale-years", type=int, default=25)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    summary = run_benchmark(build_parser().parse_args(argv))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
