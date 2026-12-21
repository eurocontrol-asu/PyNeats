"""
Non-CO2 Scaling Factors

Resolves the non-CO2 scaling factors of Method C (aCCF) and Method D
(OpenAirClim), selected by name with ``RunnerConfig.non_co2_scaling``.

A scaling is one multiplier per method and species (O3, CH4, PMO, H2O). The
GWP step (steps/climate_metrics/gwp.py) applies it, the same way for both
methods::

    Method C: ATR_20_<species>   x factor   (ATR from the aCCF regression)
    Method D: AGWP_<H>_<species> x factor   (AGWP from OpenAirClim)

The climate steps (local_accf.py, open_airclim.py) write the model output
without scaling. Contrails are not scaled.

- ``"accf_version"`` (default): the scaling used before 2026. Method C:
  1 / (aCCF V1.0A scaling x RF backward factor); Method D: 1.
- ``"scaling_to_baseline_2026"``: Method D aligned with Lee et al., Method C
  aligned with that Method D.

The values, and how they are derived, are in core/physics.py. To add a
scaling: add its two tables there, its name to ``NON_CO2_SCALINGS``
(core/neats_default_parameters.py) and one entry to ``_FACTORS`` below.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Final
from typing import Literal
from typing import get_args

from pyneats.core.neats_default_parameters import NON_CO2_SCALINGS
from pyneats.core.physics import NON_CO2_FACTOR_ACCF_VERSION_METHOD_C
from pyneats.core.physics import NON_CO2_FACTOR_ACCF_VERSION_METHOD_D
from pyneats.core.physics import NON_CO2_FACTOR_BASELINE_2026_METHOD_C
from pyneats.core.physics import NON_CO2_FACTOR_BASELINE_2026_METHOD_D


__all__ = [
    "NON_CO2_SCALED_SPECIES",
    "check_non_co2_scaling",
    "non_co2_scaling_factors",
]

# Species that have a non-CO2 scaling factor (contrails have none)
NON_CO2_SCALED_SPECIES: Final[tuple[str, ...]] = ("O3", "CH4", "PMO", "H2O")

# scaling name -> method -> species -> multiplier
_FACTORS: Final[Mapping[str, Mapping[str, Mapping[str, float]]]] = {
    "accf_version": {
        "C": NON_CO2_FACTOR_ACCF_VERSION_METHOD_C,
        "D": NON_CO2_FACTOR_ACCF_VERSION_METHOD_D,
    },
    "scaling_to_baseline_2026": {
        "C": NON_CO2_FACTOR_BASELINE_2026_METHOD_C,
        "D": NON_CO2_FACTOR_BASELINE_2026_METHOD_D,
    },
}


def check_non_co2_scaling(scaling: str) -> None:
    """Raise ``ValueError`` if ``scaling`` is not a known non-CO2 scaling."""
    known = get_args(NON_CO2_SCALINGS)
    if scaling not in known:
        raise ValueError(
            f"Unknown non-CO2 scaling '{scaling}'; expected one of {list(known)}"
        )


def non_co2_scaling_factors(
    scaling: str, method: Literal["C", "D"]
) -> dict[str, float]:
    """Return the multipliers of ``scaling`` for ``method``, keyed by species.

    Args:
        scaling: Name of the non-CO2 scaling (``RunnerConfig.non_co2_scaling``).
        method: ``"C"`` (aCCF) or ``"D"`` (OpenAirClim).

    Returns:
        ``{"O3", "CH4", "PMO", "H2O"}`` multipliers (dimensionless).

    Raises:
        ValueError: ``scaling`` is unknown, or one of its factors is missing
            or is not a positive finite number.
    """
    check_non_co2_scaling(scaling)
    table = _FACTORS[scaling][method]
    missing = sorted(sp for sp in NON_CO2_SCALED_SPECIES if table.get(sp) is None)
    if missing:
        raise ValueError(
            f"Non-CO2 scaling '{scaling}' has no Method {method} factor for "
            f"{missing} (set them in pyneats/core/physics.py)"
        )
    factors = {sp: float(table[sp]) for sp in NON_CO2_SCALED_SPECIES}
    bad = sorted(sp for sp, v in factors.items() if not (math.isfinite(v) and v > 0.0))
    if bad:
        raise ValueError(
            f"Non-CO2 scaling '{scaling}' Method {method} factors must be "
            f"positive; got {[(sp, factors[sp]) for sp in bad]}"
        )
    return factors
