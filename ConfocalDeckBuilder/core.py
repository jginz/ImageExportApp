"""Build a PowerPoint from Olympus/Evident confocal *.tif.frames exports."""
import copy
import io
import os
import tempfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw

import imaging
from sources import Sample, find_samples, load_channels, load_export_merge  # noqa: F401 (re-exported)
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt

# Label text color per channel position (DAPI, ch2, ch3, ch4) -- brightened so they read on black.
CHANNEL_COLORS = ["4C8DFF", "FF4D4D", "3DDC63", "D0D0D0"]


def _read_umask():
    m = os.umask(0)
    os.umask(m)
    return m


UMASK = _read_umask()  # read once: os.umask can only be read by setting it


@contextmanager
def atomic_path(path):
    """Yield a temp file path next to `path`; when the block succeeds it replaces `path`, otherwise it is removed.

    An interrupted save never leaves a half-written file or clobbers the old one. The result gets the usual
    permissions of a new file (mkstemp makes it private), so lab-mates on a shared folder can read it.
    """
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp")
    os.close(fd)
    try:
        yield tmp
        try:
            os.chmod(tmp, 0o666 & ~UMASK)
        except OSError:  # e.g. SMB/NTFS shares may refuse; the file is still written
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@dataclass
class Options:
    recursive: bool = True
    show_merge: bool = True
    show_title: bool = True
    show_filename: bool = True
    label_size: int = 12
    image_px: int = 900
    prefix_order: list = field(default_factory=list)  # e.g. ["BRPC-26", "26-T"]
    scale_bar: bool = True
    include_tl: bool = False
    roi_size_um: float | None = None
    group_dividers: bool = True


@dataclass
class ChannelSetting:
    lo: int = 0
    hi: int | None = None  # None with auto=True: computed from data on first use
    locked: bool = False
    visible: bool = True
    auto: bool = True


@dataclass
class SampleSettings:
    channels: dict  # channel name -> ChannelSetting (includes "TL")
    include: bool = True
    roi_center: tuple | None = None
    roi_free: tuple | None = None
    names: list | None = None  # the fluorescence names, in channel order, that `channels` is keyed by

    def rename(self, names):
        """Key the settings by new fluorescence names, moving each by channel position (C1, C2, ...); TL is kept.

        Names that are no longer used are dropped. Without known old names only the still-used names are kept.
        """
        old, names = self.names, list(names)
        if old is None:
            keep = set(names) | {"TL"}
            self.channels = {n: c for n, c in self.channels.items() if n in keep}
        elif list(old) != names:
            moved = {new: self.channels[o] for o, new in zip(old, names) if o in self.channels}
            if "TL" in self.channels:
                moved["TL"] = self.channels["TL"]
            self.channels = moved
        self.names = names

    def is_untouched(self):
        return all(c.lo == 0 and c.hi in (None, 255) and c.visible
                   for n, c in self.channels.items() if n != "TL")


def default_settings(samples):
    out = {}
    for s in samples:
        names = list(s.names) + (["TL"] if s.has_tl else [])
        out[s.key] = SampleSettings(channels={n: ChannelSetting() for n in names}, names=list(s.names))
    return out


def resolve_windows(st, chans):
    """Fill display windows that are still unset (hi is None); explicit values are left alone."""
    for ch in chans:
        cs = st.channels.setdefault(ch.name, ChannelSetting())
        if cs.hi is not None:
            continue
        if ch.max_value == 255:
            cs.lo, cs.hi, cs.auto = 0, 255, False
        else:
            cs.lo, cs.hi = imaging.auto_window(ch.data)
            cs.auto = True


def set_include_all(settings, value):
    for st in settings.values():
        st.include = value


def _copy_windows(settings, source_key, target_keys):
    """Copy the source's display windows to the target samples by channel name, skipping locked channels."""
    src = settings[source_key]
    for key in target_keys:
        st = settings.get(key)
        if st is None or key == source_key:
            continue
        for name, ch in st.channels.items():
            sch = src.channels.get(name)
            if sch is not None and not ch.locked:
                ch.lo, ch.hi, ch.auto = sch.lo, sch.hi, sch.auto


