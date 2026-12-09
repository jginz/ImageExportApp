import threading
from pathlib import Path

import pytest
from PIL import Image
from pptx import Presentation

import core
from core import Options, build_deck, default_settings, effective_roi, export_pngs, render_figure
from conftest import needs_oir_samples, OIR_FILES
from sources import find_samples


def _setup(folder, **kw):
    samples, _ = find_samples(folder)
    return samples, default_settings(samples)


def _names(path, i=0):
    return [sh.name for sh in Presentation(path).slides[i].shapes]


def test_deck_has_tl_panel(export_folder_with_c005, tmp_path):
    samples, settings = _setup(export_folder_with_c005)
    assert build_deck(samples, tmp_path / "d.pptx", Options(include_tl=True), settings)
    names = _names(tmp_path / "d.pptx")
    assert "TL" in names and "Label TL" in names and "Merge" in names


def test_no_tl_by_default(export_folder_with_c005, tmp_path):
    samples, settings = _setup(export_folder_with_c005)
    build_deck(samples, tmp_path / "d.pptx", Options(), settings)
    assert "TL" not in _names(tmp_path / "d.pptx")


def test_five_panels_grid(export_folder_with_c005, tmp_path):
    samples, settings = _setup(export_folder_with_c005)
    build_deck(samples, tmp_path / "d.pptx", Options(include_tl=True), settings)
    pics = [sh for sh in Presentation(tmp_path / "d.pptx").slides[0].shapes if sh.name in ("DAPI", "CD31", "aSMA", "Ki67", "TL")]
    assert len(pics) == 5 and len({p.width for p in pics}) == 1
    assert len({p.top for p in pics}) == 2


def test_four_panels_match_2x2(export_folder, tmp_path):
    samples, settings = _setup(export_folder)
    build_deck(samples, tmp_path / "d.pptx", Options(), settings)
    sh = {s.name: s for s in Presentation(tmp_path / "d.pptx").slides[0].shapes}
    first = sh[samples[0].names[0]]
    assert first.left / 914400 == pytest.approx(5.15, abs=1e-3)
    assert first.top / 914400 == pytest.approx(1.05, abs=1e-3)
    assert first.width / 914400 == pytest.approx(2.05, abs=1e-3)


def test_cancel_writes_nothing(export_folder, tmp_path):
    samples, settings = _setup(export_folder)
    ev = threading.Event()
    ev.set()
    assert build_deck(samples, tmp_path / "d.pptx", Options(), settings, cancel=ev) is False
    assert not (tmp_path / "d.pptx").exists()
    assert export_pngs(samples, tmp_path / "png", Options(), settings=settings, cancel=ev) == 0


def test_cancel_midway_keeps_written_pngs(make_export, tmp_path):
    for i in range(3):
        make_export(tmp_path / "in", base=f"S{i}_DAPI_CD31_aSMA_Ki67_20X_001")
    samples, settings = _setup(tmp_path / "in")
    ev = threading.Event()
    n = export_pngs(samples, tmp_path / "png", Options(), settings=settings,
                    progress=lambda i, t, m: ev.set() if i == 1 else None, cancel=ev)
    assert n == 2 and len(list((tmp_path / "png").glob("*.png"))) == 2


def test_fixed_roi_box_drawn(export_folder, tmp_path):
    samples, settings = _setup(export_folder)
    settings[samples[0].key].roi_center = (0.5, 0.5)
    build_deck(samples, tmp_path / "d.pptx", Options(roi_size_um=5.0), settings)
    assert "ROI" in _names(tmp_path / "d.pptx")


def test_effective_roi(export_folder):
    samples, settings = _setup(export_folder)
    s, st = samples[0], settings[samples[0].key]
    assert effective_roi(st, s, Options(roi_size_um=5.0)) is None
    st.roi_free = (0.1, 0.1, 0.3)
    assert effective_roi(st, s, Options()) == (0.1, 0.1, 0.3)
    st.roi_center = (0.5, 0.5)
    x, y, side = effective_roi(st, s, Options(roi_size_um=3.1))
    assert side == pytest.approx(3.1 / 0.31 / s.width) and x == pytest.approx(0.5 - side / 2)


def test_settings_not_mutated(export_folder, tmp_path):
    samples, settings = _setup(export_folder)
    before = {n: (c.lo, c.hi) for n, c in settings[samples[0].key].channels.items()}
    build_deck(samples, tmp_path / "d.pptx", Options(), settings)
    assert {n: (c.lo, c.hi) for n, c in settings[samples[0].key].channels.items()} == before


