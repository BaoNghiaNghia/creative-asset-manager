"""Physical front Main placement for Gildan 18000 with pinned collar references."""
import pytest

from app.modules.etsy_spy import picked_stock as stock, print_frames as frames

V7 = "GILDAN_STOCK_INK_7"


@pytest.mark.parametrize("shade", sorted(stock.G180_PINS))
def test_physical_front_example_and_image_center(shade):
    assert stock.active_v2_1_renderer("G180", shade) == V7
    cal = frames.stock_calibration_v2("G180", shade, renderer=V7)
    frame = frames.choose_print_frame_v2("G180", "front", 1150, 200, shade=shade)
    assert frame is not None
    x, y, w, h = frame.mockup_box_m
    assert (x, y, w, h) == stock.geometry_for_sku("G180", 1150, 200, shade, "front", renderer=V7)
    assert abs(x + w / 2 - cal.center_x) <= 0.5
    ppi = cal.body_width_px / 22
    assert abs(w - 11.5 * ppi) <= 0.5
    assert abs(h - 2 * ppi) <= 0.5
    assert abs(y - cal.collar_bottom_y - 4.25 * ppi) <= 0.5
    assert abs(y + h / 2 - cal.collar_bottom_y - 5.25 * ppi) <= 0.75
    assert frame.fit_width_mm == pytest.approx(292.1)
    assert frame.fit_height_mm == pytest.approx(50.8)


def test_g180_front_extreme_aspects_padded_low_res_and_legacy():
    for w, h in [(1200, 200), (1800, 1800), (850, 1800), (2500, 178)]:
        f = frames.choose_print_frame_v2("G180", "front", w, h, shade="Sand")
        assert f.mockup_box_m[1] == 518
        assert f.fit_height_mm <= 13 * 25.4 + 1e-8
        assert f.fit_width_mm <= 11.5 * 25.4 + 1e-8
        assert f.fit_width_mm / f.fit_height_mm == pytest.approx(w / h)
    small = frames.choose_print_frame_v2("G180", "front", 280, 200, shade="Sand")
    assert small.mockup_box_m[2:] == (280, 200)
    assert small.quality_warning == "low_source_resolution"
    assert stock.geometry_for_sku("G180", 1150, 200, "Sand", "front", renderer=V7) == (738, 518, 492, 86)
    assert stock.geometry_for_sku("G180", 1482, 158, "White", "front", renderer="GILDAN_STOCK_INK_6") == (663, 528, 642, 68)
    for loc in ("left_chest", "right_chest", "back"):
        assert not stock.renderer_allowed("G180", V7, loc)
        assert stock.active_v2_1_renderer("G180", "White", loc) == "GILDAN_STOCK_INK_4"
    for sku in ("C1717", "G185", "G500"):
        assert not stock.renderer_allowed(sku, V7, "front")
    with pytest.raises(ValueError, match="unverified_g180_shade"):
        frames.stock_calibration_v2("G180", "Unknown", renderer=V7)
