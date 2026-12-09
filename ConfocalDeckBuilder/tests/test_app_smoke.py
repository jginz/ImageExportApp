"""Headless smoke test of the main window (run under xvfb-run). Skipped without a display."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import store
from conftest import BASE, OIR_FILES, _make_export

tk = pytest.importorskip("tkinter")
appmod = pytest.importorskip("app")

pytestmark = pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="no DISPLAY (run under xvfb-run)")


@pytest.fixture
def dialogs(monkeypatch):
    """Record dialogs instead of showing them; file pickers return what the test puts in `answers`."""
    seen = {"error": [], "warning": [], "ask": [], "opened": []}
    answers = {}
    monkeypatch.setattr(appmod.messagebox, "showerror", lambda t, m, **k: seen["error"].append((t, m)))
    monkeypatch.setattr(appmod.messagebox, "showwarning", lambda t, m, **k: seen["warning"].append((t, m)))
    monkeypatch.setattr(appmod.messagebox, "askyesno", lambda t, m, **k: seen["ask"].append((t, m)) or True)
    monkeypatch.setattr(appmod.filedialog, "askdirectory", lambda **k: answers.get("dir", ""))
    monkeypatch.setattr(appmod.filedialog, "asksaveasfilename", lambda **k: answers.get("file", ""))
    monkeypatch.setattr(appmod, "open_path", lambda p: seen["opened"].append(Path(p)))
    seen["answers"] = answers
    return seen


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFOCAL_DECK_CONFIG_DIR", str(tmp_path / "cfg"))
    made = []

    def make():
        try:
            a = appmod.App()
        except tk.TclError as e:
            pytest.skip(f"Tk unavailable: {e}")
        made.append(a)
        a.update()
        return a

    yield make
    for a in made:
        try:
            a.destroy()
        except tk.TclError:
            pass


def pump(app, cond, timeout=60.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.update()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def log_text(app):
    return app.log.get("1.0", "end")


def wait_idle(app):
    pump(app, lambda: app.worker is None)


def test_export_folder_naming_validation_cancel_prefs(make_app, dialogs, tmp_path, monkeypatch):
    folder = tmp_path / "imgs"
    _make_export(folder)
    a = make_app()
    a.set_folder(folder)
    assert [s.base for s in a.samples] == [BASE]
    assert a.preview.cget("text") == f"{BASE} → DAPI · CD31 · aSMA · Ki67"
    assert str(a.rbtn.cget("state")) == "normal"

    # naming change reloads (debounced) and keeps review edits by base
    a.settings[BASE].channels["CD31"].hi = 200
    assert str(a.slot_entries[0].cget("state")) == "disabled"
    a.slot_modes[0].set("fixed")
    assert str(a.slot_entries[0].cget("state")) == "normal"
    a.slot_labels[0].set("Hoechst")
    pump(a, lambda: a.samples and a.samples[0].names[0] == "Hoechst")
    st = a.settings[BASE]
    assert st.channels["CD31"].hi == 200 and "Hoechst" in st.channels
    assert "Hoechst · CD31" in a.preview.cget("text")

    # unresolved naming: preview shows the reason, log lists the skip
    a.start_word.set("NOPE")
    pump(a, lambda: not a.samples)
    assert "has no name" in a.preview.cget("text")
    a.start_word.set("DAPI")
    pump(a, lambda: a.samples)
    assert a.settings[BASE].channels["CD31"].hi == 200  # edits survive a sample vanishing for a while

    # validation: nothing starts, the field is named
    a.lsize.set("99")
    a.run("png")
    assert a.worker is None and "label size" in dialogs["error"][-1][1].lower()
    a.lsize.set("12")
    a.px.set("abc")
    a.run("pptx")
    assert a.worker is None and "image size" in dialogs["error"][-1][1].lower()
    a.px.set("900")

    # cancel: a run that waits for the event ends with "Cancelled" and no dialog
    started = threading.Event()

    def slow_export(samples, out_dir, opts, progress=None, settings=None, cancel=None, skipped=None):
        started.set()
        progress(0, len(samples), samples[0].base)
        cancel.wait(10)
        return 0

    real_export = appmod.core.export_pngs
    monkeypatch.setattr(appmod.core, "export_pngs", slow_export)
    dialogs["answers"]["dir"] = str(tmp_path / "out_cancel")
    n_err = len(dialogs["error"])
    a.run("png")
    assert str(a.btn.cget("state")) == "disabled" and str(a.cbtn.cget("state")) == "normal"
    pump(a, started.is_set)
    a.cbtn.invoke()
    wait_idle(a)
    assert "Cancelled" in log_text(a) and len(dialogs["error"]) == n_err and not dialogs["ask"]
    assert str(a.btn.cget("state")) == "normal" and str(a.cbtn.cget("state")) == "disabled"
    monkeypatch.setattr(appmod.core, "export_pngs", real_export)

    # close saves review settings and prefs; a new window restores the options but not the folder
    a.include_tl.set(True)
    a.on_close()
    assert (folder / store.REVIEW_FILE).exists()
    prefs = json.loads((tmp_path / "cfg" / "prefs.json").read_text())
    assert prefs["last_folder"] == str(folder) and prefs["include_tl"] is True
    b = make_app()
    assert b.folder is None and b.include_tl.get() is True and b.last_folder == str(folder)
    assert b.naming_config().to_dict() == prefs["naming"]


def test_corrupt_review_file_is_logged(make_app, dialogs, tmp_path):
    folder = tmp_path / "imgs"
    _make_export(folder)
    (folder / store.REVIEW_FILE).write_text("{not json")
    (folder / (store.REVIEW_FILE + ".bak")).write_text("older backup")
    a = make_app()
    a.set_folder(folder)
    assert "could not be read" in log_text(a)
    assert "kept a copy as .confocal_deck.json.bak1" in log_text(a)
    assert a.samples
    a.on_close()
    assert (folder / (store.REVIEW_FILE + ".bak")).read_text() == "older backup"
    assert (folder / (store.REVIEW_FILE + ".bak1")).read_text() == "{not json"
    settings, _, warning = store.load_review(folder)  # the new file is valid
    assert warning is None and BASE in settings


def test_unmovable_review_file_is_never_overwritten(make_app, dialogs, tmp_path, monkeypatch):
    folder = tmp_path / "imgs"
    _make_export(folder)
    (folder / store.REVIEW_FILE).write_text('{"version": 99}')
    def fail(path):
        raise PermissionError("locked")
    monkeypatch.setattr(appmod, "set_aside", fail)
    a = make_app()
    a.set_folder(folder)
    assert "won't be saved" in log_text(a)
    a.on_review_change()
    a.save_review()
    a.on_close()
    assert (folder / store.REVIEW_FILE).read_text() == '{"version": 99}'


@pytest.mark.skipif(not OIR_FILES, reason="no tests/data/*.oir")
def test_oir_folder_review_and_png_export(make_app, dialogs, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    for f in OIR_FILES:
        shutil.copy(f, data / f.name)
    out = tmp_path / "pngs"
    dialogs["answers"]["dir"] = str(out)

    a = make_app()
    a.set_folder(data)
    assert len(a.samples) == 2
    first = a.preview.cget("text")
    assert first.startswith("2927-1_") and first.endswith("→ DAPI · NG2 · SMA · EBF1")

    a.include_tl.set(True)
    a.open_review()
    w = a.review_win
    pump(a, lambda: w.preview() is not None)
    assert "TL" in w.rows

    # a slider change and an ROI drag reach the app and are autosaved (debounced)
    st = a.settings[w.cur.key]
    cs = st.channels["DAPI"]
    w.rows["DAPI"].s_hi.set(cs.hi - 100)
    w.canvas.event_generate("<ButtonPress-1>", x=100, y=100)
    w.canvas.event_generate("<B1-Motion>", x=150, y=150)
    w.canvas.event_generate("<ButtonRelease-1>", x=200, y=200)
    pump(a, lambda: (data / store.REVIEW_FILE).exists())
    saved, _, _ = store.load_review(data)
    assert saved[w.cur.key].roi_free is not None and saved[w.cur.key].channels["DAPI"].hi == cs.hi

    # PNG export through the queue path, with the Review window still open
    a.run("png")
    assert str(a.pbtn.cget("state")) == "disabled"
    wait_idle(a)
    assert a.q.empty()
    assert sorted(p.name for p in out.glob("*.png")) == sorted(f"{s.base}.png" for s in a.samples)
    assert not dialogs["error"]
    assert dialogs["ask"] and "Open it now?" in dialogs["ask"][-1][1]
    assert dialogs["opened"] == [out]
    assert all(s.base in log_text(a) for s in a.samples)
    assert (data / store.REVIEW_FILE).exists()
    assert not (OIR_FILES[0].parent / store.REVIEW_FILE).exists()
    w.close()


# ---- final-review fixes -------------------------------------------------------

def test_roi_size_is_validated_and_the_last_valid_size_is_saved(make_app, dialogs, tmp_path):
    folder = tmp_path / "imgs"
    _make_export(folder)
    a = make_app()
    a.set_folder(folder)
    dialogs["answers"]["file"] = str(tmp_path / "d.pptx")

    a.roi_size.set("50 µm")
    assert a.options(validate=True).roi_size_um == 50.0
    a.roi_size.set("50,5")
    a.save_review()
    assert store.load_review(folder)[1] == 50.5

    a.roi_size.set("50 mm")                       # invalid: no build, the field is named
    a.run("pptx")
    assert a.worker is None and "ROI size (µm)" in dialogs["error"][-1][1]
    a.save_review()                               # ... and the last valid size is kept, not erased
    assert store.load_review(folder)[1] == 50.5

    a.roi_size.set("")                            # blank is valid: freehand
    a.save_review()
    assert store.load_review(folder)[1] is None
    a.roi_size.set("40um")
    a.run("pptx")
    wait_idle(a)
    assert (tmp_path / "d.pptx").exists() and dialogs["ask"]


def test_swapping_channel_slots_keeps_windows_on_the_same_image(make_app, dialogs, tmp_path):
    folder = tmp_path / "imgs"
    _make_export(folder)
    a = make_app()
    a.set_folder(folder)
    st = a.settings[BASE]
    st.channels["CD31"].hi, st.channels["CD31"].locked = 200, True   # image C2
    st.channels["aSMA"].visible = False                              # image C3
    a.slot_modes[1].set("word 3")
    a.slot_modes[2].set("word 2")
    pump(a, lambda: a.samples and a.samples[0].names == ["DAPI", "aSMA", "CD31", "Ki67"])
    st = a.settings[BASE]
    assert st.channels["aSMA"].hi == 200 and st.channels["aSMA"].locked and st.channels["aSMA"].visible
    assert st.channels["CD31"].hi is None and not st.channels["CD31"].visible
    assert set(st.channels) == {"DAPI", "aSMA", "CD31", "Ki67"}
    a.save_review()
    saved = json.loads((folder / store.REVIEW_FILE).read_text())["samples"][BASE]
    assert saved["names"] == ["DAPI", "aSMA", "CD31", "Ki67"] and saved["channels"]["aSMA"]["hi"] == 200

    # a new window with the default naming reads the saved file and maps it back by position
    a.on_close()
    b = make_app()
    b.set_folder(folder)
    st = b.settings[BASE]
    assert b.samples[0].names == ["DAPI", "aSMA", "CD31", "Ki67"]  # the naming panel was saved in prefs
    b.slot_modes[1].set("word 2")
    b.slot_modes[2].set("word 3")
    pump(b, lambda: b.samples and b.samples[0].names == ["DAPI", "CD31", "aSMA", "Ki67"])
    st = b.settings[BASE]
    assert st.channels["CD31"].hi == 200 and not st.channels["aSMA"].visible


def test_option_edits_rescan_only_when_needed(make_app, dialogs, tmp_path, monkeypatch):
    folder = tmp_path / "imgs"
    for b in ("B_DAPI_A_B_C_20X_001", "A_DAPI_A_B_C_20X_001", "C_DAPI_A_B_C_20X_001"):
        _make_export(folder, base=b)
    a = make_app()
    a.set_folder(folder)
    scans = []
    real = appmod.sources.find_samples
    monkeypatch.setattr(appmod.sources, "find_samples", lambda *x, **k: scans.append(1) or real(*x, **k))

    a.order.set("C, B")                           # slide order: re-sort only
    pump(a, lambda: [s.base[0] for s in a.samples] == ["C", "B", "A"])
    a.include_tl.set(True)                        # TL: settings and Review only
    a.update()
    time.sleep(appmod.RELOAD_MS / 1000 + 0.1)
    a.update()
    assert scans == []

    # a naming edit rescans; unnamed images are summarised in one line, not one per image
    a.start_word.set("NOPE")
    pump(a, lambda: not a.samples)
    assert scans
    log = log_text(a)
    assert "3 images can't be named with the current naming settings (first: " in log
    assert log.count("'NOPE' not found") == 1


def test_divider_option_defaults_on_reaches_options_and_is_saved(make_app, dialogs, tmp_path, monkeypatch):
    folder = tmp_path / "imgs"
    _make_export(folder)
    a = make_app()
    assert a.dividers.get() is True and a.options().group_dividers is True
    a.set_folder(folder)
    scans = []
    real = appmod.sources.find_samples
    monkeypatch.setattr(appmod.sources, "find_samples", lambda *x, **k: scans.append(1) or real(*x, **k))

    a.dividers.set(False)                         # no rescan: it only matters when building
    a.update()
    time.sleep(appmod.RELOAD_MS / 1000 + 0.1)
    a.update()
    assert scans == [] and a.options().group_dividers is False
    a.on_close()
    prefs = json.loads((tmp_path / "cfg" / "prefs.json").read_text())
    assert prefs["options"]["group_dividers"] is False
    b = make_app()
    assert b.dividers.get() is False and b.options().group_dividers is False


QUIT_SCRIPT = """
import gc, sys, threading, time, weakref
sys.path.insert(0, sys.argv[1])
import tkinter as tk
import app, core, review, sources
mode, folder = sys.argv[2], sys.argv[3]
if mode == "app":                     # the real quit: App.on_close closes the Review window
    root = app.App()
    root.set_folder(folder)
    root.open_review()
    w = root.review_win
    quit = root.on_close
