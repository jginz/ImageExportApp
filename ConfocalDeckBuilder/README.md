# Confocal Deck Builder

Drag a folder of confocal images onto the window. It reads raw Olympus/Evident `.oir` files (via `oirfile`) and
`*.tif.frames` exports; when both exist for the same image, the `.oir` is used. It makes one slide per image:
merged image on the left, the labelled channel panels on the right (drawn top-right on each panel in the channel color
on a black box).

## Channel names
The **Channel names** panel decides how names are read from the filename. "Names start at" is the word where names begin
(default `DAPI`; blank means after the first word). Each channel C1-C4 takes a filename word (`word 1`..`word 6`, counted
from the start word) or a `fixed` label you type. The preview shows the first image's name and the names it gets, or why
it can't be named (those images are skipped; the log says how many, with the first one and the reason). If two channels
get the same name, the later one gets its channel number added, e.g. `GFP (C3)`.

## Options
- **Show title** and **Show image name** control the text at the top of each slide (the sample name in large type,
  the full image name below it).
- **Divider slide per stain set** (on by default): slides are grouped by stain set (the same channel names, in any
  order), groups in slide order; with two or more sets, each set starts with a divider slide showing its stain names
  and image count. Untick it to leave the dividers out (the grouping stays).
- **Include TL channel** (off by default): adds the transmitted-light channel as a gray panel (never part of the merge).
  For `.oir` it is the channel with no emission range; for exports, `_C005T001.tif`. Five panels use a 3x2 grid.
- Changing the naming panel, "Include subfolders", the slide order or TL updates the list and keeps your review settings.
  Settings follow the channel position: if you swap what C2 and C3 are called, each window stays on the same image.

## Outputs
**Create PowerPoint** makes the deck. **Export PNGs...** writes one unified figure per included image to a folder you pick
(`<image name>.png`, 3000 x 1688 px, same layout as a slide). **Cancel** stops a running build (a cancelled deck is not
written). When done you can open the deck, or the PNG folder, straight away. An image that can't be read is skipped
(the log names it and says why) and the rest are still built. Files are written in full before they replace an
existing deck or PNG, so closing the app mid-save never leaves a broken file.

## Review before building
After loading a folder, click **Review...** to:
- tick/untick which images go in the deck. The list is grouped by stain set; click a group's arrow (or Left/Right) to
  collapse or expand it, and its checkbox (or Space) to tick or untick the whole group,
- set min/max display sliders per channel (Auto/Reset; Lock freezes a channel and protects it from copying),
  or type exact Min/Max values in the boxes next to them (Enter or click away to apply). For exports the sliders work
  on the exported 8-bit pixels (0-255); for `.oir` they work on the full 16-bit data, over a range that fits the
  image's brightest pixels. "Copy windows to group" copies the current image's windows to the rest of its stain set,
  "Copy windows to all" to every image; both go by channel name, and only between images of the same kind (export to
  export, `.oir` to `.oir`),
- hide a channel (it is removed from the slide and the merge),
- set the ROI: leave "ROI size (µm)" blank and drag a square, or type a size (one size for every image; `50`, `50 µm`
  and `12,5` all work) and click/drag to place the box. The slide keeps the full merge with the box drawn on it; the channel panels show only the ROI.

Untouched exports use the scope's own merge file; anything else is merged from the adjusted channels.

## Saved settings
Review settings (include, windows, hidden channels, ROI position and size) are saved automatically in
`.confocal_deck.json` in the image folder, and reloaded when you open that folder again. A file that can't be read
(e.g. from a newer version) is kept as `.confocal_deck.json.bak` before new settings are saved. App options, the naming panel
and the last folder are saved in your user settings folder.

The scale bar (merge only) uses the pixel size from the `.oir` file or the export's sidecar `.txt`; no bar if missing.

## Run from source (Python 3.12 or newer)
    pip install -r requirements.txt
    python app.py

## Build a standalone app (build on each OS you need)
    pip install pyinstaller
    pyinstaller --windowed --name ConfocalDeck --collect-all tkinterdnd2 --collect-all sv_ttk --collect-all oirfile app.py

Mac: `dist/ConfocalDeck.app`. Windows: `dist/ConfocalDeck/ConfocalDeck.exe`.
Check a build with `ConfocalDeck --selftest report.txt` (on a Mac: `ConfocalDeck.app/Contents/MacOS/ConfocalDeck --selftest report.txt`):
it builds a small deck and PNG and exits 0 when the packaged app is complete.

## Downloadable apps from GitHub
`.github/workflows/build-apps.yml` builds a Mac `.dmg` (Apple Silicon; drag the app to Applications) and a Windows
installer (`…-windows-setup.exe`; installs for the current user, no admin rights, with a Start-menu entry and uninstaller).
It runs the tests first and self-tests each built app.
- **Run it:** GitHub → Actions → "Build apps" → Run workflow. Download the files from the run's *Artifacts*.
- **Release:** push a tag such as `v2.1` (`git tag v2.1 && git push origin v2.1`) to also publish a Release with both files.
- **App in a subfolder:** set `APP_DIR` at the top of the workflow to that folder.
- **Unsigned apps (the default):** first open on a Mac is blocked; open System Settings → Privacy & Security and click
  *Open Anyway*. Windows shows "Windows protected your PC"; click *More info* → *Run anyway*.
- **Signing (optional):** add these repository secrets and the signing steps switch on.
  - Mac: `MACOS_CERTIFICATE_P12_BASE64`, `MACOS_CERTIFICATE_PASSWORD`, `MACOS_SIGN_IDENTITY` (a Developer ID Application
    certificate), plus `APPLE_ID`, `APPLE_TEAM_ID`, `APPLE_APP_PASSWORD` for notarization.
  - Windows: `WINDOWS_CERTIFICATE_PFX_BASE64`, `WINDOWS_CERTIFICATE_PASSWORD`.
- Intel Macs need a separate build on an Intel runner; this workflow builds for Apple Silicon only.

Tests: `pip install -r requirements-dev.txt && pytest` (GUI smoke tests need a display, e.g. `xvfb-run -a pytest`).

Formatting lives in `core.py` (`CHANNEL_COLORS`, `_label`, `build_deck`).
