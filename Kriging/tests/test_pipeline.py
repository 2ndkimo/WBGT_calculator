from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
from pyproj import CRS
from rasterio.transform import from_origin

from Kriging.kriging_interpolate import (
    EXPECTED_MAIN_ISLAND_STATIONS,
    EXPECTED_OFFSHORE_STATIONS,
    GridSpec,
    NODATA,
    add_station_elevation,
    build_climatology,
    build_grid,
    load_boundary,
    load_monthly_data,
    load_station_metadata,
    parse_monthly_file,
    select_elevation_variogram,
    select_variogram,
    write_geotiff,
)


ROOT = Path(__file__).resolve().parents[2]
BOUNDARY = ROOT / "Kriging" / "data" / "taiwan_main_island.geojson"
STATION_METADATA = ROOT / "weather_station_list" / "data" / "weather_sta_list_2026-07-06.csv"
OUTPUT = ROOT / "output"
DEM = ROOT / "DEM_TaiwanPenghu" / "dem_20m.tif"


class FilenameYearFilteringTests(unittest.TestCase):
    def test_rejects_thirteenth_spillover_month(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "466900_2001_wbgt_monthly.csv"
            path.write_text(
                "month,wbgt_mean_c,wbgt_max_c\n"
                "2001-12,20.0,30.0\n"
                "2002-01,21.0,31.0\n",
                encoding="utf-8",
            )
            result = parse_monthly_file(path, 2001, 2025)
        self.assertEqual(len(result), 1)
        self.assertEqual((int(result.iloc[0]["year"]), int(result.iloc[0]["month"])), (2001, 12))

    def test_2026_filename_is_always_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "466900_2026_wbgt_monthly.csv"
            path.write_text("month,wbgt_mean_c,wbgt_max_c\n2026-01,20,30\n", encoding="utf-8")
            result = parse_monthly_file(path, 2001, 2030)
        self.assertTrue(result.empty)

    def test_loader_ignores_valid_non_cohort_alphanumeric_station(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for station_id in ("466900", "72C440"):
                station_dir = root / station_id
                station_dir.mkdir()
                (station_dir / f"{station_id}_2025_wbgt_monthly.csv").write_text(
                    "month,wbgt_mean_c,wbgt_max_c\n2025-01,20,30\n",
                    encoding="utf-8",
                )
            result, station_ids = load_monthly_data(root, 2025, 2025)
        self.assertEqual(station_ids, {"466900"})
        self.assertEqual(set(result["station_id"]), {"466900"})


class LocalDataContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OUTPUT.exists():
            raise unittest.SkipTest("Local output/ data are unavailable")
        cls.boundary = load_boundary(BOUNDARY)
        cls.monthly, cls.station_ids = load_monthly_data(OUTPUT, 2001, 2025)
        cls.metadata = load_station_metadata(STATION_METADATA, cls.station_ids, cls.boundary)
        cls.metadata = add_station_elevation(cls.metadata, DEM)
        cls.climatology = build_climatology(cls.monthly, cls.metadata, 20)

    def test_station_mask_is_exactly_eighteen_and_offshore_three_are_excluded(self):
        included = set(self.metadata.loc[self.metadata["included"], "station_id"])
        excluded = set(self.metadata.loc[~self.metadata["included"], "station_id"])
        self.assertEqual(included, set(EXPECTED_MAIN_ISLAND_STATIONS))
        self.assertTrue(set(EXPECTED_OFFSHORE_STATIONS).issubset(excluded))

    def test_tainan_and_yushan_remain_usable(self):
        subset = self.climatology.loc[self.climatology["station_id"].isin(["467410", "467550"])]
        self.assertTrue((subset["mean_valid_years"] >= 20).all())
        self.assertTrue((subset["peak_valid_years"] >= 20).all())
        minimum = subset.groupby("station_id")[["mean_valid_years", "peak_valid_years"]].min()
        self.assertEqual(int(minimum.loc["467410", "mean_valid_years"]), 24)
        self.assertEqual(int(minimum.loc["467550", "mean_valid_years"]), 22)

    def test_no_retained_row_is_from_2026_or_a_spillover_year(self):
        self.assertLessEqual(int(self.monthly["year"].max()), 2025)
        self.assertTrue(self.monthly["year"].eq(self.monthly["filename_year"]).all())

    def test_dem_elevation_is_valid_at_all_main_island_stations(self):
        included = self.metadata.loc[self.metadata["included"]]
        self.assertTrue(np.isfinite(included["elevation_m"]).all())
        self.assertGreater(float(included["elevation_m"].max()), 3000)
        self.assertGreater(float(included["elevation_m"].max() - included["elevation_m"].min()), 3000)


class SyntheticSpatialTests(unittest.TestCase):
    def test_elevation_regression_kriging_reproduces_station_values(self):
        x = np.array([0, 10, 20, 30, 0, 10, 20, 30, 5, 15, 25, 35], dtype=float) * 1000
        y = np.array([0, 0, 0, 0, 10, 10, 10, 10, 20, 20, 20, 20], dtype=float) * 1000
        elevation = np.array([10, 200, 800, 1500, 30, 400, 1100, 2200, 70, 600, 1800, 3000], dtype=float)
        z = 27.0 - 0.005 * elevation + 0.2 * np.sin(x / 8000)
        ids = [f"S{i:02d}" for i in range(len(z))]
        model, selected, folds, summaries = select_elevation_variogram(ids, x, y, elevation, z)
        self.assertIn(selected["candidate_model"], {"spherical", "exponential", "gaussian"})
        self.assertEqual(len(folds), 3 * len(z))
        self.assertEqual(len(summaries), 3)
        residual, variance = model.residual_model.execute("points", x, y)
        predicted = model.trend(elevation) + np.asarray(residual)
        np.testing.assert_allclose(predicted, z, atol=1e-5)
        self.assertTrue(np.isfinite(np.asarray(variance)).all())

    def test_model_selection_and_exact_station_reproduction(self):
        x = np.array([0, 10, 20, 30, 0, 10, 20, 30, 5, 15, 25, 35], dtype=float) * 1000
        y = np.array([0, 0, 0, 0, 10, 10, 10, 10, 20, 20, 20, 20], dtype=float) * 1000
        z = 18.0 + 0.00008 * x + 0.00004 * y + 0.3 * np.sin(x / 8000)
        ids = [f"S{i:02d}" for i in range(len(z))]
        model, selected, folds, summaries = select_variogram(ids, x, y, z)
        self.assertIn(selected["candidate_model"], {"spherical", "exponential", "gaussian"})
        self.assertEqual(len(folds), 3 * len(z))
        self.assertEqual(len(summaries), 3)
        predicted, variance = model.execute("points", x, y)
        np.testing.assert_allclose(np.asarray(predicted), z, atol=1e-5)
        self.assertTrue(np.isfinite(np.asarray(variance)).all())

    def test_grid_rows_run_north_to_south(self):
        grid = build_grid(load_boundary(BOUNDARY), CRS.from_epsg(3826), 1000)
        self.assertGreater(grid.y[0], grid.y[-1])
        self.assertGreater(grid.transform.a, 0)
        self.assertLess(grid.transform.e, 0)

    def test_geotiff_crs_bands_orientation_nodata_and_variance(self):
        inside = np.array([[True, False], [True, True]])
        transform = from_origin(1000, 3000, 1000, 1000)
        grid = GridSpec(
            x=np.array([1500, 2500]),
            y=np.array([2500, 1500]),
            transform=transform,
            width=2,
            height=2,
            inside=inside,
            geometry={"type": "Polygon", "coordinates": []},
            bounds=(1000, 1000, 3000, 3000),
        )
        prediction = np.array([[25, NODATA], [20, 22]], dtype="float32")
        variance = np.array([[1.5, NODATA], [2.0, 2.5]], dtype="float32")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.tif"
            write_geotiff(path, prediction, variance, grid, CRS.from_epsg(3826), {"test": "true"})
            with rasterio.open(path) as dataset:
                self.assertEqual(dataset.crs, CRS.from_epsg(3826))
                self.assertEqual(dataset.count, 2)
                self.assertEqual(dataset.nodata, NODATA)
                self.assertLess(dataset.transform.e, 0)
                np.testing.assert_array_equal(dataset.read(1), prediction)
                np.testing.assert_array_equal(dataset.read(2), variance)
                self.assertTrue(np.isfinite(dataset.read(2)[inside]).all())


if __name__ == "__main__":
    unittest.main()
