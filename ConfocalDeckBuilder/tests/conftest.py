from pathlib import Path

import pytest
from PIL import Image

BASE = "BRPC-26_DAPI_CD31_aSMA_Ki67_20X_001"
COLORS = [(0, 0, 200), (0, 200, 0), (200, 0, 0), (200, 200, 200)]


def _make_export(root, base=BASE, c005=False, um="0.31"):
    d = Path(root) / f"{base}.tif.frames"
    d.mkdir(parents=True)
    Image.new("RGB", (32, 32), (50, 50, 50)).save(d / f"{base}_T001.tif")
    for k, col in enumerate(COLORS, 1):
        im = Image.new("RGB", (32, 32), (0, 0, 0))
        im.paste(col, (4, 4, 20, 20))
        im.save(d / f"{base}_C00{k}T001.tif")
    if c005:
        Image.new("RGB", (32, 32), (120, 120, 120)).save(d / f"{base}_C005T001.tif")
    (d / f"{base}.txt").write_text(f"[Axis 0 Parameters Common]\nX Dimension\t{um} [um/pixel]\n")
    return d


@pytest.fixture
def make_export():
    return _make_export


@pytest.fixture
def export_folder(tmp_path):
    _make_export(tmp_path)
    return tmp_path


@pytest.fixture
def export_folder_with_c005(tmp_path):
    _make_export(tmp_path, c005=True)
    return tmp_path


OIR_FILES = sorted(Path(__file__).parent.glob("data/*.oir"))
needs_oir_samples = pytest.mark.skipif(not OIR_FILES, reason="no tests/data/*.oir")


@pytest.fixture(autouse=True)
def _fresh_source_cache():
    """Each test sees files as new: the discovery metadata cache starts empty."""
    import sources
    sources.clear_cache()
    yield
    sources.clear_cache()
