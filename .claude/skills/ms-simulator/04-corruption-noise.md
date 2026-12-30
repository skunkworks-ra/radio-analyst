# 04 -- Noise and Calibration Error Models

Thermal noise and optional calibration corruptions (`SIM7`).

## Corruption algorithm

```
C1  Select preset from user request (Presets table below). If Clean -> skip SIM7.
C2  If bandpass corruption is requested (apply BEFORE thermal noise so additive noise is not scaled by B1*conj(B2)):
      - Do NOT call sm.setbandpass() -- disabled in CASA 6.7 (returns False with SEVERE exception).
      - Inject per-antenna, per-channel complex bandpass B[ant, chan, receptor] onto DATA per DATA_DESC_ID
        via casatools.table (tb.open(..., nomodify=False) + tb.query(f"DATA_DESC_ID == {ddid}")), mirroring
        DATA -> CORRECTED_DATA when CORRECTED_DATA exists (essential whenever sm.corrupt() does not follow).
C3  Reopen MS with sm.openfromms(msname) (NEVER sm.open -- that destroys the MS).
C4  Configure all desired CASA simulator corruptions BEFORE calling sm.corrupt() ONCE:
      1. Thermal noise (sm.setnoise):
           - Quick / homogeneous test -> mode="simplenoise", simplenoise="<sigma>Jy"
             (estimate sigma = SEFD / sqrt(2 * delta_nu * t_int) from SEFD table).
           - Physical / heterogeneous -> mode="tsys-atm" with QUANTITY STRINGS for pwv and altitude
             (e.g., pwv="5.0mm", altitude="2124.0m"; bare float pwv=5.0 fails as 5000 mm!).
      2. Optional time-variable gains -> sm.setgain(mode="fbm", table="", amplitude=[0.05]).
      3. Optional D-term leakage (full-pol only) -> sm.setleakage(mode="constant", table="", amplitude=[0.02]).
      4. Optional tropospheric screen (> 8 GHz) -> sm.settrop(mode="screen", table="", pwv=3.0, deltapwv=0.3, ...)
         (note: sm.settrop expects bare float pwv in mm, unlike sm.setnoise).
      Call sm.corrupt() ONCE, then sm.close().
C5  If heterogeneous array AND not using tsys-atm:
      - Do NOT call sm.setnoise(mode="simplenoise"); inject per-baseline noise with
        sigma_bl = sigma_ref * (D_ref^2)/(D1 * D2) per DATA_DESC_ID via casatools.table
        (tb.open(..., nomodify=False) + tb.query(f"DATA_DESC_ID == {ddid}")), updating
        DATA, SIGMA = sigma_bl, WEIGHT = 1/sigma_bl^2, and mirroring DATA -> CORRECTED_DATA
        when CORRECTED_DATA exists.
```

## Realism presets

| Preset | Noise | Calibration errors | When to use |
|---|---|---|---|
| Clean | None | None | Geometry, UV-coverage, or noiseless imaging checks |
| Simple noise (default) | `simplenoise` (`SEFD / sqrt(2*dnu*dt)`) | None | General testing and fast simulation |
| Realistic | `tsys-atm` | `sm.setgain` (`5%` fBM drift) | End-to-end calibration tests |
| Full corruption | `tsys-atm` | `setgain` (`5%`) + `setleakage` (`2%`, full-pol) + `settrop` (`3 mm` PWV, `> 8 GHz`) + table bandpass (`2%`) | Polarization or full calibration stress tests |

## Thermal noise recipes

### Simple noise (flat per-visibility sigma)

```python
sm.openfromms(msname)
sm.setnoise(mode="simplenoise", simplenoise="0.1Jy")
sm.corrupt()
sm.close()
```

Radiometer estimate: `sigma = SEFD / sqrt(2 * delta_nu * t_int)`. Values below match `sefd_jy` in `src/ms_inspect/data/telescopes/{vla,meerkat,ugmrt}.yaml` (authoritative source):

