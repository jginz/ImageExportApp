"""Headless smoke test of the Review window (run under xvfb-run). Skipped without a display."""
import dataclasses
import gc
import os
import time
from pathlib import Path

import pytest

import core
import review
from conftest import OIR_FILES, _make_export
from sources import find_samples

tk = pytest.importorskip("tkinter")

pytestmark = pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="no DISPLAY (run under xvfb-run)")


@pytest.fixture
def root():
    """A Tk root, with garbage collected on this thread before it is made and before it is destroyed.

    A closed Review window waits in reference cycles that hold the root, so a later collection on another thread
    (a preview worker) would free the root's Tcl interpreter there and abort the process ("Tcl_AsyncDelete"). The
    app has the same hazard at quit and does the same (App.on_close). The window drops its own Tk variables and
    images when destroyed, so collecting it mid-test on a worker thread is harmless and gc stays on.
    """
    gc.collect()
    try:
        r = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"Tk unavailable: {e}")
    r.withdraw()
    yield r
    gc.collect()
    r.destroy()


def wait_for(root, cond, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        root.update()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for the review window")


def select(root, w, key):
    w.tree.selection_set(w.item[key])
    wait_for(root, lambda: w.preview() is not None and w.cur.key == key)


def drag(root, canvas, *points):
    (x0, y0), rest = points[0], points[1:]
    canvas.event_generate("<ButtonPress-1>", x=x0, y=y0)
    for x, y in rest:
        canvas.event_generate("<B1-Motion>", x=x, y=y)
    x1, y1 = points[-1]
    canvas.event_generate("<ButtonRelease-1>", x=x1, y=y1)
    root.update()


@pytest.mark.skipif(not OIR_FILES, reason="no tests/data/*.oir")
def test_review_oir_samples(root):
    samples, _ = find_samples(Path(__file__).parent / "data", False)
    settings = core.default_settings(samples)
    opts = core.Options(include_tl=True)
    changes = []
    size = tk.StringVar(root, value="")
    w = review.open_review(root, samples, settings, lambda: opts, lambda: changes.append(1), size)
    assert w.canvas.itemcget(w.msg_item, "text") == "Loading…"
    wait_for(root, lambda: w.preview() is not None)

    big = next(i for i, s in enumerate(samples) if s.width == 2048)
    key = samples[big].key
    select(root, w, key)
    st = settings[key]
    assert list(w.rows) == list(samples[big].names) + ["TL"]
    assert all(cs.hi is not None for cs in st.channels.values())  # resolved on full-res data
    # sliders span 1.25 x the full-res data max, not the whole 16-bit range
    p = w.preview()
    top = review.slider_top(p.data_max["DAPI"], 65535, st.channels["DAPI"].lo, st.channels["DAPI"].hi)
    assert float(w.rows["DAPI"].s_hi.cget("to")) == top < 65535
    assert top >= 1.25 * p.data_max["DAPI"] and top >= st.channels["DAPI"].hi

    # slider: one channel recomputed, one coalesced redraw, on_change after the burst
    root.update()
    others = {n: w.tints[n][2] for n in w.tints if n != "DAPI"}
    cs = st.channels["DAPI"]
    target = cs.hi - 100
    t0 = time.perf_counter()
    w.rows["DAPI"].s_hi.set(target)
    root.update_idletasks()
    elapsed = time.perf_counter() - t0
    print(f"\nslider redraw on {samples[big].width}px sample: {elapsed * 1000:.1f} ms "
          f"(redraw body {w.last_redraw_s * 1000:.1f} ms)")
    assert cs.hi == target and cs.auto is False
    assert all(w.tints[n][2] is im for n, im in others.items())
    assert elapsed < 0.5
    wait_for(root, lambda: changes)

    # a burst of slider moves gives one redraw
    redraws = []
    real = w.redraw
    w.redraw = lambda: (redraws.append(1), real())
    for v in range(10):
        w.rows["DAPI"].s_hi.set(target - 10 * v)
    root.update_idletasks()
    assert len(redraws) == 1 and cs.hi == target - 90
    del w.redraw

    # lo can't pass hi
    w.rows["DAPI"].s_lo.set(cs.hi + 50)
    assert cs.lo < cs.hi and w.rows["DAPI"].lo.get() == cs.lo
    w.rows["DAPI"].s_lo.set(cs.hi + 70)  # keep dragging past: the window is unchanged, the thumb must still snap back
    assert cs.lo < cs.hi and w.rows["DAPI"].lo.get() == cs.lo

    # typed Min/Max values: Enter or leaving the box sets them; same lo < hi rule; bad text is put back
    r = w.rows["DAPI"]
    changes.clear()

    def type_in(entry, text, seq="<Return>"):
        entry.focus_force()
        root.update()                     # the previous box's FocusOut is handled before typing, as with a click
        entry.delete(0, "end")
        entry.insert(0, text)
        root.update()
        entry.event_generate(seq)
        root.update()

    type_in(r.e_hi, str(top + 1000))      # past the slider range: accepted, the range widens
    assert (cs.hi, cs.auto) == (top + 1000, False) and float(r.s_hi.cget("to")) == top + 1000
    type_in(r.e_hi, "3000")
    assert cs.hi == 3000 and r.hi.get() == 3000 and r.hi_txt.get() == "3000"
    type_in(r.e_lo, "3500")               # lo can't pass hi
    assert (cs.lo, cs.hi) == (2999, 3000) and r.lo_txt.get() == "2999"
    type_in(r.e_lo, "120")
    r.e_hi.focus_force()                  # leaving the box also applies it
    root.update()
    assert cs.lo == 120
    type_in(r.e_hi, "abc")
    assert cs.hi == 3000 and r.hi_txt.get() == "3000"
    type_in(r.e_hi, "99999", "<KP_Enter>")
    assert cs.hi == 65535
    wait_for(root, lambda: changes)

    # Auto restores the full-res auto window; Lock blocks it
    w.rows["DAPI"].b_auto.invoke()
    assert (cs.lo, cs.hi, cs.auto) == (*w.preview().autos["DAPI"], True)
    cs.lo, cs.hi = 10, 20
    w.rows["DAPI"].lock.set(True)
    w.on_lock("DAPI")
    w.on_auto("DAPI")
    assert (cs.lo, cs.hi) == (10, 20)
    assert str(w.rows["DAPI"].e_hi.cget("state")) == "disabled"
    w.on_entry(w.rows["DAPI"], "hi")      # even if text got in, a locked channel keeps its window
    assert (cs.lo, cs.hi) == (10, 20)

    # freehand ROI
    drag(root, w.canvas, (100, 100), (150, 140), (200, 180))
    assert st.roi_free == pytest.approx((100 / 480, 100 / 480, 100 / 480))

    # fixed-size ROI: press centres the box, motion drags it
    size.set("50")
    root.update()
    drag(root, w.canvas, (240, 240), (264, 252), (288, 264))
    assert st.roi_center == pytest.approx((0.6, 0.55))
    roi = core.effective_roi(st, samples[big], w._opts())
    assert roi[2] == pytest.approx(50 / samples[big].um_per_px / samples[big].width)
    assert w.canvas.itemcget(w.roi_item, "state") == "normal"
    # press inside the box grabs it (no jump), drag moves it
    drag(root, w.canvas, (290, 266), (290 - 48, 266))
    assert st.roi_center == pytest.approx((0.5, 0.55))
    # dragging far keeps the box inside
    drag(root, w.canvas, (240, 264), (2000, 2000))
    assert st.roi_center[0] == pytest.approx(1 - roi[2] / 2)

    # invalid size text: ignored, entry flagged, no crash
    size.set("abc")
    root.update()
    assert w.roi_entry.cget("style") == "Bad.TEntry"
    assert w._opts().roi_size_um is None
    size.set("50")
    root.update()
    assert w.roi_entry.cget("style") == "TEntry"

    # include toggle
    changes.clear()
    w.include_cb.invoke()
    assert st.include is False
    assert w.tree.item(w.item[key], "text").startswith("☐")
    wait_for(root, lambda: changes)

    # TL row hidden when the option is off; reload keeps the selection
    opts.include_tl = False
    w.reload(samples, settings)
    wait_for(root, lambda: w.preview() is not None)
    assert w.cur.key == key and "TL" not in w.rows

    w.close()
    root.update()


def test_review_export_sample(root, tmp_path):
    _make_export(tmp_path, c005=True)
    samples, _ = find_samples(tmp_path, False)
    settings = core.default_settings(samples)
    changes = []
    w = review.open_review(root, samples, settings, lambda: core.Options(), lambda: changes.append(1),
                           tk.StringVar(root, value=""))
    wait_for(root, lambda: w.preview() is not None)
    p = w.preview()
    st = settings[samples[0].key]
    assert "TL" not in w.rows and len(w.rows) == 4
    assert w.rows[samples[0].names[0]].s_hi.cget("to") == 255
    assert w.merge_preview(p) is p.export_merge  # untouched export shows its own merge

    name = samples[0].names[1]
    w.rows[name].s_hi.set(100)
    root.update_idletasks()
    assert st.channels[name].hi == 100
    assert w.merge_preview(p) is not p.export_merge
    wait_for(root, lambda: changes)

    w.rows[name].b_reset.invoke()
    assert (st.channels[name].lo, st.channels[name].hi) == (0, 255)
    w.close()
    root.update()


# ---- stain-set tree ----------------------------------------------------------

CD31_SET = ["DAPI", "CD31", "aSMA", "Ki67"]
NG2_SET = ["DAPI", "NG2", "SMA", "EBF1"]


@pytest.fixture
def mixed(tmp_path):
    """Two stain sets, interleaved by name: S1/S3 are CD31 images, S2/S4 NG2 images (S4 lists its channels in
    another order, so it still belongs to the NG2 group)."""
    for base in ("S1_DAPI_CD31_aSMA_Ki67_20X_001", "S2_DAPI_NG2_SMA_EBF1_20X_001",
                 "S3_DAPI_CD31_aSMA_Ki67_20X_002", "S4_DAPI_SMA_NG2_EBF1_20X_001"):
        _make_export(tmp_path, base=base)
    samples, _ = find_samples(tmp_path, False)
    return sorted(samples, key=lambda s: s.base)


def open_mixed(root, samples, opts=None):
    errors = []
    root.report_callback_exception = lambda *a: errors.append(a)
    settings = core.default_settings(samples)
    changes = []
    opts = opts or core.Options()
    w = review.open_review(root, samples, settings, lambda: opts, lambda: changes.append(1),
                           tk.StringVar(root, value=""))
    keys = [s.key for s in samples]
    return w, settings, changes, errors, keys


def text(w, iid):
    return w.tree.item(iid, "text")


def is_open(w, iid):
    return bool(w.tree.item(iid, "open"))


def click_row(root, w, iid, where="mark"):
    """Click a row's checkbox mark ("mark"), its expand arrow ("indicator") or its name ("name")."""
    root.update()
    x, y, _, h = w.tree.bbox(iid)
    y += h // 2
    x0 = next(x for x in range(x, x + 200) if w.tree.identify_element(x, y).endswith("text"))
    x = {"mark": x0 + 4, "indicator": x0 - 6, "name": x0 + 60}[where]
    assert w.tree.identify_element(x, y).endswith("indicator" if where == "indicator" else "text")
    w.tree.event_generate("<ButtonPress-1>", x=x, y=y)
    w.tree.event_generate("<ButtonRelease-1>", x=x, y=y)
    root.update()


def key_press(root, w, keysym):
    w.tree.focus_force()
    root.update()
    w.tree.event_generate(f"<{keysym}>")
    root.update()


def test_review_tree_groups_by_stain_set(root, mixed):
    w, settings, changes, errors, (k1, k2, k3, k4) = open_mixed(root, mixed)
    wait_for(root, lambda: w.preview() is not None)
    tree = w.tree
    groups = tree.get_children("")
    assert [text(w, g) for g in groups] == ["☑ DAPI · CD31 · aSMA · Ki67 (2 images)",
                                            "☑ DAPI · NG2 · SMA · EBF1 (2 images)"]
    assert [[text(w, c) for c in tree.get_children(g)] for g in groups] == [[f"☑ {k1}", f"☑ {k3}"],
                                                                             [f"☑ {k2}", f"☑ {k4}"]]
    assert all(is_open(w, g) for g in groups)
    assert w.cur.key == k1 and tree.selection() == (w.item[k1],)

    # prefetch follows the tree order: there S2's neighbours are S3 and S4 (in the sample list, S1 and S3)
    tree.selection_set(w.item[k2])
    wait_for(root, lambda: w.cur.key == k2 and k4 in w.cache)

    # Up/Down step through image rows, skipping group rows; Left/Right collapse and expand
    select(root, w, k3)
    key_press(root, w, "Down")
    assert w.cur.key == k2 and tree.selection() == (w.item[k2],)
    key_press(root, w, "Up")
    assert w.cur.key == k3
    key_press(root, w, "Left")
    assert not is_open(w, groups[0]) and is_open(w, groups[1]) and w.cur.key == k3
    key_press(root, w, "Right")
    assert is_open(w, groups[0]) and w.cur.key == k3
    key_press(root, w, "Up")  # the focus is on the group row now: the image above is in no group, so nothing moves
    assert w.cur.key == k3
    key_press(root, w, "Down")
    assert w.cur.key == k1
    assert not errors
    w.close()
    root.update()


def test_review_tree_group_order_follows_slide_order(root, mixed):
    opts = core.Options(prefix_order=["S4", "S1"])
    w, settings, changes, errors, (k1, k2, k3, k4) = open_mixed(root, mixed, opts)
    groups = w.tree.get_children("")
    assert [[text(w, c)[2:] for c in w.tree.get_children(g)] for g in groups] == [[k4, k2], [k1, k3]]
    assert text(w, groups[0]) == "☑ DAPI · SMA · NG2 · EBF1 (2 images)"  # the first image's name order
    assert w.cur.key == k4
    w.close()
    root.update()


def test_review_tree_collapse_survives_reload(root, mixed):
    w, settings, changes, errors, (k1, k2, k3, k4) = open_mixed(root, mixed)
    g_cd31, g_ng2 = w.group_item[core.stain_key(mixed[0])], w.group_item[core.stain_key(mixed[1])]
    click_row(root, w, g_ng2, "indicator")  # the arrow collapses the group; it doesn't select anything
    assert not is_open(w, g_ng2) and w.cur.key == k1
    w.reload(mixed, settings)
    root.update()
    assert not is_open(w, w.group_item[core.stain_key(mixed[1])])
    assert is_open(w, w.group_item[core.stain_key(mixed[0])])
    assert w.cur.key == k1 and w.tree.selection() == (w.item[k1],)
    assert not errors
    w.close()
    root.update()


def test_review_tree_include_toggles(root, mixed):
    w, settings, changes, errors, (k1, k2, k3, k4) = open_mixed(root, mixed)
    wait_for(root, lambda: w.preview() is not None)
    g1, g2 = w.tree.get_children("")

    # the group's checkbox excludes the whole group; the click doesn't move the selection
    changes.clear()
    click_row(root, w, g1)
    assert [settings[k].include for k in (k1, k2, k3, k4)] == [False, True, False, True]
    assert text(w, g1).startswith("☐") and text(w, w.item[k1]).startswith("☐") and text(w, w.item[k3]).startswith("☐")
    assert text(w, g2).startswith("☑")
    assert w.cur.key == k1 and w.include.get() is False
    wait_for(root, lambda: changes)

    # one image back in: the group shows "some"
    changes.clear()
    w.include_cb.invoke()
    assert settings[k1].include and not settings[k3].include
    assert text(w, g1).startswith("◩") and text(w, w.item[k1]).startswith("☑")
    wait_for(root, lambda: changes)

    # Space on the group row: some -> all
    w.tree.focus(g1)
    key_press(root, w, "space")
    assert settings[k1].include and settings[k3].include and text(w, g1).startswith("☑")
    # Space on an image row toggles that image only
    w.tree.focus(w.item[k3])
    key_press(root, w, "space")
    assert not settings[k3].include and settings[k1].include and text(w, g1).startswith("◩")

    # clicking an image's mark toggles that image without selecting it, and takes the keyboard focus there
    click_row(root, w, w.item[k4])
    assert not settings[k4].include and text(w, g2).startswith("◩") and w.cur.key == k1
    assert w.tree.focus() == w.item[k4]
    key_press(root, w, "space")                   # so Space toggles the row just clicked
    assert settings[k4].include and text(w, g2).startswith("☑") and w.cur.key == k1
    click_row(root, w, g2)                        # the same for a group's mark
    assert w.tree.focus() == g2 and not settings[k2].include and not settings[k4].include
    key_press(root, w, "space")
    assert settings[k2].include and settings[k4].include
    click_row(root, w, w.item[k4])

    # Uncheck all / Select all act on every image
    w.set_all(False)
    assert not any(settings[k].include for k in (k1, k2, k3, k4))
    assert all(text(w, i).startswith("☐") for i in (g1, g2, *w.item.values()))
    w.set_all(True)
    assert all(settings[k].include for k in (k1, k2, k3, k4)) and w.include.get() is True
    assert all(text(w, i).startswith("☑") for i in (g1, g2, *w.item.values()))
    assert not errors
    w.close()
    root.update()


def test_review_tree_prefetch_skips_collapsed_groups(root, mixed):
    w, settings, changes, errors, (k1, k2, k3, k4) = open_mixed(root, mixed)
    g1 = w.group_item[core.stain_key(mixed[0])]   # tree: [k1, k3] [k2, k4]
    asked = []
    real = w._request
    w._request = lambda s: (asked.append(s.key), real(s))

    select(root, w, k3)
    asked.clear()
    key_press(root, w, "Left")                    # collapse k3's group: from its group row, Down reaches k2 only
    assert not is_open(w, g1) and w.cur.key == k3 and asked == [k3, k2]
    asked.clear()
    select(root, w, k2)                           # above k2 only the collapsed group: k3 is not loaded
    assert asked == [k2, k4]
    asked.clear()
    click_row(root, w, g1, "indicator")           # expanded again: k3 is k2's upper neighbour once more
    assert is_open(w, g1) and asked == [k2, k4, k3]
    del w._request
    assert not errors
    w.close()
    root.update()


def test_review_tree_group_name_click_reopens_and_prefetches_neighbours(root, mixed):
    w, settings, changes, errors, (k1, k2, k3, k4) = open_mixed(root, mixed)
    g1 = w.group_item[core.stain_key(mixed[0])]   # tree: [k1, k3] [k2, k4]
    wait_for(root, lambda: w.preview() is not None and w.cur.key == k1)
    key_press(root, w, "Left")                    # collapse the current image's group
    assert not is_open(w, g1) and w.cur.key == k1
    asked = []
    real = w._request
    w._request = lambda s: (asked.append(s.key), real(s))
    click_row(root, w, g1, "name")                # reopens it through tree.see, with no <<TreeviewOpen>>
    root.update()
    assert is_open(w, g1) and w.cur.key == k1
    assert k3 in asked                            # k3 is k1's Down neighbour again
    del w._request
    assert not errors
    w.close()
    root.update()


def test_review_tree_group_row_selects_first_image(root, mixed):
    w, settings, changes, errors, (k1, k2, k3, k4) = open_mixed(root, mixed)
    g2 = w.group_item[core.stain_key(mixed[1])]
    w.tree.selection_set(g2)  # while the first previews are still loading
    root.update()
    assert w.cur.key == k2 and w.tree.selection() == (w.item[k2],)
    assert w.canvas.itemcget(w.msg_item, "text") in ("Loading…", "")
    wait_for(root, lambda: w.preview() is not None and w.cur.key == k2)
    click_row(root, w, w.group_item[core.stain_key(mixed[0])], "name")
    assert w.cur.key == k1 and w.tree.selection() == (w.item[k1],)
    assert not errors
    w.close()
    root.update()


def test_review_tree_copy_windows_to_group_and_all(root, mixed):
    w, settings, changes, errors, (k1, k2, k3, k4) = open_mixed(root, mixed)
    wait_for(root, lambda: w.preview() is not None and w.cur.key == k1)
    assert w.copy_group_btn.cget("text") == "Copy windows to group"
    assert w.copy_all_btn.cget("text") == "Copy windows to all"
    src = settings[k1].channels
    src["CD31"].lo, src["CD31"].hi, src["CD31"].auto = 10, 100, False
    src["DAPI"].lo, src["DAPI"].hi, src["DAPI"].auto = 5, 50, False
    changes.clear()
    w.copy_group_btn.invoke()
    win = lambda k, n: (settings[k].channels[n].lo, settings[k].channels[n].hi)
    assert win(k3, "CD31") == (10, 100) and win(k3, "DAPI") == (5, 50)
    assert win(k2, "DAPI") != (5, 50) and win(k4, "DAPI") != (5, 50)  # the other group is unchanged
    wait_for(root, lambda: changes)
    changes.clear()
    w.copy_all_btn.invoke()
    assert win(k2, "DAPI") == (5, 50) and win(k4, "DAPI") == (5, 50)
    wait_for(root, lambda: changes)
    assert not errors
    w.close()
    root.update()


def test_review_tree_image_moves_group_after_naming_change(root, mixed):
    w, settings, changes, errors, (k1, k2, k3, k4) = open_mixed(root, mixed)
    select(root, w, k3)
    moved = [dataclasses.replace(s, names=list(NG2_SET)) if s.key == k3 else s for s in mixed]
    settings[k3].rename(NG2_SET)
    w.reload(moved, settings)
    root.update()
    g_cd31, g_ng2 = w.tree.get_children("")
    assert text(w, g_cd31) == "☑ DAPI · CD31 · aSMA · Ki67 (1 image)"
    assert text(w, g_ng2) == "☑ DAPI · NG2 · SMA · EBF1 (3 images)"
    assert w.tree.parent(w.item[k3]) == g_ng2 == w.group_item[tuple(sorted(NG2_SET))]
    assert w.cur.key == k3 and w.tree.selection() == (w.item[k3],)
    wait_for(root, lambda: w.preview() is not None and w.cur.key == k3)
    assert list(w.rows) == NG2_SET
    assert not errors
    w.close()
    root.update()
