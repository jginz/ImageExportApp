"""Self-test for packaged builds: `ConfocalDeck --selftest [report.txt]`.

Builds a deck and a PNG from a small synthetic export folder, checks that the .oir reader and Tk are bundled,
and returns 0 on success. CI runs it on the frozen app so a missing library fails the build, not the user.
"""
import sys
import tempfile
import traceback
from pathlib import Path


def _make_export(root, base="SELFTEST_DAPI_CD31_aSMA_Ki67_20X_001"):
    from PIL import Image
    d = Path(root) / f"{base}.tif.frames"
    d.mkdir(parents=True)
    Image.new("RGB", (64, 64), (50, 50, 50)).save(d / f"{base}_T001.tif")
    for k, col in enumerate([(0, 0, 200), (200, 0, 0), (0, 200, 0), (200, 200, 200)], 1):
        im = Image.new("RGB", (64, 64), (0, 0, 0))
        im.paste(col, (8, 8, 40, 40))
        im.save(d / f"{base}_C00{k}T001.tif")
    (d / f"{base}.txt").write_text("X Dimension\t0.31 [um/pixel]\n")


def run(report=None):
    lines = []
    ok = True

    def check(name, fn):
        nonlocal ok
        try:
            detail = fn()
            lines.append(f"PASS {name}" + (f": {detail}" if detail else ""))
        except Exception:
            ok = False
            lines.append(f"FAIL {name}\n{traceback.format_exc()}")

    def imports():
        import numpy, oirfile, pptx, PIL  # noqa: F401
        return f"oirfile {oirfile.__version__}, numpy {numpy.__version__}"

    def tk():
        import tkinter
        from tkinterdnd2 import TkinterDnD
        import sv_ttk
        root = TkinterDnD.Tk()
        sv_ttk.set_theme("light")
        root.update()
        root.destroy()
        return f"Tk {tkinter.TkVersion}"

    def build():
        import core
        import sources
        from naming import NamingConfig
        with tempfile.TemporaryDirectory() as tmp:
            _make_export(tmp)
            samples, skipped = sources.find_samples(tmp, False, NamingConfig())
            assert len(samples) == 1, f"found {len(samples)} samples, skipped {skipped}"
            opts = core.Options(roi_size_um=5.0)
            settings = core.default_settings(samples)
            settings[samples[0].key].roi_center = (0.5, 0.5)
            out = Path(tmp) / "deck.pptx"
            assert core.build_deck(samples, out, opts, settings=settings), "deck build returned False"
            assert out.stat().st_size > 0
            assert core.export_pngs(samples, Path(tmp) / "png", opts, settings=settings) == 1
        return "deck + PNG"

    check("imports", imports)
    check("tk", tk)
    check("build", build)
    text = "\n".join(lines) + f"\n{'OK' if ok else 'FAILED'}\n"
    if report:
        Path(report).write_text(text)
    try:
        print(text)
    except Exception:  # windowed builds may have no stdout
        pass
    return 0 if ok else 1


def main(argv):
    """Return an exit code if argv asks for the self-test, else None."""
    if "--selftest" not in argv:
        return None
    i = argv.index("--selftest")
    report = argv[i + 1] if i + 1 < len(argv) else None
    return run(report)


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
