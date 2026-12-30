# 05 -- Script Generation, Execution, and Validation

Execution skeleton, multi-source timing, validation, and verified CASA 6.7 pitfalls (`SIM4`--`SIM8`).

## Execution & validation algorithm

```
X1  Write a single self-contained Python script (e.g., ./simulate_ms.py or inside user workdir) that:
      - Removes any stale output MS/componentlist at target path before running.
      - Runs Stages 1--5 in order (MS frame -> sky model -> predict -> noise/corruptions).
      - Prints row count, SPW/field/scan summary, and median |DATA| after Stage 3 and Stage 5.
X2  Run the script in the CASA environment:
      - Installed as a plugin: use the plugin CASA Python interpreter injected into session context by
        radio-analyst (e.g. ~/.claude/plugins/data/.../bin/python, via run-step.sh if provided --
        do NOT call bare system python3, which lacks casatools/casatasks).
      - Inside a repo clone: pixi run python <script_path>.
      - If execution fails -> read stderr, fix the script, and re-run (do not fabricate output).
X3  Validate the generated MS (Stage 6):
      - Call ms_observation_info, ms_field_list, ms_spectral_window_list, ms_correlator_config,
        ms_scan_list, ms_scan_intent_summary, ms_antenna_list, ms_baseline_lengths.
      - Confirm: non-zero rows, expected antenna count & baseline range, expected SPW/channel/pol/dump-time
        settings, expected field directions (none stuck at 0,0), and populated scan intents.
X4  Report to the user:
      - Output MS path, script path, on-disk size, antenna/SPW/field/scan/row counts, and validation status.
```

## Self-contained script skeleton

Adapt telescope config, feed/Stokes basis, sky model, schedule, and corruptions from `02`--`04`:

```python
"""Simulate a CASA Measurement Set via casatools.simulator."""

import os
import shutil
import numpy as np
from casatools import componentlist, ctsys, measures, simulator, table

# --- Parameters ---
MS_PATH = "./sim_vla_lband.ms"
CL_PATH = "./sim_vla_lband.cl"
CONFIG_FILE = os.path.join(ctsys.resolve("alma/simmos"), "vla.c.cfg")
TELESCOPE = "VLA"
FEED_MODE = "perfect R L"   # "perfect X Y" for MeerKAT
STOKES = "RR LL"            # "XX YY" for MeerKAT; 4-product string for full-pol
FREQ_START = "1.5GHz"
DELTA_FREQ = "1MHz"
N_CHAN = 64
T_INT = "10s"
REF_EPOCH = "2026/01/01/00:00:00"
NOISE_SIGMA = "0.1Jy"

def _normalize_coordsys(raw: str) -> str:
    tag = raw.strip().split()[0].upper()
    if tag in ("XYZ", "GLOBAL", "ITRF"):
        return "global"
    if tag.startswith("LOC"):
        return "local"
    if tag.startswith("LONG"):
        return "longlat"
    raise ValueError(f"Unsupported coordsys: {raw!r}")

def load_antenna_config(filepath: str) -> dict:
    x, y, z, diam, names = [], [], [], [], []
    coordsys, observatory = "global", TELESCOPE
    with open(filepath) as f:
        for line in f:
            s = line.strip()
            if s.startswith("#") and "=" in s:
                key, val = s.lstrip("#").split("=", 1)
                key = key.strip().lower()
                if key == "observatory":
                    observatory = val.strip()
                elif key == "coordsys":
                    coordsys = _normalize_coordsys(val)
            elif s and not s.startswith("#"):
                p = s.split()
                x.append(float(p[0])); y.append(float(p[1])); z.append(float(p[2]))
                diam.append(float(p[3]))
                names.append(p[4] if len(p) > 4 else f"A{len(names):02d}")
    return {"x": x, "y": y, "z": z, "diam": diam, "names": names,
            "coordsys": coordsys, "observatory": observatory}

for p in (MS_PATH, CL_PATH):
    if os.path.exists(p):
        shutil.rmtree(p)

# --- Stage 1: MS frame (use sm.open ONLY here) ---
cfg = load_antenna_config(CONFIG_FILE)
sm, me = simulator(), measures()
sm.open(ms=MS_PATH)
sm.setconfig(
    telescopename=TELESCOPE,
    x=cfg["x"], y=cfg["y"], z=cfg["z"],
    dishdiameter=cfg["diam"],
    mount=["ALT-AZ"] * len(cfg["x"]),
    antname=cfg["names"],
    coordsystem=cfg["coordsys"],
    referencelocation=me.observatory(cfg["observatory"]),
)
sm.setfeed(mode=FEED_MODE, pol=[""])
sm.setspwindow(
    spwname="spw0", freq=FREQ_START, deltafreq=DELTA_FREQ,
    freqresolution=DELTA_FREQ, nchannels=N_CHAN, stokes=STOKES,
)
sm.setfield(sourcename="3C286", sourcedirection=me.direction("J2000", "13h31m08.3s", "+30d30m33s"))
sm.setlimits(shadowlimit=0.001, elevationlimit="8deg")
sm.setauto(autocorrwt=0.0)
sm.settimes(integrationtime=T_INT, usehourangle=True, referencetime=me.epoch("UTC", REF_EPOCH))
sm.observe(
    sourcename="3C286", spwname="spw0",
    starttime="-0.5h", stoptime="+0.5h",
    state_obs_mode="CALIBRATE_FLUX#ON_SOURCE,CALIBRATE_BANDPASS#ON_SOURCE",
)
sm.close()

# --- Stage 2: Sky model ---
cl = componentlist()
cl.addcomponent(
    dir="J2000 13h31m08.3s +30d30m33s",
    flux=14.9, fluxunit="Jy", freq=FREQ_START,
    shape="point", spectrumtype="spectral index", index=-0.46,
)
cl.rename(CL_PATH)
cl.close()

# --- Stage 3: Predict visibilities (sm.openfromms; writes DATA directly) ---
sm.openfromms(MS_PATH)
sm.predict(imagename="", complist=CL_PATH)
sm.close()
# Do NOT copy MODEL_DATA -> DATA after sm.predict (only after ft or tclean).

# --- Stages 4-5: Thermal noise & optional corruptions ---
sm.openfromms(MS_PATH)
sm.setnoise(mode="simplenoise", simplenoise=NOISE_SIGMA)
sm.corrupt()
sm.close()

# --- Quick check (per DATA_DESC_ID; safe on variable-shape multi-SPW MSs) ---
tb = table()
tb.open(MS_PATH)
try:
    n_rows = tb.nrows()
    amps = []
    ddids = sorted(set(int(x) for x in tb.getcol("DATA_DESC_ID"))) if n_rows > 0 else []
    for ddid in ddids:
        sub = tb.query(f"DATA_DESC_ID == {ddid}")
        try:
            if sub.nrows() > 0:
                amps.append(np.abs(sub.getcol("DATA")).ravel())
        finally:
            sub.close()
finally:
    tb.close()
med_amp = float(np.median(np.concatenate(amps))) if amps else 0.0
print(f"Created {MS_PATH}: {n_rows} rows, median |DATA| = {med_amp:.4f} Jy")
```

