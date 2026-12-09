"""Review window: pick samples, tune per-channel display windows, hide channels, place an ROI.

Previews load on a background thread (results come back through a queue polled with `after`; the worker never
touches Tk). Only preview-size (PREVIEW x PREVIEW) channel arrays are kept per sample; display windows and
auto-contrast values are computed on the full-resolution data in the worker.
"""
import copy
import dataclasses
import math
import queue
import re
import time
import tkinter as tk
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from tkinter import ttk

import numpy as np
from PIL import Image, ImageTk

import core
import imaging
from sources import load_channels, load_export_merge

PREVIEW = 480     # merge preview size (px)
THUMB = 120       # per-channel thumbnail size (px)
POLL_MS = 50      # how often the worker queue is checked
CHANGE_MS = 250   # on_change is called once an edit burst has been quiet this long
CACHE_MAX = 24    # samples whose previews are kept in memory
ROI_COLOR = "#ffc800"
MARKS = {"all": "☑", "none": "☐", "some": "◩"}  # include marks: every / no / some image of a group
MARK_PX = 24      # a click this close to the start of a row's text hits its checkbox mark


# ---- pure helpers ------------------------------------------------------------

def roi_from_drag(x0, y0, x1, y1, view_w, view_h):
    """Square ROI (x, y, size) as fractions of the view, from a drag; clamped inside the image."""
    side = max(abs(x1 - x0), abs(y1 - y0))
    cx = x0 if x1 >= x0 else x0 - side
    cy = y0 if y1 >= y0 else y0 - side
    return imaging.clamp_roi((cx / view_w, cy / view_h, side / view_w))


def clamp_center(center, side):
    """Centre (fractions) moved so a square box of `side` around it stays inside the image."""
    x, y, s = imaging.roi_centered(center[0], center[1], side)
    return (x + s / 2, y + s / 2)


def drag_roi_center(press_xy, motion_xy, start_center, view, side=0.0):
    """ROI centre after dragging from press_xy to motion_xy (view pixels); the box stays inside the image."""
    cx = start_center[0] + (motion_xy[0] - press_xy[0]) / view
    cy = start_center[1] + (motion_xy[1] - press_xy[1]) / view
    return clamp_center((cx, cy), side)


def point_in_roi(fx, fy, roi):
    if roi is None:
        return False
    x, y, s = roi
    return x <= fx <= x + s and y <= fy <= y + s


_UM = re.compile(r"\s*(µm|μm|um)$", re.IGNORECASE)


def parse_roi_size(text):
    """(valid, value): blank is valid and means freehand (None); otherwise a finite positive number of µm.

    A trailing "µm"/"um" (any case, optional space) and a decimal comma ("50,5") are accepted.
    """
    text = text.strip()
    if not text:
        return True, None
    text = _UM.sub("", text)
    if text.count(",") == 1 and "." not in text:
        text = text.replace(",", ".")
    try:
        v = float(text)
    except ValueError:
        return False, None
    if not math.isfinite(v) or v <= 0:
        return False, None
    return True, v


def parse_level(text):
    """A typed Min/Max value: a finite number >= 0, rounded to a whole level; None when it isn't one."""
    try:
        v = float(str(text).strip())
    except ValueError:
        return None
    if not math.isfinite(v) or v < 0:
        return None
    return int(round(v))


def slider_top(data_max, max_value, lo, hi):
    """Upper end of a channel's sliders: 1.25 x the full-res data max (at least 255, at most the type's max).

    Widened so the current window always fits. 16-bit data rarely uses more than a fraction of 0..65535, so a
    slider over the whole range would move hundreds of levels per pixel.
    """
    top = max(255, min(max_value, math.ceil(1.25 * data_max)))
    return min(max_value, max(top, int(hi), int(lo) + 1))


def enforce_window(lo, hi, which, max_value):
    """Clamp a window into 0..max_value keeping lo < hi; the slider that moved (`which`) wins."""
    lo, hi = max(0, min(max_value, int(lo))), max(0, min(max_value, int(hi)))
    if hi <= lo:
        if which == "lo":
            lo = hi - 1
        else:
            hi = lo + 1
    if lo < 0:
        lo, hi = 0, max(hi, 1)
    if hi > max_value:
        lo, hi = min(lo, max_value - 1), max_value
    return lo, hi


