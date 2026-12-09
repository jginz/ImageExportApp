from pathlib import Path

import numpy as np
import pytest

import sources
from naming import NamingConfig
from sources import find_samples, load_channels, load_export_merge

DATA = Path(__file__).parent / "data"
needs_oir_samples = pytest.mark.skipif(not list(DATA.glob("*.oir")), reason="no sample .oir files")


class FakeCh:
    def __init__(self, name, start):
        self.name, self.start_wavelength = name, start


class FakeOir:
    def __init__(self, path, shape=(2, 8, 8), dims=("C", "Y", "X"), cnames=("DAPI", "CH2_Projection")):
        self.coords = {"C": np.array(cnames)}
        self.channels = [FakeCh("DAPI", 413.0), FakeCh("CH2_Projection", None)][: len(cnames)]
        self.dims, self.sizes = dims, dict(zip(dims, shape))
        self.coord_scales = {"X": 0.5}
        self._shape = shape

    def __enter__(self): return self
    def __exit__(self, *a): return False

    def asarray(self):
        return np.arange(int(np.prod(self._shape)), dtype=np.uint16).reshape(self._shape)


def test_export_discovered_with_naming(export_folder):
    (s,), skipped = find_samples(export_folder, True, NamingConfig())
    assert s.kind == "export" and s.names == ["DAPI", "CD31", "aSMA", "Ki67"] and s.um_per_px == pytest.approx(0.31)
    assert s.key == s.base and s.width == 32 and not s.has_tl and skipped == []
    assert load_export_merge(s).size == (32, 32)
    ch = load_channels(s, include_tl=True)
    assert [c.band for c in ch] == ["blue", "green", "red", "gray"] and ch[0].max_value == 255


def test_export_tl_from_c005(export_folder_with_c005):
    s = find_samples(export_folder_with_c005, True, NamingConfig())[0][0]
    chans = load_channels(s, include_tl=True)
    assert s.has_tl and chans[-1].name == "TL" and chans[-1].is_tl and len(s.names) == 4
    assert len(load_channels(s, include_tl=False)) == 4


def test_export_without_merge_skipped(export_folder):
    next(export_folder.rglob("*_T001.tif")).unlink()
    samples, skipped = find_samples(export_folder, True, NamingConfig())
    assert samples == [] and "merged" in skipped[0][1]


def test_bad_um_normalized(tmp_path, make_export):
    make_export(tmp_path, um="0")
    assert find_samples(tmp_path, True, NamingConfig())[0][0].um_per_px is None


def test_non_recursive(tmp_path, make_export):
    make_export(tmp_path / "sub")
    assert find_samples(tmp_path, False, NamingConfig())[0] == []
    assert len(find_samples(tmp_path, True, NamingConfig())[0]) == 1


def test_oir_preferred_over_export_same_base(tmp_path, make_export, monkeypatch):
    make_export(tmp_path)
    (tmp_path / "BRPC-26_DAPI_CD31_aSMA_Ki67_20X_001.oir").write_bytes(b"x")
    monkeypatch.setattr(sources.oirfile, "OirFile", FakeOir)
    samples, skipped = find_samples(tmp_path, True, NamingConfig())
    assert len(samples) == 1 and samples[0].kind == "oir" and samples[0].has_tl
    assert any("using .oir" in why for _, why in skipped)


def test_duplicate_export_names(tmp_path, make_export):
    make_export(tmp_path / "a")
    make_export(tmp_path / "b")
    samples, skipped = find_samples(tmp_path, True, NamingConfig())
    assert len(samples) == 1 and "a" in str(samples[0].path) and skipped == [(samples[0].base, "duplicate name")]


def test_unreadable_oir_skipped(tmp_path, export_folder):
    (tmp_path / "bad_DAPI_A_B_C_40X.oir").write_bytes(b"not an oir")
    samples, skipped = find_samples(tmp_path, True, NamingConfig())
    assert len(samples) == 1 and any("bad_DAPI" in b for b, _ in skipped)


