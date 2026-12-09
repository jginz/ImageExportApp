"""Drag a folder of confocal images (*.tif.frames exports or .oir files) onto the window to build a PowerPoint."""
import copy
import gc
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from types import SimpleNamespace

from tkinterdnd2 import DND_FILES, TkinterDnD

import sv_ttk

import core
import review
import sources
import store
from naming import NamingConfig, Slot

try:
    import darkdetect
except ImportError:
    darkdetect = None

POLL_MS = 50      # how often worker messages are picked up
RELOAD_MS = 300   # option edits are quiet this long before the sample list reloads
REFRESH = {"view": 0, "sort": 1, "scan": 2}  # what an option edit needs, least to most work
SAVE_MS = 1000    # review edits are quiet this long before they are saved
MODES = [f"word {i}" for i in range(1, 7)] + ["fixed"]
LABEL_SIZE, IMAGE_PX = (8, 36), (300, 2048)


def apply_theme(root):
    """Sun Valley theme, following the system light/dark setting."""
    dark = bool(darkdetect) and (darkdetect.theme() or "").lower() == "dark"
    sv_ttk.set_theme("dark" if dark else "light")
    st = ttk.Style(root)
    root.option_add("*Font", ("Segoe UI" if sys.platform.startswith("win") else "Helvetica Neue", 12))
    return st


# ---- helpers (no Tk) ---------------------------------------------------------

def merge_settings(samples, existing):
    """Settings for exactly these samples: existing ones kept by base, defaults for new ones, missing channels added.

    When a sample's channel names changed (naming panel, or a saved file from other naming settings), its
    settings move by channel position, so a window stays on the same image channel.
    """
    keys = {s.key for s in samples}
    out = {**core.default_settings(samples), **{k: v for k, v in existing.items() if k in keys}}
    for s in samples:
        out[s.key].rename(s.names)
        for name in list(s.names) + (["TL"] if s.has_tl else []):
            out[s.key].channels.setdefault(name, core.ChannelSetting())
    return out


def name_skip_summary(skipped):
    """One log line for the images the naming settings can't name (None when there are none)."""
    rows = [(b, why) for b, why in skipped if "has no name" in why]
    if not rows:
        return None
    noun = "image can't" if len(rows) == 1 else "images can't"
    return f"{len(rows)} {noun} be named with the current naming settings (first: {rows[0][0]}: {rows[0][1]})"


def int_field(text, name, lo, hi):
    msg = f"{name} must be a whole number from {lo} to {hi}."
    try:
        v = int(str(text).strip())
    except ValueError:
        raise ValueError(msg) from None
    if not lo <= v <= hi:
        raise ValueError(msg)
    return v


def open_command(path, platform=sys.platform):
    """argv that opens a file or folder in its default app; None on Windows (use os.startfile)."""
    if platform.startswith("win"):
        return None
    return ["open" if platform == "darwin" else "xdg-open", str(path)]


def open_path(path):
    cmd = open_command(path)
    if cmd is None:
        os.startfile(str(path))  # noqa: S606 (Windows only)
    else:
        subprocess.Popen(cmd)


def set_aside(path):
    """Rename an unreadable settings file to <name>.bak (or .bak1, .bak2, ...) so it is never overwritten."""
    path = Path(path)
    dst, n = path.with_name(path.name + ".bak"), 1
    while dst.exists():
        dst, n = path.with_name(f"{path.name}.bak{n}"), n + 1
    path.rename(dst)
    return dst


def work(q, kind, samples, settings, opts, out, cancel):
    """Worker thread: talks to the window only through the queue."""
    # `samples` is every sample in slide order (group order comes from all of them); core filters by include
    n = sum(1 for s in samples if (settings.get(s.key) or core.default_settings([s])[s.key]).include)
    skipped = []
    progress = lambda i, total, msg: q.put(("progress", i, total, msg))
    note = lambda: f" ({len(skipped)} skipped — see log)" if skipped else ""
    try:
        if kind == "png":
            done = core.export_pngs(samples, out, opts, progress=progress, settings=settings, cancel=cancel,
                                    skipped=skipped)
            if done + len(skipped) < n:
                q.put(("cancelled", f"Cancelled after {done} of {n} PNGs"))
            else:
                q.put(("done", f"Saved PNGs for {done} images{note()} to\n{out}", out))
        elif core.build_deck(samples, out, opts, settings=settings, progress=progress, cancel=cancel,
                             skipped=skipped):
            q.put(("done", f"Saved {n - len(skipped)} slides{note()} to\n{out}", out))
        else:
            q.put(("cancelled", "Cancelled; no deck written"))
    except Exception as e:
        q.put(("error", f"{type(e).__name__}: {e}"))


