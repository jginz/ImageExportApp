import numpy as np
import pytest
from PIL import Image

from imaging import (TINTS, auto_window, band_for_emission, band_for_rgb, crop_roi, grid_cells,
                     intensity_and_color, merge, composite, roi_centered, roi_side_fraction, tint)


def test_auto_window_blank_channel():
    lo, hi = auto_window(np.zeros((64, 64), np.uint16)); assert hi > lo
    assert np.asarray(tint(np.zeros((8, 8), np.uint16), lo, hi, (255, 0, 0))).max() == 0


def test_auto_window_constant_and_ramp():
    lo, hi = auto_window(np.full((4, 4), 7, np.uint16)); assert (lo, hi) == (7, 8)
    lo, hi = auto_window(np.arange(10000, dtype=np.uint16).reshape(100, 100))
    assert 0 <= lo < 100 and 9900 < hi <= 9999


def test_tint_16bit_full_scale():
    a = np.array([[0, 1000, 2000]], np.uint16)
    assert np.asarray(tint(a, 0, 2000, (0, 255, 0)))[0, :, 1].tolist() == [0, 128, 255]


def test_tint_uint8_and_degenerate_window():
    a = np.array([[0, 100, 255]], np.uint8)
    out = np.asarray(tint(a, 0, 255, (255, 0, 0)))
    assert out.shape == (1, 3, 3) and out[0, :, 0].tolist() == [0, 100, 255] and out[..., 1:].max() == 0
    assert np.asarray(tint(a, 50, 50, (255, 255, 255)))[0, :, 0].tolist() == [0, 255, 255]


def test_bands():
    assert [band_for_emission(x) for x in (413, 500, 575, 648, None)] == ["blue", "green", "red", "gray", None]
    assert TINTS["red"] == (255, 0, 0)


def test_band_for_rgb():
    assert band_for_rgb((250, 10, 5)) == "red" and band_for_rgb((10, 240, 10)) == "green"
    assert band_for_rgb((128, 128, 130)) == "gray"


def test_intensity_and_color_from_pseudocolored_rgb():
    im = Image.new("RGB", (10, 10), (0, 0, 0)); im.putpixel((1, 1), (0, 0, 200))
    arr, col = intensity_and_color(im); assert arr.max() == 200 and band_for_rgb(col) == "blue"


def test_merge_alias_and_add():
    a, b = Image.new("RGB", (2, 2), (200, 0, 0)), Image.new("RGB", (2, 2), (100, 50, 0))
    assert composite is merge and merge([a, b]).getpixel((0, 0)) == (255, 50, 0)


def test_roi_size_bigger_than_image():
    assert roi_side_fraction(1e6, 0.31, 1024) == 1.0
    assert roi_centered(0.5, 0.5, 1.0) == (0.0, 0.0, 1.0)


def test_roi_side_fraction_units():
    assert roi_side_fraction(100, 0.5, 1000) == pytest.approx(0.2)
    assert roi_side_fraction(256, None, 1024) == pytest.approx(0.25)


def test_roi_centered_clamps():
    assert roi_centered(0.95, 0.02, 0.2) == pytest.approx((0.8, 0.0, 0.2))


def test_crop_non_square_stays_inside():
    out = crop_roi(np.zeros((100, 200), np.uint8), (0.9, 0.0, 0.5))
    assert out.shape[0] == out.shape[1] and out.shape[0] <= 100


def test_crop_array_3d_and_pil_unchanged():
    assert crop_roi(np.zeros((100, 100, 3), np.uint8), (0.0, 0.0, 0.5)).shape == (50, 50, 3)
    assert crop_roi(Image.new("RGB", (100, 100)), (0.0, 0.0, 0.5)).size == (50, 50)


def test_grid_four_and_five():
    assert len(grid_cells(4, 5.15, 1.05, 4.5, 4.2, 0.1)) == 4
    cells = grid_cells(5, 5.15, 1.05, 4.5, 4.2, 0.1)
    assert len(cells) == 5 and max(x + s for x, y, s in cells) <= 5.15 + 4.5 + 1e-9
    assert max(y + s for x, y, s in cells) <= 1.05 + 4.2 + 1e-9
