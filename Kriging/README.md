# Taiwan WBGT elevation-regression Kriging climatologies

This self-contained subproject converts the existing per-station monthly WBGT
exports into 24 Taiwan main-island climatology surfaces for 2001–2025:

- 12 calendar-month means: the mean across yearly `wbgt_mean_c` values.
- 12 average yearly monthly maxima: the mean across yearly `wbgt_max_c` values.

Each surface first fits a linear WBGT-elevation trend from station elevations
sampled from `DEM_TaiwanPenghu/dem_20m.tif`, then applies ordinary isotropic
Kriging to the residuals in TWD97 / TM2 zone 121 (EPSG:3826). The final surface
is the DEM-based elevation trend plus the interpolated residual. Spherical,
exponential, and Gaussian residual variograms are compared using leakage-free
leave-one-station-out cross-validation (LOOCV); each fold refits both its
elevation trend and residual variogram without the held-out station. The
lowest-RMSE successful model is refit to all 18 stations. A Kriging failure is
recorded as a failed surface—there is no IDW or other interpolation fallback.

## Setup and command

The repository targets Python 3.14. Keep uv’s cache inside the workspace:

```powershell
$env:UV_CACHE_DIR = (Resolve-Path .uv-cache).Path
uv sync

uv run python Kriging/kriging_interpolate.py `
  --input-root output `
  --start-year 2001 `
  --end-year 2025 `
  --resolution-m 1000 `
  --dem DEM_TaiwanPenghu/dem_20m.tif `
  --output-root Kriging/results
```

Use `--overwrite` to replace existing products. Other explicit controls are:

- `--boundary` (default `Kriging/data/taiwan_main_island.geojson`)
- `--station-metadata` (default the checked local 2026-07-06 station list)
- `--dem` (default `DEM_TaiwanPenghu/dem_20m.tif`)
- `--target-crs` (default `EPSG:3826`)
- `--min-years` (default `20`)
- `--debug` (print tracebacks for failed surfaces)

Run the tests with:

```powershell
uv run python -m unittest discover -s Kriging/tests -v
```

To run the leakage-free one-station, ten-year timing and accuracy benchmark:

```powershell
uv run python Kriging/loocv_station_benchmark.py `
  --station 466920 `
  --start-year 2016 `
  --end-year 2025
```

The benchmark writes detailed target predictions, inner-LOOCV candidate
results, and a JSON summary to `Kriging/loocv_benchmark/`. See its generated
`REPORT.md` for the measured Taipei result and the 200-station/25-year estimate.

After a complete run, repeat the artifact-level acceptance checks with:

```powershell
uv run python Kriging/validate_results.py Kriging/results
```

## Input and station rules

The pipeline reads `output/*/*_wbgt_monthly.csv`. A file name must match
`STATION_YEAR_wbgt_monthly.csv`. Input discovery is restricted to the declared
21-station study cohort (18 main-island stations plus the 3 offshore exclusion
controls), so other valid CWA station exports in `output/` do not enter this
fixed baseline. Only rows whose `month` year equals the file name year are
retained, so the existing thirteenth spillover January is removed. Filename-year
2026 is always excluded, even if a later `--end-year` is supplied. Duplicate
station/year/month rows fail validation.

For each station and calendar month, mean and peak climatologies require at
least 20 finite yearly values; the actual valid-year counts and threshold flags
are retained. In the current inputs Tainan has 24 valid years and Yushan has 22,
so both remain usable.

Station coordinates come from the repository’s local CWA station metadata.
The checked Natural Earth main-island polygon is the inclusion authority, and
the selected set must exactly match these 18 IDs:

`466900, 466910, 466920, 466930, 466940, 466990, 467080, 467410, 467420,
467480, 467490, 467530, 467540, 467550, 467590, 467610, 467650, 467660`.

Dongjidao (`467300`), Penghu (`467350`), and Lanyu (`467620`) must remain
outside. Natural Earth’s generalized 1:10m coastline puts four shoreline CWA
points just seaward; station selection therefore records either literal
point-in-polygon or a bounded 5 km coastal-tolerance match. The raster mask is
not buffered. See [boundary provenance](data/BOUNDARY_PROVENANCE.md).

## Outputs

`Kriging/results/` contains:

- `rasters/`: 24 float32 GeoTIFFs in EPSG:3826. Band 1 is predicted WBGT in °C;
  band 2 is residual ordinary-Kriging variance in °C² (the deterministic
  elevation-trend uncertainty is not included). Both use `-9999` outside the
  unbuffered main-island coastline.
- `maps/`: 24 PNG maps. All 12 maps within a metric share one color scale. Maps
  include station markers, period, selected variogram, and LOOCV RMSE.
- `station_climatology.csv`: coordinates, inclusion status, coastal distance,
  month, climatology values, valid-year counts, and threshold flags.
- `cross_validation.csv`: one row per held-out station and candidate model,
  including elevation, fold-specific trend parameters, trend and residual
  predictions, total prediction, variance, error, fold status, error text, and
  selected-model flag.
- `variogram_models.csv`: candidate-level full-fit parameters, RMSE, MAE, bias,
  fold counts/status, error text, and selected-model flag.
- `surface_status.csv`: authoritative success/failure manifest and product paths.

The three standard variogram parameter columns are reported as partial sill,
full sill, range, and nugget. Tiny negative variances caused only by floating
point roundoff (no less than -1e-5 °C²) are clamped to zero; materially negative
or non-finite values fail the surface.

## Boundary and scientific limitation

The stored coastline is reproducibly derived from Natural Earth 10m Land at a
pinned official-repository commit and is protected by source and derived
SHA-256 checksums. Natural Earth’s layer page is
<https://www.naturalearthdata.com/downloads/10m-physical-vectors/10m-land/>.

The elevation effect is a separate linear regression for each month and WBGT
metric; the fitted °C/km coefficient is recorded in the diagnostics and raster
metadata. Residual spatial dependence remains isotropic. This captures the
dominant elevation gradient but does not model nonlinear lapse rates, slope,
aspect, land cover, or urban effects.