def preview_array(arr, size):
    """Resample a 2-D intensity array to size x size (area average), keeping its dtype."""
    arr = np.asarray(arr)
    im = Image.fromarray(arr.astype(np.float32), mode="F").resize((size, size), Image.BOX)
    info = np.iinfo(arr.dtype) if np.issubdtype(arr.dtype, np.integer) else None
    out = np.asarray(im)
    if info is not None:
        out = np.clip(np.rint(out), info.min, info.max)
    return out.astype(arr.dtype)


def group_label(key_samples):
    """Group row text for the samples of one stain set: the names in the first image's channel order, and a count."""
    n = len(key_samples)
    return f"{' · '.join(key_samples[0].names)} ({n} image{'' if n == 1 else 's'})"


def include_state(settings, samples):
    """"all", "none" or "some": how many of the samples are included in the deck (see MARKS)."""
    inc = [settings[s.key].include for s in samples]
    return "all" if all(inc) else ("some" if any(inc) else "none")


def sample_sig(s):
    """What a cached preview depends on; a change (e.g. new channel names) invalidates it."""
    return (s.kind, str(s.path), tuple(s.names), s.has_tl)


@dataclasses.dataclass
class Preview:
    sig: tuple
    chans: list           # sources.Channel with preview-size data (TL last when present)
    autos: dict           # channel name -> auto_window on full-resolution data
    data_max: dict        # channel name -> max of the full-resolution data (sets the slider range)
    windows: dict         # channel name -> (lo, hi, auto) resolved for this sample
    export_merge: object  # PIL image (PREVIEW square) for exports, else None


def load_preview(s, st):
    """Worker: load full-res channels, resolve windows on a private settings copy, keep only small arrays."""
    chans = load_channels(s, s.has_tl)
    core.resolve_windows(st, chans)
    autos = {c.name: imaging.auto_window(c.data) for c in chans}
    data_max = {c.name: int(c.data.max()) if c.data.size else 0 for c in chans}
    small = [dataclasses.replace(c, data=preview_array(c.data, PREVIEW)) for c in chans]
    merge = load_export_merge(s)
    if merge is not None:
        merge = merge.resize((PREVIEW, PREVIEW), Image.LANCZOS)
    windows = {n: (cs.lo, cs.hi, cs.auto) for n, cs in st.channels.items() if cs.hi is not None}
    return Preview(sample_sig(s), small, autos, data_max, windows, merge)


def _load_job(q, s, st, sig):
    try:
        q.put(("ok", s.key, sig, load_preview(s, st)))
    except Exception as e:  # report to the window; never touch Tk here
        q.put(("err", s.key, sig, f"{type(e).__name__}: {e}"))


# ---- window ------------------------------------------------------------------

class _Row:
    """Widgets and state of one channel row."""

    def __init__(self, **kw):
        self.__dict__.update(kw)
        self.stamp = None   # (tinted image id, roi) the thumbnail was made from
        self.photo = None