## Multi-source scheduling (`RA separation > 1 h`)

`sm.settimes(usehourangle=True, ...)` interprets **every** `sm.observe()` `starttime`/`stoptime` relative to the **first** source's transit. If a flux calibrator (`3C286`, `RA 13.5 h`) and a target (`RA 02.0 h`) are in the same MS, `usehourangle=True` puts the second source below the horizon.

Fix: use `usehourangle=False` with `referencetime` at `00:00:00 UTC` and compute each source's UTC transit time from the observatory longitude:

```python
import astropy.units as u
from astropy.coordinates import EarthLocation
from astropy.time import Time

def utc_transit_hours(ra_deg: float, obs_lon_deg: float, ref_iso: str) -> float:
    """Hours after ref_iso UTC when ra_deg transits at obs_lon_deg."""
    t0 = Time(ref_iso, scale="utc")
    loc = EarthLocation(lon=obs_lon_deg * u.deg, lat=0 * u.deg)
    lst0_deg = t0.sidereal_time("mean", longitude=loc.lon).deg
    return ((ra_deg - lst0_deg) % 360.0) / 15.0 * (23.9344696 / 24.0)

# Example: observe each source within +/- 0.1 h of its own transit, sorted chronologically
# sm.settimes(integrationtime=T_INT, usehourangle=False, referencetime=me.epoch("UTC", "2026/01/01/00:00:00"))
# scans = sorted([
#     (utc_transit_hours(202.7846, -107.6184, "2026-01-01T00:00:00"), "3C286", "CALIBRATE_FLUX#ON_SOURCE"),
#     (utc_transit_hours(30.0000, -107.6184, "2026-01-01T00:00:00"), "TARGET", "OBSERVE_TARGET#ON_SOURCE"),
# ])
# for t_tr, name, obs_mode in scans:
#     sm.observe(sourcename=name, spwname="spw0",
#                starttime=f"{t_tr - 0.1:.4f}h", stoptime=f"{t_tr + 0.1:.4f}h",
#                state_obs_mode=obs_mode)
```