def apply_to_all(settings, source_key, samples=None):
    """Copy the source sample's display windows to every other sample by channel name, skipping locked channels.

    With the samples given, windows go only to samples of the same kind: 8-bit exports and 16-bit raw files
    have different ranges, so a window from one would saturate or blacken the other.
    """
    kinds = None if samples is None else {s.key: s.kind for s in samples}
    targets = [k for k in settings
               if kinds is None or (k in kinds and kinds[k] == kinds.get(source_key))]
    _copy_windows(settings, source_key, targets)


def stain_key(s):
    """The stain set of a sample: its fluorescence channel names, order-insensitive (TL is not a stain)."""
    return tuple(sorted(s.names))


def group_samples(samples, prefix_order):
    """Group samples by stain set: [(stain_key, [samples])].

    Groups appear in the order of their first sample under the prefix slide order; members keep that order.
    """
    groups = {}
    for s in order_samples(samples, prefix_order):
        groups.setdefault(stain_key(s), []).append(s)
    return list(groups.items())


def apply_to_group(settings, source_key, samples):
    """Like apply_to_all, but only to samples with the same stain set (and the same kind) as the source."""
    src = next((s for s in samples if s.key == source_key), None)
    if src is None:
        return
    sk = stain_key(src)
    _copy_windows(settings, source_key,
                  [s.key for s in samples if stain_key(s) == sk and s.kind == src.kind])


def order_samples(samples, prefix_order):
    def key(s):
        for i, p in enumerate(prefix_order):
            if s.base.lower().startswith(p.lower()):
                return (i, s.base)
        return (len(prefix_order), s.base)
    return sorted(samples, key=key)


def _jpeg(im):
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=88)
    buf.seek(0)
    return buf


def _text(slide, x, y, w, h, text, size, bold=False, color="1F2937", name=None):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    r = tf.paragraphs[0].add_run()
    r.text = text
    r.font.name, r.font.size, r.font.bold = "Calibri", Pt(size), bold
    r.font.color.rgb = RGBColor.from_string(color)
    if name:
        tb.name = name


def _label(slide, pic, text, color, size):
    """Black box with colored text in the top-right corner of a picture."""
    pad = 0.06
    w = max(0.45, len(text) * size * 0.0095 + 2 * pad)  # rough Calibri bold width, inches
    h = size / 72 * 1.25 + 2 * pad * 0.6
    inset = 0.06
    right = (pic.left + pic.width) / 914400
    tb = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(right - inset - w), Inches(pic.top / 914400 + inset), Inches(w), Inches(h))
    tb.name = f"Label {text}"
    tb.fill.solid()
    tb.fill.fore_color.rgb = RGBColor(0, 0, 0)
    tb.line.fill.background()
    tb.shadow.inherit = False
    tf = tb.text_frame
    tf.margin_left = tf.margin_right = Inches(pad)
    tf.margin_top = tf.margin_bottom = Inches(pad * 0.6)
    tf.word_wrap = False
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = text
    r.font.name, r.font.size, r.font.bold = "Calibri", Pt(size), True
    r.font.color.rgb = RGBColor.from_string(color)


BAND_COLOR_INDEX = {"blue": 0, "red": 1, "green": 2, "gray": 3}
WORKERS = 4
WINDOW = 8  # samples prepared ahead of assembly (bounds memory)


def label_color(ch):
    return CHANNEL_COLORS[BAND_COLOR_INDEX[ch.band]]


def effective_roi(st, s, opts):
    """With a size set, that size around the chosen centre (or the free ROI's centre); otherwise the free ROI (or None)."""
    if opts.roi_size_um:
        center = st.roi_center
        if center is None and st.roi_free:
            x, y, side = st.roi_free
            center = (x + side / 2, y + side / 2)
        if center is not None:
            side = imaging.roi_side_fraction(opts.roi_size_um, s.um_per_px, s.width)
            return imaging.roi_centered(*center, side)
    return st.roi_free


def _visible(st, chans):
    return [c for c in chans if st.channels[c.name].visible]


