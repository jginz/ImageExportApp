import json

import numpy as np

import store
from core import (ChannelSetting, SampleSettings, apply_to_all, default_settings, resolve_windows)
from sources import Channel, Sample
from store import load_prefs, load_review, save_prefs, save_review


def test_apply_to_all_matches_by_name():
    a = SampleSettings({"DAPI": ChannelSetting(5, 200), "CD31": ChannelSetting(10, 90)})
    b = SampleSettings({"CD31": ChannelSetting(), "DAPI": ChannelSetting(locked=True)})
    s = {"a": a, "b": b}; apply_to_all(s, "a")
    assert (b.channels["CD31"].lo, b.channels["CD31"].hi) == (10, 90) and b.channels["DAPI"].lo == 0


def test_review_roundtrip(tmp_path):
    st = {"img1": SampleSettings({"DAPI": ChannelSetting(3, 900, visible=False, auto=False)}, include=False, roi_center=(0.4, 0.5))}
    save_review(tmp_path, st, 50.0)
    got, size, warn = load_review(tmp_path)
    assert got == st and size == 50.0 and warn is None


def test_roi_free_roundtrip_and_no_temp_left(tmp_path):
    st = {"a": SampleSettings({}, roi_center=(0.1, 0.2), roi_free=(0.1, 0.2, 0.3))}
    save_review(tmp_path, st, None)
    got, size, _ = load_review(tmp_path)
    assert got == st and size is None
    assert [p.name for p in tmp_path.iterdir()] == [".confocal_deck.json"]


def test_corrupt_review_file_ignored(tmp_path):
    (tmp_path / ".confocal_deck.json").write_text("{not json")
    got, size, warn = load_review(tmp_path)
    assert got == {} and size is None and warn


def test_missing_wrong_version_bad_shape(tmp_path):
    assert load_review(tmp_path) == ({}, None, None)
    f = tmp_path / ".confocal_deck.json"
    f.write_text(json.dumps({"version": 1, "samples": {}}))
    assert load_review(tmp_path)[2]
    f.write_text(json.dumps({"version": 2, "samples": {"a": {"channels": 5}}}))
    got, size, warn = load_review(tmp_path)
    assert got == {} and size is None and warn


def test_prefs_roundtrip_and_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFOCAL_DECK_CONFIG_DIR", str(tmp_path / "cfg"))
    assert load_prefs() == {}
    save_prefs({"a": 1})
    assert load_prefs() == {"a": 1}
    (tmp_path / "cfg" / "prefs.json").write_text("nope")
    assert load_prefs() == {}


def _sample(has_tl):
    return Sample("img", "p", "oir", None, ["DAPI", "CD31"], 0.3, 10, has_tl)


def test_default_settings_and_untouched():
    st = default_settings([_sample(True)])["img"]
    assert list(st.channels) == ["DAPI", "CD31", "TL"] and st.is_untouched()
    st.channels["TL"].lo = 50
    assert st.is_untouched()
    st.channels["CD31"].hi = 255
    assert st.is_untouched()
    st.channels["CD31"].hi = None; st.channels["DAPI"].visible = False
    assert not st.is_untouched()


def test_resolve_windows():
    rng = np.random.default_rng(0)
    d16 = rng.integers(100, 5000, (20, 20)).astype(np.uint16)
    d8 = np.full((4, 4), 7, np.uint8)
    chans = [Channel("DAPI", d16, (0, 0, 1), "blue", False, 65535),
             Channel("CD31", d8, (0, 1, 0), "green", False, 255),
             Channel("TL", d16, (1, 1, 1), "gray", True, 65535)]
    st = SampleSettings({"CD31": ChannelSetting(), "DAPI": ChannelSetting(2, 777, auto=False)})
    resolve_windows(st, chans)
    assert (st.channels["DAPI"].lo, st.channels["DAPI"].hi) == (2, 777)  # explicit hi kept
    c = st.channels["CD31"]; assert (c.lo, c.hi, c.auto) == (0, 255, False)
    tl = st.channels["TL"]; assert tl.hi > tl.lo >= 100 and tl.auto


def test_saved_review_file_is_readable_by_others(tmp_path, monkeypatch):
    import os
    import stat
    import core
    if os.name != "posix":
        return
    monkeypatch.setattr(core, "UMASK", 0o022)  # as on a normal Mac/Linux account
    save_review(tmp_path, {}, None)
    assert stat.S_IMODE((tmp_path / ".confocal_deck.json").stat().st_mode) == 0o644


def test_chmod_refused_still_saves(tmp_path, monkeypatch):
    import core
    def refuse(*a, **k):
        raise PermissionError("SMB says no")
    monkeypatch.setattr(core.os, "chmod", refuse)
    save_review(tmp_path, {}, 5.0)
    assert load_review(tmp_path)[1] == 5.0
    assert [p.name for p in tmp_path.iterdir()] == [".confocal_deck.json"]


def test_names_roundtrip_and_old_files_without_names(tmp_path):
    st = {"a": SampleSettings({"DAPI": ChannelSetting(1, 9)}, names=["DAPI", "CD31"])}
    save_review(tmp_path, st, None)
    assert json.loads((tmp_path / ".confocal_deck.json").read_text())["samples"]["a"]["names"] == ["DAPI", "CD31"]
    got, _, warn = load_review(tmp_path)
    assert got == st and got["a"].names == ["DAPI", "CD31"] and warn is None
    (tmp_path / ".confocal_deck.json").write_text(json.dumps(
        {"version": 2, "roi_size_um": None, "samples": {"a": {"channels": {"DAPI": {"lo": 1, "hi": 9}}}}}))
    got, _, warn = load_review(tmp_path)
    assert warn is None and got["a"].names is None and got["a"].channels["DAPI"].hi == 9


def test_apply_to_all_only_between_same_kind():
    samples = [Sample("e", "p", "export", None, ["DAPI"], 0.3, 10, False),
               Sample("o", "p", "oir", None, ["DAPI"], 0.3, 10, False),
               Sample("o2", "p", "oir", None, ["DAPI"], 0.3, 10, False)]
    s = {"e": SampleSettings({"DAPI": ChannelSetting(0, 255, auto=False)}),
         "o": SampleSettings({"DAPI": ChannelSetting(100, 4000, auto=False)}),
         "o2": SampleSettings({"DAPI": ChannelSetting()})}
    apply_to_all(s, "e", samples)  # 8-bit window must not land on 16-bit data
    assert (s["o"].channels["DAPI"].lo, s["o"].channels["DAPI"].hi) == (100, 4000)
    assert s["o2"].channels["DAPI"].hi is None
    apply_to_all(s, "o", samples)  # raw -> raw only; the export keeps its 8-bit window
    assert (s["o2"].channels["DAPI"].lo, s["o2"].channels["DAPI"].hi) == (100, 4000)
    assert (s["e"].channels["DAPI"].lo, s["e"].channels["DAPI"].hi) == (0, 255)
