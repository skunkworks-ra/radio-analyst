"""
make_mask.py -- ms_make_mask

Generate a native CASA `.mask` image from a flat-noise CASA `.image` using
PyBDSF island detection (`bdsf.process_image(..., stop_at='isl')`).

Why a native CASA `.mask` (and not a bare FITS file):
- Bridges CASA -> temporary FITS (blanking PB < pb_level to NaN so unblanked
  `pblimit < 0` corners never bias RMS or trigger `bstat` divide-by-zero) ->
  PyBDSF `island_mask` -> native 4D CASA `.mask` cloned directly from
  `image_path`'s exact `coordsys` and shape (`0.0`/`1.0`, `unit=''`).
- Supports iterative mask refinement via `prior_mask`: pixelwise logical OR of
  the new PyBDSF islands with the prior CASA `.mask`, clipped to `PB >= pb_level`.
- Designed for `ms_tclean(usemask='user', mask=<mask_path>)` without CASA's
  slow `auto-multithresh`.

Measures only: returns mask path, island count, RMS, pixel counts, and mask
fraction -- never pass/fail verdicts.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np

from ms_inspect.exceptions import ComputationError
from ms_inspect.util.casa_context import open_image
from ms_inspect.util.formatting import field as fmt_field
from ms_inspect.util.formatting import response_envelope
from ms_inspect.util.logs import write_script
from ms_inspect.util.stage_log import record_stage

TOOL_NAME = "ms_make_mask"


def infer_pb_path(image_path: Path) -> Path | None:
    """Infer companion `.pb` image path from a CASA `.image` (or `.image.tt0`) path."""
    name = image_path.name
    parent = image_path.parent
    candidates: list[Path] = []
    if name.endswith(".image.tt0"):
        stem = name[: -len(".image.tt0")]
        candidates.extend([parent / f"{stem}.pb.tt0", parent / f"{stem}.pb"])
    elif name.endswith(".image.tt0.pbcor"):
        stem = name[: -len(".image.tt0.pbcor")]
        candidates.extend([parent / f"{stem}.pb.tt0", parent / f"{stem}.pb"])
    elif name.endswith(".image.pbcor.tt0"):
        stem = name[: -len(".image.pbcor.tt0")]
        candidates.extend([parent / f"{stem}.pb.tt0", parent / f"{stem}.pb"])
    elif name.endswith(".image.pbcor"):
        stem = name[: -len(".image.pbcor")]
        candidates.append(parent / f"{stem}.pb")
    elif name.endswith(".image"):
        stem = name[: -len(".image")]
        candidates.append(parent / f"{stem}.pb")
    for cand in candidates:
        if cand.exists():
            return cand
    return None


_DEG_PER_ANGLE_UNIT: dict[str, float] = {
    "deg": 1.0,
    "degs": 1.0,
    "degree": 1.0,
    "degrees": 1.0,
    "arcmin": 1.0 / 60.0,
    "arcmins": 1.0 / 60.0,
    "'": 1.0 / 60.0,
    "arcsec": 1.0 / 3600.0,
    "arcsecs": 1.0 / 3600.0,
    '"': 1.0 / 3600.0,
    "''": 1.0 / 3600.0,
    "mas": 1e-3 / 3600.0,
    "uas": 1e-6 / 3600.0,
    "rad": 180.0 / float(np.pi),
    "radian": 180.0 / float(np.pi),
    "radians": 180.0 / float(np.pi),
}


def _quantity_to_deg(q: dict) -> float:
    """Convert a CASA angular quantity dict {'value': ..., 'unit': ...} to degrees."""
    val = float(q["value"])
    unit = str(q.get("unit", "deg")).strip()
    scale = _DEG_PER_ANGLE_UNIT.get(unit) or _DEG_PER_ANGLE_UNIT.get(unit.lower())
    if scale is not None:
        return val * scale
    import astropy.units as u

    return float((val * u.Unit(unit)).to_value(u.deg))


def _extract_beam_deg(beam_info: dict, stokes_idx: int = 0) -> tuple[float, float, float] | None:
    """Return `(bmaj_deg, bmin_deg, bpa_deg)` for Stokes `stokes_idx` from `ia.restoringbeam()`."""
    if not isinstance(beam_info, dict):
        return None
    if "major" in beam_info and "minor" in beam_info and "positionangle" in beam_info:
        try:
            return (
                _quantity_to_deg(beam_info["major"]),
                _quantity_to_deg(beam_info["minor"]),
                _quantity_to_deg(beam_info["positionangle"]),
            )
        except (KeyError, TypeError, ValueError):
            return None
    beams = beam_info.get("beams")
    if not isinstance(beams, dict) or not beams:
        return None
    chan_entry = beams.get("*0")
    if not isinstance(chan_entry, dict):
        chan_entry = next((v for v in beams.values() if isinstance(v, dict)), None)
    if not isinstance(chan_entry, dict):
        return None
    if "major" in chan_entry:
        entry = chan_entry
    else:
        entry = chan_entry.get(f"*{stokes_idx}") or chan_entry.get("*0")
        if not isinstance(entry, dict):
            entry = next((v for v in chan_entry.values() if isinstance(v, dict)), None)
    if not isinstance(entry, dict):
        return None
    try:
        return (
            _quantity_to_deg(entry["major"]),
            _quantity_to_deg(entry["minor"]),
            _quantity_to_deg(entry["positionangle"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _slice_stokes_plane(arr: np.ndarray, stokes_axis: int = 2, stokes_i_idx: int = 0) -> np.ndarray:
    """Slice a single Stokes plane (keeping axis dimensionality) when nstokes > 1."""
    if 0 <= stokes_axis < arr.ndim and arr.shape[stokes_axis] > 1:
        idx = stokes_i_idx if 0 <= stokes_i_idx < arr.shape[stokes_axis] else 0
        return np.take(arr, [idx], axis=stokes_axis)
    return arr


def _align_to_image_shape(
    arr: np.ndarray,
    target_shape: tuple[int, ...],
    label: str,
    *,
    stokes_axis: int = 2,
    stokes_i_idx: int = 0,
) -> np.ndarray:
    """Align a mask or PB array to `target_shape`, handling 1 <-> N Stokes broadcast/slicing."""
    if arr.shape == target_shape:
        return arr
    if arr.ndim != len(target_shape) or arr.shape[:2] != target_shape[:2]:
        raise ComputationError(
            f"{label} shape {arr.shape} does not match image shape {target_shape}.",
            ms_path="",
        )
    cur = arr
    for ax in range(2, cur.ndim):
        if cur.shape[ax] == target_shape[ax] or cur.shape[ax] == 1:
            continue
        if target_shape[ax] == 1 and ax == stokes_axis:
            idx = stokes_i_idx if 0 <= stokes_i_idx < cur.shape[ax] else 0
            cur = np.take(cur, [idx], axis=ax)
            continue
        raise ComputationError(
            f"{label} shape {arr.shape} does not match image shape {target_shape}.",
            ms_path="",
        )
    try:
        return np.broadcast_to(cur, target_shape).copy()
    except ValueError as exc:
        raise ComputationError(
            f"{label} shape {arr.shape} does not match image shape {target_shape}: {exc}",
            ms_path="",
        ) from exc


def fits_mask_to_casa(mask_fits: np.ndarray, expected_shape: tuple[int, ...]) -> np.ndarray:
    """Convert a PyBDSF FITS island mask array to CASA `(ra, dec, stokes, freq)` float64."""
    arr = np.asarray(mask_fits)
    if arr.ndim == 4:
        out = np.transpose(arr, (3, 2, 1, 0))
    elif arr.ndim == 3:
        out = np.transpose(arr, (2, 1, 0))[:, :, :, None]
    elif arr.ndim == 2:
        out = arr.T[:, :, None, None]
    else:
        raise ComputationError(
            f"Unexpected FITS mask dimensionality {arr.ndim} (shape {arr.shape}).",
            ms_path="",
        )
    if out.shape != expected_shape:
        # Broadcast singleton trailing axes if needed (e.g. 2D/Stokes-I mask onto 4-Stokes image)
        if out.shape[:2] == expected_shape[:2] and len(expected_shape) == 4:
            try:
                out = np.broadcast_to(out, expected_shape).copy()
            except ValueError as exc:
                raise ComputationError(
                    f"Mask shape {out.shape} does not match image shape {expected_shape}: {exc}",
                    ms_path="",
                ) from exc
        else:
            raise ComputationError(
                f"Mask shape {out.shape} does not match image shape {expected_shape}.",
                ms_path="",
            )
    return (np.nan_to_num(out, nan=0.0) > 0.5).astype(np.float64)


def combine_masks(
    new_mask: np.ndarray,
    pb_arr: np.ndarray | None,
    pb_level: float,
    prior_mask: np.ndarray | None = None,
    *,
    stokes_axis: int = 2,
    stokes_i_idx: int = 0,
) -> tuple[np.ndarray, int, int]:
    """
    Combine new PyBDSF mask with optional prior_mask (logical OR) and clip to PB >= pb_level.

    Handles 1-Stokes vs 4-Stokes alignment cleanly along `stokes_axis` so a Stokes-I
    `prior_mask` or `pb_arr` combines with a 4-Stokes image (and vice versa).

    Returns `(combined_mask_float64, n_mask_px, n_pb_px)`.
    """
    m = np.nan_to_num(np.asarray(new_mask, dtype=np.float64), nan=0.0) > 0.5
    if prior_mask is not None:
        pm_raw = np.nan_to_num(np.asarray(prior_mask, dtype=np.float64), nan=0.0) > 0.5
        pm = _align_to_image_shape(
            pm_raw,
            m.shape,
            "prior_mask",
            stokes_axis=stokes_axis,
            stokes_i_idx=stokes_i_idx,
        )
        m = m | pm
    if pb_arr is not None:
        pb_aligned = _align_to_image_shape(
            np.asarray(pb_arr, dtype=np.float64),
            m.shape,
            "pb image",
            stokes_axis=stokes_axis,
            stokes_i_idx=stokes_i_idx,
        )
        pb_valid = np.isfinite(pb_aligned) & (pb_aligned >= pb_level)
        m = m & pb_valid
        n_pb_px = int(pb_valid.sum())
    else:
        n_pb_px = int(m.size)
    out = m.astype(np.float64)
    return out, int(m.sum()), n_pb_px


def _script_path(workdir: Path, mask_path: str) -> Path:
    stem = Path(mask_path).name.replace(".", "_")
    return workdir / f"make_mask_{stem}.py"


def _build_script(
    *,
    workdir: str,
    image_str: str,
    mask_str: str,
    pb_str: str | None,
    pb_level: float,
    prior_mask_str: str | None,
    thresh_isl: float,
    thresh_pix: float,
    atrous_do: bool,
    adaptive_rms_box: bool,
    png_str: str | None,
) -> str:
    from ms_inspect.util.stage_log import RECORD_STAGE_SNIPPET as record

    stem = Path(mask_str).name.replace(".", "_")
    return f"""\