def merge_image(s, st, chans, px, opts, untouched=None):
    """Original merge for untouched exports; otherwise tinted visible fluorescence channels merged."""
    if untouched is None:
        untouched = st.is_untouched()
    if s.kind == "export" and untouched:
        im = load_export_merge(s).resize((px, px), Image.LANCZOS)
    else:
        tints = [imaging.tint(c.data, st.channels[c.name].lo, st.channels[c.name].hi, c.color).resize((px, px), Image.LANCZOS)
                 for c in _visible(st, chans) if not c.is_tl]
        im = imaging.merge(tints).convert("RGB").resize((px, px), Image.LANCZOS)
    if opts.scale_bar and s.um_per_px:
        im = imaging.draw_scale_bar(im, s.um_per_px * s.width / px)
    return im


def _prepare(s, st, opts, merge_px, panel_px):
    """Worker: everything image-related for one sample, as PIL images. Never touches the caller's settings."""
    st = copy.deepcopy(st if st is not None else default_settings([s])[s.key])
    untouched = st.is_untouched()
    chans = load_channels(s, opts.include_tl and s.has_tl)
    resolve_windows(st, chans)
    roi = effective_roi(st, s, opts)
    merge = merge_image(s, st, chans, merge_px, opts, untouched) if opts.show_merge else None
    panels = []
    for c in _visible(st, chans):
        cs = st.channels[c.name]
        im = imaging.tint(imaging.crop_roi(c.data, roi), cs.lo, cs.hi, c.color)
        panels.append((c.name, label_color(c), im.resize((panel_px, panel_px), Image.LANCZOS)))
    return {"merge": merge, "roi": roi, "panels": panels, "bands": {c.name: c.band for c in chans if not c.is_tl}}


def _layout(n_panels, opts):
    top, size = 1.05, 4.2
    left_grid = 0.65 + size + 0.3 if opts.show_merge else (10 - size) / 2
    # lay out at least 3 cells so 1-4 panels keep the classic 2x2 positions
    cells = imaging.grid_cells(max(n_panels, 3), left_grid, top, 10 - 0.35 - left_grid, size, 0.1)[:n_panels]
    return top, size, cells


def _run(samples, prep, assemble, progress, cancel, failed):
    """Prepare samples on worker threads, assemble in order on this thread.

    A sample whose preparation fails is reported through progress as "skipped <base>: <error>", added to
    `failed` as (base, error), and the rest go on. Returns the number handled (assembled or skipped).
    """
    n, done = len(samples), 0
    pending, it = deque(), iter(samples)
    ex = ThreadPoolExecutor(max_workers=WORKERS)
    try:
        while True:
            while len(pending) < WINDOW:
                s = next(it, None)
                if s is None:
                    break
                pending.append((s, ex.submit(prep, s)))
            if not pending:
                break
            if cancel is not None and cancel.is_set():
                break
            s, fut = pending.popleft()
            try:
                data = fut.result()
            except Exception as e:  # one bad image must not stop the build
                why = f"{type(e).__name__}: {e}"
                failed.append((s.base, why))
                progress(done, n, f"skipped {s.base}: {why}")
                done += 1
                continue
            progress(done, n, s.base)
            assemble(s, data)
            done += 1
    finally:
        for _, f in pending:
            f.cancel()
        ex.shutdown(wait=True, cancel_futures=True)
    return done


def _check_not_all_failed(failed, n):
    if n and len(failed) == n:
        base, why = failed[0]
        raise RuntimeError(f"none of the {n} images could be read; the first was {base}: {why}")


def _settings_for(s, settings):
    return settings.get(s.key) if settings else None


def _deck_payload(s, st, opts):
    d = _prepare(s, st, opts, opts.image_px, opts.image_px)
    return {"merge": _jpeg(d["merge"]) if d["merge"] is not None else None, "roi": d["roi"], "bands": d["bands"],
            "panels": [(n, c, _jpeg(im)) for n, c, im in d["panels"]]}


