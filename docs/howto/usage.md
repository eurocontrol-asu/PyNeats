# Usage Guide

## Parse Trajectories

### From JSON (NEATS format)

Convert raw NEATS JSON records into a list of DataFrames ready for the pipeline:

```python
from pyneats.steps.parsing.neats_io import neats_json_to_flights

flights_df = neats_json_to_flights(flights=raw_json_list, model_type="CTFM")
```

If the same flight is spread across multiple sources (e.g. primary + secondary data), merge them with `concat_neats_flight`:

```python
from pyneats.steps.parsing.neats_io import concat_neats_flight

combined_df = concat_neats_flight(dfs=[primary_df, secondary_df])
```

Filter by flight ID or airport pair:

```python
from pyneats.steps.parsing.neats_io import select_json_flights

filtered = select_json_flights(
    flights=raw_json_list,
    flight_id="FLIGHT001",
    adep="EGLL",
    ades=None,
)
```

### From a DataFrame

If your flight data is already in a single pandas DataFrame with mixed flights, split it into per-flight DataFrames:

```python
from pyneats.steps.parsing.neats_io import split_df_into_flights

per_flight_dfs = split_df_into_flights(df=my_dataframe, attr_columns=["flight_id", "aircraft_type"])
```

Then run the fleet example:

```bash
uv run python examples/fleet_computation_from_dataframe.py \
  --weather-path /path/to/weather/zarr \
  --bada-path /path/to/bada/data \
  --njobs 4
```

