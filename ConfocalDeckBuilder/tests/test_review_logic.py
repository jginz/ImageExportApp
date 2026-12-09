import numpy as np
import pytest

import review


def test_drag_moves_center_by_delta():
    cx, cy = review.drag_roi_center((100, 100), (148, 124), (0.5, 0.5), 480)
    assert cx == pytest.approx(0.6)
    assert cy == pytest.approx(0.55)


def test_drag_keeps_box_inside():
    # side 0.2: centre may not leave [0.1, 0.9]
    assert review.drag_roi_center((0, 0), (480, -480), (0.5, 0.5), 480, side=0.2) == pytest.approx((0.9, 0.1))


def test_drag_without_side_stays_in_image():
    assert review.drag_roi_center((0, 0), (-960, 960), (0.5, 0.5), 480) == pytest.approx((0.0, 1.0))


def test_clamp_center_full_size_box_is_centred():
    assert review.clamp_center((0.1, 0.9), 1.0) == pytest.approx((0.5, 0.5))


def test_roi_from_drag_square_from_larger_side():
    assert review.roi_from_drag(10, 10, 58, 34, 480, 480) == pytest.approx((10 / 480, 10 / 480, 48 / 480))


def test_point_in_roi():
    roi = (0.25, 0.25, 0.5)
    assert review.point_in_roi(0.5, 0.5, roi)
    assert not review.point_in_roi(0.1, 0.5, roi)
    assert not review.point_in_roi(0.5, 0.5, None)


@pytest.mark.parametrize("text, expected", [
    ("", (True, None)), ("  ", (True, None)), ("50", (True, 50.0)), ("12.5", (True, 12.5)),
    ("0", (False, None)), ("-3", (False, None)), ("abc", (False, None)), ("nan", (False, None)), ("inf", (False, None)),
])
def test_parse_roi_size(text, expected):
    assert review.parse_roi_size(text) == expected


def test_enforce_window_keeps_lo_below_hi():
    assert review.enforce_window(100, 50, "lo", 65535) == (49, 50)
    assert review.enforce_window(100, 50, "hi", 65535) == (100, 101)
    assert review.enforce_window(20, 30, "lo", 255) == (20, 30)


def test_enforce_window_at_range_edges():
    assert review.enforce_window(255, 255, "hi", 255) == (254, 255)
    assert review.enforce_window(0, 0, "lo", 255) == (0, 1)


def test_preview_array_downsamples_and_keeps_dtype():
    arr = np.zeros((2048, 2048), np.uint16)
    arr[:1024] = 4000
    out = review.preview_array(arr, 480)
    assert out.shape == (480, 480) and out.dtype == np.uint16
    assert out[0, 0] == 4000 and out[-1, 0] == 0


def test_preview_array_8bit():
    arr = np.full((32, 32), 200, np.uint8)
    out = review.preview_array(arr, 480)
    assert out.shape == (480, 480) and out.dtype == np.uint8 and int(out.max()) == 200


@pytest.mark.parametrize("text, expected", [
    ("50 µm", (True, 50.0)), ("50µm", (True, 50.0)), ("50 um", (True, 50.0)), ("50UM", (True, 50.0)),
    ("50 μm", (True, 50.0)), ("50,5", (True, 50.5)), (" 50,5 µm ", (True, 50.5)),
    ("µm", (False, None)), ("50 mm", (False, None)), ("1,000.5", (False, None)), ("5,0,0", (False, None)),
])
def test_parse_roi_size_units_and_decimal_comma(text, expected):
    assert review.parse_roi_size(text) == expected


@pytest.mark.parametrize("data_max, max_value, window, expected", [
    (4000, 65535, (100, 3000), 5000),      # 1.25 x the data max
    (100, 65535, (0, 50), 255),            # at least 255
    (60000, 65535, (0, 50), 65535),        # never past the type's max
    (4000, 65535, (100, 9000), 9000),      # the current window always fits
    (200, 255, (0, 255), 255),             # 8-bit exports keep 0..255
])
def test_slider_top(data_max, max_value, window, expected):
    assert review.slider_top(data_max, max_value, *window) == expected


@pytest.mark.parametrize("text, expected", [("1200", 1200), (" 1200 ", 1200), ("1200.4", 1200), ("", None),
                                            ("abc", None), ("-5", None), ("nan", None)])
def test_parse_level(text, expected):
    assert review.parse_level(text) == expected


def _sample(base, names):
    from types import SimpleNamespace
    return SimpleNamespace(base=base, key=base, names=list(names), kind="export")


def test_group_label_uses_first_image_name_order_and_counts():
    a = _sample("A", ["DAPI", "NG2", "SMA", "EBF1"])
    b = _sample("B", ["DAPI", "SMA", "NG2", "EBF1"])
    assert review.group_label([a, b]) == "DAPI · NG2 · SMA · EBF1 (2 images)"
    assert review.group_label([b, a]) == "DAPI · SMA · NG2 · EBF1 (2 images)"
    assert review.group_label([a]) == "DAPI · NG2 · SMA · EBF1 (1 image)"


def test_include_state_and_marks():
    from types import SimpleNamespace
    a, b = _sample("A", ["DAPI"]), _sample("B", ["DAPI"])
    settings = {"A": SimpleNamespace(include=True), "B": SimpleNamespace(include=True)}
    assert review.include_state(settings, [a, b]) == "all"
    settings["B"].include = False
    assert review.include_state(settings, [a, b]) == "some"
    settings["A"].include = False
    assert review.include_state(settings, [a, b]) == "none"
    assert review.MARKS == {"all": "☑", "none": "☐", "some": "◩"}
