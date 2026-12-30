# 02 -- Antenna Configurations

Array geometry, CASA `simmos` config loading, and telescope tables (`SIM3`).

## Config resolution algorithm

```
A1  If using a shipped CASA config (vla.{a,b,c,d}.cfg, meerkat.cfg, ngvla-*.cfg):
      - Locate directory via casatools.ctsys.resolve("alma/simmos")
        (do NOT use casatools.casadata.datapath -- raises AttributeError in CASA 6.7).
      - Parse with load_antenna_config(filepath):
          * Columns are X Y Z diam [name] (4 columns in meerkat.cfg, 5 in vla.*.cfg).
          * Normalize # coordsys= header to sm.setconfig coordsystem:
              XYZ -> "global" | LOC* -> "local" | LONG* -> "longlat".
          * Shipped meerkat.cfg has 80 positions with diam=12.0 m; for standard 64-dish MeerKAT,
            slice [:64] and set dishdiameter = [13.5] * 64.
A2  If telescope is uGMRT:
      - No gmrt.cfg is shipped in alma/simmos; supply custom ENU/ITRF positions (or Y-arm generator).
      - Use me.observatory("GMRT") (me.observatory("uGMRT") returns False).
A3  If custom / synthetic array:
      - Generate local ENU positions (e.g., make_y_array or random core+halo), set coordsystem="local",
        and pass referencelocation=me.observatory(<known>) or explicit quantity strings:
        me.position("WGS84", f"{lon_deg}deg", f"{lat_deg}deg", f"{alt_m}m") or
        me.position("ITRF", f"{x_m}m", f"{y_m}m", f"{z_m}m")
        (NEVER pass bare floats to me.position -- CASA silently returns (0, +90 deg, 1e-6 m)).
A4  Match feed mode in sm.setfeed to the telescope native basis:
      - VLA / uGMRT -> mode="perfect R L", pol=[""]
      - MeerKAT     -> mode="perfect X Y", pol=[""]
```

## Shipped CASA config loader

```python
import os
import numpy as np
from casatools import ctsys

SIMMOS_DIR = ctsys.resolve("alma/simmos")
# Verified shipped files include: vla.{a,b,c,d,bna,cnb,dnc}.cfg, meerkat.cfg, ngvla-*.cfg
# Note: gmrt.cfg is NOT shipped in alma/simmos.

def _normalize_coordsys(raw: str) -> str:
    tag = raw.strip().split()[0].upper()
    if tag in ("XYZ", "GLOBAL", "ITRF"):
        return "global"
    if tag.startswith("LOC"):
        return "local"
    if tag.startswith("LONG"):
        return "longlat"
    raise ValueError(f"Unsupported coordsys header: {raw!r}")

def load_antenna_config(filename: str) -> dict:
    """Parse a CASA alma/simmos antenna config file (4 or 5 data columns)."""
    filepath = filename if os.path.isabs(filename) else os.path.join(SIMMOS_DIR, filename)
    x, y, z, diam, names = [], [], [], [], []
    coordsys = "global"
    observatory = "VLA"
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
                parts = s.split()
                x.append(float(parts[0]))
                y.append(float(parts[1]))
                z.append(float(parts[2]))
                diam.append(float(parts[3]))
                names.append(parts[4] if len(parts) > 4 else f"A{len(names):02d}")
    return {
        "x": np.array(x), "y": np.array(y), "z": np.array(z),
        "diam": np.array(diam), "names": names,
        "coordsys": coordsys, "observatory": observatory,
    }
```

## VLA

- Config files: `vla.a.cfg`, `vla.b.cfg`, `vla.c.cfg`, `vla.d.cfg` (hybrids: `vla.bna.cfg`, `vla.cnb.cfg`, `vla.dnc.cfg`).
- Mount: `ALT-AZ`, dish: `25.0 m`, feed: `perfect R L`, `me.observatory("VLA")`, `coordsys`: `XYZ` -> `"global"`.

| Config | Max baseline | N antennas | Typical use |
|---|---|---|---|
| D | 1.03 km | 27 | Low-res surveys, extended emission |
| C | 3.4 km | 27 | Moderate resolution |
| B | 11.1 km | 27 | High resolution continuum |
| A | 36.4 km | 27 | Highest resolution |

### VLA bands