See [fleet_computation_from_dataframe.py](https://github.com/eurocontrol-asu/PyNeats/blob/main/examples/fleet_computation_from_dataframe.py) for the full example.

## Build a Weather Cache

PyNeats supports two weather backends:

| Backend | Source | Class |
| --- | --- | --- |
| **DWD ICON** | NWP model (operational) | `DWDFactory` |
| **ERA5** | Reanalysis (historical) | `ERA5Factory` |

### DWD ICON (recommended for operational use)

Pre-cache DWD ICON weather data for faster pipeline runs:

```bash
uv run python examples/weather_cache.py \
  --dwd-path /path/to/dwd/icon/data \
  --zarr-path /path/to/output/zarr \
  --date 2025-07-09 \
  --hour 0
```

This converts DWD ICON data into Zarr stores in `--zarr-path`: `icon_met.zarr` and `icon_rad.zarr`, plus `icon_wind.zarr` with `--include-wind`.

To load the cache programmatically, use `get_weather_from_zarr`:

```python
from pyneats.steps.weather.weather_store import get_weather_from_zarr, ZarrPaths

weather = get_weather_from_zarr(
    zp=ZarrPaths(
        met_store="/path/to/output/zarr/icon_met.zarr",
        rad_store="/path/to/output/zarr/icon_rad.zarr",
        wind_store=None,  # "/path/to/output/zarr/icon_wind.zarr" if built with --include-wind; None uses the met store
    ),
    t0="2025-07-09T00:00:00",
    t1="2025-07-09T23:59:59",
    chunks=None,
)
```

!!! tip "Cache troubleshooting"

    If you encounter stale or corrupted data, clear the in-memory dataset cache:

    ```python
    from pyneats.steps.weather.weather_store import clear_dataset_cache
    clear_dataset_cache()
    ```

## Choose a Runner

PyNeats provides different runners depending on the flight type:

| Runner | Use case |
| --- | --- |
| `FlightRunnerLargeEmitter` | Single large-emitter flight (Method C) |
| `FleetRunnerLargeEmitter` | Fleet of large emitters with parallelisation |
| `FlightRunnerSmallEmitter` | Single small-emitter flight (Method D) |
| `FleetRunnerSmallEmitter` | Fleet of small emitters |
| `FleetRunnerPerformanceOnly` | Fleet performance (fuel flow, aircraft mass, true airspeed, engine efficiency) — skips emissions and climate metrics |

### Large emitters (Method C — fleet)

```python
from pyneats.runners.fleet import FleetRunnerParams
from pyneats.runners.large_emitter import FleetRunnerLargeEmitter
from pyneats.steps.weather.weather_store import ZarrPaths

params = FleetRunnerParams(
    trajectory_json_filepath="flights.json",
    zarr_paths=ZarrPaths(met_store="met.zarr", rad_store="rad.zarr"),
    bada_path="/path/to/bada",
    njobs=4,
)
runner = FleetRunnerLargeEmitter(params)
runner.eval()            # runs the pipeline and populates runner.results
```

### Small emitters (Method D — fleet)

Small emitters use OpenAirClim, which requires a temporary directory for its
file I/O. Use `SmallFleetRunnerParams` (a `FleetRunnerParams` subclass with
the additional `tmp_base_dir_path` field). The runner creates the directory if
it is missing and stops at start-up if it cannot write to it:

```python
from pyneats.runners.small_emitter import (
    FleetRunnerSmallEmitter,
    SmallFleetRunnerParams,
)
from pyneats.steps.weather.weather_store import ZarrPaths

params = SmallFleetRunnerParams(
    trajectory_json_filepath="flights.json",
    zarr_paths=ZarrPaths(met_store="met.zarr", rad_store="rad.zarr"),
    bada_path="/path/to/bada",
    tmp_base_dir_path="/tmp/pyneats_openairclim",
    njobs=4,
)
runner = FleetRunnerSmallEmitter(params)
runner.eval()
```

### Non-CO2 scaling

Both fleet runners and both single-flight runners take the non-CO2 scaling
from `non_co2_scaling`. A scaling is one multiplier per method and species
(O3, CH4, PMO, H2O), applied in the climate metrics step to the Method C ATR
and to the Method D AGWP. The default `"accf_version"` is the scaling used
before 2026. To use the 2026 scaling for Methods C and D:

```python
params = FleetRunnerParams(..., non_co2_scaling="scaling_to_baseline_2026")
```

The factors and their derivation are in `pyneats/core/physics.py` (see also
the [MRV specification](../explanation/mrv-specification.md), section 3.6).
Set the scaling on the runner config only, not in
`params["climate_impact"]`. The value is written
to `results["fleet_meta_data"]["non_co2_scaling"]`.

### Single flight (debugging / notebooks)

`FlightRunnerLargeEmitter` and `FlightRunnerSmallEmitter` process one flight
at a time — useful for prototyping, profiling a specific step, or reproducing
a failure found in a fleet run. Unlike fleet runners, they take a weather
provider and a trajectory DataFrame directly, with an optional `RunnerConfig`
to override default step names:

```python
from datetime import datetime

from pyneats.runners.flight import RunnerConfig
from pyneats.runners.large_emitter import FlightRunnerLargeEmitter
from pyneats.steps.weather.weather_factory import DWDFactory, WeatherFactoryParams

factory = DWDFactory(WeatherFactoryParams(data_dir="/path/to/dwd/icon/data"))
weather = factory(datetime(2025, 7, 9), hour=0)   # DWD ICON run of 2025-07-09 00 UTC
cfg = RunnerConfig(trajectory_parser="adsb")   # swap to OpenSky parser

runner = FlightRunnerLargeEmitter(
    weather=weather,
    source=flight_df,
    cfg=cfg,
    bada_path="/path/to/bada",
)
runner.eval()
```

## Check the BADA Model and Engine of an Aircraft

`resolve_aircraft` tells, without running a flight, which BADA model the
performance step uses and which engine UID goes to pycontrails for the
emissions. The performance step uses the same mapping chain and the same
BADA4/BADA3 rule. It raises `FileNotFoundError` when the BADA4 or BADA3
directory under `bada_path` does not exist, and `KeyError` when the type
cannot be resolved.

```python
from pyneats.steps.performance import resolve_aircraft

r = resolve_aircraft("A320", series=None, engine_uid=None, bada_path="/path/to/bada")
# ResolvedAircraft(bada_version='BADA4', bada_release='4.2.1',
#     bada_model='A320-214', bada_engine='CFM56-5B4/P SAC',
#     bada_engine_uid='3CM026', n_engine=2, aircraft_type='A320',
#     emissions_engine_uid='1IA001',
#     emissions_engine_source='MRR conservative',
#     emissions_engine_uid_used='1IA001')
```

`emissions_engine_source` is `"operator"` (the declared `engine_uid`),
`"MRR conservative"` (the engine of `MRR_conservative_mapping.csv` for the
type, when no engine is declared) or `"ECTL mapping row"` (the engine of the
mapping row, when the type is not in `MRR_conservative_mapping.csv`). The
emissions engine can differ from the engine of the BADA model. Golden flight
EAF2143 (A320, no engine declared) flies the BADA4 A320-214 model (CFM56-5B4/P,
`3CM026`), and its emissions use the MRR conservative engine `1IA001`: total NOx
51.9 kg, against 30.3 kg with the pycontrails default engine for the A320.

`emissions_engine_uid_used` is the engine pycontrails computes the emissions
with (`engine_uid_used` in the flight attributes). It is `emissions_engine_uid`,
or its latest successor when the ICAO EDB marks that UID as superseded (for
example `01P21GE217` → `07P27GE240`, GE90-115B), and `None` when the UID is not
in the EDB; pycontrails then uses constant emission indices.

PyNeats computes nvPM with the MEEM2 workflow of pycontrails (`use_meem = True`
in `DEFAULT_EMISSIONS_KWARGS`; `nvpm_data_source` is then `"ICAO EDB (MEEM2)"`).
pycontrails estimates nvPM with SCOPE11 (from the smoke numbers) for an engine
without nvPM data in the ICAO EDB. SCOPE11 needs the bypass ratio, which EDB
v32 does not give for PW4098 (`5PW076`) and JT9D (`8PW086`, `8PW087`,
`8PW088`; e.g. the MRR conservative engine of B741 and B74S): nvPM would then
be NaN at every point and CoCiP would give no contrail. For such a flight the
emissions step logs a warning and uses the pycontrails constant nvPM emission
indices (0.088 g/kg fuel, 10^15 particles/kg fuel, with the ICAO Annex 16 fuel
correction); `nvpm_data_source` records the fallback.

`force_bada3=True` gives the BADA3 model of the BADA3 retry (when the BADA4
attempt of a flight fails); the engine UID and the number of engines do not
change. When the AO provides fuel flow, engine efficiency and aircraft mass,
no BADA calculation is made, and `n_engine` in the output is read from the
BADA file instead of the mapping.

## Read the Output

After `eval()`, `FleetRunnerLargeEmitter` and `FleetRunnerSmallEmitter` put
their results on `runner.results`, a dict with two keys:

```python
runner.results["fleet_meta_data"]    # dict: tool versions
runner.results["flight_results"]     # list[dict]: one entry per input flight (a multi-engine flight can give more)

for flight_result in runner.results["flight_results"]:
    print(flight_result)
```

Each entry in `flight_results` is a successful result (the
`Flight.attrs["climate_impact"]` payload), a zero result for a low-altitude
flight, or an error record for a flight that failed at some step. The pipeline
does not crash on per-flight failures — it collects them so partial results
remain usable. Successful results come first, then low-altitude zero results,
then error records, so the list is not in input order.

`FleetRunnerPerformanceOnly` uses the same two keys, but each successful entry
holds `flight_information` and `performance` (trajectory vectors) instead of
climate metrics, and a low-altitude flight is an ordinary error record.
Each engine copy of a multi-engine flight gives its own entry (`flight_id`
`"<flight_id>__eng<i>"`). Successful entries come first, then error records.

The single-flight runners (`FlightRunnerLargeEmitter`,
`FlightRunnerSmallEmitter`) have no `results` attribute. After `eval()`, the
same payload as a successful fleet entry is in
`runner.flight_with_climate_impact.attrs["climate_impact"]`.

See [reference/output-format.md](../reference/output-format.md) for the full
output schema.