def _add_slide(prs, s, opts, d):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = RGBColor(255, 255, 255)
    if opts.show_title:
        _text(slide, 0.5, 0.25, 9, 0.45, s.prefix.replace("_", " ") or s.base, 24, True, name="Title")
    if opts.show_filename:
        _text(slide, 0.5, 0.72, 9, 0.25, s.base, 10, False, "6B7280", name="Filename")
    top, size, cells = _layout(len(d["panels"]), opts)
    if d["merge"] is not None:
        left = 0.65
        pic = slide.shapes.add_picture(d["merge"], Inches(left), Inches(top), Inches(size), Inches(size))
        pic.name = "Merge"
        if d["roi"]:
            rx, ry, rs = imaging.clamp_roi(d["roi"])
            box = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(left + rx * size), Inches(top + ry * size),
                                         Inches(rs * size), Inches(rs * size))
            box.name = "ROI"
            box.fill.background()
            box.line.color.rgb = RGBColor(255, 200, 0)
            box.line.width = Pt(1.5)
            box.shadow.inherit = False
    for (name, color, buf), (x, y, side) in zip(d["panels"], cells):
        pic = slide.shapes.add_picture(buf, Inches(x), Inches(y), Inches(side), Inches(side))
        pic.name = name
        _label(slide, pic, name, color, opts.label_size)


DARK = "1F2937"
DIVIDER_COLORS = {"blue": "2563EB", "red": "DC2626", "green": "16A34A", "gray": "4B5563"}  # legible on white


def _add_divider(prs, names):
    """Section slide: the stain names, then the image count. Returns (slide, {name: run}, count paragraph);
    the runs are colored later (_color_divider), the count by _set_count."""
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = RGBColor(255, 255, 255)

    def box(y, h, name):
        tb = slide.shapes.add_textbox(Inches(0.5), Inches(y), Inches(9), Inches(h))
        tb.name = name
        tf = tb.text_frame
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
        tf.word_wrap = True
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        tf.paragraphs[0].alignment = PP_ALIGN.CENTER
        return tf.paragraphs[0]

    def run(p, text, size, bold, color):
        r = p.add_run()
        r.text = text
        r.font.name, r.font.size, r.font.bold = "Calibri", Pt(size), bold
        r.font.color.rgb = RGBColor.from_string(color)
        return r

    p = box(2.0, 1.0, "Divider")
    runs = {}
    for i, n in enumerate(names):
        if i:
            run(p, " \u00b7 ", 32, True, DARK)
        runs[n] = run(p, n, 32, True, DARK)
    count = box(3.1, 0.4, "Divider count")
    return slide, runs, count


def _color_divider(runs, bands):
    for name, r in runs.items():
        if name in bands:
            r.font.color.rgb = RGBColor.from_string(DIVIDER_COLORS[bands[name]])


def _set_count(count_par, n):
    for r in list(count_par.runs):
        r._r.getparent().remove(r._r)
    r = count_par.add_run()
    r.text = f"{n} image" if n == 1 else f"{n} images"
    r.font.name, r.font.size, r.font.bold = "Calibri", Pt(14), False
    r.font.color.rgb = RGBColor.from_string("6B7280")


def build_deck(samples, out_path, opts, settings=None, progress=lambda i, n, msg: None, cancel=None, skipped=None):
    """Write the deck; returns False (and writes nothing) when cancelled.

    Images that can't be read are left out and appended to `skipped` as (base, error); when every image
    fails nothing is written and RuntimeError names the first failure.
    """
    settings = settings or default_settings(samples)
    included = lambda s: (_settings_for(s, settings) or default_settings([s])[s.key]).include
    # group order, member order and divider names come from ALL samples (as in the Review tree); then filter
    all_groups = group_samples(samples, opts.prefix_order)
    groups = [(k, [s for s in members if included(s)]) for k, members in all_groups]
    divider_names = [list(members[0].names) for _, members in all_groups]
    keep = [i for i, (_, members) in enumerate(groups) if members]
    groups, divider_names = [groups[i] for i in keep], [divider_names[i] for i in keep]
    samples = [s for _, members in groups for s in members]
    group_of = {s.key: i for i, (_, members) in enumerate(groups) for s in members}
    dividers = {}  # group index -> (name runs, count paragraph), for groups that got a divider slide
    bands = {}  # group index -> {name: band}, from the first built image that has the channel
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(10), Inches(5.625)
    n, failed = len(samples), []

    def assemble(s, d):
        g = group_of[s.key]
        if opts.group_dividers and len(groups) >= 2:
            if g not in dividers:
                dividers[g] = _add_divider(prs, divider_names[g])[1:]
            for name, band in d["bands"].items():  # hidden channels are loaded too: first image with the channel
                bands.setdefault(g, {}).setdefault(name, band)
        _add_slide(prs, s, opts, d)

    done = _run(samples, lambda s: _deck_payload(s, _settings_for(s, settings), opts), assemble,
                progress, cancel, failed)
    bad = {b for b, _ in failed}
    for g, (runs, par) in dividers.items():  # a later image of the group may have failed: count what is in the deck
        _color_divider(runs, bands.get(g, {}))
        _set_count(par, sum(1 for s in groups[g][1] if s.base not in bad))
    if skipped is not None:
        skipped.extend(failed)
    if done < n:
        return False
    _check_not_all_failed(failed, n)
    with atomic_path(out_path) as tmp:
        prs.save(tmp)
    progress(n, n, "done")
    return True


