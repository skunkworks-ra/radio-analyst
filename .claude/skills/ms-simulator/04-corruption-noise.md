# 04 -- Noise and Calibration Error Models

Thermal noise and optional calibration corruptions (`SIM7`).

## Corruption algorithm

```
C1  Select preset from user request (Presets table below). If Clean -> skip SIM7.
C2  If bandpass corruption is requested (apply BEFORE thermal noise so additive noise is not scaled by B1*conj(B2)):
      - Do NOT call sm.setbandpass() -- disabled in CASA 6.7 (returns False with SEVERE exception).
      - Inject per-antenna, per-channel complex bandpass B[ant, chan, receptor] directly onto DATA via casatools.table.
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
        sigma_bl = sigma_ref * (D_ref^2)/(D1 * D2) via casatools.ms (adddefaultsortcolumns=False),
        and update SIGMA = sigma_bl and WEIGHT = 1/sigma_bl^2 alongside DATA.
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

Radiometer estimate: `sigma = SEFD / sqrt(2 * delta_nu * t_int)`.

| Telescope | Band | Approx SEFD (Jy) |
|---|---|---|
| VLA | L | 420 |
| VLA | S | 370 |
| VLA | C | 310 |
| VLA | X | 250 |
| MeerKAT | L | 420 |
| MeerKAT | UHF | 830 |
| uGMRT | Band-5 | 500 |
| uGMRT | Band-4 | 670 |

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

```python
from casatools import ms as mstool
import numpy as np

rng = np.random.default_rng(42)
myms = mstool()
myms.open(msname, nomodify=False)
myms.msselect({"baseline": "***"})

sigma_ref = 0.1  # Jy on D_ref x D_ref baseline
D_ref = 25.0     # m

myms.iterinit(columns=["ANTENNA1", "ANTENNA2"], adddefaultsortcolumns=False)
myms.iterorigin()
while True:
    rec = myms.getdata(["data", "sigma", "weight", "antenna1", "antenna2"])
    a1, a2 = int(rec["antenna1"][0]), int(rec["antenna2"][0])
    if a1 != a2:
        sigma_bl = sigma_ref * (D_ref * D_ref) / (dish_diameters[a1] * dish_diameters[a2])
        # Matches CASA simplenoise convention: std(Re) = std(Im) = sigma_bl
        noise = sigma_bl * (
            rng.normal(size=rec["data"].shape) + 1j * rng.normal(size=rec["data"].shape)
        )
        myms.putdata({
            "data": rec["data"] + noise,
            "sigma": np.full_like(rec["sigma"], sigma_bl),
            "weight": np.full_like(rec["weight"], 1.0 / (sigma_bl * sigma_bl)),
        })
    if not myms.iternext():
        break
myms.close()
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

`sm.setbandpass()` is disabled in CASA 6.7 (`Corruption by simulated errors temporarily disabled`, returns `False`). Apply smooth antenna-based channel gains directly to `DATA` (before thermal noise, or after prediction):

```python
import numpy as np
from casatools import table

rng = np.random.default_rng(42)
tb = table()
tb.open(msname, nomodify=False)
data = tb.getcol("DATA")        # shape: [n_pol, n_chan, n_row]
a1 = tb.getcol("ANTENNA1")
a2 = tb.getcol("ANTENNA2")
n_pol, n_chan, _ = data.shape
n_ant = int(max(a1.max(), a2.max())) + 1

# Smooth 2% amplitude + 5 deg phase ripple per antenna & receptor (0=R/X, 1=L/Y)
ch = np.linspace(-1.0, 1.0, n_chan)
bp = np.ones((n_ant, n_chan, 2), dtype=np.complex128)
for ant in range(n_ant):
    for rec_idx in range(2):
        amp = 1.0 + 0.02 * rng.normal() * ch + 0.01 * np.cos(np.pi * ch + rng.uniform(0, 2 * np.pi))
        ph = np.radians(5.0) * rng.normal() * ch
        bp[ant, :, rec_idx] = amp * np.exp(1j * ph)

# Exact receptor-pair mapping for both dual-pol (RR/LL, XX/YY) and full-pol (RR/RL/LR/LL, XX/XY/YX/YY)
pairs = [(0, 0), (1, 1)] if n_pol == 2 else [(0, 0), (0, 1), (1, 0), (1, 1)]
for p, (r1, r2) in enumerate(pairs):
    data[p] *= bp[a1, :, r1].T * np.conj(bp[a2, :, r2].T)

tb.putcol("DATA", data)
tb.close()
```