#!/usr/bin/env python
\"\"\"
Auto-generated by ms_make_mask (ms_modify).
Run with: python make_mask_{stem}.py
\"\"\"
import os
import shutil
import tempfile
from pathlib import Path

import bdsf
import numpy as np
from astropy.io import fits
from casatools import image, regionmanager

{record}

workdir = {workdir!r}
image_path = {image_str!r}
mask_path = {mask_str!r}
pb_path = {pb_str!r}
pb_level = {pb_level}
prior_mask_path = {prior_mask_str!r}
thresh_isl = {thresh_isl}
thresh_pix = {thresh_pix}
atrous_do = {atrous_do!r}
adaptive_rms_box = {adaptive_rms_box!r}
png_path = {png_str!r}

_DEG_PER_UNIT = {{
    "deg": 1.0, "degs": 1.0, "degree": 1.0, "degrees": 1.0,
    "arcmin": 1.0 / 60.0, "arcmins": 1.0 / 60.0, "'": 1.0 / 60.0,
    "arcsec": 1.0 / 3600.0, "arcsecs": 1.0 / 3600.0, '"': 1.0 / 3600.0, "''": 1.0 / 3600.0,
    "mas": 1e-3 / 3600.0, "uas": 1e-6 / 3600.0,
    "rad": 180.0 / float(np.pi), "radian": 180.0 / float(np.pi), "radians": 180.0 / float(np.pi),
}}