def test_missing_settings_key_uses_defaults(export_folder, tmp_path):
    samples, _ = _setup(export_folder)
    assert build_deck(samples, tmp_path / "d.pptx", Options(), {})


def test_excluded_sample_skipped(export_folder, tmp_path):
    samples, settings = _setup(export_folder)
    settings[samples[0].key].include = False
    build_deck(samples, tmp_path / "d.pptx", Options(), settings)
    assert len(Presentation(tmp_path / "d.pptx").slides) == 0


def test_untouched_uses_original_merge(export_folder):
    samples, settings = _setup(export_folder)
    s = samples[0]
    im = core.merge_image(s, settings[s.key], [], 64, Options(scale_bar=False))
    assert im.getpixel((32, 32)) == (50, 50, 50)


def test_png_size_unchanged(export_folder_with_c005, tmp_path):
    samples, settings = _setup(export_folder_with_c005)
    assert export_pngs(samples, tmp_path / "p", Options(include_tl=True), settings=settings) == 1
    assert Image.open(tmp_path / "p" / f"{samples[0].base}.png").size == (3000, 1688)


def test_render_figure_size_and_hidden_channel(export_folder):
    samples, settings = _setup(export_folder)
    settings[samples[0].key].channels["CD31"].visible = False
    assert render_figure(samples[0], settings[samples[0].key], Options(show_merge=False)).size == (3000, 1688)


@needs_oir_samples
def test_oir_deck_builds(tmp_path):
    folder = OIR_FILES[0].parent
    samples, _ = find_samples(folder)
    samples = [s for s in samples if s.kind == "oir"]
    assert len(samples) == 2
    out = tmp_path / "d.pptx"
    assert build_deck(samples, out, Options(image_px=300, group_dividers=False), default_settings(samples))
    prs = Presentation(out)
    assert len(prs.slides) == 2
    for sl in prs.slides:
        names = [sh.name for sh in sl.shapes]
        assert "Merge" in names and sum(n.startswith("Label ") for n in names) == 4


@pytest.mark.parametrize("show_merge", [True, False])
def test_two_panels_keep_2x2_positions(export_folder, tmp_path, show_merge):
    samples, settings = _setup(export_folder)
    st = settings[samples[0].key]
    st.channels["CD31"].visible = False
    st.channels["aSMA"].visible = False
    opts = Options(show_merge=show_merge)
    left = 0.65 + 4.2 + 0.3 if show_merge else (10 - 4.2) / 2
    top, _, cells = core._layout(2, opts)
    assert len(cells) == 2
    for (x, y, side), col in zip(cells, (0, 1)):
        assert (x, y, side) == pytest.approx((left + col * 2.15, 1.05, 2.05))
    build_deck(samples, tmp_path / "d.pptx", opts, settings)
    sh = {s.name: s for s in Presentation(tmp_path / "d.pptx").slides[0].shapes}
    for name, col in (("DAPI", 0), ("Ki67", 1)):
        p = sh[name]
        assert p.left / 914400 == pytest.approx(left + col * 2.15, abs=1e-3)
        assert p.top / 914400 == pytest.approx(1.05, abs=1e-3)
        assert p.width / 914400 == pytest.approx(2.05, abs=1e-3)


def test_fixed_size_applies_to_free_roi_centre(export_folder):
    samples, settings = _setup(export_folder)
    s, st = samples[0], settings[samples[0].key]
    st.roi_free = (0.2, 0.3, 0.4)  # centre (0.4, 0.5)
    x, y, side = effective_roi(st, s, Options(roi_size_um=3.1))
    assert side == pytest.approx(3.1 / 0.31 / s.width)
    assert (x + side / 2, y + side / 2) == (pytest.approx(0.4), pytest.approx(0.5))
    st.roi_center = (0.6, 0.6)  # an explicit centre wins
    x, y, side = effective_roi(st, s, Options(roi_size_um=3.1))
    assert (x + side / 2, y + side / 2) == (pytest.approx(0.6), pytest.approx(0.6))
    assert effective_roi(st, s, Options()) == (0.2, 0.3, 0.4)  # no size: freehand as before


# ---- final-review fixes -------------------------------------------------------

