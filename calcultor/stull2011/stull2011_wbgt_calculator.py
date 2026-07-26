"""Calculate wet-bulb temperature and shaded WBGT using Stull (2011).

Stull (2011) provides an empirical estimate of wet-bulb temperature from
dry-bulb air temperature and relative humidity at standard sea-level pressure.
The paper does not model globe temperature. Consequently, this module computes
only shaded/indoor WBGT, where globe temperature is approximated by air
temperature:

    WBGT_shade = 0.7 * Tw + 0.3 * T

For sun-exposed outdoor WBGT, use the Liljegren et al. (2008) calculator in the
sibling ``Lijegren2008`` directory.

Reference:
    Stull, R. (2011), Wet-Bulb Temperature from Relative Humidity and Air
    Temperature, J. Appl. Meteor. Climatol., 50, 2267-2269.
    https://doi.org/10.1175/JAMC-D-11-0143.1
"""

from __future__ import annotations

import argparse
import math
from collections.abc import Sequence


def wet_bulb_temperature_stull(temperature_c: float, relative_humidity_pct: float) -> float:
    """Return Stull's wet-bulb temperature estimate in degrees Celsius.

    The published fit is for 101.325 kPa, dry-bulb temperatures from -20 to
    50 °C, and relative humidity from 5 to 99 percent. A ``ValueError`` is
    raised outside that domain instead of silently extrapolating the fit.
    """
    temperature_c = float(temperature_c)
    relative_humidity_pct = float(relative_humidity_pct)

    if not math.isfinite(temperature_c) or not math.isfinite(relative_humidity_pct):
        raise ValueError("temperature and relative humidity must be finite")
    if not -20.0 <= temperature_c <= 50.0:
        raise ValueError("temperature must be between -20 and 50 °C")
    if not 5.0 <= relative_humidity_pct <= 99.0:
        raise ValueError("relative humidity must be between 5 and 99 percent")

    rh = relative_humidity_pct
    return (
        temperature_c * math.atan(0.151977 * math.sqrt(rh + 8.313659))
        + math.atan(temperature_c + rh)
        - math.atan(rh - 1.676331)
        + 0.00391838 * rh**1.5 * math.atan(0.023101 * rh)
        - 4.686035
    )


def shaded_wbgt_stull(temperature_c: float, relative_humidity_pct: float) -> float:
    """Return shaded/indoor WBGT in degrees Celsius."""
    wet_bulb_c = wet_bulb_temperature_stull(temperature_c, relative_humidity_pct)
    return 0.7 * wet_bulb_c + 0.3 * float(temperature_c)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Calculate Stull (2011) wet-bulb temperature and shaded WBGT."
    )
    parser.add_argument("temperature_c", type=float, help="Dry-bulb air temperature in °C.")
    parser.add_argument("relative_humidity_pct", type=float, help="Relative humidity in percent (5-99).")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    wet_bulb_c = wet_bulb_temperature_stull(args.temperature_c, args.relative_humidity_pct)
    wbgt_c = shaded_wbgt_stull(args.temperature_c, args.relative_humidity_pct)
    print(f"wet_bulb_c={wet_bulb_c:.3f}")
    print(f"shaded_wbgt_c={wbgt_c:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