def _q_to_deg(q):
    unit = str(q.get("unit", "deg")).strip()
    scale = _DEG_PER_UNIT.get(unit) or _DEG_PER_UNIT.get(unit.lower(), 1.0)
    return float(q["value"]) * scale


def _extract_beam_deg(beam_info, stokes_idx=0):
    if not isinstance(beam_info, dict):
        return None
    if "major" in beam_info and "minor" in beam_info and "positionangle" in beam_info:
        return (_q_to_deg(beam_info["major"]), _q_to_deg(beam_info["minor"]), _q_to_deg(beam_info["positionangle"]))
    beams = beam_info.get("beams")
    if not isinstance(beams, dict) or not beams:
        return None
    chan = beams.get("*0") or next((v for v in beams.values() if isinstance(v, dict)), None)
    if not isinstance(chan, dict):
        return None
    ent = chan if "major" in chan else (
        chan.get(f"*{{stokes_idx}}") or chan.get("*0") or next((v for v in chan.values() if isinstance(v, dict)), None)
    )
    if not isinstance(ent, dict) or "major" not in ent:
        return None
    return (_q_to_deg(ent["major"]), _q_to_deg(ent["minor"]), _q_to_deg(ent["positionangle"]))


def _read_stokes_axis(ia_handle):
    stokes_axis = 2
    stokes_names = []
    csys = ia_handle.coordsys()
    try:
        rec = csys.findcoordinate("stokes")
        if isinstance(rec, dict) and rec.get("return", False):
            pix = rec.get("pixel")
            if pix is not None and len(pix) > 0:
                stokes_axis = int(pix[0])
        sn = csys.stokes()
        if sn:
            stokes_names = [str(s).upper() for s in sn]
    except Exception:
        pass
    finally:
        csys.done()
    stokes_i_idx = stokes_names.index("I") if "I" in stokes_names else 0
    stokes_sel = "I" if "I" in stokes_names else (stokes_names[0] if stokes_names else "I")
    return stokes_axis, stokes_i_idx, stokes_sel


def _align_to_shape(arr, target_shape, label, stokes_axis=2, stokes_i_idx=0):
    if arr.shape == target_shape:
        return arr
    if arr.ndim != len(target_shape) or arr.shape[:2] != target_shape[:2]:
        raise RuntimeError(f"{{label}} shape {{arr.shape}} does not match image shape {{target_shape}}.")
    cur = arr
    for ax in range(2, cur.ndim):
        if cur.shape[ax] == target_shape[ax] or cur.shape[ax] == 1:
            continue
        if target_shape[ax] == 1 and ax == stokes_axis:
            idx = stokes_i_idx if 0 <= stokes_i_idx < cur.shape[ax] else 0
            cur = np.take(cur, [idx], axis=ax)
            continue
        raise RuntimeError(f"{{label}} shape {{arr.shape}} does not match image shape {{target_shape}}.")
    return np.broadcast_to(cur, target_shape).copy()


