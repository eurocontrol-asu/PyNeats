"""Tests for the non-CO2 scaling of Methods C and D (``RunnerConfig.non_co2_scaling``).

A scaling is one multiplier per method and species. The GWP step applies it:
Method C ``ATR_20_<species> x factor``, Method D ``AGWP_<H>_<species> x factor``.
The climate steps write the model output without scaling.

``"accf_version"`` (default) must give the results of before the factors were
multipliers: Method C divided the aCCF by ``ACCF_V10A_SCALE`` (aCCF step) and by
``RF_BACKWARD_FACTOR`` (GWP step); Method D applied nothing.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest
from pycontrails import Flight

from pyneats.core import non_co2_scaling
from pyneats.core import physics
from pyneats.core.non_co2_scaling import NON_CO2_SCALED_SPECIES
from pyneats.core.non_co2_scaling import non_co2_scaling_factors
from pyneats.core.physics import ACCF_V10A_SCALE
from pyneats.core.physics import CO2_AGWP_COEFF_WM2YR_PER_KG
from pyneats.core.physics import CONVERSION_FACTORS_AGWP_TO_RF
from pyneats.core.physics import CONVERSION_FACTORS_ATR_TO_RF
from pyneats.core.physics import EFFICACY
from pyneats.core.physics import RF_BACKWARD_FACTOR
from pyneats.runners.flight import RunnerConfig
from pyneats.runners.flight import with_non_co2_scaling
from pyneats.steps.climate_functions.local_accf import LocalACCFModel
from pyneats.steps.climate_functions.local_accf import LocalACCFParams
from pyneats.steps.climate_functions.open_airclim import OpenAirClimParams
from pyneats.steps.climate_functions.open_airclim import _agwp_attrs
from pyneats.steps.climate_functions.protocol import ACCFStepError
from pyneats.steps.climate_metrics.gwp import GWPMetrics
from pyneats.steps.climate_metrics.gwp import GWPParams
from pyneats.steps.climate_metrics.protocol import ClimateImpactStepError


LEGACY = "accf_version"
NEW = "scaling_to_baseline_2026"
SPECIES = ("O3", "CH4", "PMO", "H2O")
HORIZONS = (20, 50, 100)
C_FACTORS = {"O3": 0.25, "CH4": 0.05, "PMO": 0.125, "H2O": 2.0}
D_FACTORS = {"O3": 0.8, "CH4": 1.25, "PMO": 2.0, "H2O": 0.5}


@pytest.fixture()
def factors_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the "scaling_to_baseline_2026" scaling test factors."""
    monkeypatch.setitem(non_co2_scaling._FACTORS, NEW, {"C": C_FACTORS, "D": D_FACTORS})


# ---------------------------------------------------------------------------
# Tables (core/physics.py) and resolver
# ---------------------------------------------------------------------------


def test_scaled_species() -> None:
    assert NON_CO2_SCALED_SPECIES == SPECIES


def test_historical_inputs_are_unchanged() -> None:
    """The values the code divided by before the factors were multipliers."""
    assert ACCF_V10A_SCALE == {"O3": 11.0, "CH4": 35.0, "PMO": 35.0, "H2O": 3.0}
    assert RF_BACKWARD_FACTOR == {"O3": 0.508, "CH4": 0.492, "PMO": 0.492, "H2O": 0.52}


@pytest.mark.parametrize(
    ("species", "value"),
    [("O3", 0.178955), ("CH4", 0.058072), ("PMO", 0.058072), ("H2O", 0.641026)],
)
def test_accf_version_method_c_factor(species: str, value: float) -> None:
    """factor = 1 / (aCCF V1.0A scaling x RF backward factor); values as in physics.py."""
    factor = non_co2_scaling_factors(LEGACY, "C")[species]
    assert factor == 1.0 / (ACCF_V10A_SCALE[species] * RF_BACKWARD_FACTOR[species])
    assert factor == pytest.approx(value, abs=5e-7)


def test_accf_version_method_d_factor_is_one() -> None:
    assert non_co2_scaling_factors(LEGACY, "D") == dict.fromkeys(SPECIES, 1.0)