class ReviewWindow(tk.Toplevel):
    def __init__(self, parent, samples, settings, opts_getter=None, on_change=None, roi_size_var=None):
        super().__init__(parent)
        self.title("Review images")
        self.geometry("1120x800")
        self.opts_getter = opts_getter or core.Options
        self.on_change = on_change or (lambda: None)
        self.roi_size = roi_size_var if roi_size_var is not None else tk.StringVar(self, value="")
        self.samples, self.settings = [], {}
        self.cache = OrderedDict()   # key -> Preview
        self.errors = {}             # key -> load error message
        self.futures = {}            # key -> (sig, Future)
        self.tints = {}              # channel name -> (lo, hi, tinted PIL image), current sample only
        self.q = queue.Queue()
        self.ex = ThreadPoolExecutor(max_workers=1)
        self.cur = None
        self.order = []              # samples in tree order (group by group): prefetch and arrow-key neighbours
        self.item = {}               # sample key -> image row id
        self.group_item = {}         # stain key -> group row id
        self._groups = {}            # group row id -> [samples]
        self._by_item = {}           # image row id -> sample
        self.rows = {}
        self._drag = None
        self._idle_id = self._change_id = None
        self.last_redraw_s = 0.0

        self._build_left()
        self._build_middle()
        self.right = ttk.Frame(self)
        self.right.pack(side="left", fill="both", expand=True, padx=8, pady=8)

        self._trace = self.roi_size.trace_add("write", lambda *a: self.on_roi_size())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Destroy>", self._on_destroy)
        self._poll_id = self.after(POLL_MS, self._poll)
        self.on_roi_size(notify=False)
        self.reload(samples, settings)

    # --- layout -----------------------------------------------------------
    def _build_left(self):
        left = ttk.Frame(self)
        left.pack(side="left", fill="y", padx=8, pady=8)
        box = ttk.Frame(left)
        box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, show="tree", selectmode="browse")
        self.tree.column("#0", width=270, stretch=True)
        bar = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<ButtonPress-1>", self._on_click)
        self.tree.bind("<space>", self._on_space)
        self.tree.bind("<Up>", lambda e: self._step(-1))
        self.tree.bind("<Down>", lambda e: self._step(1))
        self.tree.bind("<Left>", lambda e: self._set_open(False))
        self.tree.bind("<Right>", lambda e: self._set_open(True))
        for seq in ("<<TreeviewOpen>>", "<<TreeviewClose>>"):  # a double-click: sent before the group changes
            self.tree.bind(seq, lambda e: self.after_idle(self._refetch))
        bulk = ttk.Frame(left)
        bulk.pack(fill="x", pady=(6, 0))
        ttk.Button(bulk, text="Select all", command=lambda: self.set_all(True)).pack(side="left", expand=True, fill="x", padx=(0, 3))
        ttk.Button(bulk, text="Uncheck all", command=lambda: self.set_all(False)).pack(side="left", expand=True, fill="x", padx=(3, 0))
        self.include = tk.BooleanVar(value=True)
        self.include_cb = ttk.Checkbutton(left, text="Include in deck", variable=self.include, command=self.toggle_include)
        self.include_cb.pack(anchor="w", pady=4)

    def _build_middle(self):
        mid = ttk.Frame(self)
        mid.pack(side="left", padx=8, pady=8, anchor="n")
        self.canvas = tk.Canvas(mid, width=PREVIEW, height=PREVIEW, bg="black", highlightthickness=0, cursor="crosshair")
        self.canvas.pack()
        self.photo = ImageTk.PhotoImage("RGB", (PREVIEW, PREVIEW))
        self.img_item = self.canvas.create_image(0, 0, image=self.photo, anchor="nw", state="hidden")
        self.roi_item = self.canvas.create_rectangle(0, 0, 0, 0, outline=ROI_COLOR, width=2, state="hidden")
        self.msg_item = self.canvas.create_text(PREVIEW // 2, PREVIEW // 2, text="", fill="white", width=PREVIEW - 40)
        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_motion)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.hint = ttk.Label(mid, text="")
        self.hint.pack(pady=4)
        roi = ttk.Frame(mid)
        roi.pack(pady=(0, 4))
        ttk.Label(roi, text="ROI size (µm)").pack(side="left")
        ttk.Style(self).configure("Bad.TEntry", foreground="red")
        self.roi_entry = ttk.Entry(roi, textvariable=self.roi_size, width=8)
        self.roi_entry.pack(side="left", padx=4)
        ttk.Label(roi, text="blank = draw freehand").pack(side="left")
        self.roi_err = tk.Label(mid, text="", fg="#d00000")
        self.roi_err.pack()
        row = ttk.Frame(mid)
        row.pack()
        ttk.Button(row, text="Clear ROI", command=self.clear_roi).pack(side="left", padx=4)
        self.copy_group_btn = ttk.Button(row, text="Copy windows to group", command=self.copy_group)
        self.copy_group_btn.pack(side="left", padx=4)
        self.copy_all_btn = ttk.Button(row, text="Copy windows to all", command=self.apply_all)
        self.copy_all_btn.pack(side="left", padx=4)
        ttk.Button(row, text="Close", command=self.close).pack(side="left", padx=4)

    # --- data -------------------------------------------------------------
    def st(self):
        return self.settings[self.cur.key]

    def preview(self):
        return self.cache.get(self.cur.key) if self.cur else None

    def _opts(self):
        """Main-window options, with the ROI size taken from this window's box when it holds a valid value."""
        opts = self.opts_getter()
        ok, size = parse_roi_size(self.roi_size.get())
        return dataclasses.replace(opts, roi_size_um=size) if ok else opts

    def _request(self, s):
        p = self.cache.get(s.key)
        sig = sample_sig(s)
        if (p is not None and p.sig == sig) or s.key in self.errors:
            return
        job = self.futures.get(s.key)
        if job and job[0] == sig and not job[1].done():
            return
        st = copy.deepcopy(self.settings[s.key])  # the worker gets its own copy
        self.futures[s.key] = (sig, self.ex.submit(_load_job, self.q, s, st, sig))

    def _prefetch(self, s):
        """Load image s and the images Up/Down reach from it: its tree-order neighbours outside collapsed groups."""
        open_keys = {x.key for g, members in self._groups.items() if self.tree.item(g, "open") for x in members}
        shown = [x for x in self.order if x is s or x.key in open_keys]
        i = shown.index(s)
        near = [shown[j] for j in (i, i + 1, i - 1) if 0 <= j < len(shown)]
        wanted = {x.key for x in near}
        for x in near:
            self._request(x)
        for key, (_, fut) in list(self.futures.items()):  # drop queued jobs the user has scrolled past
            if key not in wanted and fut.cancel():
                del self.futures[key]

    def _apply_windows(self, key, p):
        """Fill still-unset windows of the real settings (main thread only)."""
        st = self.settings.get(key)
        if st is None:
            return
        for name, (lo, hi, auto) in p.windows.items():
            cs = st.channels.setdefault(name, core.ChannelSetting())
            if cs.hi is None:
                cs.lo, cs.hi, cs.auto = lo, hi, auto

    def _poll(self):
        sigs = {s.key: sample_sig(s) for s in self.samples}
        while True:
            try:
                kind, key, sig, payload = self.q.get_nowait()
            except queue.Empty:
                break
            job = self.futures.get(key)
            if job and job[0] == sig:
                del self.futures[key]
            if sigs.get(key) != sig:
                continue  # sample changed or vanished since the job was queued
            if kind == "ok":
                self.cache[key] = payload
                self._apply_windows(key, payload)
                self._evict()
            else:
                self.errors[key] = payload
            if self.cur and self.cur.key == key:
                self.show_current()
        self._poll_id = self.after(POLL_MS, self._poll)

    def _evict(self):
        keep = {self.cur.key} if self.cur else set()
        for key in list(self.cache):
            if len(self.cache) <= CACHE_MAX:
                break
            if key not in keep:
                del self.cache[key]

    # --- tree / selection -------------------------------------------------
    def reload(self, samples, settings):
        """Show a new sample list (e.g. after the main window's options changed).

        Keeps the selected image and which stain-set groups are collapsed, where they still exist.
        """
        cur_key = self.cur.key if self.cur else None
        collapsed = {k for k, g in self.group_item.items() if not self.tree.item(g, "open")}
        self.samples, self.settings = list(samples), settings
        for s in self.samples:
            if s.key not in settings:
                settings[s.key] = core.default_settings([s])[s.key]
        sigs = {s.key: sample_sig(s) for s in self.samples}
        for key in list(self.cache):
            if sigs.get(key) != self.cache[key].sig:
                del self.cache[key]
        for key, (sig, fut) in list(self.futures.items()):
            if sigs.get(key) != sig:
                fut.cancel()
                del self.futures[key]
        self.errors.clear()
        self.cur, self.tints = None, {}
        self._fill_tree(collapsed)
        if self.order:
            self._choose(next((s for s in self.order if s.key == cur_key), self.order[0]), see=False)
        else:
            self.show_current()

    def _fill_tree(self, collapsed):
        """One row per stain set (open unless in `collapsed`), the set's images under it, in slide order."""
        self.tree.delete(*self.tree.get_children(""))
        self.order, self.item, self.group_item, self._groups, self._by_item = [], {}, {}, {}, {}
        for key, members in core.group_samples(self.samples, self.opts_getter().prefix_order):
            g = self.tree.insert("", "end", text=self._group_line(members), open=key not in collapsed)
            self.group_item[key], self._groups[g] = g, members
            for s in members:
                i = self.tree.insert(g, "end", text=self._line(s))
                self.item[s.key], self._by_item[i] = i, s
                self.order.append(s)

    def _line(self, s):
        return MARKS["all" if self.settings[s.key].include else "none"] + " " + s.base

    def _group_line(self, members):
        return MARKS[include_state(self.settings, members)] + " " + group_label(members)

    def refresh_list(self):
        """Re-draw every row's include mark."""
        for g, members in self._groups.items():
            self.tree.item(g, text=self._group_line(members))
            for s in members:
                self.tree.item(self.item[s.key], text=self._line(s))

    def _choose(self, s, see=True):
        """Select an image's row and show the image. Without `see`, a collapsed group stays collapsed."""
        i = self.item[s.key]
        self.tree.selection_set(i)
        self.tree.focus(i)
        g = self.tree.parent(i)
        was_open = self.tree.item(g, "open")
        if see or was_open:
            self.tree.see(i)
            if not was_open:  # tree.see opened the group without a <<TreeviewOpen>>: its neighbours are reachable now
                self._refetch()
        if s is not self.cur:
            self._show_sample(s)

    def _show_sample(self, s):
        if self.cur is not s:
            self.tints = {}
        self.cur = s
        self.include.set(self.st().include)
        self._prefetch(s)
        self.show_current()

    def _on_tree_select(self, e=None):
        sel = self.tree.selection()
        if not sel:
            return
        if sel[0] in self._groups:  # a group row stands for its first image
            self._choose(self._groups[sel[0]][0])
        elif sel[0] in self._by_item:
            self.tree.focus(sel[0])  # arrow keys step from the selected row
            if self._by_item[sel[0]] is not self.cur:
                self._show_sample(self._by_item[sel[0]])

    def _on_mark(self, x, y):
        """Whether (x, y) is on a row's checkbox mark: the first MARK_PX of its text."""
        is_text = lambda xx: self.tree.identify_element(xx, y).endswith("text")
        return is_text(x) and (x < MARK_PX or not is_text(x - MARK_PX))

    def _on_click(self, e):
        """A click on a mark toggles include; a group's arrow only collapses or expands it. Neither selects."""
        iid = self.tree.identify_row(e.y)
        if not iid:
            return None
        if iid in self._groups and self.tree.identify_element(e.x, e.y).endswith("indicator"):
            self.tree.focus_set()
            self.tree.item(iid, open=not self.tree.item(iid, "open"))
            self._refetch()
            return "break"
        if self._on_mark(e.x, e.y):
            self.tree.focus_set()
            self.tree.focus(iid)  # so Space toggles the row just clicked
            self.toggle_row(iid)
            return "break"
        return None

    def _on_space(self, e):
        iid = self.tree.focus() or next(iter(self.tree.selection()), "")
        if iid:
            self.toggle_row(iid)
        return "break"

    def _step(self, d):
        """Up/Down: the previous/next image row on screen, skipping group rows and collapsed groups."""
        rows = []
        for g in self.tree.get_children(""):
            rows.append(g)
            if self.tree.item(g, "open"):
                rows.extend(self.tree.get_children(g))
        at = self.tree.focus() or next(iter(self.tree.selection()), "")
        if at and at not in rows:  # an image of a collapsed group: step from its group row
            at = self.tree.parent(at)
        j = rows.index(at) + d if at in rows else (0 if d > 0 else len(rows) - 1)
        while 0 <= j < len(rows) and rows[j] in self._groups:
            j += d
        if 0 <= j < len(rows):
            self._choose(self._by_item[rows[j]])
        return "break"

    def _set_open(self, value):
        """Left/Right: collapse/expand the focused group (or the focused image's group)."""
        iid = self.tree.focus()
        if iid:
            g = iid if iid in self._groups else self.tree.parent(iid)
            self.tree.item(g, open=value)
            if not value:
                self.tree.focus(g)  # the image row is hidden now
            self.tree.see(self.tree.focus())
            self._refetch()
        return "break"

    def _refetch(self):
        """A group was expanded or collapsed: Up/Down may reach other images now, so load those."""
        if self.cur is not None and self.winfo_exists():
            self._prefetch(self.cur)

    def toggle_row(self, iid):
        """Toggle include for an image row, or for every image of a group row (all in, unless all already are)."""
        if iid in self._groups:
            members = self._groups[iid]
            value = include_state(self.settings, members) != "all"
        else:
            members = [self._by_item[iid]]
            value = not self.settings[members[0].key].include
        for s in members:
            self.settings[s.key].include = value
        if self.cur:
            self.include.set(self.st().include)
        self.refresh_list()
        self._edited(redraw=False)

    def set_all(self, value):
        core.set_include_all(self.settings, value)
        if self.cur:
            self.include.set(value)
        self.refresh_list()
        self._edited(redraw=False)

    def toggle_include(self):
        """The "Include in deck" box: the selected image."""
        if not self.cur:
            return
        self.st().include = self.include.get()
        self.refresh_list()
        self._edited(redraw=False)

    # --- channel rows -----------------------------------------------------
    def show_current(self):
        self.rows = {}  # first: a Min/Max box losing focus as it is destroyed must not edit the new sample
        for w in self.right.winfo_children():
            w.destroy()
        p = self.preview()
        if p is None:
            msg = "" if not self.cur else self.errors.get(self.cur.key)
            msg = f"Could not load {self.cur.base}:\n{msg}" if msg else ("Loading…" if self.cur else "No images")
            self.canvas.itemconfigure(self.img_item, state="hidden")
            self.canvas.itemconfigure(self.roi_item, state="hidden")
            self.canvas.itemconfigure(self.msg_item, text=msg, state="normal")
            return
        self.cache.move_to_end(self.cur.key)
        self._apply_windows(self.cur.key, p)
        self.canvas.itemconfigure(self.msg_item, state="hidden")
        self.canvas.itemconfigure(self.img_item, state="normal")
        self.build_controls(p)
        self.redraw()

    def build_controls(self, p):
        st, opts = self.st(), self._opts()
        for ch in p.chans:
            if ch.is_tl and not opts.include_tl:
                continue
            cs = st.channels.setdefault(ch.name, core.ChannelSetting())
            if cs.hi is None:  # e.g. settings replaced since the preview loaded
                cs.lo, cs.hi = p.autos[ch.name] if ch.max_value != 255 else (0, 255)
            self.rows[ch.name] = self._make_row(ch, cs, p.data_max.get(ch.name, ch.max_value))
            self.set_lock_state(ch.name)

    def _make_row(self, ch, cs, data_max):
        name = ch.name
        top = slider_top(data_max, ch.max_value, cs.lo, cs.hi)
        f = ttk.LabelFrame(self.right, text=name)
        f.pack(fill="x", pady=3)
        thumb = tk.Label(f, bg="black")
        thumb.grid(row=0, column=0, rowspan=3, padx=4, pady=4)
        lo, hi = tk.DoubleVar(value=cs.lo), tk.DoubleVar(value=cs.hi)
        vis, lock = tk.BooleanVar(value=cs.visible), tk.BooleanVar(value=cs.locked)
        lo_txt, hi_txt = tk.StringVar(value=str(cs.lo)), tk.StringVar(value=str(cs.hi))
        s_lo = ttk.Scale(f, from_=0, to=top - 1, orient="horizontal", variable=lo, length=200,
                         command=lambda v: self.on_slider(name, "lo"))
        s_hi = ttk.Scale(f, from_=1, to=top, orient="horizontal", variable=hi, length=200,
                         command=lambda v: self.on_slider(name, "hi"))
        entries = []
        for i, (text, var) in enumerate((("Min", lo_txt), ("Max", hi_txt))):
            box = ttk.Frame(f)
            box.grid(row=i, column=1, sticky="w")
            ttk.Label(box, text=text, width=4).pack(side="left")
            e = ttk.Entry(box, textvariable=var, width=7)
            e.pack(side="left")
            entries.append(e)
        s_lo.grid(row=0, column=2, columnspan=4, padx=4, pady=2)
        s_hi.grid(row=1, column=2, columnspan=4, padx=4, pady=2)
        ttk.Checkbutton(f, text="Show", variable=vis, command=lambda: self.on_show(name)).grid(row=2, column=1)
        ttk.Checkbutton(f, text="Lock", variable=lock, command=lambda: self.on_lock(name)).grid(row=2, column=2)
        b_auto = ttk.Button(f, text="Auto", width=6, command=lambda: self.on_auto(name))
        b_auto.grid(row=2, column=3)
        b_reset = ttk.Button(f, text="Reset", width=6, command=lambda: self.on_reset(name))
        b_reset.grid(row=2, column=4)
        r = _Row(ch=ch, thumb=thumb, lo=lo, hi=hi, vis=vis, lock=lock, s_lo=s_lo, s_hi=s_hi, lo_txt=lo_txt,
                 hi_txt=hi_txt, e_lo=entries[0], e_hi=entries[1], b_auto=b_auto, b_reset=b_reset,
                 top=top, data_max=data_max)
        for e, which in zip(entries, ("lo", "hi")):
            for seq in ("<Return>", "<KP_Enter>", "<FocusOut>"):
                e.bind(seq, lambda ev, w=which: self.on_entry(r, w))
        return r

    def set_lock_state(self, name):
        r, state = self.rows[name], ("disabled" if self.st().channels[name].locked else "normal")
        for w in (r.s_lo, r.s_hi, r.e_lo, r.e_hi, r.b_auto, r.b_reset):
            w.config(state=state)

    def _sync_row(self, name):
        cs, r = self.st().channels[name], self.rows[name]
        top = slider_top(r.data_max, r.ch.max_value, cs.lo, cs.hi)
        if top > r.top:  # a typed or applied value past the range: widen it (never shrink under a drag)
            r.top = top
            r.s_lo.configure(to=top - 1)
            r.s_hi.configure(to=top)
        r.lo.set(cs.lo)
        r.hi.set(cs.hi)
        r.lo_txt.set(str(cs.lo))
        r.hi_txt.set(str(cs.hi))

    # --- handlers ---------------------------------------------------------
    def on_slider(self, name, which):
        cs, r = self.st().channels[name], self.rows[name]
        if cs.locked:
            return
        lo, hi = enforce_window(round(r.lo.get()), round(r.hi.get()), which, r.ch.max_value)
        changed = (lo, hi) != (cs.lo, cs.hi)
        if changed:
            cs.lo, cs.hi, cs.auto = lo, hi, False
        self._sync_row(name)  # always: snaps a thumb dragged past the other one back to the clamped value
        if changed:
            self._edited()

    def on_entry(self, r, which):
        """A Min/Max value typed into its box (Enter or leaving the box); same rules as the sliders.

        Text that isn't a number, or a locked channel, puts the current value back.
        """
        if self.cur is None or self.rows.get(r.ch.name) is not r:
            return  # the row belongs to a sample no longer shown
        name = r.ch.name
        cs = self.st().channels[name]
        v = parse_level((r.lo_txt if which == "lo" else r.hi_txt).get())
        if cs.locked or v is None:
            self._sync_row(name)
            return
        lo, hi = enforce_window(v if which == "lo" else cs.lo, v if which == "hi" else cs.hi, which, r.ch.max_value)
        changed = (lo, hi) != (cs.lo, cs.hi)
        if changed:
            cs.lo, cs.hi, cs.auto = lo, hi, False
        self._sync_row(name)
        if changed:
            self._edited()

    def on_show(self, name):
        self.st().channels[name].visible = self.rows[name].vis.get()
        self._edited()

    def on_lock(self, name):
        self.st().channels[name].locked = self.rows[name].lock.get()
        self.set_lock_state(name)
        self._edited(redraw=False)

    def on_auto(self, name):
        """Auto-contrast from the full-resolution data (0.5-99.8th percentile)."""
        cs = self.st().channels[name]
        if cs.locked:
            return
        cs.lo, cs.hi = self.preview().autos[name]
        cs.auto = True
        self._sync_row(name)
        self._edited()

    def on_reset(self, name):
        """Back to the default a new sample gets: full range for 8-bit exports, auto-contrast for raw data."""
        cs, ch = self.st().channels[name], self.rows[name].ch
        if cs.locked:
            return
        if ch.max_value == 255:
            cs.lo, cs.hi, cs.auto = 0, 255, False
        else:
            (cs.lo, cs.hi), cs.auto = self.preview().autos[name], True
        self._sync_row(name)
        self._edited()

    def copy_group(self):
        """Copy windows to the other images of the current image's stain set."""
        if not self.cur:
            return
        core.apply_to_group(self.settings, self.cur.key, self.samples)
        self._edited()

    def apply_all(self):
        """Copy windows to all images (of the same kind)."""
        if not self.cur:
            return
        core.apply_to_all(self.settings, self.cur.key, self.samples)
        self._edited()

    def clear_roi(self):
        if not self.cur:
            return
        st = self.st()
        st.roi_center = st.roi_free = None
        self._edited()

    def on_roi_size(self, notify=True):
        ok, size = parse_roi_size(self.roi_size.get())
        self.roi_entry.configure(style="TEntry" if ok else "Bad.TEntry")
        self.roi_err.configure(text="" if ok else "ROI size must be a positive number of µm, like 50 (or blank); "
                                                  "ignored until fixed.")
        if size:
            self.hint.configure(text=f"Click the merge to place the {size:g} µm ROI box; drag to move it.")
        else:
            self.hint.configure(text="Drag on the merge to draw a square ROI. Channel panels show only the ROI.")
        if ok and notify:
            self._edited()

    def _roi_side(self, opts):
        return imaging.roi_side_fraction(opts.roi_size_um, self.cur.um_per_px, self.cur.width)

    def on_press(self, e):
        if self.preview() is None:
            return
        st, opts = self.st(), self._opts()
        if not opts.roi_size_um:
            self._drag = ("draw", (e.x, e.y))
            return
        side = self._roi_side(opts)
        fx, fy = e.x / PREVIEW, e.y / PREVIEW
        roi = core.effective_roi(st, self.cur, opts)
        if point_in_roi(fx, fy, roi):  # grab the box where it is
            x, y, s = imaging.clamp_roi(roi)
            start = (x + s / 2, y + s / 2)
        else:                          # centre the box on the cursor
            start = (fx, fy)
        st.roi_center = clamp_center(start, side)
        self._drag = ("move", (e.x, e.y), st.roi_center, side)
        self._schedule_redraw()

    def on_motion(self, e):
        if not self._drag or self.preview() is None:
            return
        st = self.st()
        if self._drag[0] == "move":
            _, press, start, side = self._drag
            st.roi_center = drag_roi_center(press, (e.x, e.y), start, PREVIEW, side)
        else:
            st.roi_free = roi_from_drag(*self._drag[1], e.x, e.y, PREVIEW, PREVIEW)
        self._schedule_redraw()

    def on_release(self, e):
        if not self._drag or self.preview() is None:
            self._drag = None
            return
        if self._drag[0] == "draw":
            roi = roi_from_drag(*self._drag[1], e.x, e.y, PREVIEW, PREVIEW)
            self.st().roi_free = roi if roi[2] > 0.01 else None  # a plain click clears the freehand ROI
        else:
            self.on_motion(e)
        self._drag = None
        self._edited()

    def close(self):
        if self._change_id is not None:  # flush a pending autosave
            self.after_cancel(self._change_id)
            self._change_id = None
            self.on_change()
        self.destroy()

    # --- redraw coalescing ------------------------------------------------
    def _edited(self, redraw=True):
        """A user edit: redraw once when idle, tell the app (debounced) so it can autosave."""
        if redraw:
            self._schedule_redraw()
        if self._change_id is not None:
            self.after_cancel(self._change_id)
        self._change_id = self.after(CHANGE_MS, self._notify)

    def _notify(self):
        self._change_id = None
        self.on_change()

    def _schedule_redraw(self):
        if self._idle_id is None:
            self._idle_id = self.after_idle(self._flush)

    def _flush(self):
        self._idle_id = None
        self.redraw()

    # --- drawing ----------------------------------------------------------
    def _tinted(self, ch):
        cs = self.st().channels[ch.name]
        hit = self.tints.get(ch.name)
        if hit and hit[:2] == (cs.lo, cs.hi):
            return hit[2]
        im = imaging.tint(ch.data, cs.lo, cs.hi, ch.color)
        self.tints[ch.name] = (cs.lo, cs.hi, im)
        return im

    def merge_preview(self, p):
        st = self.st()
        if self.cur.kind == "export" and st.is_untouched() and p.export_merge is not None:
            return p.export_merge
        vis = [self._tinted(c) for c in p.chans if not c.is_tl and st.channels[c.name].visible]
        return imaging.merge(vis) if vis else Image.new("RGB", (PREVIEW, PREVIEW))

    def redraw(self):
        t0 = time.perf_counter()
        p = self.preview()
        if p is None:
            return
        st, opts = self.st(), self._opts()
        self.photo.paste(self.merge_preview(p))
        roi = core.effective_roi(st, self.cur, opts)
        if roi:
            x, y, s = imaging.clamp_roi(roi)
            self.canvas.coords(self.roi_item, x * PREVIEW, y * PREVIEW, (x + s) * PREVIEW, (y + s) * PREVIEW)
            self.canvas.itemconfigure(self.roi_item, state="normal")
        else:
            self.canvas.itemconfigure(self.roi_item, state="hidden")
        for r in self.rows.values():
            im = self._tinted(r.ch)
            stamp = (id(im), roi)
            if r.stamp != stamp:
                r.photo = ImageTk.PhotoImage(imaging.crop_roi(im, roi).resize((THUMB, THUMB), Image.BILINEAR))
                r.thumb.configure(image=r.photo)
                r.stamp = stamp
        self.last_redraw_s = time.perf_counter() - t0

    def _on_destroy(self, e):
        if e.widget is not self:
            return
        for aid in (self._poll_id, self._idle_id, self._change_id):
            if aid is not None:
                try:
                    self.after_cancel(aid)
                except tk.TclError:
                    pass
        try:
            self.roi_size.trace_remove("write", self._trace)
        except tk.TclError:
            pass
        self.ex.shutdown(wait=False, cancel_futures=True)
        # Tk variables and images talk to Tcl when freed. The window itself stays in reference cycles until a
        # garbage collection, which may run on a worker thread after mainloop has returned (a stall, or an abort);
        # dropping them here frees them now, on this thread.
        self.rows, self.tints = {}, {}
        self.include = self.roi_size = self.photo = None


def open_review(parent, samples, settings, opts_getter=None, on_change=None, roi_size_var=None):
    return ReviewWindow(parent, samples, settings, opts_getter, on_change, roi_size_var)