tmp_dir = Path(tempfile.mkdtemp(prefix="ra_pybdsf_", dir=workdir))
try:
    tmp_fits = tmp_dir / "input.fits"
    tmp_mask_fits = tmp_dir / "island_mask.fits"

    ia = image()
    rg = regionmanager()
    sub_ia = None
    try:
        ia.open(image_path)
        img_shape = tuple(int(x) for x in ia.shape())
        stokes_axis, stokes_i_idx, _ = _read_stokes_axis(ia)
        try:
            beam_deg = _extract_beam_deg(ia.restoringbeam(), stokes_idx=stokes_i_idx)
        except Exception:
            beam_deg = None
        img_arr = np.asarray(ia.getchunk(), dtype=np.float64) if png_path else None
        nstokes = img_shape[stokes_axis] if stokes_axis < len(img_shape) else 1
        if nstokes > 1:
            blc = [0] * len(img_shape)
            trc = [s - 1 for s in img_shape]
            blc[stokes_axis] = stokes_i_idx
            trc[stokes_axis] = stokes_i_idx
            reg = rg.box(blc=blc, trc=trc)
            sub_ia = ia.subimage(outfile="", region=reg, dropdeg=False, overwrite=True)
            sub_ia.tofits(outfile=str(tmp_fits), overwrite=True, dropdeg=False)
        else:
            ia.tofits(outfile=str(tmp_fits), overwrite=True, dropdeg=False)
    finally:
        if sub_ia is not None:
            sub_ia.close()
        ia.close()
        rg.done()

    pb_arr = None
    pb_i_arr = None
    pb_stokes_axis = 2
    if pb_path:
        try:
            ia.open(pb_path)
            pb_arr = np.asarray(ia.getchunk(), dtype=np.float64)
            pb_stokes_axis, pb_stokes_i_idx, _ = _read_stokes_axis(ia)
        finally:
            ia.close()
        if 0 <= pb_stokes_axis < pb_arr.ndim and pb_arr.shape[pb_stokes_axis] > 1:
            pb_idx = pb_stokes_i_idx if 0 <= pb_stokes_i_idx < pb_arr.shape[pb_stokes_axis] else 0
            pb_i_arr = np.take(pb_arr, [pb_idx], axis=pb_stokes_axis)
        else:
            pb_i_arr = pb_arr

    with fits.open(tmp_fits, mode="update") as hdul:
        changed = False
        if beam_deg is not None and (hdul[0].header.get("BMAJ") is None):
            hdul[0].header["BMAJ"] = beam_deg[0]
            hdul[0].header["BMIN"] = beam_deg[1]
            hdul[0].header["BPA"] = beam_deg[2]
            changed = True
        if pb_i_arr is not None:
            data = np.asarray(hdul[0].data, dtype=np.float32)
            pb_valid_i = np.isfinite(pb_i_arr) & (pb_i_arr >= pb_level)
            pb_valid_fits = np.transpose(pb_valid_i, (3, 2, 1, 0))
            if (
                pb_valid_fits.shape != data.shape
                and pb_valid_fits.ndim == 4
                and data.ndim == 4
                and pb_valid_fits.shape == (data.shape[1], data.shape[0], data.shape[2], data.shape[3])
            ):
                pb_valid_fits = np.swapaxes(pb_valid_fits, 0, 1)
            hdul[0].data = np.where(pb_valid_fits, data, np.nan)
            changed = True
        if changed:
            hdul.flush()

    bimg = bdsf.process_image(
        str(tmp_fits),
        thresh_isl=thresh_isl,
        thresh_pix=thresh_pix,
        atrous_do=atrous_do,
        adaptive_rms_box=adaptive_rms_box,
        stop_at="isl",
        quiet=True,
    )
    bimg.export_image(
        outfile=str(tmp_mask_fits),
        img_type="island_mask",
        img_format="fits",
        clobber=True,
    )
    with fits.open(tmp_mask_fits) as hdul:
        mf = np.asarray(hdul[0].data)
    if mf.ndim == 4:
        mask_casa = np.transpose(mf, (3, 2, 1, 0))
    elif mf.ndim == 3:
        mask_casa = np.transpose(mf, (2, 1, 0))[:, :, :, None]
    elif mf.ndim == 2:
        mask_casa = mf.T[:, :, None, None]
    else:
        raise RuntimeError(f"Unexpected FITS mask shape: {{mf.shape}}")
    if mask_casa.shape != img_shape:
        mask_casa = np.broadcast_to(mask_casa, img_shape).copy()
    mask_bool = np.nan_to_num(mask_casa, nan=0.0) > 0.5

    pb_valid = None
    if pb_arr is not None:
        pb_aligned = _align_to_shape(pb_arr, img_shape, "pb image", stokes_axis=stokes_axis, stokes_i_idx=stokes_i_idx)
        pb_valid = np.isfinite(pb_aligned) & (pb_aligned >= pb_level)

    prior_px = None
    if prior_mask_path:
        try:
            ia.open(prior_mask_path)
            prior_arr = np.asarray(ia.getchunk(), dtype=np.float64)
        finally:
            ia.close()
        prior_bool = _align_to_shape(
            np.nan_to_num(prior_arr, nan=0.0) > 0.5,
            img_shape,
            "prior_mask",
            stokes_axis=stokes_axis,
            stokes_i_idx=stokes_i_idx,
        )
        if pb_valid is not None:
            prior_px = int((prior_bool & pb_valid).sum())
        else:
            prior_px = int(prior_bool.sum())
        mask_bool = mask_bool | prior_bool

    if pb_valid is not None:
        mask_bool = mask_bool & pb_valid
        n_pb_px = int(pb_valid.sum())
    else:
        n_pb_px = int(mask_bool.size)

    mask_out = mask_bool.astype(np.float64)
    if os.path.exists(mask_path):
        shutil.rmtree(mask_path)
    ia_out = image()
    try:
        ia_out.fromimage(outfile=mask_path, infile=image_path, overwrite=True)
        ia_out.putchunk(mask_out)
        ia_out.setbrightnessunit("")
    finally:
        ia_out.close()

    n_mask_px = int(mask_bool.sum())
    mask_frac = round(n_mask_px / max(1, n_pb_px), 6)
    new_mask_px = n_mask_px - prior_px if prior_px is not None else n_mask_px
    mask_growth_frac = (
        round(new_mask_px / prior_px, 6) if (prior_px is not None and prior_px > 0) else None
    )

    if png_path and img_arr is not None:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        img2d = np.take(img_arr, stokes_i_idx, axis=stokes_axis)[:, :, 0]
        m2d = np.take(mask_out, stokes_i_idx, axis=stokes_axis)[:, :, 0]
        pb2d = np.take(pb_i_arr, 0, axis=pb_stokes_axis)[:, :, 0] if pb_i_arr is not None else None
        ref = img2d[pb2d >= pb_level] if pb2d is not None else img2d[np.isfinite(img2d)]
        vlo, vhi = (np.nanpercentile(ref, [1, 99.8]) if ref.size else (0.0, 1.0))
        fig, ax = plt.subplots(figsize=(6, 6), dpi=130)
        ax.imshow(img2d.T, origin="lower", cmap="inferno", vmin=vlo, vmax=vhi)
        if pb2d is not None:
            ax.contour(pb2d.T, levels=[pb_level], colors="white", linewidths=1.0, linestyles="--")
        if n_mask_px > 0:
            ax.contour(m2d.T, levels=[0.5], colors="cyan", linewidths=1.1)
        ax.set_title(f"{{Path(mask_path).name}} ({{bimg.nisl}} isl, {{n_mask_px}} px, {{100*mask_frac:.1f}}% PB)")
        fig.tight_layout()
        fig.savefig(png_path)
        plt.close(fig)

    _record_stage(
        workdir,
        "make_mask",
        mask_path,
        {{
            "n_islands": int(bimg.nisl),
            "clipped_rms_jy": float(bimg.clipped_rms),
            "mask_pixels": n_mask_px,
            "pb_pixels": n_pb_px,
            "mask_fraction_in_pb": mask_frac,
            "prior_mask_pixels": prior_px,
            "new_mask_pixels": new_mask_px,
            "mask_growth_fraction": mask_growth_frac,
        }},
    )
    print(f"make_mask OK: {{mask_path}} ({{bimg.nisl}} islands, {{n_mask_px}} px, {{100*mask_frac:.2f}}% of PB)")