## Verified CASA 6.7 pitfalls & invariants

| Pitfall | Failure mode | Invariant / fix |
|---|---|---|
| `sm.open(ms=msname)` after Stage 1 | Silently **wipes** the existing MS | Use `sm.open` ONLY in Stage 1; use `sm.openfromms(msname)` for predict and corrupt. |
| Copying `MODEL_DATA -> DATA` after `sm.predict` | **Destroys** predicted visibilities (replaces `DATA` with `1+0j`) | `sm.predict` writes `DATA` directly. Copy `MODEL_DATA -> DATA` **only** after `ft(..., usescratch=True)` or `tclean(..., savemodel="modelcolumn")`. |
| `casatools.casadata.datapath` | `AttributeError` in CASA 6.7 | Use `casatools.ctsys.resolve("alma/simmos")`. |
| Passing raw `# coordsys=` (`XYZ`, `LOC (...)`) to `sm.setconfig` | Rejected by `sm.setconfig` | Map `XYZ -> "global"`, `LOC* -> "local"`, `LONG* -> "longlat"`. |
| Hardcoding `perfect R L` for MeerKAT | Wrong feed basis vs `XX YY` | VLA/uGMRT: `"perfect R L"` + `RR/LL`; MeerKAT: `"perfect X Y"` + `XX/YY`. |
| Bare floats in `sm.setnoise(mode="tsys-atm", pwv=5.0)` | Interpreted as `5000 mm` -> returns `False` (`SEVERE`) | Always pass quantity strings: `pwv="5.0mm"`, `altitude="2124.0m"`. |
| Calling `sm.setbandpass(...)` | Disabled in CASA 6.7 (`SEVERE`, returns `False`) | Inject antenna/channel complex bandpass directly on `DATA` via `casatools.table`. |
| `me.observatory("uGMRT")` or bare floats in `me.position(...)` | `me.observatory("uGMRT")` returns `False`; bare floats in `me.position` silently return `(0, +90 deg, 1e-6 m)` | Use `me.observatory("GMRT")` for uGMRT; always pass quantity strings to `me.position("WGS84", f"{lon}deg", f"{lat}deg", f"{alt}m")` or `me.position("ITRF", f"{x}m", f"{y}m", f"{z}m")`. |
| Omitting `sm.setauto(autocorrwt=0.0)` / `sm.setlimits(...)` | Writes unwanted `WEIGHT=1` autocorrelations and drops elevation/shadow cutoffs | Always call `sm.setlimits(shadowlimit=0.001, elevationlimit="8deg")` and `sm.setauto(autocorrwt=0.0)` in Stage 1 before `sm.settimes`. |
| `usehourangle=True` with RAs `> 1 h` apart | Second source observed at wrong HA / below horizon | Switch to `usehourangle=False` with per-source UTC transit offsets. |
| Missing `state_obs_mode` on `sm.observe` | All scans default to `OBSERVE_TARGET.ON_SOURCE` | Pass `state_obs_mode` (`CALIBRATE_FLUX#ON_SOURCE`, `CALIBRATE_BANDPASS#ON_SOURCE`, `CALIBRATE_PHASE#ON_SOURCE`, `OBSERVE_TARGET#ON_SOURCE`). |
| Whole-table `tb.getcol("DATA")` on variable-shape multi-SPW MSs, or omitting `"DATA_DESC_ID"` in `myms.iterinit` | `SIGABRT` heap corruption or silent truncation of SPW 1+ | Always iterate per `DATA_DESC_ID` (`tb.open(msname, nomodify=False)` -> `sub = tb.query(f"DATA_DESC_ID == {ddid}")` with `try/finally: sub.close()`). |
| Table-level edits to `DATA` when `sm.corrupt()` does not follow | Leaves `CORRECTED_DATA` stale (zeros or pre-edit visibilities) | Mirror `DATA -> CORRECTED_DATA` whenever `"CORRECTED_DATA" in tb.colnames()`. |
| `vp.setpbairy(telescope="MeerKAT", ...)` | `SEVERE` error; `sm.predict()` returns `False` | Call `vp.reset()`, `vp.setpbairy(telescope="OTHER", othertelescope="MeerKAT", ...)`, `vp.saveastable(vp_table)`, `vp.done()`, and `sm.setvp(dovp=True, vptable=vp_table)`. |