def test_baseline_2026_method_d_factor_is_d_to_lee() -> None:
    assert non_co2_scaling_factors(NEW, "D") == dict(physics._BASELINE_2026_D_TO_LEE)


@pytest.mark.parametrize(
    ("species", "value"),
    [("O3", 0.095461), ("CH4", 0.142626), ("PMO", 0.246231), ("H2O", 2.259372)],
)
def test_baseline_2026_method_c_factor(species: str, value: float) -> None:
    """C* = C x (C to D) x (D to Lee et al.); values as in physics.py."""
    factor = non_co2_scaling_factors(NEW, "C")[species]
    legacy = non_co2_scaling_factors(LEGACY, "C")[species]
    assert factor == pytest.approx(
        legacy
        * physics._BASELINE_2026_C_TO_D[species]
        * physics._BASELINE_2026_D_TO_LEE[species],
        rel=1e-15,
    )
    assert factor == pytest.approx(value, abs=5e-7)


def test_baseline_2026_method_c_equals_previous_divisor() -> None:
    """Same number as the divisor table this scaling used before (1 / divisor)."""
    for sp in SPECIES:
        divisor = (ACCF_V10A_SCALE[sp] * RF_BACKWARD_FACTOR[sp]) / (
            physics._BASELINE_2026_C_TO_D[sp] * physics._BASELINE_2026_D_TO_LEE[sp]
        )
        assert non_co2_scaling_factors(NEW, "C")[sp] == pytest.approx(
            1.0 / divisor, rel=1e-15
        )


def test_unknown_scaling_raises() -> None:
    with pytest.raises(ValueError, match="Unknown non-CO2 scaling"):
        non_co2_scaling_factors("V1.0B", "C")


@pytest.mark.parametrize("method", ["C", "D"])
@pytest.mark.parametrize("missing", SPECIES)
def test_missing_factor_raises(
    monkeypatch: pytest.MonkeyPatch, method: str, missing: str
) -> None:
    table = {sp: 1.0 for sp in SPECIES if sp != missing}
    monkeypatch.setitem(non_co2_scaling._FACTORS, NEW, {"C": table, "D": table})
    with pytest.raises(
        ValueError, match=rf"no Method {method} factor for \['{missing}'\]"
    ):
        non_co2_scaling_factors(NEW, method)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf")])
def test_non_positive_factor_raises(
    monkeypatch: pytest.MonkeyPatch, bad: float
) -> None:
    monkeypatch.setitem(
        non_co2_scaling._FACTORS, NEW, {"C": {**C_FACTORS, "O3": bad}, "D": D_FACTORS}
    )
    with pytest.raises(ValueError, match="must be positive"):
        non_co2_scaling_factors(NEW, "C")


def test_every_scaling_resolves_for_both_methods() -> None:
    assert set(non_co2_scaling._FACTORS) == {LEGACY, NEW}
    for scaling in non_co2_scaling._FACTORS:
        for method in ("C", "D"):
            factors = non_co2_scaling_factors(scaling, method)  # type: ignore[arg-type]
            assert set(factors) == set(SPECIES)


# ---------------------------------------------------------------------------
# Climate steps write the model output without scaling
# ---------------------------------------------------------------------------


def _model(**params: object) -> LocalACCFModel:
    m = LocalACCFModel.__new__(LocalACCFModel)
    m.params = LocalACCFParams(**params)  # type: ignore[arg-type]
    m.logger = MagicMock()
    return m


def _flight(n: int = 3) -> Flight:
    df = pd.DataFrame(
        {
            "longitude": np.linspace(0.0, 1.0, n),
            "latitude": np.full(n, 45.0),
            "altitude": np.full(n, 11000.0),
            "time": pd.date_range("2025-07-09 12:00", periods=n, freq="1min"),
            "air_temperature": np.full(n, 220.0),
            "geopotential": np.full(n, 105000.0),
            "potential_vorticity": np.full(n, 2e-6),
            "nox_ei": np.full(n, 0.015),
            "fuel_burn": np.full(n, 40.0),
        }
    )
    return Flight(df)


