"""Louis floral borders surround a curved coffee panel with a bottom caption."""
import numpy as np
import pytest
from PIL import Image, ImageDraw

from shape_crop.core.source_renderer import render_source
from shape_crop.models.design import BorderSpec, DesignSpec, MaterialSpec
from shape_crop.services.contoured_frame import detect_louis_panel
from shape_crop.services.materials import prepare


@pytest.mark.parametrize('mode,width', [('circular', 121), ('arc', 155)])
def test_louis_panel_retains_margins_and_caption(tmp_path, mode, width):
    image = Image.new('RGB', (600, 400), (239, 226, 211))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 599, 399), outline='black', width=12)
    # A resampled black rim can have one row matching the coffee fill.
    draw.line((12, 12, 587, 12), fill=(154, 134, 116))
    for x in (22, 560):
        for y in (24, 345):
            draw.ellipse((x, y, x + 16, y + 23), fill=(50, 35, 25))
    draw.rectangle((72, 70, 527, 329), fill=(154, 134, 116))
    draw.rectangle((266, 304, 333, 313), fill=(30, 20, 15))
    path = tmp_path / '双面格-定制-定制尺寸-路易花坊;80x120cm.jpg'
    image.save(path, quality=95)
    material = prepare(MaterialSpec(str(path)), preview=True)
    assert material.source_layout.contoured_frame is not None
    design = DesignSpec(diameter_cm=width, height_cm=81, straight_cm=100,
                        shape_mode=mode, border=BorderSpec(0, 0, 0))
    result = np.asarray(render_source(design, material, max_side=width * 10))
    for side in (result, result[:, ::-1]):
        edge = [np.flatnonzero(abs(side[y, :, 0].astype(int) - 154) < 5)[0]
                for y in (205, 405, 605)]
        assert edge[1] + 15 < min(edge[0], edge[2])
        assert side[405, 10, 0] < 30 and side[405, 70, 0] > 210
        assert np.any((side[:, :200, 0] > 40) & (side[:, :200, 0] < 60) &
                      (side[:, :200, 3] == 255))
    centre = result[:, width * 5 - 100:width * 5 + 100, 0]
    rows, cols = np.nonzero(centre[405:680] < 60)
    assert 6 < np.ptp(cols) / np.ptp(rows) < 8
    assert abs(cols.mean() - 100) < 2


def test_louis_without_surrounding_margins_keeps_generic_layout():
    image = Image.new('RGB', (600, 400), (154, 134, 116))
    ImageDraw.Draw(image).rectangle((0, 0, 599, 399), outline='black', width=12)
    assert detect_louis_panel(image) is None
