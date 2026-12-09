"""Pure helpers of the main window (no display needed)."""
import pytest

import core
from app import int_field, merge_settings, open_command, set_aside
from sources import find_samples


def test_merge_settings_keeps_edits_and_fills_channels(make_export, tmp_path):
    make_export(tmp_path, c005=True)
    make_export(tmp_path, base="X_DAPI_A_B_C_20X_002")
    samples, _ = find_samples(tmp_path)
    old = core.default_settings(samples[:1])
    st = old[samples[0].key]
    del st.channels["TL"]                      # e.g. saved before TL existed
    st.channels["CD31"].hi = 99
    old["gone"] = core.SampleSettings({})       # no longer found
    out = merge_settings(samples, old)
    assert set(out) == {s.key for s in samples}
    assert out[samples[0].key] is st and st.channels["CD31"].hi == 99 and "TL" in st.channels
    assert out[samples[1].key].channels.keys() == {"DAPI", "A", "B", "C"}


def test_int_field():
    assert int_field(" 12 ", "Label size", 8, 36) == 12
    for bad in ("7", "37", "12.5", "", "x"):
        with pytest.raises(ValueError, match="Label size"):
            int_field(bad, "Label size", 8, 36)


def test_open_command():
    assert open_command("/x/a.pptx", "darwin") == ["open", "/x/a.pptx"]
    assert open_command("/x/a.pptx", "linux") == ["xdg-open", "/x/a.pptx"]
    assert open_command("C:/a.pptx", "win32") is None  # os.startfile instead


def test_set_aside_picks_a_free_name(tmp_path):
    f = tmp_path / ".confocal_deck.json"
    for i, expect in enumerate([".confocal_deck.json.bak", ".confocal_deck.json.bak1", ".confocal_deck.json.bak2"]):
        f.write_text(str(i))
        dst = set_aside(f)
        assert dst.name == expect and dst.read_text() == str(i) and not f.exists()


# ---- final-review fixes -------------------------------------------------------

import queue
import threading
from pathlib import Path

import store
from app import work
from naming import NamingConfig, Slot


def _drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def test_names_change_moves_settings_by_position(make_export, tmp_path):
    make_export(tmp_path, c005=True)
    (s,), _ = find_samples(tmp_path)
    settings = merge_settings([s], {})
    st = settings[s.key]
    st.channels["CD31"].hi, st.channels["CD31"].locked = 99, True    # C2
    st.channels["aSMA"].visible = False                              # C3
    st.channels["TL"].hi = 7
    st.channels["stale"] = core.ChannelSetting(hi=1)                 # a name no longer used
    swapped = NamingConfig(slots=[Slot("word", 1), Slot("word", 3), Slot("word", 2), Slot("word", 4)])
    (s2,), _ = find_samples(tmp_path, naming=swapped)
    assert s2.names == ["DAPI", "aSMA", "CD31", "Ki67"]
    out = merge_settings([s2], settings)
    st = out[s.key]
    assert list(st.channels) == ["DAPI", "aSMA", "CD31", "Ki67", "TL"] and st.names == s2.names
    assert st.channels["aSMA"].hi == 99 and st.channels["aSMA"].locked      # still on image C2
    assert not st.channels["CD31"].visible and st.channels["CD31"].hi is None  # still on image C3
    assert st.channels["TL"].hi == 7


def test_saved_names_remap_on_load(make_export, tmp_path):
    make_export(tmp_path)
    (s,), _ = find_samples(tmp_path)
    settings = merge_settings([s], {})
    settings[s.key].channels["CD31"].hi = 99   # image C2, saved while it was called CD31
    store.save_review(tmp_path, settings, None)
    loaded, _, _ = store.load_review(tmp_path)
    fixed = NamingConfig(slots=[Slot("word", 1), Slot("fixed", label="PECAM"), Slot("word", 3), Slot("word", 4)])
    (s2,), _ = find_samples(tmp_path, naming=fixed)
    st = merge_settings([s2], loaded)[s.key]
    assert st.channels["PECAM"].hi == 99 and "CD31" not in st.channels


def _three_with_bad(make_export, root, bad):
    bases = [f"S{i}_DAPI_CD31_aSMA_Ki67_20X_001" for i in range(3)]
    for b in bases:
        make_export(root, base=b)
    for i in bad:
        (Path(root) / f"{bases[i]}.tif.frames" / f"{bases[i]}_C002T001.tif").write_bytes(b"junk")
    samples, _ = find_samples(root)
    return bases, samples, core.default_settings(samples)


@pytest.mark.parametrize("kind", ["pptx", "png"])
def test_work_reports_skipped_images(make_export, tmp_path, kind):
    bases, samples, settings = _three_with_bad(make_export, tmp_path / "in", [1])
    q = queue.Queue()
    out = tmp_path / ("d.pptx" if kind == "pptx" else "png")
    work(q, kind, samples, settings, core.Options(), out, threading.Event())
    msgs = _drain(q)
    assert any(m[0] == "progress" and m[3].startswith(f"skipped {bases[1]}: ") for m in msgs)
    assert msgs[-1][0] == "done" and "(1 skipped — see log)" in msgs[-1][1]
    assert ("Saved 2 slides" if kind == "pptx" else "Saved PNGs for 2 images") in msgs[-1][1]


def test_work_all_failing_is_an_error_naming_the_first(make_export, tmp_path):
    bases, samples, settings = _three_with_bad(make_export, tmp_path / "in", [0, 1, 2])
    q = queue.Queue()
    work(q, "pptx", samples, settings, core.Options(), tmp_path / "d.pptx", threading.Event())
    last = _drain(q)[-1]
    assert last[0] == "error" and bases[0] in last[1]
    assert not (tmp_path / "d.pptx").exists()


@pytest.mark.parametrize("kind", ["pptx", "png"])
def test_work_counts_only_included_when_given_every_sample(make_export, tmp_path, kind):
    bases, samples, settings = _three_with_bad(make_export, tmp_path / "in", [])
    settings[samples[0].key].include = False
    q = queue.Queue()
    out = tmp_path / ("d.pptx" if kind == "pptx" else "png")
    work(q, kind, samples, settings, core.Options(), out, threading.Event())
    last = _drain(q)[-1]
    assert last[0] == "done" and ("Saved 2 slides" if kind == "pptx" else "Saved PNGs for 2 images") in last[1]