import os
import stat
from pathlib import Path

import pptx.presentation


def _corrupt_channel(folder, base, k=2):
    (Path(folder) / f"{base}.tif.frames" / f"{base}_C00{k}T001.tif").write_bytes(b"not a tif")


def _three(make_export, root):
    bases = [f"S{i}_DAPI_CD31_aSMA_Ki67_20X_001" for i in range(3)]
    for b in bases:
        make_export(root, base=b)
    return bases


def test_bad_image_is_skipped_and_the_rest_is_built(make_export, tmp_path):
    bases = _three(make_export, tmp_path / "in")
    _corrupt_channel(tmp_path / "in", bases[1])
    samples, settings = _setup(tmp_path / "in")
    msgs, skipped = [], []
    assert build_deck(samples, tmp_path / "d.pptx", Options(), settings,
                      progress=lambda i, n, m: msgs.append(m), skipped=skipped)
    assert len(Presentation(tmp_path / "d.pptx").slides) == 2
    assert [b for b, _ in skipped] == [bases[1]]
    assert any(m.startswith(f"skipped {bases[1]}: ") for m in msgs) and msgs[-1] == "done"
    skipped = []
    assert export_pngs(samples, tmp_path / "png", Options(), settings=settings, skipped=skipped) == 2
    assert sorted(p.name for p in (tmp_path / "png").iterdir()) == [f"{bases[0]}.png", f"{bases[2]}.png"]
    assert [b for b, _ in skipped] == [bases[1]]


def test_every_image_failing_writes_nothing_and_names_the_first(make_export, tmp_path):
    bases = _three(make_export, tmp_path / "in")
    for b in bases:
        _corrupt_channel(tmp_path / "in", b)
    samples, settings = _setup(tmp_path / "in")
    with pytest.raises(RuntimeError, match=bases[0]):
        build_deck(samples, tmp_path / "d.pptx", Options(), settings)
    assert not (tmp_path / "d.pptx").exists()
    with pytest.raises(RuntimeError, match=bases[0]):
        export_pngs(samples, tmp_path / "png", Options(), settings=settings)
    assert not list((tmp_path / "png").glob("*"))


def test_cancel_still_reported_with_skips(make_export, tmp_path):
    bases = _three(make_export, tmp_path / "in")
    _corrupt_channel(tmp_path / "in", bases[0])
    samples, settings = _setup(tmp_path / "in")
    ev = threading.Event()
    assert build_deck(samples, tmp_path / "d.pptx", Options(), settings,
                      progress=lambda i, n, m: ev.set() if m.startswith("skipped") else None, cancel=ev) is False
    assert not (tmp_path / "d.pptx").exists()


def test_failed_deck_save_keeps_the_old_deck(export_folder, tmp_path, monkeypatch):
    samples, settings = _setup(export_folder)
    out = tmp_path / "out"
    out.mkdir()
    deck = out / "d.pptx"
    deck.write_bytes(b"old deck")

    def bad_save(self, file):
        Path(file).write_bytes(b"partial")
        raise OSError("disk full")
    monkeypatch.setattr(pptx.presentation.Presentation, "save", bad_save)
    with pytest.raises(OSError):
        build_deck(samples, deck, Options(), settings)
    assert deck.read_bytes() == b"old deck" and [p.name for p in out.iterdir()] == ["d.pptx"]


def test_failed_png_save_keeps_the_old_png(export_folder, tmp_path, monkeypatch):
    samples, settings = _setup(export_folder)
    out = tmp_path / "png"
    out.mkdir()
    old = out / f"{samples[0].base}.png"
    old.write_bytes(b"old png")

    def bad_save(self, fp, *a, **k):
        Path(fp).write_bytes(b"partial")
        raise OSError("disk full")
    monkeypatch.setattr(Image.Image, "save", bad_save)
    with pytest.raises(OSError):
        export_pngs(samples, out, Options(), settings=settings)
    assert old.read_bytes() == b"old png" and [p.name for p in out.iterdir()] == [old.name]


