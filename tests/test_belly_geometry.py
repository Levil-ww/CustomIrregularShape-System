"""Check dimensioned belly outline and its corner connections."""
import math
import pytest
from shape_crop.core.belly_geometry import BellyOutline


def test_c_and_d_measure_full_corner_to_corner_chords():
    points = BellyOutline(140, 80, 63, 120, 15).points()
    # C is the vertical chord at x=(D-d)/2; D is the horizontal
    # chord at y=(C-d)/2, as in the measurement diagram.
    assert (52.5, -31.5) in points
    assert (60, -24) in points


def test_belly_outline_dimensions_and_quarter_circle():
    shape = BellyOutline(140, 80, 63, 120, 15)
    points = shape.points(48)
    assert points[0] == points[-1]
    assert max(x for x, _ in points) == pytest.approx(70)
    assert min(x for x, _ in points) == pytest.approx(-70)
    assert max(y for _, y in points) == pytest.approx(40)
    assert min(y for _, y in points) == pytest.approx(-40)
    assert (52.5, -31.5) in points
    assert (60, -24) in points
    for x, y in points[48:97]:
        assert math.hypot(x - 52.5, y + 24) == pytest.approx(7.5)
    for x, y in points:
        assert any(abs(a + x) < 1e-8 and abs(b - y) < 1e-8 for a, b in points)


@pytest.mark.parametrize('values', [(140, 80, 63, 141, 15), (140, 80, 81, 120, 15),
                                    (140, 80, 63, 120, 0), (140, 80, 14, 120, 15)])
def test_invalid_corner_geometry(values):
    with pytest.raises(ValueError):
        BellyOutline(*values)


def test_reference_approximation_shows_adjusted_spans_and_keeps_other_dimensions():
    shape = BellyOutline(121, 76, 60, 100, 15).reference_approximation()
    assert (shape.width, shape.height, shape.side_span, shape.horizontal_span, shape.corner_diameter) == (121, 76, 57, 103, 15)
    points = shape.points(300)
    assert (44, -28.5) in points
    assert (51.5, -21) in points
    assert points[0][1] == -38