def test_local_accf_writes_the_regression_without_scaling() -> None:
    """K per segment = regression x NOx EI x fuel burn (H2O: x fuel burn)."""
    flight = _flight()
    m = _model()
    t, gp = np.full(3, 220.0), np.full(3, 105000.0)
    o3 = np.maximum(m.o3_raw_formula(t, gp), 0.0) * 0.015 * 40.0
    h2o = m.h2o_raw_formula(np.full(3, 2e-6)) * 40.0
    assert np.all(o3 > 0.0)
    np.testing.assert_allclose(m.compute_o3(flight), o3, rtol=1e-15, atol=0.0)
    np.testing.assert_allclose(m.compute_h2o(flight), h2o, rtol=1e-15, atol=0.0)
    ch4 = m.compute_ch4(flight)
    assert np.all(ch4 < 0.0)
    # CH4 regression value x NOx EI x fuel burn, back to the regression
    per_kg_nox = ch4 / (0.015 * 40.0)
    assert np.all(per_kg_nox > -1e-11) and np.all(per_kg_nox < -1e-14)


def test_climate_steps_have_no_scaling_param() -> None:
    for params_cls in (LocalACCFParams, OpenAirClimParams):
        assert "non_co2_scaling" not in params_cls.__dataclass_fields__
    for name in ("scale_o3", "scale_ch4", "scale_h2o"):
        assert name not in LocalACCFParams.__dataclass_fields__
    assert "rf_backward_factor" not in GWPParams.__dataclass_fields__


_RESULTS = {
    h: {
        "O3": 1e-14 * h,
        "CH4": -2e-14 * h,
        "PMO": -6e-15 * h,
        "H2O": 3e-15 * h,
        "cont": 5e-14 * h,
    }
    for h in HORIZONS
}


def test_agwp_attrs_are_the_openairclim_output() -> None:
    attrs = _agwp_attrs(_RESULTS, HORIZONS)
    for h, by_sp in _RESULTS.items():
        for sp in SPECIES:
            assert attrs[f"AGWP_{h}_{sp}"] == by_sp[sp]
        assert attrs[f"AGWP_{h}_CONT"] == by_sp["cont"]


def test_agwp_attrs_follow_horizons() -> None:
    attrs = _agwp_attrs(_RESULTS, (20,))
    assert set(attrs) == {f"AGWP_20_{sp}" for sp in (*SPECIES, "CONT")}


# ---------------------------------------------------------------------------
# GWP step: Method C, ATR x factor
# ---------------------------------------------------------------------------

ATR_RAW_K = {"O3": 3.3e-10, "CH4": -7.0e-10, "PMO": -2.03e-10, "H2O": 9.0e-12}


def _gwp(scaling: str = LEGACY) -> GWPMetrics:
    m = GWPMetrics.__new__(GWPMetrics)
    m.params = GWPParams(non_co2_scaling=scaling)
    m.logger = MagicMock()
    return m


def _old_method_c_eagwp(species: str, atr_raw: float, h: int) -> float:
    """EAGWP as computed before: aCCF / ACCF scale, then / RF backward in gwp."""
    atr = atr_raw / ACCF_V10A_SCALE[species]
    k = (
        CONVERSION_FACTORS_AGWP_TO_RF[h][species]
        / CONVERSION_FACTORS_ATR_TO_RF[20][species]
    )
    return k / RF_BACKWARD_FACTOR[species] * EFFICACY[species] ** 2 * atr


@pytest.mark.parametrize("species", SPECIES)
def test_gwp_c_accf_version_reproduces_previous_chain(species: str) -> None:
    """Default scaling: same EAGWP as the two historical divisions (to rounding)."""
    got = _gwp()._eagwp_spec_Wm2yr(species, ATR_RAW_K[species])
    for h in HORIZONS:
        assert got[h] == pytest.approx(
            _old_method_c_eagwp(species, ATR_RAW_K[species], h), rel=1e-14, abs=0.0
        )