def test_multi_plane_array_max_projected(tmp_path, monkeypatch):
    (tmp_path / "x_DAPI_A_40X.oir").write_bytes(b"x")
    monkeypatch.setattr(sources.oirfile, "OirFile",
                        lambda p: FakeOir(p, (2, 3, 8, 8), ("C", "Z", "Y", "X")))
    (s,), skipped = find_samples(tmp_path, True, NamingConfig())
    assert any("3 planes, used max projection" in why for _, why in skipped)
    ch = load_channels(s, include_tl=True)
    assert ch[0].data.shape == (8, 8) and ch[-1].is_tl and ch[-1].max_value == 65535
    full = FakeOir(None, (2, 3, 8, 8), ("C", "Z", "Y", "X")).asarray()
    assert np.array_equal(ch[0].data, full[0].max(axis=0))


@needs_oir_samples
def test_real_oir_channels():
    s = find_samples(DATA, False, NamingConfig())[0]
    s = next(x for x in s if x.base.startswith("2927-1"))
    ch = load_channels(s, include_tl=True)
    assert s.names == ["DAPI", "NG2", "SMA", "EBF1"] and s.um_per_px == pytest.approx(0.31074, rel=1e-3)
    assert [c.band for c in ch] == ["blue", "red", "green", "gray", "gray"] and ch[-1].name == "TL" and ch[0].max_value == 65535
    assert s.width == 1024 and s.has_tl and ch[0].data.shape == (1024, 1024)


# ---- final-review fixes -------------------------------------------------------

import os

from naming import Slot


def test_extensions_match_in_any_case(tmp_path, make_export, monkeypatch):
    d = make_export(tmp_path / "sub")
    d.rename(d.with_name(d.name[: -len(".tif.frames")] + ".TIF.FRAMES"))
    (tmp_path / "Y_DAPI_A_40X.OIR").write_bytes(b"x")
    monkeypatch.setattr(sources.oirfile, "OirFile", FakeOir)
    samples, skipped = find_samples(tmp_path, True, NamingConfig())
    assert sorted((s.kind, s.base) for s in samples) == [("export", "BRPC-26_DAPI_CD31_aSMA_Ki67_20X_001"),
                                                         ("oir", "Y_DAPI_A_40X")]
    assert [s.base for s in find_samples(tmp_path, False, NamingConfig())[0]] == ["Y_DAPI_A_40X"]


def test_metadata_cache_skips_reopening_until_the_file_changes(tmp_path, monkeypatch):
    f = tmp_path / "x_DAPI_A_40X.oir"
    f.write_bytes(b"x")
    opened = []
    monkeypatch.setattr(sources.oirfile, "OirFile",
                        lambda p: opened.append(p) or FakeOir(p, (2, 3, 8, 8), ("C", "Z", "Y", "X")))
    (s1,), notes1 = find_samples(tmp_path, True, NamingConfig())
    (s2,), notes2 = find_samples(tmp_path, True, NamingConfig(slots=[Slot("fixed", label="Hoechst")]))
    assert len(opened) == 1  # a naming change only re-runs the naming
    assert s1.names == ["DAPI"] and s2.names == ["Hoechst"] and notes1 == notes2
    assert (s2.kind, s2.path, s2.um_per_px, s2.width, s2.has_tl, s2.prefix) == \
           (s1.kind, s1.path, s1.um_per_px, s1.width, s1.has_tl, s1.prefix)
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 5 * 10**9))
    find_samples(tmp_path, True, NamingConfig())
    assert len(opened) == 2


def test_metadata_cache_keeps_unreadable_files_skipped(tmp_path, monkeypatch):
    (tmp_path / "bad_DAPI_A_40X.oir").write_bytes(b"x")
    opened = []

    def boom(p):
        opened.append(p)
        raise ValueError("not an oir")
    monkeypatch.setattr(sources.oirfile, "OirFile", boom)
    for start in ("DAPI", "D", "DA"):
        samples, skipped = find_samples(tmp_path, True, NamingConfig(start_word=start))
        assert samples == [] and skipped == [("bad_DAPI_A_40X", "unreadable: not an oir")]
    assert len(opened) == 1


def test_export_metadata_cached(tmp_path, make_export, monkeypatch):
    make_export(tmp_path)
    (s1,), _ = find_samples(tmp_path, True, NamingConfig())
    opened = []
    real = sources.Image.open
    monkeypatch.setattr(sources.Image, "open", lambda *a, **k: opened.append(a) or real(*a, **k))
    (s2,), _ = find_samples(tmp_path, True, NamingConfig(slots=[Slot("fixed", label=x) for x in "ABCD"]))
    assert opened == [] and s2.names == list("ABCD") and (s2.width, s2.um_per_px) == (s1.width, s1.um_per_px)