def _pref(d, key, typ, default):
    v = d.get(key, default) if isinstance(d, dict) else default
    if typ is int and isinstance(v, bool):
        return default
    return v if isinstance(v, typ) else default


def _naming_from_prefs(d):
    try:
        cfg = NamingConfig.from_dict(d) if isinstance(d, dict) else NamingConfig()
        slots = [Slot("fixed" if s.mode == "fixed" else "word", max(1, min(6, int(s.word))), str(s.label))
                 for s in cfg.slots[:4]]
        slots += NamingConfig().slots[len(slots):]
        return NamingConfig(str(cfg.start_word), slots)
    except Exception:
        return NamingConfig()


# ---- window ------------------------------------------------------------------

class App(TkinterDnD.Tk):
    def __init__(self):
        super().__init__()
        self.title("Confocal Deck Builder")
        self.geometry("660x820")
        self.style = apply_theme(self)
        prefs = store.load_prefs()
        self.last_folder = _pref(prefs, "last_folder", str, None)
        self.folder = None
        self.samples, self.settings, self._known, self._skipped = [], {}, {}, []
        self.q = queue.Queue()
        self.worker = self.cancel_ev = self.review_win = None
        self.roi_size = tk.StringVar(self, value="")
        self._roi_valid = None        # last valid ROI size: saved while the box holds something invalid
        self.roi_size.trace_add("write", lambda *a: self._note_roi_size())
        self._loading = False
        self._reload_id = self._save_id = None
        self._pending = None          # the REFRESH level waiting for _reload_id
        self._logged, self._save_warned, self._last_found = set(), False, None
        self._last_name_summary = None
        self._no_save = False

        self._build_drop()
        self._build_options(_pref(prefs, "options", dict, {}), _pref(prefs, "include_tl", bool, False))
        self._build_naming(_naming_from_prefs(prefs.get("naming")))
        self._build_actions()

        # only the subfolder and naming options need a rescan (cheap: file metadata is cached in sources)
        for v in (self.recursive, self.start_word, *self.slot_modes, *self.slot_labels):
            v.trace_add("write", lambda *a: self._schedule_reload("scan"))
        self.order.trace_add("write", lambda *a: self._schedule_reload("sort"))
        self.include_tl.trace_add("write", lambda *a: self._schedule_reload("view"))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self._poll_id = self.after(POLL_MS, self._poll)

    # --- layout -----------------------------------------------------------
    def _build_drop(self):
        card = ttk.Frame(self, style="Card.TFrame", padding=20)
        card.pack(fill="x", padx=20, pady=(20, 8))
        self.drop = ttk.Label(card, text="Drop a folder here\nor click to browse", anchor="center", justify="center",
                              font=("Helvetica Neue", 15), cursor="hand2")
        self.drop.pack(fill="x", ipady=14)
        for w in (card, self.drop):
            w.drop_target_register(DND_FILES)
            w.dnd_bind("<<Drop>>", self.on_drop)
            w.bind("<Button-1>", lambda e: self.browse())

    def _build_options(self, p, include_tl):
        o = ttk.LabelFrame(self, text="Options")
        o.pack(fill="x", padx=20, pady=8, ipady=4)
        b = lambda key, default: tk.BooleanVar(self, value=_pref(p, key, bool, default))
        self.recursive, self.merge = b("recursive", True), b("show_merge", True)
        self.title_on, self.fname, self.scalebar = b("show_title", True), b("show_filename", True), b("scale_bar", True)
        self.dividers = b("group_dividers", True)
        self.include_tl = tk.BooleanVar(self, value=include_tl)
        self.lsize = tk.StringVar(self, value=str(_pref(p, "label_size", int, 12)))
        self.px = tk.StringVar(self, value=str(_pref(p, "image_px", int, 900)))
        self.order = tk.StringVar(self, value=_pref(p, "prefix_order", str, ""))
        checks = [("Include subfolders", self.recursive, 0, 0), ("Show merged image", self.merge, 1, 0),
                  ("Show image name", self.fname, 2, 0), ("Show title", self.title_on, 2, 1),
                  ("Scale bar on merge", self.scalebar, 3, 0), ("Divider slide per stain set", self.dividers, 3, 1),
                  ("Include TL channel", self.include_tl, 4, 0)]
        for text, var, r, c in checks:
            ttk.Checkbutton(o, text=text, variable=var).grid(row=r, column=c, columnspan=1 + c, sticky="w", padx=8, pady=2)
        ttk.Label(o, text="Channel label size (pt)").grid(row=0, column=1, sticky="e", padx=8)
        ttk.Spinbox(o, from_=8, to=36, textvariable=self.lsize, width=5).grid(row=0, column=2, padx=8)
        ttk.Label(o, text="Image size (px)").grid(row=1, column=1, sticky="e", padx=8)
        ttk.Spinbox(o, from_=300, to=2048, increment=100, textvariable=self.px, width=5).grid(row=1, column=2, padx=8)
        ttk.Label(o, text="Slide order by prefix (comma-separated, e.g. BRPC-26, 26-T)").grid(row=5, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        ttk.Entry(o, textvariable=self.order).grid(row=6, column=0, columnspan=3, sticky="ew", padx=8, pady=(0, 8))
        o.columnconfigure(0, weight=1)

    def _build_naming(self, cfg):
        n = ttk.LabelFrame(self, text="Channel names")
        n.pack(fill="x", padx=20, pady=8, ipady=4)
        top = ttk.Frame(n)
        top.pack(fill="x", padx=8, pady=(2, 4))
        ttk.Label(top, text="Names start at").pack(side="left")
        self.start_word = tk.StringVar(self, value=cfg.start_word)
        ttk.Entry(top, textvariable=self.start_word, width=10).pack(side="left", padx=6)
        ttk.Label(top, text="(blank: after the first word)").pack(side="left")
        grid = ttk.Frame(n)
        grid.pack(fill="x", padx=8)
        self.slot_modes, self.slot_labels, self.slot_entries = [], [], []
        for i, slot in enumerate(cfg.slots[:4]):
            r, c = i // 2, (i % 2) * 3
            mode = tk.StringVar(self, value="fixed" if slot.mode == "fixed" else f"word {slot.word}")
            label = tk.StringVar(self, value=slot.label)
            ttk.Label(grid, text=f"C{i + 1}").grid(row=r, column=c, sticky="e", padx=(0 if c == 0 else 12, 4), pady=2)
            ttk.Combobox(grid, values=MODES, textvariable=mode, state="readonly", width=7).grid(row=r, column=c + 1, pady=2)
            e = ttk.Entry(grid, textvariable=label, width=9)
            e.grid(row=r, column=c + 2, padx=4, pady=2)
            mode.trace_add("write", lambda *a, k=i: self._sync_slot(k))
            self.slot_modes.append(mode)
            self.slot_labels.append(label)
            self.slot_entries.append(e)
            self._sync_slot(i)
        self.preview = ttk.Label(n, text="Choose a folder to preview the names.", wraplength=580, justify="left")
        self.preview.pack(fill="x", padx=8, pady=(6, 2))

    def _build_actions(self):
        row = ttk.Frame(self)
        row.pack(pady=10)
        self.rbtn = ttk.Button(row, text="Review...", command=self.open_review, state="disabled")
        self.rbtn.pack(side="left", padx=4)
        self.btn = ttk.Button(row, text="Create PowerPoint", command=self.run, state="disabled", style="Accent.TButton")
        self.btn.pack(side="left", padx=4)
        self.pbtn = ttk.Button(row, text="Export PNGs...", command=lambda: self.run("png"), state="disabled")
        self.pbtn.pack(side="left", padx=4)
        self.cbtn = ttk.Button(row, text="Cancel", command=self.cancel, state="disabled")
        self.cbtn.pack(side="left", padx=4)
        self.bar = ttk.Progressbar(self, mode="determinate")
        self.bar.pack(fill="x", padx=20)
        fg, bg = self.style.lookup("TEntry", "foreground") or "black", self.style.lookup("TEntry", "fieldbackground") or "white"
        self.log = tk.Text(self, height=7, state="disabled", font=("Menlo" if sys.platform == "darwin" else "Consolas", 10),
                           relief="flat", bd=0, padx=10, pady=8, fg=fg, bg=bg, highlightthickness=0)
        self.log.pack(fill="both", expand=True, padx=20, pady=(10, 20))

    def _sync_slot(self, i):
        self.slot_entries[i].configure(state="normal" if self.slot_modes[i].get() == "fixed" else "disabled")

    def say(self, msg):
        self.log.configure(state="normal"); self.log.insert("end", msg + "\n"); self.log.see("end"); self.log.configure(state="disabled")

    # --- options ----------------------------------------------------------
    def naming_config(self):
        slots = []
        for mode, label in zip(self.slot_modes, self.slot_labels):
            m = mode.get()
            word = int(m.split()[1]) if m.startswith("word ") else 1
            slots.append(Slot("fixed" if m == "fixed" else "word", word, label.get()))
        return NamingConfig(self.start_word.get().strip(), slots)

    def prefix_order(self):
        return [x.strip() for x in self.order.get().split(",") if x.strip()]

    def options(self, validate=False):
        """Current options; with validate, bad numbers raise ValueError naming the field, else fall back to defaults."""
        try:
            lsize = int_field(self.lsize.get(), "Channel label size (pt)", *LABEL_SIZE)
        except ValueError:
            if validate:
                raise
            lsize = core.Options.label_size
        try:
            px = int_field(self.px.get(), "Image size (px)", *IMAGE_PX)
        except ValueError:
            if validate:
                raise
            px = core.Options.image_px
        ok, _ = review.parse_roi_size(self.roi_size.get())
        if validate and not ok:
            raise ValueError("ROI size (µm) must be a positive number, like 50 or 12.5 (or blank to draw freehand).")
        return core.Options(recursive=self.recursive.get(), show_merge=self.merge.get(), show_title=self.title_on.get(),
                            show_filename=self.fname.get(), scale_bar=self.scalebar.get(), label_size=lsize, image_px=px,
                            prefix_order=self.prefix_order(), include_tl=self.include_tl.get(),
                            roi_size_um=self.roi_size_um(), group_dividers=self.dividers.get())

    def roi_size_um(self):
        ok, size = review.parse_roi_size(self.roi_size.get())
        return size if ok else None

    def _note_roi_size(self):
        ok, size = review.parse_roi_size(self.roi_size.get())
        if ok:
            self._roi_valid = size

    # --- folder / samples -------------------------------------------------
    def set_folder(self, p):
        p = Path(p)
        if not p.is_dir():
            messagebox.showerror("Not a folder", f"{p} is not a folder."); return
        self._close_review()          # its pending edits belong to the old folder
        self.save_review()
        if self._reload_id is not None:
            self.after_cancel(self._reload_id)
            self._reload_id = None
        self._pending = None
        self.folder, self.last_folder = p, str(p)
        self._logged, self._save_warned, self._last_found = set(), False, None
        self._last_name_summary = None
        self._no_save = False
        settings, size, warning = store.load_review(p)
        if warning:
            self._keep_unreadable(p, warning.removesuffix("; ignored"))
        self._known, self.settings = settings, {}
        self._loading = True          # setting the ROI size is not a user edit: no autosave
        try:
            self.roi_size.set("" if size is None else f"{size:g}")
        finally:
            self._loading = False
        self._roi_valid = size
        self.drop.config(text=f"{p.name}\n{p}")
        self.reload()

    def _keep_unreadable(self, folder, why):
        """Move a review file we could not read out of the way before anything is saved over it."""
        try:
            dst = set_aside(folder / store.REVIEW_FILE)
        except OSError as e:
            self._no_save = True
            self.say(f"{folder.name}: {why}; could not keep a copy ({e}), "
                     "so review settings for this folder won't be saved this session")
            return
        self.say(f"{folder.name}: {why}; kept a copy as {dst.name}")

    def _schedule_reload(self, level="scan"):
        """Debounced refresh after an option edit; edits in one burst get the most work any of them needs."""
        if self._reload_id is not None:
            self.after_cancel(self._reload_id)
        if self._pending is None or REFRESH[level] > REFRESH[self._pending]:
            self._pending = level
        self._reload_id = self.after(RELOAD_MS, self._flush_reload)

    def _flush_reload(self):
        level, self._pending, self._reload_id = self._pending or "scan", None, None
        if level == "scan":
            self.reload()
        elif level == "sort":
            self.resort()
        else:
            self._refresh_samples()

    def resort(self):
        """Slide order changed: re-sort the samples we have (no rescan)."""
        if self.folder is None:
            return
        self.samples = core.order_samples(self.samples, self.prefix_order())
        self.preview.config(text=self._preview_text(self._skipped))
        self._refresh_samples()

    def _refresh_samples(self):
        """Settings for the current samples, and the Review window, brought up to date (no rescan)."""
        if self.folder is None:
            return
        self._known.update(self.settings)
        self.settings = merge_settings(self.samples, self._known)
        self._known.update(self.settings)
        if self._review_open():
            self.review_win.reload(self.samples, self.settings)

    def _log_skips(self, skipped):
        for b, why in skipped:
            if "has no name" not in why and (b, why) not in self._logged:
                self._logged.add((b, why))
                self.say(f"{b}: {why}")
        summary = name_skip_summary(skipped)
        if summary is not None and summary != self._last_name_summary:
            self.say(summary)
        self._last_name_summary = summary

    def reload(self):
        """Find samples with the current options, keeping review settings by base name."""
        if self._reload_id is not None:
            self.after_cancel(self._reload_id)
        self._reload_id, self._pending = None, None
        if self.folder is None:
            self._update_buttons()
            return
        try:
            samples, skipped = sources.find_samples(self.folder, self.recursive.get(), self.naming_config())
        except Exception as e:
            self.say(f"Could not read {self.folder}: {type(e).__name__}: {e}")
            samples, skipped = [], []
        self._log_skips(skipped)
        self._skipped = skipped
        self._known.update(self.settings)
        self.samples = core.order_samples(samples, self.prefix_order())
        self.settings = merge_settings(self.samples, self._known)
        self._known.update(self.settings)
        self.preview.config(text=self._preview_text(skipped))
        found = (self.folder, len(samples), len(skipped))
        if found != self._last_found:  # option edits reload often: only log when something changed
            self._last_found = found
            self.say(f"Found {len(samples)} images in {self.folder.name}" + (f" ({len(skipped)} notes)" if skipped else ""))
        if self._review_open():
            self.review_win.reload(self.samples, self.settings)
        self._update_buttons()

    def _preview_text(self, skipped):
        rows = {b: why for b, why in skipped if "has no name" in why}
        rows.update({s.base: " · ".join(s.names) for s in self.samples})
        if not rows:
            return "No images found"
        first = core.order_samples([SimpleNamespace(base=b) for b in rows], self.prefix_order())[0].base
        return f"{first} → {rows[first]}"

    def on_drop(self, event):
        paths = self.tk.splitlist(event.data)
        if paths:
            self.set_folder(paths[0])

    def browse(self):
        start = self.folder or (self.last_folder if self.last_folder and Path(self.last_folder).is_dir() else None)
        p = filedialog.askdirectory(title="Choose folder of confocal images", initialdir=str(start) if start else None)
        if p:
            self.set_folder(p)

    # --- review / saving --------------------------------------------------
    def _review_open(self):
        return self.review_win is not None and bool(self.review_win.winfo_exists())

    def open_review(self):
        if self._review_open():
            self.review_win.lift()
            return
        self.review_win = review.open_review(self, self.samples, self.settings, lambda: self.options(),
                                             self.on_review_change, self.roi_size)

    def _close_review(self):
        if self._review_open():
            self.review_win.close()
        self.review_win = None

    def on_review_change(self):
        if self._loading:
            return
        if self._save_id is not None:
            self.after_cancel(self._save_id)
        self._save_id = self.after(SAVE_MS, self.save_review)

    def save_review(self):
        if self._save_id is not None:
            self.after_cancel(self._save_id)
            self._save_id = None
        if self.folder is None or self._no_save:
            return
        self._known.update(self.settings)
        try:
            store.save_review(self.folder, self._known, self._roi_valid)
        except OSError as e:
            if not self._save_warned:
                self._save_warned = True
                self.say(f"Could not save review settings in {self.folder.name}: {e}")

    def prefs(self):
        opts = {"recursive": self.recursive.get(), "show_merge": self.merge.get(), "show_title": self.title_on.get(),
                "show_filename": self.fname.get(), "scale_bar": self.scalebar.get(), "prefix_order": self.order.get(),
                "group_dividers": self.dividers.get()}
        for key, var, (lo, hi) in (("label_size", self.lsize, LABEL_SIZE), ("image_px", self.px, IMAGE_PX)):
            try:
                opts[key] = int_field(var.get(), key, lo, hi)
            except ValueError:
                pass
        return {"options": opts, "naming": self.naming_config().to_dict(), "include_tl": self.include_tl.get(),
                "last_folder": self.last_folder}

    def on_close(self):
        if self.cancel_ev is not None:
            self.cancel_ev.set()
        self._close_review()
        # a closed Review window waits in reference cycles; collected later on a worker thread, after mainloop has
        # returned, its Tk objects stall that thread and can abort the process ("Tcl_AsyncDelete"): free them here
        gc.collect()
        self.save_review()
        try:
            store.save_prefs(self.prefs())
        except OSError:
            pass
        for aid in (self._poll_id, self._reload_id):
            if aid is not None:
                self.after_cancel(aid)
        self.destroy()

    # --- building ---------------------------------------------------------
    def _update_buttons(self):
        busy = self.worker is not None
        ready = "normal" if self.folder is not None and not busy else "disabled"
        self.btn.config(state=ready)
        self.pbtn.config(state=ready)
        self.rbtn.config(state="normal" if self.samples else "disabled")
        self.cbtn.config(state="normal" if busy and not self.cancel_ev.is_set() else "disabled")

    def run(self, kind="pptx"):
        if self.worker is not None or self.folder is None:
            return
        try:
            opts = self.options(validate=True)
        except ValueError as e:
            messagebox.showerror("Check the options", str(e)); return
        if self._reload_id is not None:  # an option edit is still waiting: use it
            self.after_cancel(self._reload_id)
            self._flush_reload()
        if not self.samples:
            messagebox.showwarning("Nothing found", "No images were found in this folder."); return
        n_included = sum(1 for s in self.samples if self.settings[s.key].include)
        if not n_included:
            messagebox.showwarning("Nothing selected", "No images are included."); return
        if kind == "png":
            out = filedialog.askdirectory(title="Choose folder for PNGs", initialdir=str(self.folder))
        else:
            out = filedialog.asksaveasfilename(defaultextension=".pptx", filetypes=[("PowerPoint", "*.pptx")],
                                               initialdir=str(self.folder), initialfile=f"{self.folder.name}_deck.pptx")
        if not out:
            return
        self.save_review()
        settings = copy.deepcopy(self.settings)  # the worker gets its own copy; nothing is read from Tk there
        self.cancel_ev = threading.Event()
        self.bar.config(maximum=n_included, value=0)
        self.worker = threading.Thread(target=work, args=(self.q, kind, list(self.samples), settings, opts, out, self.cancel_ev),
                                       daemon=True)
        self._update_buttons()
        self.worker.start()

    def cancel(self):
        if self.cancel_ev is not None and not self.cancel_ev.is_set():
            self.cancel_ev.set()
            self.say("Cancelling…")
            self._update_buttons()

    def _poll(self):
        try:
            while True:
                try:
                    msg = self.q.get_nowait()
                except queue.Empty:
                    break
                self._handle(msg)
        finally:
            self._poll_id = self.after(POLL_MS, self._poll)

    def _handle(self, msg):
        kind = msg[0]
        if kind == "progress":
            _, i, n, text = msg
            self.bar.config(maximum=max(n, 1), value=i)
            if text != "done":
                self.say(text)
            return
        self._finish()
        if kind == "done":
            _, text, path = msg
            self.bar.config(value=self.bar.cget("maximum"))
            self.say(text.replace("\n", " "))
            if messagebox.askyesno("Done", f"{text}\n\nOpen it now?"):
                try:
                    open_path(path)
                except OSError as e:
                    self.say(f"Could not open {path}: {e}")
        elif kind == "cancelled":
            self.say(msg[1])  # "Cancelled ..."; no dialog
        elif kind == "error":
            self.say(f"Error: {msg[1]}")
            messagebox.showerror("Error", msg[1])

    def _finish(self):
        self.worker = self.cancel_ev = None
        self._update_buttons()


if __name__ == "__main__":
    import selftest
    code = selftest.main(sys.argv[1:])
    if code is not None:
        sys.exit(code)
    App().mainloop()