@pytest.mark.parametrize("species", SPECIES)
def test_gwp_c_factor_replaces_the_previous_one(
    factors_set: None, species: str
) -> None:
    """Another scaling: EAGWP in the ratio of the factors, nothing on top."""
    legacy = _gwp()._eagwp_spec_Wm2yr(species, ATR_RAW_K[species])
    new = _gwp(NEW)._eagwp_spec_Wm2yr(species, ATR_RAW_K[species])
    ratio = C_FACTORS[species] / non_co2_scaling_factors(LEGACY, "C")[species]
    for h in HORIZONS:
        assert new[h] == pytest.approx(legacy[h] * ratio, rel=1e-14, abs=0.0)


def test_gwp_c_segment_sum_then_factor() -> None:
    """Sum of unscaled segments x factor = sum of segments scaled one by one."""
    rng = np.random.default_rng(0)
    seg = rng.uniform(1e-13, 5e-12, 400)
    old = _old_method_c_eagwp("O3", 1.0, 100) * float(np.sum(seg / 1.0))
    got = _gwp()._eagwp_spec_Wm2yr("O3", float(seg.sum()))[100]
    assert got == pytest.approx(old, rel=1e-13, abs=0.0)


# ---------------------------------------------------------------------------
# GWP step: Method D, AGWP x factor
# ---------------------------------------------------------------------------


def _global_flight() -> SimpleNamespace:
    return SimpleNamespace(attrs=_agwp_attrs(_RESULTS, HORIZONS))


def _by_species(
    results: list[dict[str, object]],
) -> dict[str, dict[int, dict[str, float]]]:
    return {
        e["species"]: {v["horizon"]: v for v in e["value"]}  # type: ignore[index,union-attr,misc]
        for e in results
    }


def test_gwp_d_accf_version_is_the_openairclim_agwp() -> None:
    """Default scaling (factor 1): AGWP x efficacy, as before."""
    out = _by_species(_gwp()._compute_from_global_agwp(_global_flight()))  # type: ignore[arg-type]
    for h in HORIZONS:
        r = _RESULTS[h]
        assert out["O3"][h]["EAGWP_Wm2yr"] == r["O3"] * EFFICACY["O3"]
        assert out["H2O"][h]["EAGWP_Wm2yr"] == r["H2O"] * EFFICACY["H2O"]
        assert out["CH4"][h]["EAGWP_Wm2yr"] == (
            r["CH4"] * EFFICACY["CH4"] + r["PMO"] * EFFICACY["PMO"]
        )
        assert out["Contrails"][h]["EAGWP_Wm2yr"] == r["cont"] * EFFICACY["Contrails"]


def test_gwp_d_factor_applies_to_species_not_contrails(factors_set: None) -> None:
    out = _by_species(_gwp(NEW)._compute_from_global_agwp(_global_flight()))  # type: ignore[arg-type]
    for h in HORIZONS:
        r = _RESULTS[h]
        for sp in ("O3", "H2O"):
            assert out[sp][h]["EAGWP_Wm2yr"] == pytest.approx(
                r[sp] * D_FACTORS[sp] * EFFICACY[sp], rel=1e-14, abs=0.0
            )
        ch4 = (
            r["CH4"] * D_FACTORS["CH4"] * EFFICACY["CH4"]
            + r["PMO"] * D_FACTORS["PMO"] * EFFICACY["PMO"]
        )
        assert out["CH4"][h]["EAGWP_Wm2yr"] == pytest.approx(ch4, rel=1e-14, abs=0.0)
        assert out["CH4"][h]["CO2eq_kg"] == pytest.approx(
            ch4 / CO2_AGWP_COEFF_WM2YR_PER_KG[h], rel=1e-14, abs=0.0
        )
        assert out["Contrails"][h]["EAGWP_Wm2yr"] == r["cont"] * EFFICACY["Contrails"]


# ---------------------------------------------------------------------------
# GWP params: an unknown or incomplete scaling stops at construction
# ---------------------------------------------------------------------------


