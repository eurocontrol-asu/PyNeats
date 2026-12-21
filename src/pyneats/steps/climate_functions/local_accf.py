"""
Local Implementation of Algorithmic Climate Change Functions (ACCF)

Provides a local implementation of the ACCF approach for computing non-CO2 climate impacts of aviation outside of contrails impacts.
Calculates temperature responses in K at 20 years horizon for three key species:
    - Ozone (O3) formation from NOx emissions
    - Methane (CH4) depletion from NOx emissions
    - Water vapor (H2O) direct effects

The use of a local implementation allows for a more efficient computation, avoiding heavy weather data transfers between pycontrails and the CLIMaCCF library, whose aCCF V1.0A regressions it implements.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Any

import numpy as np
import pandas as pd
from numpy.typing import NDArray
from pycontrails import Flight
from pycontrails.core.met import MetDataset

from pyneats.core.neats_default_parameters import DEFAULT_ACCF_KWARGS
from pyneats.core.neats_default_parameters import DEFAULT_ACCF_VALIDITY_PRESSURE
from pyneats.core.non_co2_scaling import ACCF_VERSION_SCALING
from pyneats.core.non_co2_scaling import non_co2_scaling_divisors
from pyneats.core.physics import ACCF_SCALE_03
from pyneats.core.physics import ACCF_SCALE_CH4
from pyneats.core.physics import ACCF_SCALE_H2O
from pyneats.core.physics import PMO_CH4_RF_RATIO
from pyneats.core.physics import PVU_PER_SI
from pyneats.core.physics import SOLAR_CONSTANT
from pyneats.core.steps import BaseStep
from pyneats.core.steps_registry import register
from pyneats.steps.climate_functions.params import ClimateParams
from pyneats.steps.climate_functions.protocol import ACCFStepError
from pyneats.steps.climate_functions.protocol import NonCO2Model
from pyneats.steps.climate_functions.views import FlightWithNonCO2Impact
from pyneats.steps.climate_functions.views import FlightWithSegmentATR
from pyneats.steps.emissions.views import FlightWithEmissions


__all__ = ["LocalACCFParams", "LocalACCFModel"]

# ----------------------------- Params -------------------------------- #


@dataclass(frozen=True)
class LocalACCFParams(ClimateParams):
    """Parameters for the Local Algorithmic Climate Change Functions (ACCF) model."""

    # Accepted and not used: the flight runner passes its met and rad datasets
    # to every non-CO2 step. The aCCF inputs are read from the flight columns.
    met: MetDataset | None = None
    surface: MetDataset | None = None

    # ``accf_v`` (aCCF version, "V1.0A") and ``PMO`` (write ATR_20_PMO)
    accf_kwargs: Mapping[str, Any] = field(default_factory=lambda: DEFAULT_ACCF_KWARGS)

    col_air_temperature: str = "air_temperature"  # [K]
    col_geopotential: str = "geopotential"  # [m^2 s^-2]
    col_time: str = "time"  # datetime64
    col_latitude: str = "latitude"  # [deg]
    # [K m^2 kg^-1 s^-1] (SI, pycontrails PotentialVorticity), not PVU
    # (1 PVU = 1e-6 SI). h2o_raw_formula converts it to PVU before the
    # regression; see docs/internal/pyneats_units_audit.md (O1).
    col_potential_vorticity: str = "potential_vorticity"
    # [kg(NOx)/kg(fuel)]; pycontrails NOx EI, NOx expressed as NO2 (ICAO EDB)
    col_nox_ei: str = "nox_ei"
    col_fuel_burn: str = "fuel_burn"  # [kg(fuel)] per segment
    col_air_pressure: str = "air_pressure"  # [Pa]
    col_phase: str = "phase"

    # Version-specific divisors applied to the raw regressions (dimensionless),
    # under the "accf_version" non-CO2 scaling only; other scalings use the
    # Method C divisors of core/physics.py (see core/non_co2_scaling.py)
    scale_o3: Mapping[str, float] = field(default_factory=lambda: ACCF_SCALE_03)
    scale_ch4: Mapping[str, float] = field(
        default_factory=lambda: ACCF_SCALE_CH4,
    )
    scale_h2o: Mapping[str, float] = field(
        default_factory=lambda: ACCF_SCALE_H2O,
    )
    solar_constant: float = SOLAR_CONSTANT  # [W m^-2]

    def __post_init__(self) -> None:
        if self.non_co2_scaling != ACCF_VERSION_SCALING:
            # Fails here, at construction, if a divisor is not set yet
            try:
                non_co2_scaling_divisors(self.non_co2_scaling, "C")
            except ValueError as e:
                raise ACCFStepError(str(e)) from None
            return
        if self.accf_kwargs["accf_v"] not in self.scale_o3:
            raise ACCFStepError(
                f"Unknown ACCF version '{self.accf_kwargs['accf_v']}' for O3 scaling."
            )
        if self.accf_kwargs["accf_v"] not in self.scale_ch4:
            raise ACCFStepError(
                f"Unknown ACCF version '{self.accf_kwargs['accf_v']}' for CH4 scaling."
            )
        if self.accf_kwargs["accf_v"] not in self.scale_h2o:
            raise ACCFStepError(
                f"Unknown ACCF version '{self.accf_kwargs['accf_v']}' for H2O scaling."
            )


# --------------------------- Utilities -------------------------------- #

FloatArray = NDArray[np.float64]


def _as_np(series: pd.Series | FloatArray) -> FloatArray:
    """Convert a pandas Series or array to float64 NumPy array (preserve NaNs)."""
    return np.asarray(series, dtype=np.float64)


def _fin_rowwise(
    time_series: pd.Series | NDArray[np.datetime64],
    lat_series: pd.Series | FloatArray,
    solar_constant: float,
) -> FloatArray:
    """Top-of-atmosphere incoming shortwave parametrization [W m^-2].

    ``lat_series`` is in degrees; the result has the units of
    ``solar_constant`` (W m^-2).
    """
    times = np.asarray(pd.to_datetime(time_series), dtype="datetime64[ns]")
    doy = (times.astype("datetime64[D]") - times.astype("datetime64[Y]")).astype(
        "timedelta64[D]"
    ).astype(int) + 1
    delta = np.deg2rad(-23.44 * np.cos(2.0 * np.pi / 365.0 * (doy + 10)))
    phi = np.deg2rad(np.asarray(lat_series, dtype=np.float64))
    theta = np.sin(phi) * np.sin(delta) + np.cos(phi) * np.cos(delta)
    return (solar_constant * theta).astype(np.float64)


# ----------------------------- Model ---------------------------------- #


@register(NonCO2Model, "local_accf")  # type: ignore[type-abstract]
class LocalACCFModel(
    BaseStep[
        FlightWithEmissions,
        FlightWithSegmentATR,
        LocalACCFParams,
    ]
):
    """Local implementation of Algorithmic Climate Change Functions (ACCF).

    This model computes non-CO2 climate impacts for aircraft emissions using the ACCF
    simple surrogate approach. It calculates impacts for:
    - Ozone (O3) formation
    - Methane (CH4) depletion
    - Water vapor (H2O) effects

    The implementation uses local meteorological conditions already interpolated on the flight
    using PyContrails utilities

    Key Features:
        - Species-specific formulations based on meteorological parameters
        - Version-specific scaling factors
        - Optional PMO column (``ATR_20_PMO`` = PMO_CH4_RF_RATIO x ``ATR_20_CH4``)
    """

    default_params = LocalACCFParams

    # ---- plumbing ----
    def _divisor(self, species: str, by_version: Mapping[str, float]) -> float:
        """Divisor of the raw ``species`` regression (dimensionless).

        ``by_version[accf_v]`` under the "accf_version" non-CO2 scaling, else
        the Method C divisor of the selected scaling.
        """
        divisors = non_co2_scaling_divisors(self.params.non_co2_scaling, "C")
        if divisors is None:
            return by_version[self.params.accf_kwargs["accf_v"]]
        return divisors[species]

    def _pmo_factor(self) -> float:
        """Factor of ``ATR_20_PMO`` on top of 0.29 x ``ATR_20_CH4`` (dimensionless).

        1.0 under the "accf_version" non-CO2 scaling. Else the CH4 divisor over
        the PMO divisor of the selected scaling, so that PMO is scaled by its
        own divisor (1.0 when the scaling gives PMO the CH4 divisor).
        """
        divisors = non_co2_scaling_divisors(self.params.non_co2_scaling, "C")
        if divisors is None:
            return 1.0
        return divisors["CH4"] / divisors["PMO"]

    def _require_cols(self, flight: Flight, cols: list[str]) -> None:
        columns = list(flight.data.keys())
        missing = [c for c in cols if c not in columns]
        if missing:
            raise ACCFStepError(f"Missing required flight columns: {missing}")

    # ---- O3: raw formula & compute ----
    @staticmethod
    def o3_raw_formula(t: FloatArray, gp: FloatArray) -> FloatArray:
        """Returns raw (unscaled, unclamped) P-ATR20-O3 [K/kg(NOx)].

        ``t`` in K, ``gp`` (geopotential) in m^2 s^-2. NOx mass is expressed
        as NO2 (CLIMaCCF states K/kg(NO2)).
        """

        return -5.20e-11 + 2.30e-13 * t + 4.85e-16 * gp - 2.04e-18 * t * gp

    def compute_o3(self, flight: Flight) -> FloatArray:
        """Compute ozone (O3) Pulse-based Average Temperature Response over 20 years (P-ATR20)
        for ozone formation from NOx emissions.
        Uses air temperature and geopotential as input parameters.
        Returns K per segment.
        """

        t = _as_np(flight[self.params.col_air_temperature])
        gp = _as_np(flight[self.params.col_geopotential])

        accf = self.o3_raw_formula(t, gp)
        accf = np.where(
            np.isfinite(accf), np.maximum(accf, 0.0), np.nan
        )  # clamp negatives to 0
        try:
            # Scaling with the version-specific or non-CO2 scaling divisor
            accf /= self._divisor("O3", self.params.scale_o3)

            # convert from K-per-kg(NOx as NO2) to K-per-kg(fuel) with NOx EI
            accf *= _as_np(flight[self.params.col_nox_ei])

            # Final conversion from K-per-kg(fuel) to K per segment
            accf *= _as_np(flight[self.params.col_fuel_burn])

        except KeyError as e:
            raise ACCFStepError(
                f"Unknown ACCF version for O3: {self.params.accf_kwargs['accf_v']}"
            ) from e

        return accf

    # ---- CH4: raw formula & compute ----
    @staticmethod
    def ch4_raw_formula(gp: FloatArray, fin: FloatArray) -> FloatArray:
        """Returns raw (unscaled, unclamped) P-ATR20-CH4 [K/kg(NOx)].

        ``gp`` (geopotential) in m^2 s^-2, ``fin`` (TOA incoming solar) in
        W m^-2. NOx mass is expressed as NO2 (CLIMaCCF states K/kg(NO2)).
        """

        return -9.83e-13 + 1.99e-18 * gp - 6.32e-16 * fin + 6.12e-21 * gp * fin

    def compute_ch4(self, flight: Flight) -> FloatArray:
        """Compute methane (CH4) Pulse-based Average Temperature Response over 20 years (P-ATR20)
        for methane depletion from NOx emissions.
        Uses geopotential and top-of-atmosphere incoming shortwave radiation as input parameters.
        Returns K per segment, CH4 only (PMO is written separately by ``run``).
        """

        gp = _as_np(flight[self.params.col_geopotential])
        fin = _fin_rowwise(
            flight[self.params.col_time],
            flight[self.params.col_latitude],
            self.params.solar_constant,
        )

        accf = self.ch4_raw_formula(gp, fin)
        accf = np.where(
            np.isfinite(accf), np.minimum(accf, 0.0), np.nan
        )  # clamp positives to 0
        try:
            # Scaling with the version-specific or non-CO2 scaling divisor
            accf /= self._divisor("CH4", self.params.scale_ch4)

            # convert from K-per-kg(NOx as NO2) to K-per-kg(fuel) with NOx EI
            accf *= _as_np(flight[self.params.col_nox_ei])

            # Final conversion from K-per-kg(fuel) to K per segment
            accf *= _as_np(flight[self.params.col_fuel_burn])

        except KeyError as e:
            raise ACCFStepError(
                f"Unknown ACCF version for CH4: {self.params.accf_kwargs['accf_v']}"
            ) from e
        return accf

    # ---- H2O: raw formula & compute ----
    @staticmethod
    def h2o_raw_formula(pv: FloatArray) -> FloatArray:
        """Returns raw (unscaled) P-ATR20-H2O [K/kg(fuel)].

        ``pv`` is in SI units (K m^2 kg^-1 s^-1), as pycontrails supplies it.
        The regression (CLIMaCCF; Matthes et al., 2023, Annex A) is defined
        for PV in PVU, so ``pv`` is converted with ``PVU_PER_SI``
        (1 PVU = 1e-6 SI) before it is applied, as CLIMaCCF does
        (see docs/internal/pyneats_units_audit.md, O1).
        """

        pv_pvu = np.abs(pv) * PVU_PER_SI  # [PVU]
        return 4.05e-16 + 1.48e-16 * pv_pvu

    def compute_h2o(self, flight: Flight) -> FloatArray:
        """Compute water vapor (H2O) Pulse-based Average Temperature Response
        over 20 years (P-ATR20) for water vapor emissions.
        Uses potential vorticity as input parameter (SI units;
        ``h2o_raw_formula`` converts it to PVU, see
        docs/internal/pyneats_units_audit.md, O1).
        Returns K per segment.
        """

        pv = _as_np(flight[self.params.col_potential_vorticity])
        accf = self.h2o_raw_formula(pv)
        try:
            # Scaling with the version-specific or non-CO2 scaling divisor
            accf /= self._divisor("H2O", self.params.scale_h2o)

            # Final conversion from K-per-kg(fuel) to K per segment
            accf *= _as_np(flight[self.params.col_fuel_burn])

        except KeyError as e:
            raise ACCFStepError(
                f"Unknown ACCF version for H2O: {self.params.accf_kwargs['accf_v']}"
            ) from e

        return accf

    # ---- pipeline entrypoint ----
    def run(self, flight: FlightWithEmissions) -> FlightWithNonCO2Impact:
        """Compute non-CO2 ATR via the local aCCF regression implementation.

        In-tree reimplementation of the aCCF v1.0A regressions (O3, CH4, H2O),
        useful when CLIMaCCF is unavailable or pinned. Applies a validity mask
        based on air pressure: samples where pressure exceeds
        ``DEFAULT_ACCF_VALIDITY_PRESSURE`` (40000 Pa) are set to NaN, since aCCF
        formulas are only valid at cruise altitudes.

        Args:
            flight: Flight with emissions; required columns are
                ``air_temperature``, ``geopotential``, ``time``, ``latitude``,
                and ``potential_vorticity``.

        Returns:
            ``FlightWithNonCO2Impact`` — flight with ``ATR_20_O3``,
            ``ATR_20_CH4`` and ``ATR_20_H2O`` columns in K per segment
            (P-ATR20 of that segment's emissions; NaN outside validity).
            With ``accf_kwargs["PMO"]`` True (default) it also writes
            ``ATR_20_PMO`` = ``PMO_CH4_RF_RATIO`` (0.29) x ``ATR_20_CH4``
            [K per segment], times the CH4 divisor over the PMO divisor
            under a non-CO2 scaling with a PMO divisor of its own;
            ``ATR_20_CH4`` itself excludes PMO.

        Raises:
            ACCFStepError: If the local regression evaluation fails.
        """
        self._require_cols(
            flight,
            [
                self.params.col_air_temperature,
                self.params.col_geopotential,
                self.params.col_time,
                self.params.col_latitude,
                self.params.col_potential_vorticity,
            ],
        )

        try:
            o3 = self.compute_o3(flight)
            ch4 = self.compute_ch4(flight)
            h2o = self.compute_h2o(flight)

            # Discounting output values from the regression functions on part of the flight
            # that are outside the validity region of aCCFs formulas
            # Create the mask for INVALID rows
            # Condition: Pressure is too high (Altitude too low)
            mask = flight[self.params.col_air_pressure] > DEFAULT_ACCF_VALIDITY_PRESSURE

            o3[mask] = np.nan
            ch4[mask] = np.nan
            h2o[mask] = np.nan

            # Write directly on the flight
            flight["ATR_20_O3"] = o3
            flight["ATR_20_CH4"] = ch4
            flight["ATR_20_H2O"] = h2o
            if self.params.accf_kwargs["PMO"]:
                # Primary-mode ozone, derived from the CH4 aCCF [K per segment]
                flight["ATR_20_PMO"] = PMO_CH4_RF_RATIO * ch4 * self._pmo_factor()

        except Exception as e:
            self.logger.exception("local ACCF evaluation failed")
            raise ACCFStepError(f"local ACCF evaluation failed: {e}") from e

        return FlightWithSegmentATR.from_flight(flight)