finally:
    shutil.rmtree(tmp_dir, ignore_errors=True)
"""


def _read_stokes_axis_from_image(ia) -> tuple[int, int, str]:
    """Return `(stokes_axis, stokes_i_idx, stokes_sel)` from an open CASA image handle."""
    stokes_axis = 2
    stokes_names: list[str] = []
    csys = ia.coordsys()
    try:
        rec = csys.findcoordinate("stokes")
        if isinstance(rec, dict) and rec.get("return", False):
            pix = rec.get("pixel")
            if pix is not None and len(pix) > 0:
                stokes_axis = int(pix[0])
        sn = csys.stokes()
        if sn:
            stokes_names = [str(s).upper() for s in sn]
    except Exception:
        pass
    finally:
        csys.done()
    stokes_i_idx = stokes_names.index("I") if "I" in stokes_names else 0
    stokes_sel = "I" if "I" in stokes_names else (stokes_names[0] if stokes_names else "I")
    return stokes_axis, stokes_i_idx, stokes_sel


def _execute_make_mask(
    *,
    workdir_path: Path,
    image_str: str,
    mask_str: str,
    pb_str: str | None,
    pb_level: float,
    prior_mask_str: str | None,
    thresh_isl: float,
    thresh_pix: float,
    atrous_do: bool,
    adaptive_rms_box: bool,
    png_str: str | None,
) -> dict:
    import tempfile

    try:
        import bdsf
    except ImportError:
        raise ComputationError(
            "PyBDSF (`bdsf`) is not installed in this environment. Install it with "
            "`python -m pip install bdsf==1.14.1 --only-binary=:all:` using this "
            "environment's python.",
            ms_path=image_str,
        ) from None
    try:
        from astropy.io import fits
        from casatools import image as casa_image
        from casatools import regionmanager
    except ImportError as exc:
        from ms_inspect.exceptions import CASANotAvailableError

        raise CASANotAvailableError(f"Required imaging dependency unavailable: {exc}") from None

    tmp_dir = Path(tempfile.mkdtemp(prefix="ra_pybdsf_", dir=str(workdir_path)))
    try:
        tmp_fits = tmp_dir / "input.fits"
        tmp_mask_fits = tmp_dir / "island_mask.fits"

        with open_image(image_str) as ia:
            img_shape = tuple(int(x) for x in ia.shape())
            stokes_axis, stokes_i_idx, _ = _read_stokes_axis_from_image(ia)
            try:
                beam_deg = _extract_beam_deg(ia.restoringbeam(), stokes_idx=stokes_i_idx)
            except Exception:
                beam_deg = None
            img_arr = np.asarray(ia.getchunk(), dtype=np.float64) if png_str is not None else None

            nstokes = img_shape[stokes_axis] if stokes_axis < len(img_shape) else 1
            if nstokes > 1:
                rg = regionmanager()
                sub_ia = None
                try:
                    blc = [0] * len(img_shape)
                    trc = [s - 1 for s in img_shape]
                    blc[stokes_axis] = stokes_i_idx
                    trc[stokes_axis] = stokes_i_idx
                    reg = rg.box(blc=blc, trc=trc)
                    sub_ia = ia.subimage(outfile="", region=reg, dropdeg=False, overwrite=True)
                    sub_ia.tofits(outfile=str(tmp_fits), overwrite=True, dropdeg=False)
                finally:
                    if sub_ia is not None:
                        sub_ia.close()
                    rg.done()
            else:
                ia.tofits(outfile=str(tmp_fits), overwrite=True, dropdeg=False)

        pb_arr: np.ndarray | None = None
        pb_i_arr: np.ndarray | None = None
        pb_stokes_axis = 2
        if pb_str is not None:
            with open_image(pb_str) as ia:
                pb_arr = np.asarray(ia.getchunk(), dtype=np.float64)
                pb_stokes_axis, pb_stokes_i_idx, _ = _read_stokes_axis_from_image(ia)
            pb_i_arr = _slice_stokes_plane(pb_arr, pb_stokes_axis, pb_stokes_i_idx)

        with fits.open(tmp_fits, mode="update") as hdul:
            changed = False
            if beam_deg is not None and hdul[0].header.get("BMAJ") is None:
                hdul[0].header["BMAJ"] = beam_deg[0]
                hdul[0].header["BMIN"] = beam_deg[1]
                hdul[0].header["BPA"] = beam_deg[2]
                changed = True
            if pb_i_arr is not None:
                data = np.asarray(hdul[0].data, dtype=np.float32)
                pb_valid_i = np.isfinite(pb_i_arr) & (pb_i_arr >= pb_level)
                pb_valid_fits = np.transpose(pb_valid_i, (3, 2, 1, 0))
                if (
                    pb_valid_fits.shape != data.shape
                    and pb_valid_fits.ndim == 4
                    and data.ndim == 4
                    and pb_valid_fits.shape
                    == (data.shape[1], data.shape[0], data.shape[2], data.shape[3])
                ):
                    pb_valid_fits = np.swapaxes(pb_valid_fits, 0, 1)
                hdul[0].data = np.where(pb_valid_fits, data, np.nan)
                changed = True
            if changed:
                hdul.flush()

        bimg = bdsf.process_image(
            str(tmp_fits),
            thresh_isl=thresh_isl,
            thresh_pix=thresh_pix,
            atrous_do=atrous_do,
            adaptive_rms_box=adaptive_rms_box,
            stop_at="isl",
            quiet=True,
        )
        bimg.export_image(
            outfile=str(tmp_mask_fits),
            img_type="island_mask",
            img_format="fits",
            clobber=True,
        )
        with fits.open(tmp_mask_fits) as hdul:
            mf = np.asarray(hdul[0].data)
        new_mask = fits_mask_to_casa(mf, img_shape)

        prior_arr: np.ndarray | None = None
        prior_px: int | None = None
        if prior_mask_str is not None:
            with open_image(prior_mask_str) as ia:
                prior_arr = np.asarray(ia.getchunk(), dtype=np.float64)
            prior_bool = _align_to_image_shape(
                np.nan_to_num(prior_arr, nan=0.0) > 0.5,
                img_shape,
                "prior_mask",
                stokes_axis=stokes_axis,
                stokes_i_idx=stokes_i_idx,
            )
            if pb_arr is not None:
                pb_aligned = _align_to_image_shape(
                    pb_arr,
                    img_shape,
                    "pb image",
                    stokes_axis=stokes_axis,
                    stokes_i_idx=stokes_i_idx,
                )
                prior_px = int(
                    (prior_bool & np.isfinite(pb_aligned) & (pb_aligned >= pb_level)).sum()
                )
            else:
                prior_px = int(prior_bool.sum())

        combined, n_mask_px, n_pb_px = combine_masks(
            new_mask,
            pb_arr,
            pb_level,
            prior_mask=prior_arr,
            stokes_axis=stokes_axis,
            stokes_i_idx=stokes_i_idx,
        )
        new_mask_px = n_mask_px - prior_px if prior_px is not None else n_mask_px
        mask_growth_frac = (
            round(new_mask_px / prior_px, 6) if (prior_px is not None and prior_px > 0) else None
        )

        mask_p = Path(mask_str)
        if mask_p.exists():
            shutil.rmtree(mask_p)
        ia_out = casa_image()
        try:
            ia_out.fromimage(outfile=mask_str, infile=image_str, overwrite=True)
            ia_out.putchunk(combined)
            ia_out.setbrightnessunit("")
        finally:
            ia_out.close()

        mask_frac = round(n_mask_px / max(1, n_pb_px), 6)

        if png_str is not None and img_arr is not None:
            import matplotlib

            matplotlib.use("Agg")
            import matplotlib.pyplot as plt

            img2d = np.take(img_arr, stokes_i_idx, axis=stokes_axis)[:, :, 0]
            m2d = np.take(combined, stokes_i_idx, axis=stokes_axis)[:, :, 0]
            pb2d = (
                np.take(pb_i_arr, 0, axis=pb_stokes_axis)[:, :, 0] if pb_i_arr is not None else None
            )
            ref = img2d[pb2d >= pb_level] if pb2d is not None else img2d[np.isfinite(img2d)]
            vlo, vhi = (
                (float(x) for x in np.nanpercentile(ref, [1, 99.8])) if ref.size else (0.0, 1.0)
            )
            fig, ax = plt.subplots(figsize=(6, 6), dpi=130)
            ax.imshow(img2d.T, origin="lower", cmap="inferno", vmin=vlo, vmax=vhi)
            if pb2d is not None:
                ax.contour(
                    pb2d.T,
                    levels=[pb_level],
                    colors="white",
                    linewidths=1.0,
                    linestyles="--",
                )
            if n_mask_px > 0:
                ax.contour(m2d.T, levels=[0.5], colors="cyan", linewidths=1.1)
            ax.set_title(
                f"{mask_p.name} ({bimg.nisl} isl, {n_mask_px} px, {100 * mask_frac:.1f}% PB)"
            )
            fig.tight_layout()
            fig.savefig(png_str)
            plt.close(fig)

        return {
            "n_islands": int(bimg.nisl),
            "clipped_rms_jy": round(float(bimg.clipped_rms), 8),
            "mask_pixels": n_mask_px,
            "pb_pixels": n_pb_px,
            "mask_fraction_in_pb": mask_frac,
            "prior_mask_pixels": prior_px,
            "new_mask_pixels": new_mask_px,
            "mask_growth_fraction": mask_growth_frac,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def run(
    image_path: str,
    mask_path: str,
    workdir: str,
    pb_path: str | None = None,
    pb_level: float = 0.1,
    prior_mask: str | None = None,
    thresh_isl: float = 3.0,
    thresh_pix: float = 5.0,
    atrous_do: bool = False,
    adaptive_rms_box: bool = False,
    png_path: str | None = None,
    execute: bool = False,
) -> dict:
    """
    Generate (or execute) a PyBDSF native CASA `.mask` image from a flat-noise `.image`.

    Args:
        image_path:       Path to flat-noise CASA `.image` (or `.image.tt0`).
        mask_path:        Output path for native CASA `.mask` image inside `workdir`.
        workdir:          Existing working directory.
        pb_path:          Optional companion `.pb` image (auto-inferred if None).
        pb_level:         PB cutoff (default 0.1); pixels with PB < pb_level are blanked.
        prior_mask:       Optional previous CASA `.mask` to OR with new islands.
        thresh_isl:       PyBDSF island boundary threshold in sigma (default 3.0).
        thresh_pix:       PyBDSF peak threshold in sigma (default 5.0).
        atrous_do:        PyBDSF wavelet decomposition for diffuse emission (default False).
        adaptive_rms_box: PyBDSF adaptive local RMS box (default False).
        png_path:         Optional diagnostic overlay PNG path inside `workdir`.
        execute:          False (default) writes script; True builds the `.mask` in-process.
    """
    warnings: list[str] = []
    casa_calls: list[str] = []

    if thresh_isl <= 0 or thresh_pix <= 0:
        raise ComputationError(
            f"thresh_isl ({thresh_isl}) and thresh_pix ({thresh_pix}) must be > 0.",
            ms_path=image_path,
        )
    if thresh_pix < thresh_isl:
        raise ComputationError(
            f"thresh_pix ({thresh_pix}) must be >= thresh_isl ({thresh_isl}).",
            ms_path=image_path,
        )
    if pb_level < 0 or pb_level >= 1.0:
        raise ComputationError(
            f"pb_level must be in [0, 1), got {pb_level}.",
            ms_path=image_path,
        )

    img_p = Path(image_path).expanduser().resolve()
    if not img_p.exists():
        raise ComputationError(f"image_path does not exist: {image_path}", ms_path=image_path)
    if img_p.name.endswith(".pbcor"):
        warnings.append(
            "image_path appears to be a .pbcor image; pass the flat-noise .image instead so "
            "PB edge noise amplification does not bias PyBDSF RMS estimation."
        )

    workdir_path = Path(workdir).expanduser().resolve()
    if not workdir_path.is_dir():
        raise ComputationError(f"workdir does not exist: {workdir}", ms_path=image_path)

    from ms_modify.pathguard import validate_output_caltable

    resolved_mask = str(validate_output_caltable(mask_path, str(workdir_path), str(img_p)))

    resolved_pb: str | None = None
    if pb_path:
        pb_p = Path(pb_path).expanduser().resolve()
        if not pb_p.exists():
            raise ComputationError(f"pb_path does not exist: {pb_path}", ms_path=image_path)
        resolved_pb = str(pb_p)
    else:
        inferred = infer_pb_path(img_p)
        if inferred is not None:
            resolved_pb = str(inferred)
        else:
            warnings.append(
                "No companion .pb image found; PyBDSF will run without primary-beam blanking."
            )

    resolved_prior: str | None = None
    if prior_mask:
        pm_p = Path(prior_mask).expanduser().resolve()
        if not pm_p.exists():
            raise ComputationError(f"prior_mask does not exist: {prior_mask}", ms_path=image_path)
        resolved_prior = str(pm_p)

    resolved_png: str | None = None
    if png_path:
        resolved_png = str(validate_output_caltable(png_path, str(workdir_path), str(img_p)))

    script_file = _script_path(workdir_path, resolved_mask)
    script_content = _build_script(
        workdir=str(workdir_path),
        image_str=str(img_p),
        mask_str=resolved_mask,
        pb_str=resolved_pb,
        pb_level=pb_level,
        prior_mask_str=resolved_prior,
        thresh_isl=thresh_isl,
        thresh_pix=thresh_pix,
        atrous_do=atrous_do,
        adaptive_rms_box=adaptive_rms_box,
        png_str=resolved_png,
    )
    write_script(script_file, script_content)
    casa_calls.append(f"write_script -> {script_file}")

    if not execute:
        data = {
            "script_path": fmt_field(str(script_file)),
            "mask_path": fmt_field(resolved_mask),
            "pb_path": fmt_field(resolved_pb, flag="COMPLETE" if resolved_pb else "UNAVAILABLE"),
            "prior_mask": fmt_field(resolved_prior),
            "completed": fmt_field(False, note="script not yet executed"),
        }
        return response_envelope(
            tool_name=TOOL_NAME,
            ms_path=image_path,
            data=data,
            warnings=warnings,
            casa_calls=casa_calls,
        )

    stats = _execute_make_mask(
        workdir_path=workdir_path,
        image_str=str(img_p),
        mask_str=resolved_mask,
        pb_str=resolved_pb,
        pb_level=pb_level,
        prior_mask_str=resolved_prior,
        thresh_isl=thresh_isl,
        thresh_pix=thresh_pix,
        atrous_do=atrous_do,
        adaptive_rms_box=adaptive_rms_box,
        png_str=resolved_png,
    )
    casa_calls.append(
        f"exportfits -> bdsf.process_image(stop_at='isl', thresh_isl={thresh_isl}, "
        f"thresh_pix={thresh_pix}) -> casatools.image.fromimage({resolved_mask})"
    )
    record_stage(
        str(workdir_path),
        "make_mask",
        resolved_mask,
        {
            "n_islands": stats["n_islands"],
            "clipped_rms_jy": stats["clipped_rms_jy"],
            "mask_pixels": stats["mask_pixels"],
            "pb_pixels": stats["pb_pixels"],
            "mask_fraction_in_pb": stats["mask_fraction_in_pb"],
            "prior_mask_pixels": stats["prior_mask_pixels"],
            "new_mask_pixels": stats["new_mask_pixels"],
            "mask_growth_fraction": stats["mask_growth_fraction"],
        },
    )
    if stats["mask_pixels"] == 0:
        warnings.append(
            "PyBDSF produced an empty mask (0 pixels above threshold); passing an empty "
            "mask to tclean will trigger stopcode=7 (zero mask)."
        )

    growth_val = stats["mask_growth_fraction"]
    growth_note = (
        "(mask_pixels - prior_mask_pixels) / prior_mask_pixels"
        if growth_val is not None
        else ("prior_mask had 0 pixels" if stats["prior_mask_pixels"] == 0 else "no prior_mask")
    )

    data = {
        "script_path": fmt_field(str(script_file)),
        "mask_path": fmt_field(resolved_mask),
        "pb_path": fmt_field(resolved_pb, flag="COMPLETE" if resolved_pb else "UNAVAILABLE"),
        "prior_mask": fmt_field(resolved_prior),
        "png_path": fmt_field(resolved_png) if resolved_png else fmt_field(None),
        "completed": fmt_field(True),
        "thresh_isl": thresh_isl,
        "thresh_pix": thresh_pix,
        "pb_level": pb_level,
        "n_islands": fmt_field(stats["n_islands"]),
        "clipped_rms_jy": fmt_field(stats["clipped_rms_jy"]),
        "mask_pixels": fmt_field(stats["mask_pixels"]),
        "pb_pixels": fmt_field(stats["pb_pixels"]),
        "mask_fraction_in_pb": fmt_field(stats["mask_fraction_in_pb"]),
        "prior_mask_pixels": fmt_field(stats["prior_mask_pixels"]),
        "new_mask_pixels": fmt_field(stats["new_mask_pixels"]),
        "mask_growth_fraction": fmt_field(
            growth_val,
            flag="COMPLETE" if growth_val is not None else "UNAVAILABLE",
            note=growth_note,
        ),
    }
    return response_envelope(
        tool_name=TOOL_NAME,
        ms_path=image_path,
        data=data,
        warnings=warnings,
        casa_calls=casa_calls,
    )
