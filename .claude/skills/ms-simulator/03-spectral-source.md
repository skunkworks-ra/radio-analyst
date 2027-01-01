# 03 -- Spectral Setup, Sky Models, and Visibility Prediction

SPW configuration (`SIM4`), sky model construction (`SIM5`), and visibility prediction (`SIM6`).

## Spectral & prediction algorithm

```
S1  Configure SPWs in Stage 1 via sm.setspwindow (once per SPW, unique spwname).
      - Match stokes to telescope feed basis (Polarization table below).
      - Use full-pol (4 products) only if polarization calibration, polarized sources, or leakage is requested.
S2  Build sky model (Stage 2):
      - Point / Gaussian discrete sources -> componentlist (cl.addcomponent -> cl.rename).
      - Extended morphology / cubes / custom pixel patterns -> 4D image [RA, Dec, Stokes, Freq] via ia.fromshape.
S3  Predict visibilities (Stage 3):
      - Choice A (default for component lists / standard images):
          sm.openfromms(msname) -> sm.predict(imagename="", complist=cl_path) -> sm.close().
          CRITICAL: sm.predict writes predicted visibilities directly to DATA and leaves MODEL_DATA at 1+0j.
          Do NOT copy MODEL_DATA -> DATA after sm.predict (that wipes out the predicted sky model).
      - Choice B (exact DFT for point-source component lists):
          casatasks.ft(vis=msname, complist=cl_path, usescratch=True).
          Writes MODEL_DATA only -> MUST copy MODEL_DATA -> DATA per DATA_DESC_ID
          (and mirror to CORRECTED_DATA when present if sm.corrupt() will not follow).
      - Choice C (mosaic or heterogeneous dish primary beams):
          casatasks.tclean(vis=msname, startmodel=im_path, imsize=[nx, ny], cell=cell_str,
                           phasecenter=dir_str, specmode="cube", nchan=n_chan,
                           savemodel="modelcolumn", niter=0, calcres=False,
                           gridder="mosaic", imagename=predict_prefix)
          (use specmode="mfs" only for a 1-channel startmodel; ensure imsize * cell spans the primary beam
          to avoid mosaic PB-edge flux mis-scaling).
          Writes MODEL_DATA only -> MUST copy MODEL_DATA -> DATA per DATA_DESC_ID
          (and mirror to CORRECTED_DATA when present if sm.corrupt() will not follow).
S4  Verify DATA is non-zero and matches expected flux scale before adding noise/errors.
```

## Spectral window configuration

```python
sm.setspwindow(
    spwname="spw0",
    freq="1.5GHz",          # center frequency of channel 0
    deltafreq="1MHz",       # channel width
    freqresolution="1MHz",  # frequency resolution (typically = deltafreq)
    nchannels=64,
    stokes="RR LL",         # match telescope feed basis below
)
```

For multiple SPWs, call `sm.setspwindow` once per SPW with distinct `spwname` values (`spw0`, `spw1`, ...) and call `sm.observe` for each SPW.

### Polarization products by telescope

| Telescope | Native basis | `sm.setfeed` mode | Dual-pol `stokes` | Full-pol `stokes` |
|---|---|---|---|---|
| VLA | Circular | `"perfect R L"` | `"RR LL"` | `"RR RL LR LL"` |
| MeerKAT | Linear | `"perfect X Y"` | `"XX YY"` | `"XX XY YX YY"` |
| uGMRT | Circular | `"perfect R L"` | `"RR LL"` | `"RR RL LR LL"` |

## Sky model recipes

### 1. Component list (point sources and Gaussians)

```python
import os, shutil
from casatools import componentlist

cl_path = "./sky_model.cl"
if os.path.exists(cl_path):
    shutil.rmtree(cl_path)

cl = componentlist()
cl.addcomponent(
    dir="J2000 13h31m08.3s +30d30m33s",
    flux=14.9, fluxunit="Jy", freq="1.5GHz",
    shape="point", spectrumtype="spectral index", index=-0.46,
)
cl.addcomponent(
    dir="J2000 12h30m00s +40d00m00s",
    flux=1.0, fluxunit="Jy", freq="1.5GHz",
    shape="Gaussian", majoraxis="10arcsec", minoraxis="5arcsec",
    positionangle="45deg", spectrumtype="spectral index", index=-0.7,
)
cl.rename(cl_path)
cl.close()
```