| Band | Freq range | Typical center | Default channels |
|---|---|---|---|
| P | 230--470 MHz | 350 MHz | 64 x 1 MHz |
| L | 1--2 GHz | 1.5 GHz | 64 x 1 MHz |
| S | 2--4 GHz | 3.0 GHz | 64 x 2 MHz |
| C | 4--8 GHz | 6.0 GHz | 64 x 2 MHz |
| X | 8--12 GHz | 10.0 GHz | 64 x 2 MHz |
| Ku | 12--18 GHz | 15.0 GHz | 64 x 2 MHz |
| K | 18--26.5 GHz | 22.0 GHz | 64 x 2 MHz |
| Ka | 26.5--40 GHz | 33.0 GHz | 64 x 2 MHz |
| Q | 40--50 GHz | 45.0 GHz | 64 x 2 MHz |

## MeerKAT

- Config file: `meerkat.cfg` (`coordsys=LOC` -> `"local"`, shipped file has 80 positions with `12.0 m`; slice `[:64]` and set `diam=13.5` for standard MeerKAT).
- Mount: `ALT-AZ`, dish: `13.5 m`, feed: `perfect X Y`, `me.observatory("MeerKAT")`.
- Note on `sm.predict`: CASA's `vpmanager` does not ship a default MeerKAT beam and logs `WARN vpmanager does not have a beam for MeerKAT`; phase-center component predictions still succeed unattenuated. If off-axis primary-beam attenuation is needed, register a custom Airy voltage pattern with `telescope="OTHER"` and `othertelescope="MeerKAT"` (calling `setpbairy(telescope="MeerKAT", ...)` directly fails with `SEVERE` in CASA 6.7), save it to a table, and pass it to `sm.setvp`:

```python
import os
import shutil
from casatools import vpmanager

vp_table = "./meerkat_vp.tab"
if os.path.exists(vp_table):
    shutil.rmtree(vp_table)

vp = vpmanager()
vp.reset()
vp.setpbairy(
    telescope="OTHER",
    othertelescope="MeerKAT",
    dishdiam="13.5m",
    blockagediam="0.0m",
    maxrad="3.5deg",
    reffreq="1.284GHz",
    dopb=True,
)
vp.saveastable(vp_table)
vp.done()

# Inside the Stage 3 sm.openfromms(msname) block, before sm.predict(...):
# sm.setvp(dovp=True, vptable=vp_table)
```

| Band | Freq range | Typical center | Default channels |
|---|---|---|---|
| UHF | 544--1088 MHz | 800 MHz | 64 x 1 MHz |
| L | 856--1712 MHz | 1284 MHz | 64 x 1 MHz |
| S | 1750--3500 MHz | 2625 MHz | 64 x 2 MHz |

## uGMRT

- Config file: none shipped in `alma/simmos` (supply positions manually or via Y-array generator).
- Mount: `ALT-AZ`, N antennas: `30`, dish: `45.0 m`, feed: `perfect R L`, `me.observatory("GMRT")` (NOT `"uGMRT"`).

| Band | Freq range | Typical center | Default channels |
|---|---|---|---|
| Band-2 | 125--250 MHz | 185 MHz | 64 x 1 MHz |
| Band-3 | 250--500 MHz | 375 MHz | 64 x 1 MHz |
| Band-4 | 550--850 MHz | 700 MHz | 64 x 1 MHz |
| Band-5 | 1000--1460 MHz | 1260 MHz | 64 x 1 MHz |

## Custom and heterogeneous arrays

```python
import numpy as np

def make_y_array(n_antennas: int, max_baseline_m: float) -> np.ndarray:
    """Generate a Y-shaped ENU array (coordsystem='local') with exact count and max baseline."""
    arm_radius = max_baseline_m / np.sqrt(3.0)  # tip-to-tip separation between 120-deg arms = sqrt(3) * R
    positions = []
    for arm_idx, arm_angle in enumerate((0.0, 120.0, 240.0)):
        n_this_arm = n_antennas // 3 + (1 if arm_idx < (n_antennas % 3) else 0)
        rad = np.radians(arm_angle)
        for i in range(n_this_arm):
            r = arm_radius * (i + 1) / n_this_arm
            positions.append([r * np.sin(rad), r * np.cos(rad), 0.0])
    return np.array(positions)
```

- Random arrays: draw within radius `max_baseline / 2` and include a compact core of short baselines.
- Heterogeneous dishes (e.g., ALMA 12 m + 7 m, ngVLA 18 m + 6 m):
  1. Pass per-antenna `dishdiameter` array to `sm.setconfig`.
  2. Predict with `tclean(..., gridder="mosaic", savemodel="modelcolumn")` when primary-beam differences matter, then copy `MODEL_DATA -> DATA`.
  3. Use `sm.setnoise(mode="tsys-atm", ...)` (scales with `D^2`) or manual per-baseline `sigma ~ 1/(D1 * D2)` scaling (`04-corruption-noise.md`).