else:                                 # a Review window closed on its own: nothing but refcounting frees it
    root = tk.Tk()
    samples, _ = sources.find_samples(folder, False)
    size = tk.StringVar(root, value="")
    w = review.open_review(root, samples, core.default_settings(samples), core.Options, None, size)
    held = [w]
    quit = lambda: (held.pop().close(), root.destroy())
end = time.monotonic() + 30
while w.preview() is None and time.monotonic() < end:
    root.update()
assert w.preview() is not None and w.rows, "the review window never showed the image"
gone = weakref.ref(w)
del w
root.after(50, quit)
root.mainloop()
if mode == "app":
    assert gone() is None, "on_close left the closed Review window for a later garbage collection"
    del root                          # the review mode keeps its root: only the window's cycle is collected
t0 = time.monotonic()
t = threading.Thread(target=gc.collect)  # a worker thread (preview loader, cancelled build) collecting after quit
t.start()
t.join()
print(f"thread gc {time.monotonic() - t0:.1f}s")
"""


@pytest.mark.parametrize("mode", ["app", "review"])
def test_quit_with_a_closed_review_window_frees_tk_objects_on_the_main_thread(tmp_path, mode):
    """A closed Review window sits in reference cycles. Collected on another thread after mainloop returns, each of
    its Tk variables and images stalls about a second ("main thread is not in main loop"), and freeing the last Tk
    reference there aborts the process ("Tcl_AsyncDelete"). Runs in a subprocess because a failure kills it."""
    folder = tmp_path / "imgs"
    _make_export(folder)
    script = tmp_path / "quit_check.py"
    script.write_text(QUIT_SCRIPT)
    env = {**os.environ, "CONFOCAL_DECK_CONFIG_DIR": str(tmp_path / "cfg")}
    r = subprocess.run([sys.executable, str(script), str(Path(appmod.__file__).parent), mode, str(folder)],
                       capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "Tcl_AsyncDelete" not in r.stderr
    assert "main thread is not in main loop" not in r.stderr, r.stderr[-2000:]
    assert "thread gc" in r.stdout


def test_run_keeps_deck_group_order_when_a_groups_first_image_is_unticked(make_app, dialogs, tmp_path):
    from pptx import Presentation
    folder = tmp_path / "imgs"
    for base in ("A_DAPI_CD31_aSMA_Ki67_20X_001", "B_DAPI_NG2_aSMA_Ki67_20X_001", "C_DAPI_CD31_aSMA_Ki67_20X_001"):
        _make_export(folder, base=base)
    a = make_app()
    a.set_folder(folder)
    a.settings[next(s.key for s in a.samples if s.base.startswith("A_"))].include = False
    dialogs["answers"]["file"] = str(tmp_path / "d.pptx")
    a.run("pptx")
    assert a.bar.cget("maximum") == 2
    wait_idle(a)
    assert not dialogs["error"] and "Saved 2 slides" in dialogs["ask"][-1][1]
    titles = [next((sh.text_frame.text for sh in sl.shapes if sh.name == "Divider"), None)
              for sl in Presentation(tmp_path / "d.pptx").slides]
    assert titles == ["DAPI · CD31 · aSMA · Ki67", None, "DAPI · NG2 · aSMA · Ki67", None]
