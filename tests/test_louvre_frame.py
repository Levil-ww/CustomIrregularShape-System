"""Checkered corner joints must retain ink instead of grey median patches."""
import numpy as np
import pytest
from PIL import Image, ImageDraw

from shape_crop.core.source_renderer import render_source
from shape_crop.models.design import BorderSpec, DesignSpec, MaterialSpec
from shape_crop.services.materials import prepare


@pytest.mark.parametrize('mode', ['arc', 'circular'])
@pytest.mark.parametrize('pattern', ['卢浮梦境', '绽蔓', '罗马假日'])
def test_checker_joints_keep_both_colours(tmp_path, mode, pattern):
    image = Image.new('RGB', (600, 400), (242, 228, 210))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 599, 399), outline='black', width=14)
    for i in range(20, 580, 20):
        for y in (20, 360):
            draw.rectangle((i, y, i+9, y+9), fill='black')
            draw.rectangle((i+10, y+10, i+19, y+19), fill='black')
    if pattern == '卢浮梦境':
        draw.rectangle((52, 48, 547, 351), fill=(168, 105, 72), outline='black', width=4)
    else:
        for i in range(40, 360, 20):
            for x in (20, 560):
                draw.rectangle((x, i, x+9, i+9), fill='black')
                draw.rectangle((x+10, i+10, x+19, i+19), fill='black')
        if pattern == '绽蔓':
            draw.rectangle((85, 72, 514, 327), fill=(205, 171, 130))
        else:
            draw.rectangle((40, 40, 559, 359), fill=(194, 123, 68))
    path = tmp_path / f'双面格-定制-定制尺寸-{pattern};68x100cm.png'
    image.save(path)
    material = prepare(MaterialSpec(str(path)), preview=True)
    assert material.source_layout.checker_origin_px is not None
    design = DesignSpec(diameter_cm=121, height_cm=81, straight_cm=85,
                        shape_mode=mode, border=BorderSpec(0, 0, 0))
    result = np.asarray(render_source(design, material, max_side=1200))
    if pattern == '绽蔓':
        assert material.source_layout.contoured_frame is not None
        assert 190 < result[401, 160, 0] < 220
        assert result[210, 160, 0] > 230
    band = result[40:80, :, 0]
    assert np.count_nonzero(np.diff((band[10] > 150).astype(int))) > 30
    # Bilinear edge pixels are fine, solid mid-tone triangles are not.
    grey = (band > 70) & (band < 170)
    assert not np.any(np.lib.stride_tricks.sliding_window_view(grey, (4, 4)).all(axis=(-1, -2)))
    np.testing.assert_allclose(band, band[:, ::-1], atol=1)
    np.testing.assert_allclose(band, result[::-1][40:80, :, 0], atol=1)


def test_print_checker_with_antialias_gap_keeps_both_rows(tmp_path):
    image = Image.new('RGB', (2400, 1600), (194, 123, 68))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 2399, 1599), outline='black', width=48)
    for edge in (64, 1456):
        for x in range(80, 2320, 80):
            draw.rectangle((x, edge, x+39, edge+38), fill='black')
            draw.rectangle((x+40, edge+41, x+79, edge+79), fill='black')
    for edge in (64, 2256):
        for y in range(160, 1440, 80):
            draw.rectangle((edge, y, edge+38, y+39), fill='black')
            draw.rectangle((edge+41, y+40, edge+79, y+79), fill='black')
    path = tmp_path / '罗马假日;79x130cm.png'
    image.save(path)
    layout = prepare(MaterialSpec(str(path)), preview=False).source_layout
    assert layout.checker_origin_px is not None
    assert layout.strip_period_px == 80
    assert 144 <= layout.border_depth_px < 150


@pytest.mark.parametrize('pattern', ['绽蔓', '罗马假日'])
def test_unverified_border_does_not_invent_checks(tmp_path, pattern):
    path = tmp_path / f'{pattern};80x120cm.png'
    Image.new('RGB', (600, 400), (195, 125, 70)).save(path)
    assert prepare(MaterialSpec(str(path)), preview=True).source_layout.checker_origin_px is None