def test_outputs_are_complete_and_readable_by_others(export_folder, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "UMASK", 0o022)
    samples, settings = _setup(export_folder)
    out = tmp_path / "out"
    out.mkdir()
    assert build_deck(samples, out / "d.pptx", Options(), settings)
    assert export_pngs(samples, out, Options(), settings=settings) == 1
    assert sorted(p.name for p in out.iterdir()) == sorted(["d.pptx", f"{samples[0].base}.png"])
    assert len(Presentation(out / "d.pptx").slides) == 1
    assert Image.open(out / f"{samples[0].base}.png").size == (3000, 1688)
    if os.name == "posix":
        assert {stat.S_IMODE(p.stat().st_mode) for p in out.iterdir()} == {0o644}


def _merge_blob(path):
    return next(sh for sh in Presentation(path).slides[0].shapes if sh.name == "Merge").image.blob


def test_tl_is_never_part_of_the_merge(export_folder_with_c005, tmp_path):
    samples, settings = _setup(export_folder_with_c005)
    s = samples[0]
    settings[s.key].channels["CD31"].hi = 200  # touched: the merge is built from the channels
    settings[s.key].channels["TL"].lo, settings[s.key].channels["TL"].hi = 0, 50  # a bright TL
    build_deck(samples, tmp_path / "tl.pptx", Options(include_tl=True), settings)
    build_deck(samples, tmp_path / "no.pptx", Options(include_tl=False), settings)
    assert "TL" in _names(tmp_path / "tl.pptx") and "TL" not in _names(tmp_path / "no.pptx")
    assert _merge_blob(tmp_path / "tl.pptx") == _merge_blob(tmp_path / "no.pptx")
    box = tuple(round(v * core.FIG_DPI) for v in (0.65, 1.05, 0.65 + 4.2, 1.05 + 4.2))
    with_tl = render_figure(s, settings[s.key], Options(include_tl=True)).crop(box)
    without = render_figure(s, settings[s.key], Options(include_tl=False)).crop(box)
    assert with_tl.tobytes() == without.tobytes()


@needs_oir_samples
def test_tl_is_never_part_of_the_oir_merge(tmp_path):
    samples, _ = find_samples(OIR_FILES[0].parent)
    s = next(x for x in samples if x.kind == "oir" and x.has_tl)
    settings = default_settings([s])
    a = core._prepare(s, settings[s.key], Options(include_tl=True), 200, 100)
    b = core._prepare(s, settings[s.key], Options(include_tl=False), 200, 100)
    assert [n for n, _, _ in a["panels"]][-1] == "TL" and "TL" not in [n for n, _, _ in b["panels"]]
    assert a["merge"].tobytes() == b["merge"].tobytes()


# ---- stain-set grouping -------------------------------------------------------------------------

from pptx.dml.color import RGBColor  # noqa: E402
from sources import Sample  # noqa: E402

SET_A = "BRPC-26_DAPI_CD31_aSMA_Ki67_20X_00{}"
SET_B = "X_DAPI_LEL_Ki67_SFN_20X_00{}"


def _stub(base, names, kind="export", has_tl=False):
    return Sample(base=base, prefix=base.split("_")[0], kind=kind, path=Path(base), names=list(names),
                  um_per_px=None, width=32, has_tl=has_tl)


def _two_sets(make_export, root, a=2, b=1):
    bases = [SET_A.format(i) for i in range(1, a + 1)] + [SET_B.format(i) for i in range(1, b + 1)]
    for base in bases:
        make_export(root, base=base)
    return bases


def _slide_names(path):
    return [[sh.name for sh in sl.shapes] for sl in Presentation(path).slides]


def _kinds(path):
    return ["Divider" if "Divider" in names else "img" for names in _slide_names(path)]


def _text_of(slide, name):
    return next(sh for sh in slide.shapes if sh.name == name).text_frame.text


def test_order_insensitive_and_tl_ignored():
    a = _stub("P_a_001", ["DAPI", "NG2", "SMA"], has_tl=True)
    b = _stub("P_b_001", ["DAPI", "SMA", "NG2"])
    groups = core.group_samples([a, b], [])
    assert len(groups) == 1 and groups[0][0] == ("DAPI", "NG2", "SMA") and len(groups[0][1]) == 2
    assert core.stain_key(a) == core.stain_key(b)


def test_group_order_follows_prefix_order():
    a1, a2 = _stub("A_1", ["DAPI", "X"]), _stub("A_2", ["DAPI", "X"])
    b1, b2 = _stub("B_1", ["DAPI", "Y"]), _stub("B_2", ["DAPI", "X"])
    groups = core.group_samples([a1, a2, b1, b2], ["B", "A"])
    assert [k for k, _ in groups] == [("DAPI", "Y"), ("DAPI", "X")]
    assert [s.base for s in groups[1][1]] == ["B_2", "A_1", "A_2"]  # B_2 is first under the prefix order
    assert [s.base for s in groups[0][1]] == ["B_1"]