def test_gwp_params_reject_unknown_scaling() -> None:
    with pytest.raises(ClimateImpactStepError, match="Unknown non-CO2 scaling"):
        GWPParams(non_co2_scaling="V1.0B")


@pytest.mark.parametrize("method", ["C", "D"])
@pytest.mark.parametrize("missing", ["CH4", "PMO"])
def test_gwp_params_reject_missing_factor(
    monkeypatch: pytest.MonkeyPatch, method: str, missing: str
) -> None:
    """A species without a factor must not fall back to 1.0."""
    tables = {"C": dict(C_FACTORS), "D": dict(D_FACTORS)}
    del tables[method][missing]
    monkeypatch.setitem(non_co2_scaling._FACTORS, NEW, tables)
    with pytest.raises(ClimateImpactStepError, match=missing):
        GWPParams(non_co2_scaling=NEW)


# ---------------------------------------------------------------------------
# Runner config
# ---------------------------------------------------------------------------


def test_accf_v10_is_rejected() -> None:
    """aCCF V1.0 was removed: only V1.0A is implemented."""
    with pytest.raises(ACCFStepError, match=r"Unknown ACCF version 'V1\.0';"):
        LocalACCFParams(accf_kwargs={"accf_v": "V1.0", "PMO": True})


def test_climaccf_backend_is_not_registered() -> None:
    """The "accf" (CLIMaCCF) backend was removed."""
    from pyneats.core.steps_registry import known
    from pyneats.steps.climate_functions.protocol import NonCO2Model

    names = set(known(NonCO2Model))  # type: ignore[type-abstract]
    assert "accf" not in names
    assert {"local_accf", "open_airclim"} <= names


def test_runner_config_default_is_accf_version() -> None:
    assert RunnerConfig().non_co2_scaling == "accf_version"


@pytest.mark.parametrize("non_co2_model", ["local_accf", "open_airclim"])
@pytest.mark.parametrize("scaling", [LEGACY, NEW])
def test_with_non_co2_scaling_sets_the_gwp_step_only(
    non_co2_model: str, scaling: str
) -> None:
    given = {"non_co2_model": {"accf_kwargs": {"accf_v": "V1.0A", "PMO": False}}}
    cfg = RunnerConfig(
        params=given, non_co2_model=non_co2_model, non_co2_scaling=scaling
    )
    out = with_non_co2_scaling(cfg)
    assert out.params["climate_impact"]["non_co2_scaling"] == scaling
    assert "non_co2_scaling" not in out.params["non_co2_model"]
    # the caller's params are not changed
    assert given == {
        "non_co2_model": {"accf_kwargs": {"accf_v": "V1.0A", "PMO": False}}
    }
    assert cfg.params is given


def test_with_non_co2_scaling_rejects_conflicting_step_param() -> None:
    cfg = RunnerConfig(params={"climate_impact": {"non_co2_scaling": NEW}})
    with pytest.raises(ValueError, match="differs from non_co2_scaling"):
        with_non_co2_scaling(cfg)


def test_with_non_co2_scaling_rejects_unknown_scaling() -> None:
    with pytest.raises(ValueError, match="Unknown non-CO2 scaling"):
        with_non_co2_scaling(RunnerConfig(non_co2_scaling="V1.0B"))


def test_with_non_co2_scaling_fails_at_start_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tables = {"C": {k: v for k, v in C_FACTORS.items() if k != "O3"}, "D": D_FACTORS}
    monkeypatch.setitem(non_co2_scaling._FACTORS, NEW, tables)
    with pytest.raises(ClimateImpactStepError, match="no Method C factor"):
        with_non_co2_scaling(RunnerConfig(non_co2_scaling=NEW))


def test_fleet_meta_data_reports_scaling() -> None:
    pytest.importorskip("pyBADA", reason="pyBADA required")
    from pyneats.runners.fleet import FleetRunner

    runner = FleetRunner.__new__(FleetRunner)
    runner.cfg = RunnerConfig()
    assert runner._fleet_meta_data()["non_co2_scaling"] == "accf_version"
