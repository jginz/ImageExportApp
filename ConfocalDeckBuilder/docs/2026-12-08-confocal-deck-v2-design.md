# Confocal Deck Builder v2: design

## Why
The app turns confocal images into one-slide-per-image decks and PNG figures. Three goals for this version:
1. It should feel smooth and never freeze or crash.
2. Review work and channel names should take less effort and stay put.
3. It should work directly on raw FluoView `.oir` files, not only on `*.tif.frames` exports.

## Goals
- **Smoothness**
  - The Review window stays responsive while you switch images and drag sliders.
  - Background builds never touch the window directly.
  - Exports run several images at once.
- **Ease of use**
  - Review settings are saved and restored.
  - The Review list follows option changes.
  - Bad input in a box gets a clear message instead of failing silently.
  - "Apply to all" matches channels by name.
- **Fixed-size ROI**
  - You set one ROI size in µm, which applies to every image.
  - Clicking places the box and dragging moves it. Each image keeps its own position.
- **Channel naming** that handles all three cases: names in a different order, fixed labels, and filenames without "DAPI".
- **Raw `.oir` input** that produces the same slides and PNGs as the exports.

## Non-goals
- Z-stack handling. The `.oir` files are already max projections, so if a file holds more than one plane, the app uses the brightest value at each pixel and shows a note.
- Mosaics (`.mpoir`), time series, and other microscope brands.
- Changing the slide or figure layout, except for the grid growing to fit a TL panel.

## Anti-goals (would count as failure even if it runs)
- A raw `.oir` image that opens almost black, or with colors that don't match the exports.
- Settings silently landing on the wrong marker.
- An app that's much bigger or harder to build. For example, no Java.

## Constraints
- Stay with Python, Tk, python-pptx and Pillow, packaged with PyInstaller for Mac and Windows.
- `.oir` reading uses `oirfile` (C. Gohlke, BSD license, version 2026.10.22), pinned to that version because it's early-stage. It adds numpy as a dependency.
  - Verified on both sample files: they read in about 0.1 s each.
  - Both are 16-bit with 5 channels in this order: DAPI, Alexa Fluor 594, Alexa Fluor 488, Alexa Fluor 647, CH5_Projection.
  - The 5th channel has no emission range. It's a transmitted-light image in one file and empty in the other.
  - Pixel size (0.31 and 0.155 µm/pixel) comes from the file.

## Approaches considered
- **Channel naming**
  - *Chosen:* a per-channel table (word number from the filename, or a fixed label), a "names start at" word, and a live preview on a real filename.
  - *Rejected:* a typed pattern such as `{sample}_{C1}_…`, which is fiddly and error-prone.
- **Reading `.oir`**
  - *Chosen:* `oirfile`, which is pure Python, adds little to the app's size, and is verified on your files.
  - *Rejected:* Bio-Formats, which needs Java bundled into the app and makes the build heavier and more fragile.
  - *Rejected:* converting files in Fiji first, which adds a manual step to every batch.

## Design

### Images as data, not files
- Introduce one image source per sample, with two kinds:
  - **Export:** today's merge file plus C001–C004.
  - **Raw:** one `.oir` file.
- Both kinds give the same things:
  - the channel images, at full bit depth
  - the scope's channel labels and emission ranges
  - µm/pixel
  - a merge (the existing merge file for exports; built from the channels for raw files)
- Everything downstream (Review, slides, PNGs) uses this, so the slide and figure code doesn't change.
- **Raw channels**
  - Raw channels are 16-bit, so the display window runs over 0–65535 instead of 0–255.
  - A new raw image starts with auto-contrast: 0.5th to 99.8th percentile per channel. That looked right on both samples.
  - Colors follow emission range, using the same palette as today: blue below 490 nm, green 490–560, red 560–640, light gray above 640.
  - The channel with no emission range is the transmitted-light channel, labelled **TL** (see below).