For polarized point sources (when `stokes` is full-pol), pass `flux=[I, Q, U, V]` (e.g., `flux=[10.0, 0.5, 0.8, 0.0]`).

### 2. Image model (extended emission or spectral cubes)

```python
from casatools import image, coordsys, componentlist

im_path = "./sky_model.im"
ia = image()
cs = coordsys().newcoordsys(direction=True, spectral=True, stokes="I")  # or stokes="I Q U V"
cs.setunits(["rad", "rad", "", "Hz"])
cs.setdirection(
    refcode="J2000", refpix=[128.0, 128.0],
    refval="13h31m08.3s +30d30m33s", incr="-1arcsec 1arcsec",
)
cs.setspectral(refcode="LSRK", restfreq="1.5GHz")
cs.setreferencepixel(type="spectral", value=0.0)
cs.setreferencevalue(type="spectral", value="1.5GHz")
cs.setincrement(type="spectral", value="1MHz")

ia.fromshape(im_path, shape=[256, 256, 1, 64], csys=cs.torecord(), overwrite=True)
ia.setbrightnessunit("Jy/pixel")
ia.set(0.0)

cl = componentlist()
cl.addcomponent(dir="J2000 13h31m08.3s +30d30m33s", flux=1.0, fluxunit="Jy", freq="1.5GHz", shape="point")
ia.modify(cl.torecord(), subtract=False)
cl.close()
ia.close()
cs.done()
```

### 3. Direct pixel manipulation

```python
ia.open(im_path)
pixels = ia.getchunk()  # shape [RA, Dec, Stokes, Freq]
# modify pixels in-place
ia.putchunk(pixels)
ia.close()
```

## Visibility prediction recipes

| Method | Writes column | Copy `MODEL_DATA -> DATA`? | Best for |
|---|---|---|---|
| `sm.predict(imagename="", complist=cl_path)` | `DATA` (leaves `MODEL_DATA = 1+0j`) | **NO** (copying wipes `DATA`) | Standard component list or image prediction |
| `casatasks.ft(vis=msname, complist=cl_path, usescratch=True)` | `MODEL_DATA` only | **YES** (required before `sm.corrupt`) | Exact DFT point-source prediction |
| `casatasks.tclean(..., startmodel=im_path, imsize=..., cell=..., phasecenter=..., specmode="cube", nchan=..., savemodel="modelcolumn", niter=0, calcres=False, gridder="mosaic")` | `MODEL_DATA` only | **YES** (required before `sm.corrupt`) | Mosaic or heterogeneous-dish PB prediction (`imsize * cell` must span the primary beam; use `specmode="mfs"` for 1-channel models) |

Copy helper (use **only** after `ft` or `tclean`, never after `sm.predict`; iterates per `DATA_DESC_ID` to avoid `SIGABRT` on variable-shape multi-SPW MSs and mirrors `DATA -> CORRECTED_DATA` when present so `CORRECTED_DATA` is never left stale if `sm.corrupt()` does not follow):

```python
from casatools import table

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
            mod = sub.getcol("MODEL_DATA")
            sub.putcol("DATA", mod)
            if has_corr:
                sub.putcol("CORRECTED_DATA", mod)
        finally:
            sub.close()
finally:
    tb.close()
```

## Common calibrator models

Approximate L-band fluxes on Perley-Butler 2017 (`S(nu) = S_ref * (nu / 1.5 GHz)^alpha`):

| Source | RA (J2000) | Dec (J2000) | L-band flux (Jy) | Spectral index |
|---|---|---|---|---|
| 3C286 | `13h31m08.3s` | `+30d30m33s` | `14.9` | `-0.46` |
| 3C48 | `01h37m41.3s` | `+33d09m35s` | `15.8` | `-0.76` |
| 3C138 | `05h21m09.9s` | `+16d38m22s` | `8.3` | `-0.50` |
| 3C147 | `05h42m36.1s` | `+49d51m07s` | `21.8` | `-0.69` |
