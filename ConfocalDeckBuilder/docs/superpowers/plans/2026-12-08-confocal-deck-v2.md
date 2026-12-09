# Confocal Deck Builder v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the app smooth and stateful, add fixed-size draggable ROIs, a flexible channel-naming panel, an optional TL channel, and raw FluoView `.oir` input producing the same slides/PNGs.

**Architecture:** Every image becomes a `Sample` whose channels load as 2-D intensity arrays (uint8 for exports, uint16 for `.oir`) plus a tint color, so windowing, merging, ROI, slides and PNGs share one path. Naming, persistence and layout are small pure modules with tests; the GUI files only wire them up, with all worker→GUI traffic through a queue.

**Tech Stack:** Python ≥ 3.12, Tk (ttk + sv_ttk + tkinterdnd2), Pillow, numpy, python-pptx, oirfile 2026.10.22, pytest.

**Spec:** `docs/2026-12-08-confocal-deck-v2-design.md`

## Global Constraints
- Python ≥ 3.12 (oirfile requires it). Pin `oirfile==2026.10.22`; add `numpy` to requirements.txt.
- No Java, no Bio-Formats.
- Auto-contrast for raw channels: 0.5th–99.8th percentile.
- Emission → color band: start < 490 nm blue; 490–560 green; 560–640 red; > 640 gray. Panel tints: blue (0,0,255), green (0,255,0), red (255,0,0), gray (255,255,255). Label text colors stay `CHANNEL_COLORS` (blue `4C8DFF`, red `FF4D4D`, green `3DDC63`, gray `D0D0D0`), chosen by band, not position.
- TL: label always `"TL"`, off by default, never added to the merge, shown gray.
- `.oir` wins over a `.tif.frames` export with the same base name; log it.
- Review settings file: `.confocal_deck.json` in the loaded folder, keyed by image base name.
- Worker→GUI messages via `queue.Queue`, polled every 50 ms. Parallel image prep: up to 4 workers.
- Grid: ≤ 4 visible panels → 2×2 as today; 5 → 3 columns × 2 rows, right of the merge, within slide width.