FIG_DPI = 300  # the figure uses the slide layout (10 x 5.625 in) rendered at this resolution


def render_figure(s, st, opts):
    """One PNG-sized image laid out like the slide: title, name, merge (scale bar + ROI box), labelled channel panels."""
    d = FIG_DPI
    inch = lambda v: round(v * d)
    d_ = _prepare(s, st, opts, inch(4.2), inch((4.2 - 0.1) / 2))
    return _compose_figure(s, opts, d_)


def _compose_figure(s, opts, data):
    d = FIG_DPI
    inch = lambda v: round(v * d)
    fig = Image.new("RGB", (inch(10), inch(5.625)), "white")
    draw = ImageDraw.Draw(fig)
    if opts.show_title:
        draw.text((inch(0.5), inch(0.25) + inch(0.45) // 2), s.prefix.replace("_", " ") or s.base, fill="#1F2937",
                  font=imaging.load_font(round(24 / 72 * d), True), anchor="lm")
    if opts.show_filename:
        draw.text((inch(0.5), inch(0.72) + inch(0.25) // 2), s.base, fill="#6B7280",
                  font=imaging.load_font(round(10 / 72 * d)), anchor="lm")
    top, size, cells = _layout(len(data["panels"]), opts)
    if data["merge"] is not None:
        merge, mpx = data["merge"], data["merge"].width
        if data["roi"]:
            x, y, side = imaging.clamp_roi(data["roi"])
            ImageDraw.Draw(merge).rectangle((x * mpx, y * mpx, (x + side) * mpx, (y + side) * mpx),
                                            outline=(255, 200, 0), width=max(2, d // 100))
        fig.paste(merge, (inch(0.65), inch(top)))
    font = imaging.load_font(round(opts.label_size / 72 * d), True)
    for (name, color, im), (x, y, side) in zip(data["panels"], cells):
        x0, y0, pw = inch(x), inch(y), inch(side)
        fig.paste(im.resize((pw, pw), Image.LANCZOS) if im.width != pw else im, (x0, y0))
        l, t, r, b = draw.textbbox((0, 0), name, font=font)
        padx, pady, inset = inch(0.06), inch(0.04), inch(0.06)
        bw, bh = r - l + 2 * padx, b - t + 2 * pady
        bx, by = x0 + pw - inset - bw, y0 + inset
        draw.rectangle((bx, by, bx + bw, by + bh), fill="black")
        draw.text((bx + bw // 2, by + bh // 2), name, fill="#" + color, font=font, anchor="mm")
    return fig


def _save_png(fig, path):
    with atomic_path(path) as tmp:
        fig.save(tmp, format="PNG")


def export_pngs(samples, out_dir, opts, progress=lambda i, n, msg: None, settings=None, cancel=None, skipped=None):
    """Write one unified figure PNG per included sample: <base>.png. Returns the number written.

    Images that can't be read are left out and appended to `skipped` as (base, error); when every image
    fails RuntimeError names the first failure.
    """
    settings = settings or default_settings(samples)
    samples = [s for s in samples if (_settings_for(s, settings) or default_settings([s])[s.key]).include]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    n, failed = len(samples), []
    done = _run(samples, lambda s: render_figure(s, _settings_for(s, settings), opts),
                lambda s, fig: _save_png(fig, out_dir / f"{s.base}.png"), progress, cancel, failed)
    if skipped is not None:
        skipped.extend(failed)
    if done == n:
        _check_not_all_failed(failed, n)
        progress(n, n, "done")
    return done - len(failed)