def test_apply_to_group_only_same_group_same_kind_unlocked():
    src = _stub("A_1", ["DAPI", "X"])
    same = _stub("A_2", ["X", "DAPI"])
    locked = _stub("A_3", ["DAPI", "X"])
    other_set = _stub("A_4", ["DAPI", "Y"])
    raw = _stub("A_5", ["DAPI", "X"], kind="oir")
    samples = [src, same, locked, other_set, raw]
    settings = default_settings(samples)
    settings["A_1"].channels["X"] = core.ChannelSetting(lo=10, hi=99, auto=False)
    settings["A_3"].channels["X"].locked = True
    core.apply_to_group(settings, "A_1", samples)
    assert (settings["A_2"].channels["X"].lo, settings["A_2"].channels["X"].hi) == (10, 99)
    assert settings["A_3"].channels["X"].hi is None
    assert settings["A_5"].channels["X"].hi is None
    assert "X" not in settings["A_4"].channels and settings["A_4"].channels["DAPI"].hi is None
    assert settings["A_2"].channels["DAPI"].hi is None  # DAPI was not changed in the source


def test_deck_has_divider_per_group_when_two_or_more(make_export, tmp_path):
    _two_sets(make_export, tmp_path / "in")
    samples, settings = _setup(tmp_path / "in")
    assert build_deck(samples, tmp_path / "d.pptx", Options(), settings)
    assert _kinds(tmp_path / "d.pptx") == ["Divider", "img", "img", "Divider", "img"]
    slides = Presentation(tmp_path / "d.pptx").slides
    assert _text_of(slides[0], "Divider") == "DAPI · CD31 · aSMA · Ki67"
    assert _text_of(slides[0], "Divider count") == "2 images"
    assert _text_of(slides[3], "Divider count") == "1 image"


def test_no_divider_for_single_group_or_option_off(make_export, tmp_path):
    _two_sets(make_export, tmp_path / "in", b=0)
    samples, settings = _setup(tmp_path / "in")
    build_deck(samples, tmp_path / "one.pptx", Options(), settings)
    assert _kinds(tmp_path / "one.pptx") == ["img", "img"]
    _two_sets(make_export, tmp_path / "in2")
    samples, settings = _setup(tmp_path / "in2")
    build_deck(samples, tmp_path / "off.pptx", Options(group_dividers=False), settings)
    assert _kinds(tmp_path / "off.pptx") == ["img", "img", "img"]


def test_divider_counts_only_included_and_skips_empty_group(make_export, tmp_path):
    bases = _two_sets(make_export, tmp_path / "in", a=3, b=1)
    samples, settings = _setup(tmp_path / "in")
    settings[bases[2]].include = False
    build_deck(samples, tmp_path / "d.pptx", Options(), settings)
    slides = Presentation(tmp_path / "d.pptx").slides
    assert _text_of(slides[0], "Divider count") == "2 images"
    settings[bases[3]].include = False  # group B now has no included image
    build_deck(samples, tmp_path / "e.pptx", Options(), settings)
    assert _kinds(tmp_path / "e.pptx") == ["img", "img"]  # one group left: no divider at all


def test_divider_survives_skipped_image_and_absent_for_all_failed_group(make_export, tmp_path):
    bases = _two_sets(make_export, tmp_path / "in", a=3, b=1)
    _corrupt_channel(tmp_path / "in", bases[0])  # the first image of group A fails; the divider waits
    samples, settings = _setup(tmp_path / "in")
    skipped = []
    assert build_deck(samples, tmp_path / "d.pptx", Options(), settings, skipped=skipped)
    assert _kinds(tmp_path / "d.pptx") == ["Divider", "img", "img", "Divider", "img"]
    assert _text_of(Presentation(tmp_path / "d.pptx").slides[0], "Divider count") == "2 images"
    assert [b for b, _ in skipped] == [bases[0]]
    _corrupt_channel(tmp_path / "in", bases[3])  # group B fails entirely: no divider for it
    skipped = []
    assert build_deck(samples, tmp_path / "e.pptx", Options(), settings, skipped=skipped)
    assert _kinds(tmp_path / "e.pptx") == ["Divider", "img", "img"]
    assert len(skipped) == 2