- **Name check:** on the sample files, the filename words after DAPI follow the scope's channel order (CH2 = 594, CH3 = 488, CH4 = 647), the same as the exports. The user confirmed this.

### Transmitted-light (TL) channel
- **Where TL comes from:** for a raw file, the channel with no emission range. For an export, `_C005T001.tif` if it exists.
- **Label:** always "TL", never read from the filename.
- **Main window:** a new "Include TL channel" option, off by default.
- **Review window:** each image gets a "Show" checkbox for TL, like the other channels. With the main option off, TL doesn't appear at all.
- **Not in the merge:** TL is never added into the merge, because it would wash out the fluorescence. It only gets its own panel, in gray, with the usual min/max window and ROI crop.
- **Layout:** the channel grid grows to fit the number of visible panels. Up to 4 panels stay in today's 2×2 grid. With 5, the grid becomes 3 columns × 2 rows with smaller panels, still to the right of the merge, so the slide stays within its width.
  - The same rule applies to the PNG figure.
- **Same image in both formats:** if a folder has an `.oir` and a `.tif.frames` with the same name, the `.oir` wins and the log says so.

### Channel naming
- The main window gets a "Channel names" panel.
  - **Names start at:** a word to look for, by default `DAPI`. Blank means the first word after the sample name.
  - **For each of C1–C4:** either "word N" (by default C1 = word 1, C2 = word 2, …) or "fixed" with a typed label.
  - **Preview:** shows the first image's filename and the names that result.
- An image is skipped only if one of its channels ends up with no name. The reason goes in the log.
- **Raw files:** C1–C4 are the scope's channels in acquisition order (DAPI, 594, 488, 647 on the sample files), named from the filename the same way.
- The panel's settings are remembered between sessions.

### Fixed-size ROI
- The Review window gets "ROI size (µm)". Blank means draw freehand as today.
  - The size is converted to pixels using each image's µm/pixel. Images without a pixel size use pixels.
  - With a size set, clicking centers the box on the cursor and dragging moves it. The box stays inside the image.
- Changing the size keeps each box's center where it was.
- The size is saved with the other review settings.

### Smoothness
- **Background loading:** the Review window loads previews off the main thread, shows a "Loading…" placeholder, and preloads the images just before and after the current one.
- **Faster redraws:** slider changes are batched into at most one redraw per screen refresh, and only the channel that changed is recomputed.
- **Thread-safe updates:** worker threads send progress through a queue that the window checks every 50 ms. They never call the window directly.
- **Faster exports:** slides and PNGs are prepared in parallel (up to 4 at a time) and assembled in order. A Cancel button stops a running export.
- **No locked files:** files are closed after reading, so Windows doesn't keep them locked.

### Ease of use
- **Saved review settings:** settings go to `.confocal_deck.json` in the image folder. They're loaded when the folder is opened and saved automatically when you close Review or build.
  - Saved: include/exclude, windows, hidden channels, ROI position, ROI size.
  - Settings are keyed by image name, so they survive the folder moving.
- **Remembered app options:** main-window options (sizes, order, naming panel) are stored in the user's app settings, along with the last folder used.
- **List stays current:** changing "Include subfolders", the slide order or the naming panel reloads the list and keeps existing review settings.
- **Number checks:** number boxes are checked before a build starts, with a clear message if one is invalid.
- **Apply to all by name:** "Apply windows to all" matches channels by name, so CD31 goes to CD31 wherever it sits. Locked channels are still skipped.
- **Open when done:** after a build, the app offers "Open" to show the result.

## Left to the builder
- Widget layout details, tests for every pure function (naming, ROI math, color-from-wavelength, settings round-trip, `.oir` loading on the two samples), and README updates.

## Builder's calls (flagged for review)
- Auto-contrast percentiles (0.5 / 99.8).
- Palette cut-offs by wavelength.
- TL is off by default, never part of the merge, and gets a 3×2 grid when shown.
- `.oir` wins over an export with the same name.
- Review settings live in a hidden file inside the image folder.
