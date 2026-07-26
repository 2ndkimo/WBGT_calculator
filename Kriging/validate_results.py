"""Validate the complete Kriging result set against the V1 acceptance contract.
A validation tool for automatically verify if the process of kriging finish or not.
But not able to identify the reason the failure.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio


def validate(root: Path) -> dict:
    tiffs = sorted((root / "rasters").glob("*.tif"))
    pngs = sorted((root / "maps").glob("*.png"))
    status = pd.read_csv(root / "surface_status.csv")
    cross_validation = pd.read_csv(root / "cross_validation.csv")
    variograms = pd.read_csv(root / "variogram_models.csv")
    problems: list[str] = []
    shapes: set[tuple[int, int]] = set()

    if len(tiffs) != 24:
        problems.append(f"expected 24 GeoTIFFs, found {len(tiffs)}")
    if len(pngs) != 24:
        problems.append(f"expected 24 PNGs, found {len(pngs)}")
    if len(status) != 24 or not status["status"].eq("success").all():
        problems.append("surface status is not 24/24 successful")
    if len(cross_validation) != 24 * 3 * 18:
        problems.append(f"expected 1296 LOOCV rows, found {len(cross_validation)}")
    if not cross_validation["fold_status"].eq("success").all():
        problems.append("one or more LOOCV folds failed")
    if len(variograms) != 24 * 3 or int(variograms["selected_model"].sum()) != 24:
        problems.append("variogram summary does not contain exactly one selected model per surface")

    for path in tiffs:
        with rasterio.open(path) as dataset:
            shapes.add((dataset.height, dataset.width))
            if dataset.crs.to_epsg() != 3826 or dataset.count != 2 or dataset.nodata != -9999:
                problems.append(f"{path.name}: invalid CRS, band count, or nodata")
            prediction = dataset.read(1)
            variance = dataset.read(2)
            inside = prediction != dataset.nodata
            if not inside.any() or not (~inside).any():
                problems.append(f"{path.name}: invalid island mask")
            if not np.isfinite(prediction[inside]).all() or not np.isfinite(variance[inside]).all():
                problems.append(f"{path.name}: non-finite inside-island value")
            if (variance[inside] < 0).any():
                problems.append(f"{path.name}: negative inside-island variance")
            if not (variance[~inside] == dataset.nodata).all():
                problems.append(f"{path.name}: band masks differ")

    result = {
        "geotiffs": len(tiffs),
        "pngs": len(pngs),
        "successful_surfaces": int(status["status"].eq("success").sum()),
        "successful_loocv_folds": int(cross_validation["fold_status"].eq("success").sum()),
        "variogram_candidates": len(variograms),
        "selected_models": int(variograms["selected_model"].sum()),
        "raster_shapes": sorted(shapes),
        "problems": problems,
    }
    if problems:
        raise ValueError("Validation failed:\n- " + "\n- ".join(problems))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_root", nargs="?", type=Path, default=Path(__file__).parent / "results")
    args = parser.parse_args()
    print(validate(args.output_root.resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