def _title_runs(path, i=0):
    title = next(sh for sh in Presentation(path).slides[i].shapes if sh.name == "Divider")
    return [(r.text, r.font.color.rgb) for r in title.text_frame.paragraphs[0].runs]


def test_divider_title_runs_use_dark_palette_by_band(make_export, tmp_path):
    _two_sets(make_export, tmp_path / "in")
    samples, settings = _setup(tmp_path / "in")
    build_deck(samples, tmp_path / "d.pptx", Options(), settings)
    runs = dict(_title_runs(tmp_path / "d.pptx"))
    rgb = RGBColor.from_string
    assert runs["DAPI"] == rgb("2563EB") and runs["aSMA"] == rgb("DC2626")  # fixture: blue, green, red, gray
    assert runs["CD31"] == rgb("16A34A") and runs["Ki67"] == rgb("4B5563")
    assert core.DIVIDER_COLORS == {"blue": "2563EB", "red": "DC2626", "green": "16A34A", "gray": "4B5563"}
    title = next(sh for sh in Presentation(tmp_path / "d.pptx").slides[0].shapes if sh.name == "Divider")
    assert title.text_frame.paragraphs[0].runs[0].font.size.pt == 32


def test_divider_color_not_lost_when_channel_hidden_on_first_image(make_export, tmp_path):
    _two_sets(make_export, tmp_path / "in")
    samples, settings = _setup(tmp_path / "in")
    settings[SET_A.format(1)].channels["aSMA"].visible = False  # hidden on the first image only
    build_deck(samples, tmp_path / "d.pptx", Options(), settings)
    assert dict(_title_runs(tmp_path / "d.pptx"))["aSMA"] == RGBColor.from_string("DC2626")
    settings[SET_A.format(2)].channels["aSMA"].visible = False  # hidden everywhere: still its loaded band
    build_deck(samples, tmp_path / "e.pptx", Options(), settings)
    assert dict(_title_runs(tmp_path / "e.pptx"))["aSMA"] == RGBColor.from_string("DC2626")


def test_divider_color_survives_failed_first_image(make_export, tmp_path):
    bases = _two_sets(make_export, tmp_path / "in", a=2, b=1)
    _corrupt_channel(tmp_path / "in", bases[0])
    samples, settings = _setup(tmp_path / "in")
    assert build_deck(samples, tmp_path / "d.pptx", Options(), settings, skipped=[])
    assert dict(_title_runs(tmp_path / "d.pptx"))["CD31"] == RGBColor.from_string("16A34A")


def test_group_order_and_divider_title_ignore_unticked_first_image(make_export, tmp_path):
    root = tmp_path / "in"
    a1 = SET_A.format(1)                                   # CD31 set, first image
    b1 = SET_B.format(1)                                   # LEL set
    c1 = "Z_DAPI_aSMA_CD31_Ki67_20X_001"                   # CD31 set again, names in another order
    for base in (a1, b1, c1):
        make_export(root, base=base)
    samples, settings = _setup(root)
    build_deck(samples, tmp_path / "all.pptx", Options(), settings)
    full = [_text_of(sl, "Divider") for sl in Presentation(tmp_path / "all.pptx").slides if "Divider" in [s.name for s in sl.shapes]]
    assert full == ["DAPI \u00b7 CD31 \u00b7 aSMA \u00b7 Ki67", "DAPI \u00b7 LEL \u00b7 Ki67 \u00b7 SFN"]
    settings[a1].include = False
    build_deck(samples, tmp_path / "d.pptx", Options(), settings)
    slides = Presentation(tmp_path / "d.pptx").slides
    assert _kinds(tmp_path / "d.pptx") == ["Divider", "img", "Divider", "img"]
    assert [_text_of(slides[i], "Divider") for i in (0, 2)] == full  # same order and same title as the tree's
    assert _text_of(slides[0], "Divider count") == "1 image"


def test_divider_precedes_first_image_with_tl_on(make_export, tmp_path):
    _two_sets(make_export, tmp_path / "in", a=1, b=1)
    samples, settings = _setup(tmp_path / "in")
    build_deck(samples, tmp_path / "d.pptx", Options(include_tl=True), settings)
    assert _kinds(tmp_path / "d.pptx") == ["Divider", "img", "Divider", "img"]