## Review Focus
- A channel that is entirely zero (the second sample's TL is) → auto-contrast must not divide by zero; panel renders black. Test in Task 2.
- A corrupt or older-format `.confocal_deck.json` → ignored with a log line, defaults used, app keeps working. Test in Task 4.
- An `.oir` that oirfile cannot read → that image is skipped with the error as the reason; other images still load. Test in Task 3.
- ROI size in µm larger than the image → box becomes the whole image, no crash. Test in Task 2.
- Non-square image → ROI crop stays square in pixels and inside the image. Test in Task 2.

---

### Task 1: Naming module

**Files:**
- Create: `naming.py`, `tests/test_naming.py`

**Interfaces:**
- Produces: `@dataclass Slot(mode: str = "word", word: int = 1, label: str = "")` (mode is `"word"` or `"fixed"`); `@dataclass NamingConfig(start_word: str = "DAPI", slots: list[Slot] = 4 slots with word 1..4)`; `resolve_names(base: str, cfg: NamingConfig, n: int) -> tuple[list[str] | None, str, str]` returning (names for the first n slots or None, sample prefix, reason when None); `NamingConfig.to_dict()` / `NamingConfig.from_dict(d)`.

- [ ] **Step 1: Write failing tests**

```python
def test_default_reads_words_after_dapi():
    names, prefix, _ = resolve_names("BRPC-26_DAPI_CD31_aSMA_Ki67_20X_001", NamingConfig(), 4)
    assert names == ["DAPI", "CD31", "aSMA", "Ki67"] and prefix == "BRPC-26"

def test_reorder_and_fixed():
    cfg = NamingConfig(slots=[Slot("word", 1), Slot("word", 3), Slot("word", 2), Slot("fixed", label="CD31")])
    names, _, _ = resolve_names("BRPC-26_DAPI_aSMA_Ki67_20X_001", cfg, 4)
    assert names == ["DAPI", "Ki67", "aSMA", "CD31"]

def test_custom_start_word_and_blank_start():
    assert resolve_names("S1_Hoechst_A_B_C_40X", NamingConfig(start_word="Hoechst"), 4)[0] == ["Hoechst", "A", "B", "C"]
    assert resolve_names("S1_A_B_C_D_40X", NamingConfig(start_word=""), 4)[0] == ["A", "B", "C", "D"]

def test_extra_words_dropped_and_stops_at_magnification():
    assert resolve_names("3767_DTd7_DAPI_LEL_Ki67_SFN_Ag_40X_24mar26", NamingConfig(), 4)[0] == ["DAPI", "LEL", "Ki67", "SFN"]

def test_missing_name_gives_reason():
    names, _, why = resolve_names("S1_DAPI_A_40X", NamingConfig(), 4)
    assert names is None and "C3" in why

def test_all_fixed_works_without_start_word():
    cfg = NamingConfig(slots=[Slot("fixed", label=x) for x in "ABCD"])
    assert resolve_names("whatever_name", cfg, 4)[0] == list("ABCD")

def test_roundtrip_dict():
    cfg = NamingConfig(start_word="X", slots=[Slot("fixed", label="Q")] * 4)
    assert NamingConfig.from_dict(cfg.to_dict()) == cfg
```

- [ ] **Step 2: Run** `pytest tests/test_naming.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement `naming.py`.** Words = tokens from the start word (inclusive) up to the first token matching `\d+XL?` or `\d+`; with blank start, words begin after the first token. Prefix = tokens before the start word, or the first token when blank. When the start word is missing, the prefix is the whole base, and only fixed slots can resolve. `from_dict` tolerates missing keys.
- [ ] **Step 4: Run** `pytest tests/test_naming.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: configurable channel naming`.

### Task 2: Imaging on intensity arrays (window, color, auto-contrast, ROI, layout)

**Files:**
- Modify: `imaging.py`
- Create: `tests/test_imaging.py`

**Interfaces:**
- Produces:
  - `auto_window(arr: np.ndarray, lo_pct=0.5, hi_pct=99.8) -> tuple[int, int]`, with hi > lo guaranteed.
  - `tint(arr, lo: int, hi: int, color: tuple[int, int, int]) -> PIL.Image` (RGB).
  - `merge(images: list[Image]) -> Image` (rename `composite`; keep the alias).
  - `band_for_emission(start_nm: float | None) -> str | None` returning "blue"/"green"/"red"/"gray", or None meaning TL.
  - `band_for_rgb(color) -> str`.
  - `TINTS: dict[str, tuple]`.
  - `intensity_and_color(img: Image) -> tuple[np.ndarray, tuple]`: max over RGB bands, plus the normalized color of the brightest 0.1 % of pixels.
  - `roi_centered(cx: float, cy: float, side: float) -> tuple`, using fractions of width, clamped.
  - `roi_side_fraction(size_um: float, um_per_px: float | None, width_px: int) -> float`, where `um_per_px=None` means size_um is already in pixels. Result capped at 1.0.
  - `grid_cells(n: int, left: float, top: float, avail_w: float, avail_h: float, gap: float) -> list[tuple[float, float, float]]`, giving (x, y, side) per panel.
  - Existing `clamp_roi`, `crop_roi`, `scale_bar_length_um` and `draw_scale_bar` stay. `crop_roi` also accepts numpy arrays.

- [ ] **Step 1: Write failing tests**

```python
def test_auto_window_blank_channel():
    lo, hi = auto_window(np.zeros((64, 64), np.uint16)); assert hi > lo
    assert np.asarray(tint(np.zeros((8, 8), np.uint16), lo, hi, (255, 0, 0))).max() == 0

def test_tint_16bit_full_scale():
    a = np.array([[0, 1000, 2000]], np.uint16)
    assert np.asarray(tint(a, 0, 2000, (0, 255, 0)))[0, :, 1].tolist() == [0, 128, 255]

def test_bands():
    assert [band_for_emission(x) for x in (413, 500, 575, 648, None)] == ["blue", "green", "red", "gray", None]

def test_intensity_and_color_from_pseudocolored_rgb():
    im = Image.new("RGB", (10, 10), (0, 0, 0)); im.putpixel((1, 1), (0, 0, 200))
    arr, col = intensity_and_color(im); assert arr.max() == 200 and band_for_rgb(col) == "blue"

def test_roi_size_bigger_than_image():
    assert roi_side_fraction(1e6, 0.31, 1024) == 1.0
    assert roi_centered(0.5, 0.5, 1.0) == (0.0, 0.0, 1.0)

def test_roi_centered_clamps():
    assert roi_centered(0.95, 0.02, 0.2) == pytest.approx((0.8, 0.0, 0.2))

def test_crop_non_square_stays_inside():
    out = crop_roi(np.zeros((100, 200), np.uint8), (0.9, 0.0, 0.5))
    assert out.shape[0] == out.shape[1] and out.shape[0] <= 100

def test_grid_four_and_five():
    assert len(grid_cells(4, 5.15, 1.05, 4.5, 4.2, 0.1)) == 4
    cells = grid_cells(5, 5.15, 1.05, 4.5, 4.2, 0.1)
    assert len(cells) == 5 and max(x + s for x, y, s in cells) <= 5.15 + 4.5 + 1e-9
```

- [ ] **Step 2: Run** `pytest tests/test_imaging.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - `tint` builds a float LUT over 0..hi and multiplies by the color. Use numpy, no Python loops per pixel.
  - `grid_cells` uses 2 columns for n ≤ 4 and 3 columns for n = 5, with 2 rows. The side is the largest square that fits both `avail_w` and `avail_h`, and the grid is centered vertically in `avail_h`.
  - `crop_roi` on an array uses side = min(round(s·w), h, w) and clamps the origin.
- [ ] **Step 4: Run** `pytest tests/test_imaging.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: intensity-array imaging, auto contrast, ROI helpers, grid layout`.

### Task 3: Image sources (exports + .oir) and discovery

**Files:**
- Create: `sources.py`, `tests/test_sources.py`, `tests/conftest.py` (synthetic `.tif.frames` folder fixture; `.oir` tests are skipped unless `tests/data/*.oir` exist)
- Modify: `requirements.txt` (add `numpy`, `oirfile==2026.10.22`)

**Interfaces:**
- Consumes: `naming.resolve_names`, `NamingConfig` (Task 1); `imaging.band_for_emission`, `intensity_and_color`, `TINTS` (Task 2); `imaging.parse_um_per_pixel`.
- Produces:
  - `@dataclass Sample(base: str, prefix: str, kind: str, path: Path, names: list[str], um_per_px: float | None, width: int, has_tl: bool)`.
    - `kind` is `"export"` (path = the `.tif.frames` dir) or `"oir"` (path = file).
    - `names` covers the fluorescence channels only.
    - `key` property returns `base`.
  - `load_channels(s: Sample, include_tl: bool) -> list[Channel]`, where `@dataclass Channel(name: str, data: np.ndarray, color: tuple, band: str, is_tl: bool, max_value: int)`.
  - `load_export_merge(s: Sample) -> Image | None`.
  - `find_samples(folder, recursive: bool, naming: NamingConfig) -> tuple[list[Sample], list[tuple[str, str]]]`.

- [ ] **Step 1: Write failing tests**

```python
def test_export_discovered_with_naming(export_folder):  # fixture: BRPC-26_DAPI_CD31_aSMA_Ki67_20X_001.tif.frames with T001 + C001..C004 + .txt
    (s,), skipped = find_samples(export_folder, True, NamingConfig())
    assert s.kind == "export" and s.names == ["DAPI", "CD31", "aSMA", "Ki67"] and s.um_per_px == pytest.approx(0.31)

def test_export_tl_from_c005(export_folder_with_c005):
    s = find_samples(export_folder_with_c005, True, NamingConfig())[0][0]
    chans = load_channels(s, include_tl=True)
    assert s.has_tl and chans[-1].name == "TL" and chans[-1].is_tl
    assert len(load_channels(s, include_tl=False)) == 4

def test_oir_preferred_over_export_same_base(tmp_path, monkeypatch): ...  # both present → one Sample, kind "oir"; skipped contains a note with "using .oir"

def test_unreadable_oir_skipped(tmp_path, export_folder):
    (tmp_path / "bad_DAPI_A_B_C_40X.oir").write_bytes(b"not an oir")
    samples, skipped = find_samples(tmp_path, True, NamingConfig())
    assert any("bad_DAPI" in b for b, _ in skipped)

@needs_oir_samples
def test_real_oir_channels():
    s = find_samples(DATA, False, NamingConfig())[0]
    s = next(x for x in s if x.base.startswith("2927-1"))
    ch = load_channels(s, include_tl=True)
    assert s.names == ["DAPI", "NG2", "SMA", "EBF1"] and s.um_per_px == pytest.approx(0.31074, rel=1e-3)
    assert [c.band for c in ch] == ["blue", "red", "green", "gray", "gray"] and ch[-1].name == "TL" and ch[0].max_value == 65535
```

- [ ] **Step 2: Run** `pytest tests/test_sources.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `sources.py`.**
  - **Discovery:** discovery for `.oir` only opens the header with `oirfile.OirFile` to read the channel count, emissions and pixel size. It doesn't read pixels.
  - **Channel order:** `.oir` channel order is `OirFile.coords['C']`. The emission range comes from `OirFile.channels` matched by name. A channel without an emission range is TL.
  - **Extra planes:** if the array has a Z or T axis, take the maximum over it and add a note to `skipped`, for example `"<base>: 12 planes, used max projection"`, without skipping the image. Test: `test_multi_plane_array_max_projected`, which uses a monkeypatched reader returning shape (C=2, Z=3, Y, X).
  - **Export channels:** export channels use `intensity_and_color`.
  - **File handles:** open files with `with` (or `Image.open(...)` followed by `.load()` and `.close()`).
  - **Errors:** catch any exception per file and add it to `skipped`.
- [ ] **Step 4: Run** `pytest tests/ -v` with the two sample `.oir` files copied into `tests/data/`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: unified image sources with .oir support`.

### Task 4: Settings model and persistence

**Files:**
- Modify: `core.py` (settings dataclasses, `default_settings`, `apply_to_all`)
- Create: `store.py`, `tests/test_store.py`

**Interfaces:**
- Consumes: `Sample` and `load_channels` (Task 3); `imaging.auto_window` (Task 2).
- Produces:
  - `ChannelSetting(lo: int = 0, hi: int | None = None, locked=False, visible=True, auto=True)`. `hi=None` with `auto=True` means "compute from data on first use".
  - `SampleSettings(channels: dict[str, ChannelSetting], include=True, roi_center: tuple | None = None, roi_free: tuple | None = None)`. `channels` is keyed by channel name, including "TL".
  - `resolve_windows(st: SampleSettings, chans: list[Channel]) -> None`: fills auto windows. Exports default to 0..255, untouched. `.oir` uses `auto_window`.
  - `apply_to_all(settings: dict, source_key: str) -> None`, matching by channel name and skipping locked channels.
  - `store.load_review(folder) -> tuple[dict[str, SampleSettings], float | None, str | None]` returns (settings, roi_size_um, warning).
  - `store.save_review(folder, settings, roi_size_um) -> None`.
  - `store.load_prefs() -> dict` and `store.save_prefs(d: dict) -> None` read and write the user config dir: `~/Library/Application Support/ConfocalDeck/prefs.json`, `%APPDATA%\ConfocalDeck\prefs.json`, or `~/.config/ConfocalDeck/prefs.json`.

- [ ] **Step 1: Write failing tests**

```python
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

def test_corrupt_review_file_ignored(tmp_path):
    (tmp_path / ".confocal_deck.json").write_text("{not json")
    got, size, warn = load_review(tmp_path)
    assert got == {} and size is None and warn
```

- [ ] **Step 2: Run** `pytest tests/test_store.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** JSON carries `"version": 2`. Any parse error or a different version leads to `({}, None, "<reason>")`. Write to a temp file, then rename.
- [ ] **Step 4: Run** `pytest tests/ -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: name-keyed settings, auto windows, saved review state`.

### Task 5: Rendering (slides + PNGs) on the new model, parallel and cancellable

**Files:**
- Modify: `core.py` (`build_deck`, `render_figure`, `export_pngs`, `_merge_image`, `Options`)
- Create: `tests/test_core.py`

**Interfaces:**
- Consumes: Tasks 2–4.
- Produces:
  - `Options` adds `include_tl: bool = False` and `roi_size_um: float | None = None`.
  - `effective_roi(st, s: Sample, opts) -> tuple | None`. With a fixed size and a `roi_center`, it uses `roi_centered` plus `roi_side_fraction`. Otherwise it uses `roi_free`.
  - `merge_image(s, st, chans, px, opts) -> Image`. Exports that are untouched use the original merge file. Otherwise it merges the tinted visible non-TL channels.
  - `build_deck(samples, out, opts, settings, progress, cancel: threading.Event | None = None) -> bool` returns False when cancelled, and then no file is written.
  - `export_pngs(..., cancel=None) -> int`.
  - `progress(i, n, msg)` keeps its signature.

- [ ] **Step 1: Write failing tests** using the synthetic export fixture and, when available, the `.oir` data:

```python
def test_deck_has_one_slide_per_included_and_tl_panel(export_folder_with_c005, tmp_path):
    ok = build_deck(samples, tmp_path / "d.pptx", Options(include_tl=True), settings)
    names = [sh.name for sh in Presentation(tmp_path / "d.pptx").slides[0].shapes]
    assert ok and "TL" in names and "Label TL" in names

def test_cancel_writes_nothing(...):
    ev = threading.Event(); ev.set()
    assert build_deck(..., cancel=ev) is False and not (tmp_path / "d.pptx").exists()

def test_fixed_roi_box_drawn(...):
    settings[key].roi_center = (0.5, 0.5)
    build_deck(..., Options(roi_size_um=50.0), ...)
    assert "ROI" in shape_names

def test_png_size_unchanged(...): assert Image.open(png).size == (3000, 1688)

@needs_oir_samples
def test_oir_deck_builds(tmp_path): ...  # 2 slides, merge + 4 panels each
```

- [ ] **Step 2: Run** `pytest tests/test_core.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - **Parallel prep:** per-sample prep (load channels, resolve windows, merge, crops, JPEG/PNG bytes) runs in `ThreadPoolExecutor(max_workers=4)`.
  - **Order:** slides are assembled in submission order on the calling thread.
  - **Cancel:** check `cancel` between samples.
  - **Layout:** both renderers place panels with `grid_cells(n_visible, left_grid, 1.05, 10 - 0.35 - left_grid, 4.2, 0.1)`.
  - **Label colors:** use `CHANNEL_COLORS[{"blue": 0, "red": 1, "green": 2, "gray": 3}[band]]`.
- [ ] **Step 4: Run** `pytest tests/ -v`. Expected: PASS. Then open one generated PNG and check by eye that the merge and panels look right.
- [ ] **Step 5: Commit** `feat: unified rendering, TL panel, parallel cancellable export`.

### Task 6: Review window: background loading, smooth sliders, fixed ROI, TL

**Files:**
- Modify: `review.py`
- Create: `tests/test_review_logic.py` (pure helpers only)

**Interfaces:**
- Consumes: `sources.load_channels`, `core.resolve_windows`, `core.effective_roi`, `imaging.roi_centered`, `roi_side_fraction`, `tint`, `merge`.
- Produces: `open_review(parent, samples, settings, opts_getter: Callable[[], Options], on_change: Callable[[], None])`. `on_change` is called after any edit so the app can autosave. Also produces the pure helper `drag_roi_center(press_xy, motion_xy, start_center, view: int) -> tuple[float, float]`.

- [ ] **Step 1: Write failing test** `test_drag_moves_center_by_delta`: dragging (100, 100) to (148, 124) in a 480 px view moves the center by (0.1, 0.05).
- [ ] **Step 2: Run.** Expected: FAIL. **Step 3: Implement.**
  - **Background loading:** previews load in a `ThreadPoolExecutor(1)`, keyed by `base`, and also prefetch the next and previous image. While loading, the canvas shows "Loading…", and the result is delivered through a queue polled every 50 ms.
  - **Smooth sliders:**
    - Slider callbacks only set a dirty flag. A single `after_idle` redraw runs per burst.
    - Each channel's tinted preview is cached and invalidated only when its own window changes.
    - Slider ranges are `0..max_value`.
  - **ROI controls:** an "ROI size (µm)" entry, saved to the review file.
    - With a size set, a press centers the box (or grabs it if the press is inside) and motion drags it.
    - Without a size, freehand drawing works as today.
  - **TL row:** appears only when `opts.include_tl`.
  - **Auto button:** an "Auto" button per row resets that channel to `auto_window`.
- [ ] **Step 4: Run** `pytest tests/ -v`. Expected: PASS. **Step 5: Commit** `feat: responsive review window with fixed-size draggable ROI`.

### Task 7: Main window: naming panel, TL option, safe threading, persistence, cancel/open

**Files:**
- Modify: `app.py`, `README.md`, `requirements.txt`

**Interfaces:**
- Consumes: everything above.
- Produces: no new public API.

- [ ] **Step 1: Implement.**
  - **Channel names panel:** a "Channel names" LabelFrame with a "Names start at" entry and 4 rows of `[word 1..6 | fixed ▾] [label]`, plus a preview label showing the first sample's base name and its resolved names.
  - **New option:** an "Include TL channel" checkbox.
  - **Reloading:** a change to the naming panel, subfolders, order or TL reloads the samples (debounced 300 ms) and keeps existing settings by `base`.
  - **Worker messages:** workers put `("progress", i, n, msg)`, `("done", text, path)` and `("error", text)` on a queue, and the main loop polls it every 50 ms. Remove all `self.after` calls from the worker thread.
  - **Cancel:** a Cancel button sets the event.
  - **When done:** the dialog offers "Open" via `os.startfile`, `open`, or `xdg-open`.
  - **Input checks:** validate spinboxes before starting, with `messagebox.showerror` naming the field.
  - **Saved options:** load and save prefs on startup and close, including the last folder. Load and save review settings when a folder is set, after a review edit (debounced 1 s) and before a build.
  - **Docs:** update README for `.oir`, naming, TL, fixed ROI, saved settings and the Python ≥ 3.12 requirement. The PyInstaller command gains `--collect-all oirfile`.
- [ ] **Step 2: Smoke test** under Xvfb. Construct `App()`, call `set_folder()` on the synthetic folder and on `tests/data`, open Review, simulate a slider change and an ROI drag with `event_generate`, then run a PNG export through the queue path. Expected: no exceptions, files written, progress messages drained.
- [ ] **Step 3: Run** `pytest tests/ -v`. Expected: PASS. **Step 4: Commit** `feat: naming panel, TL option, queue-based worker, saved prefs`.

### Task 8: Verify end to end
- [ ] Build a deck and PNGs from both sample `.oir` files, plus the synthetic export folder with TL on and off, a fixed 50 µm ROI and a reordered naming config.
- [ ] Render slide 1 of each deck to an image (LibreOffice, if available) and check by eye: names, label colors, TL panel, ROI box, scale bar.
- [ ] Time the Review redraw on a 2048² image. Target: < 50 ms per slider event.
- [ ] A fresh reviewer reads the whole diff against the spec.