| Telescope | Band | SEFD (Jy) |
|---|---|---|
| VLA | L | 420 |
| VLA | S | 370 |
| VLA | C | 310 |
| VLA | X | 250 |
| MeerKAT | L | 400 |
| MeerKAT | S | 380 |
| uGMRT | Band-2 | 1500 |
| uGMRT | Band-3 | 350 |
| uGMRT | Band-4 | 285 |
| uGMRT | Band-5 | 300 |

(For other VLA bands see `vla.yaml`; MeerKAT UHF has no tabulated `sefd_jy` in `meerkat.yaml`.)

### Physically motivated noise (`tsys-atm`)

Accounts for dish diameter (`~ 1/D^2`), atmospheric opacity, spillover, and receiver temperature. **Always pass quantity strings for `pwv` and `altitude`** (bare floats default to meters and fail `pwv`).

```python
sm.openfromms(msname)
sm.setnoise(
    mode="tsys-atm",
    pwv="5.0mm",           # MUST include unit ("mm")
    altitude="2124.0m",    # MUST include unit ("m")
    tatmos=250.0,
    tground=270.0,
    antefficiency=0.8,
    spillefficiency=0.85,
    correfficiency=0.88,
    trx=30.0,
)
sm.corrupt()
sm.close()
```

| Telescope | Altitude | Typical `trx` |
|---|---|---|
| VLA | `"2124.0m"` | `30 K` (L), `25 K` (S), `20 K` (C/X) |
| MeerKAT | `"1054.0m"` | `18 K` (L) |
| uGMRT | `"588.0m"` | `50 K` (Band-5) |

### Heterogeneous dish noise (when not using `tsys-atm`)

Iterate per `DATA_DESC_ID` via `casatools.table` (avoids SPW 1+ truncation and variable-shape `SIGABRT` on multi-SPW MSs) and mirror `DATA -> CORRECTED_DATA` when present:

```python
import numpy as np
from casatools import table

rng = np.random.default_rng(42)
diams = np.asarray(dish_diameters, dtype=float)
sigma_ref = 0.1  # Jy on D_ref x D_ref baseline
D_ref = 25.0     # m

tb = table()
tb.open(msname, nomodify=False)
try:
    has_corr = "CORRECTED_DATA" in tb.colnames()
    ddids = sorted(set(int(x) for x in tb.getcol("DATA_DESC_ID"))) if tb.nrows() > 0 else []
    for ddid in ddids:
        sub = tb.query(f"DATA_DESC_ID == {ddid}")
        try:
            if sub.nrows() == 0:
                continue
            a1 = sub.getcol("ANTENNA1")
            a2 = sub.getcol("ANTENNA2")
            cross = a1 != a2
            if not np.any(cross):
                continue
            data = sub.getcol("DATA")      # shape: [n_pol, n_chan, n_row]
            sigma = sub.getcol("SIGMA")    # shape: [n_pol, n_row]
            weight = sub.getcol("WEIGHT")  # shape: [n_pol, n_row]
            n_pol, n_chan, _ = data.shape
            n_cross = int(np.sum(cross))
            sigma_bl = sigma_ref * (D_ref * D_ref) / (diams[a1[cross]] * diams[a2[cross]])
            # Matches CASA simplenoise convention: std(Re) = std(Im) = sigma_bl
            noise = sigma_bl[None, None, :] * (
                rng.normal(size=(n_pol, n_chan, n_cross))
                + 1j * rng.normal(size=(n_pol, n_chan, n_cross))
            )
            data[:, :, cross] = data[:, :, cross] + noise.astype(data.dtype, copy=False)
            sigma[:, cross] = sigma_bl[None, :].astype(sigma.dtype, copy=False)
            weight[:, cross] = (1.0 / (sigma_bl[None, :] ** 2)).astype(weight.dtype, copy=False)
            sub.putcol("DATA", data)
            sub.putcol("SIGMA", sigma)
            sub.putcol("WEIGHT", weight)
            if has_corr:
                sub.putcol("CORRECTED_DATA", data)
        finally:
            sub.close()
finally:
    tb.close()
```

