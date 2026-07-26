# One-station, ten-year Kriging/LOOCV benchmark

## Result

The benchmark held out Taipei station `466920` for every month from 2016
through 2025. It evaluated both monthly mean WBGT and monthly maximum WBGT:
240 independent target predictions in total. All 240 target predictions and
all 720 inner candidate-model evaluations succeeded.

| Target measure | Cases | RMSE (°C) | MAE (°C) | Bias (°C) | Observed/predicted correlation R² |
|---|---:|---:|---:|---:|---:|
| Monthly mean WBGT | 120 | 0.702 | 0.422 | -0.185 | 0.979 |
| Monthly maximum WBGT | 120 | 2.246 | 1.739 | -1.658 | 0.804 |
| Combined | 240 | 1.664 | 1.081 | -0.921 | — |

The mean-WBGT interpolation is strong for this station. Peak WBGT is less
accurate and is systematically underestimated. The peak bias of -1.658 °C is
large enough that the current model should not be used for threshold or heat
extreme decisions without bias correction or a model designed for extremes.
The largest mean error was +2.967 °C (February 2018); the largest peak error
was -6.509 °C (April 2016). The 95th percentiles of absolute error were 1.913 °C
for mean WBGT and 4.396 °C for peak WBGT.

The selected inner-LOOCV variogram was spherical in 100 cases, Gaussian in 74,
and exponential in 66. No single variogram consistently dominated, supporting
case-specific selection.

## Validation method

This is nested leave-one-station-out validation, not an in-sample test. For
each year, month, and metric:

1. Taipei was removed and retained only as the final test observation.
2. The 16–17 other stations were used for inner LOOCV of spherical,
   exponential, and Gaussian residual variograms. Each fold refit the elevation
   regression as well as the variogram.
3. The lowest-inner-RMSE model was freshly fit to all available training
   stations and used to predict Taipei.

This prevents target information leaking into variogram selection. “One
station” means one held-out evaluation station; spatial Kriging cannot be fit
from one spatial observation alone.

## Measured runtime

The timed run used Python 3.14.6 under Linux/WSL2 on the current machine.

| Work | Time |
|---|---:|
| Inner LOOCV/model selection | 157.771 s (2 min 37.8 s) |
| Fresh selected-model Kriging fit + target prediction | 3.104 s |
| Total wall time, including data handling/output | 162.563 s (2 min 42.6 s) |
| Mean wall time per year-month-metric case | 0.677 s |

LOOCV/model selection accounted for about 97.1% of elapsed time. These timings
exclude prediction of full raster grids; they measure station-level evaluation.

## Estimated runtime for 200 stations over 25 years

The requested workload contains 5,000 station-years versus 10 station-years in
the benchmark, a linear factor of 500. With identical monthly/metric/model
settings, 16–17 training stations per fit, the same hardware, and no parallel
speedup:

| Scaled work | Estimated serial time |
|---|---:|
| LOOCV/model selection | 78,885 s = 21 h 54 min 45 s |
| Selected-model Kriging fit + point prediction | 1,552 s = 25 min 52 s |
| Total wall time | 81,281 s = 22 h 34 min 41 s |

This is an order-of-magnitude planning estimate, not a guarantee. It is valid
when “200 stations” means repeating this target-station evaluation workload.
If 200 stations are simultaneously used to fit each Kriging system, runtime
will not scale linearly because solving the dense Kriging system grows roughly
cubically with training-station count. Full Taiwan raster generation also adds
grid prediction and raster I/O not measured here. Benchmark the intended
station count and grid resolution before scheduling a production raster run.

## Reproduction and artifacts

Run from the repository root:

```bash
MPLCONFIGDIR=/tmp/wbgt-matplotlib .venv/bin/python Kriging/loocv_station_benchmark.py
```

- `summary.json`: machine-readable accuracy, timing, and scaling summary.
- `target_predictions.csv`: all 240 untouched Taipei predictions and errors.
- `inner_loocv_candidates.csv`: all 720 candidate variogram summaries.

