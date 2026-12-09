"""Image sources: Olympus *.tif.frames export folders and raw .oir files."""
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import oirfile
from PIL import Image

import imaging
from imaging import TINTS
from naming import NamingConfig, resolve_names

EXPORT_SUFFIX = ".tif.frames"


@dataclass
class Sample:
    base: str
    prefix: str
    kind: str  # "export" (path = .tif.frames dir) or "oir" (path = file)
    path: Path
    names: list  # fluorescence channels only
    um_per_px: float | None
    width: int
    has_tl: bool

    @property
    def key(self):
        return self.base


@dataclass
class Channel:
    name: str
    data: np.ndarray
    color: tuple
    band: str
    is_tl: bool
    max_value: int


def _um(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v > 0 and v == v else None


def _tl_channel(data, max_value):
    return Channel("TL", data, TINTS["gray"], "gray", True, max_value)


# ---- exports -------------------------------------------------------------

def _export_files(d, base):
    return d / f"{base}_T001.tif", lambda k: d / f"{base}_C{k:03d}T001.tif"


def _export_fluor_count(d, base):
    _, chan = _export_files(d, base)
    n = 0
    while n < 4 and chan(n + 1).exists():
        n += 1
    return n


def _export_meta(d):
    base = d.name[: -len(EXPORT_SUFFIX)]
    merge, chan = _export_files(d, base)
    if not merge.exists():
        return _Meta("export", skip_before="no merged image (T001)")
    n = _export_fluor_count(d, base)
    if n == 0:
        return _Meta("export", skip_after="no channel images (C001)")
    with Image.open(merge) as im:
        width = im.size[0]
    return _Meta("export", n, _um(imaging.parse_um_per_pixel(d / f"{base}.txt")), width, chan(5).exists())


def load_export_merge(s):
    """The merged RGB image of an export sample (None for .oir samples)."""
    if s.kind != "export":
        return None
    with Image.open(s.path / f"{s.base}_T001.tif") as im:
        im.load()
        return im.convert("RGB")


def _load_export_channels(s, include_tl):
    _, chan = _export_files(s.path, s.base)
    out = []
    for k, name in enumerate(s.names, 1):
        with Image.open(chan(k)) as im:
            im.load()
            arr, color = imaging.intensity_and_color(im)
        out.append(Channel(name, arr, color, imaging.band_for_rgb(color), False, 255))
    if include_tl and s.has_tl:
        with Image.open(chan(5)) as im:
            im.load()
            out.append(_tl_channel(np.asarray(im.convert("RGB")).max(axis=2), 255))
    return out


# ---- .oir ----------------------------------------------------------------

def _oir_channels(o):
    """[(name, emission start nm or None)] in coords['C'] order."""
    out = []
    for name in o.coords["C"]:
        name = str(name)
        starts = [c.start_wavelength for c in o.channels if c.name == name and c.start_wavelength is not None]
        out.append((name, starts[0] if starts else None))
    return out


def _oir_meta(path):
    with oirfile.OirFile(str(path)) as o:
        chans = _oir_channels(o)
        fluor = [c for c in chans if imaging.band_for_emission(c[1]) is not None]
        sizes = dict(o.sizes)
        scale = o.coord_scales.get("X") if hasattr(o.coord_scales, "get") else None
        planes = 1
        for ax, n in sizes.items():
            if ax not in "CYX":
                planes *= int(n)
        width = int(sizes["X"])
    if not fluor:
        return _Meta("oir", skip_after="no fluorescence channels")
    notes = (f"{planes} planes, used max projection",) if planes > 1 else ()
    return _Meta("oir", len(fluor), _um(scale), width, len(fluor) < len(chans), notes)


def _load_oir_channels(s, include_tl):
    with oirfile.OirFile(str(s.path)) as o:
        chans = _oir_channels(o)
        arr = np.asarray(o.asarray())
        dims = list(o.dims)
    arr = np.moveaxis(arr, dims.index("C"), 0)
    rest = [d for d in dims if d != "C"]
    extra = tuple(i + 1 for i, d in enumerate(rest) if d not in "YX")
    if extra:
        arr = arr.max(axis=extra)
    fluor, tl = [], []
    names = iter(s.names)
    for i, (_, start) in enumerate(chans):
        band = imaging.band_for_emission(start)
        if band is None:
            tl.append(_tl_channel(arr[i], 65535))
        else:
            fluor.append(Channel(next(names), arr[i], TINTS[band], band, False, 65535))
    return fluor + (tl[:1] if include_tl else [])


def load_channels(s, include_tl):
    """Fluorescence channels in acquisition order, then TL last when asked for and present."""
    if s.kind == "oir":
        return _load_oir_channels(s, include_tl)
    return _load_export_channels(s, include_tl)


# ---- discovery -----------------------------------------------------------

@dataclass(frozen=True)
class _Meta:
    """Everything discovery reads from a file, except the channel names (those depend on the naming settings)."""
    kind: str
    n_fluor: int = 0
    um_per_px: float | None = None
    width: int = 0
    has_tl: bool = False
    notes: tuple = ()             # reasons logged for a usable sample (e.g. max projection)
    skip_before: str | None = None  # skipped whatever the naming (checked before the names)
    skip_after: str | None = None   # skipped once the names resolve
    error: str | None = None


_META = {}  # resolved path -> (stamp, _Meta); a naming change re-runs only resolve_names


def clear_cache():
    _META.clear()


def _stat(p):
    try:
        st = p.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _base(p):
    return p.name[: -len(EXPORT_SUFFIX)] if p.is_dir() else p.stem


def _stamp(p):
    """(mtime_ns, size) of the file; for an export folder also of its merge image and sidecar text file."""
    if p.is_dir():
        base = _base(p)
        return _stat(p), _stat(p / f"{base}_T001.tif"), _stat(p / f"{base}.txt")
    return (_stat(p),)


def _metadata(p):
    key, stamp = str(p.resolve()), _stamp(p)
    hit = _META.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    try:
        meta = _export_meta(p) if p.is_dir() else _oir_meta(p)
    except Exception as e:  # unreadable file: report, keep going
        meta = _Meta("", error=f"unreadable: {e}")
        if isinstance(e, OSError):
            return meta  # may be a passing I/O problem (e.g. a network share): try again next time
    _META[key] = (stamp, meta)
    return meta


def _candidates(folder, recursive):
    """Export folders and .oir files, matching the extensions in any case (X.OIR, Y.TIF.FRAMES)."""
    out = []
    for root, dirs, files in os.walk(folder):
        root = Path(root)
        exports = [d for d in dirs if d.lower().endswith(EXPORT_SUFFIX)]
        out += [root / d for d in exports]
        out += [root / f for f in files if f.lower().endswith(".oir")]
        if not recursive:
            break
        dirs[:] = [d for d in dirs if d not in exports]  # an export folder holds no further images
    return sorted(out)


def _read(p, naming):
    base, meta = _base(p), _metadata(p)
    why = meta.error or meta.skip_before
    if why:
        return None, [(base, why)]
    names, prefix, why = resolve_names(base, naming, meta.n_fluor)
    if names is None:
        return None, [(base, why)]
    if meta.skip_after:
        return None, [(base, meta.skip_after)]
    return Sample(base, prefix, meta.kind, p, names, meta.um_per_px, meta.width, meta.has_tl), \
        [(base, n) for n in meta.notes]


def find_samples(folder, recursive=True, naming=None):
    naming = naming or NamingConfig()
    found, skipped = {}, []
    for p in _candidates(Path(folder), recursive):
        s, notes = _read(p, naming)
        skipped += notes
        if s is None:
            continue
        old = found.get(s.base)
        if old is None:
            found[s.base] = s
        elif {old.kind, s.kind} == {"oir", "export"}:
            found[s.base] = old if old.kind == "oir" else s
            skipped.append((s.base, "using .oir; export folder ignored"))
        else:
            skipped.append((s.base, "duplicate name"))
    return list(found.values()), skipped