## Calibration error recipes

Configure all CASA-supported corruptions inside one `sm.openfromms(msname)` block, then call `sm.corrupt()` **once**:

```python
sm.openfromms(msname)
sm.setnoise(mode="tsys-atm", pwv="5.0mm", altitude="2124.0m", trx=30.0)
sm.setgain(mode="fbm", table="", amplitude=[0.05])          # 5% complex RMS fBM drift
# Full-pol only:
# sm.setleakage(mode="constant", table="", amplitude=[0.02]) # 2% D-term leakage
# High frequency (> 8 GHz) only:
# sm.settrop(mode="screen", table="", pwv=3.0, deltapwv=0.3, beta=1.1, windspeed=15.0)
sm.corrupt()
sm.close()
```

### Bandpass corruption (CASA 6.7 table workaround)

`sm.setbandpass()` is disabled in CASA 6.7 (`Corruption by simulated errors temporarily disabled`, returns `False`). Apply smooth antenna-based channel gains per `DATA_DESC_ID` directly to `DATA` (and mirror to `CORRECTED_DATA` when present so `CORRECTED_DATA` is never stale if `sm.corrupt()` does not follow):

```python
import os
import numpy as np
from casatools import table

rng = np.random.default_rng(42)
tb_ant = table()
tb_ant.open(os.path.join(msname, "ANTENNA"))
try:
    n_ant = tb_ant.nrows()
finally:
    tb_ant.close()

tb = table()
tb.open(msname, nomodify=False)
try:
    has_corr = "CORRECTED_DATA" in tb.colnames()
    ddids = sorted(set(int(x) for x in tb.getcol("DATA_DESC_ID"))) if tb.nrows() > 0 else []
    for ddid in ddids:
        sub = tb.query(f"DATA_DESC_ID == {ddid}")
        try:
            if sub.nrows() == 0:
                continue
            data = sub.getcol("DATA")  # shape: [n_pol, n_chan, n_row]
            a1 = sub.getcol("ANTENNA1")
            a2 = sub.getcol("ANTENNA2")
            n_pol, n_chan, _ = data.shape

            # Smooth 2% amplitude + 5 deg phase ripple per antenna & receptor (0=R/X, 1=L/Y)
            ch = np.linspace(-1.0, 1.0, n_chan)
            bp = np.ones((n_ant, n_chan, 2), dtype=np.complex128)
            for ant in range(n_ant):
                for rec_idx in range(2):
                    amp = (
                        1.0
                        + 0.02 * rng.normal() * ch
                        + 0.01 * np.cos(np.pi * ch + rng.uniform(0, 2 * np.pi))
                    )
                    ph = np.radians(5.0) * rng.normal() * ch
                    bp[ant, :, rec_idx] = amp * np.exp(1j * ph)

            # Exact receptor-pair mapping for single-pol, dual-pol, and full-pol
            if n_pol == 1:
                pairs = [(0, 0)]
            elif n_pol == 2:
                pairs = [(0, 0), (1, 1)]
            elif n_pol == 4:
                pairs = [(0, 0), (0, 1), (1, 0), (1, 1)]
            else:
                raise ValueError(f"Unsupported n_pol={n_pol} for DATA_DESC_ID={ddid}")

            for p, (r1, r2) in enumerate(pairs):
                gain = (bp[a1, :, r1].T * np.conj(bp[a2, :, r2].T)).astype(
                    data.dtype, copy=False
                )
                data[p] = data[p] * gain

            sub.putcol("DATA", data)
            if has_corr:
                sub.putcol("CORRECTED_DATA", data)
        finally:
            sub.close()
finally:
    tb.close()
```
