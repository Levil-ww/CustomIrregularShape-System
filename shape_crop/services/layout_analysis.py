"""Detect the complete outer-to-content band, retaining source colours and lines."""
from dataclasses import dataclass
import numpy as np
from PIL import Image
from shape_crop.services.texture_period import extract_period, extract_dark_period
from shape_crop.services.floating_artwork import (detect_floating_artwork,
    detect_contrasting_artwork, detect_neutral_background_artwork, _components)
from shape_crop.services.inset_panel import detect_inset_panel
from shape_crop.services.floral_composition import detect_patterned_inset, detect_corner_composition
from shape_crop.services.framed_artwork import detect_framed_artwork, detect_rectangular_artwork


@dataclass(frozen=True)
class SourceLayout:
    image: np.ndarray
    strip: np.ndarray
    border_depth_px: int
    width_px: int
    height_px: int
    report: str
    content: np.ndarray
    content_box_px: tuple[int, int, int, int]
    strip_period_px: int = 0
    strip_is_sentence: bool = False
    sentence_layers: tuple = ()
    floating_artwork: object = None
    inset_panel: object = None
    corner_gaps: object = None
    framed_artwork: object = None
    texture_fill: bool = False
    patterned_inset: object = None
    corner_composition: object = None
    layered_strip: object = None
    contoured_frame: object = None
    checker_origin_px: float | None = None

    @property
    def category(self):
        """Classify the prepared visual layout for user-facing descriptions."""
        if self.contoured_frame is not None:
            return '纹理内框随轮廓类'
        if self.patterned_inset is not None:
            return '中央花纹内框类'
        if self.corner_composition is not None:
            return '角落花组独立排版类'
        if self.texture_fill:
            return '满铺纹理细线类'
        if self.framed_artwork is not None:
            return '装饰背景独立画框类'
        if self.inset_panel is not None:
            return '中央内框类'
        if self.floating_artwork is not None:
            return '独立图案留白类'
        if self.layered_strip is not None:
            return '多层装饰边框类'
        if self.strip_is_sentence:
            return '局部文字边框类'
        if self.strip_period_px:
            return '周期装饰边框类'
        if not self.border_depth_px:
            return '原图填充类'
        if np.any(np.std(self.strip.astype(np.float32), axis=1) > 2):
            return '连续装饰边框类'
        return '纯色边框类'


def _touching_ornament_end(pixels, row, left, right, run):
    """Keep a short periodic dark ornament that overlaps non-periodic content."""
    region = pixels[row:row + max(8, 3 * run), left:right]
    active = np.flatnonzero(np.mean(np.max(region, axis=2) < 40, axis=1) >= .01)
    if (len(active) < 3 or active[0] >= run or
            active[-1] >= len(region) - 2 or np.any(np.diff(active) > 1)):
        return None
    # Require the complete bounded ink run, not a periodic one-row fragment.
    end = int(active[-1]) + 2
    _, period = extract_dark_period(region[:end])
    return row + end if period else None


def _blank_content_start(uniform, colours, depth, height, run):
    """Exclude long artwork whitespace after an enclosed thin frame separator."""
    if depth <= 1:
        return depth
    end = depth
    # The first content transition may be a central motif after a long blank
    # moat. Search back through that moat, not just a few rows near the motif.
    while end > 0:
        if not uniform[end - 1]:
            end -= 1
            continue
        background = colours[end - 1]
        matches = uniform & (np.max(np.abs(colours - background), axis=1) <= 18)
        start = end - 1
        while start > 0 and matches[start - 1]:
            start -= 1
        if start == 0:
            return depth
        if end - start >= max(6 * run, round(height * .10)):
            # Require a bounded separator returning to the same background on
            # both sides. A horizontal artwork line can follow the blank area;
            # it belongs to content and must not become a perimeter stripe.
            earlier = np.flatnonzero(matches[max(0, start - 4 * run):start])
            return start if earlier.size else depth
        end = start
    return depth


def boundary_depth(pixels):
    """Scan one edge toward the middle, independent of the other three edge widths."""
    height, width = pixels.shape[:2]
    # Evaluate horizontal uniformity inside the middle half, away from rectangular corners.
    limit = max(2, int(height * .40))
    columns = np.linspace(width * .25, width * .75 - 1, min(384, max(2, width // 2))).astype(int)
    rows = pixels[:limit, columns].astype(np.float32)
    median = np.median(rows, axis=1)
    uniform = np.mean(np.max(np.abs(rows - median[:, None, :]), axis=2) <= 10, axis=1) >= .93
    # Stop at the first sustained content transition. A later blank row inside an illustration
    # is artwork, not another separator; scanning past content silently discards the picture.
    run = max(5, round(height * .009))
    depth = None
    periodic_end = 0
    for row in range(1, limit - run):
        if uniform[row - 1] and not uniform[row] and not np.any(uniform[row:row + run]):
            # A short, genuinely periodic ornament followed by another separator is still
            # a border layer. A later white gap after non-periodic floral content is not.
            following = np.flatnonzero(uniform[row:row + max(run + 1, round(height * .10))])
            if following.size:
                end = row + int(following[0])
                _, period = extract_period(pixels[row:end, columns[0]:columns[-1] + 1])
                # Repetition alone also describes tiled interior artwork. A
                # frame ornament must be a shallow band with a compact repeat;
                # do not scan through a full floral tile to its next blank gap.
                band_depth = end - row
                # Round beads can span about four recognition runs, including
                # their outline. Keep the compact-repeat guard so large tiled
                # flowers still stop the scan at the content boundary.
                band = pixels[row:end, columns[0]:columns[-1] + 1].astype(np.float32)
                # Straight ticks repeat tangentially and stay constant radially;
                # two-dimensional floral tiles must still stop the scan.
                straight_ticks = (band_depth <= height * .09 and
                    period and period <= band_depth and
                    np.mean(np.std(band, axis=0)) < 5)
                # Two checker rows are wider than the compact bead allowance.
                # Prove their alternating half-period cells instead of raising
                # the limit for every periodic floral band.
                half_period = period // 2 if period else 0
                dark = np.max(band, axis=2) < 40
                ink_fraction = np.mean(dark, axis=1)
                checker_rows = (ink_fraction >= .25) & (ink_fraction <= .75)
                checker = (period and band_depth <= height * .07 + 2 and
                    .7 * period <= band_depth <= 1.4 * period and
                    np.mean(checker_rows) >= .85 and
                    np.mean(dark[checker_rows, half_period:] !=
                            dark[checker_rows, :-half_period]) >= .90)
                if period and (band_depth <= 4 * run or straight_ticks or checker) and period <= max(4 * run, 2 * band_depth):
                    periodic_end = end
                    continue
                # A sentence is not periodic. Keep sparse ink on the preceding
                # flat background when it is enclosed by another flat row.
                # Dense/non-periodic artwork must still stop the edge scan.
                background = median[row - 1]
                matches = np.max(np.abs(rows[row:end] - background), axis=2) <= 18
                enclosed = np.max(np.abs(median[end] - background)) <= 18
                if not period and enclosed and np.mean(matches) >= .45 and np.min(np.mean(matches, axis=1)) >= .25:
                    continue
            ornament_end = _touching_ornament_end(pixels, row, columns[0], columns[-1] + 1, run)
            depth = ornament_end if ornament_end is not None else row
            break
    scan_end = depth or limit
    blank_start = _blank_content_start(uniform, median, scan_end, height, run)
    if blank_start < scan_end:
        # The 93% flat-row criterion may classify a few glyph descenders as
        # blank. Keep them until three completely clear sampled rows follow.
        end = min(limit, blank_start + 4 * run)
        background = median[end - 1]
        clear = np.all(np.max(np.abs(rows[blank_start:end] - background), axis=2) <= 18, axis=1)
        for offset in range(len(clear) - 2):
            if np.all(clear[offset:offset + 3]):
                return blank_start + offset
        return blank_start
    if depth:
        return depth
    # A proven shallow periodic frame may surround a completely plain centre,
    # with no later artwork transition or inner separator to stop the scan.
    # Retain its measured band instead of reporting an unframed image while
    # the other edge scans still exclude the original side decorations.
    return periodic_end if (0 < periodic_end <= height * .12 and
                            np.all(uniform[periodic_end:])) else 0


def _sentence_layer(strip):
    """Extract sparse original ink and its tangential source anchor."""
    variation = np.std(strip.astype(np.float32), axis=1).mean(axis=1)
    rows = np.flatnonzero(variation > max(2., variation.max() * .25))
    if not rows.size:
        return None
    selected = strip[rows].astype(np.float32)
    background = np.median(selected, axis=1)
    ink = np.max(np.abs(selected - background[:, None, :]), axis=2) > 30
    if np.mean(ink) > .45:
        return None
    columns = np.flatnonzero(np.any(ink, axis=0))
    if not columns.size:
        return None
    # Full-span English can have sparse strokes too. It belongs to continuous
    # perimeter mapping; treating it as four local sentences cuts the side ink.
    if columns[-1] - columns[0] + 1 >= strip.shape[1] * .8:
        return None
    offset = round((strip.shape[1] - 1 - columns[0] - columns[-1]) / 2)
    # Salient rows classify the decoration, but cannot serve as its mask:
    # sparse crossbars and descenders have lower row variance than the main
    # glyph bodies. Preserve ink on every row against that row's flat colour.
    all_pixels = strip.astype(np.float32)
    row_background = np.median(all_pixels, axis=1)
    alpha = (np.max(np.abs(all_pixels - row_background[:, None, :]), axis=2) > 8).astype(np.uint8) * 255
    layer = np.concatenate((strip, alpha[..., None]), axis=2)
    anchor = (columns[0] + columns[-1]) / 2 / max(1, strip.shape[1] - 1)
    return np.roll(layer, offset, axis=1), float(anchor)


def _straight_outline_rows(region):
    """Remove rectangle corner fragments from otherwise flat dark separators."""
    height, width = region.shape[:2]
    if width < 20:
        return region
    middle = region[:, width // 5:width * 4 // 5].astype(np.float32)
    colours = np.median(middle, axis=1)
    flat = np.mean(np.max(np.abs(middle - colours[:, None]), axis=2) <= 10, axis=1) >= .99
    dark = flat & (np.max(colours, axis=1) < 80)
    selected = dark.copy()
    # Include antialiased rows beside the solid dark stroke, but no distant
    # sparse letters or decorative rows with variation across the middle.
    for shift in (1, 2):
        selected[shift:] |= dark[:-shift]
        selected[:-shift] |= dark[shift:]
    # Rounded rectangle ends also leave diagonal fragments in the light gap
    # between parallel strokes. Complete that entire gap only when every row
    # has an undecorated middle; text and repeating ornaments break this run.
    undecorated = np.max(np.abs(middle - colours[:, None]), axis=(1, 2)) <= 18
    strokes = np.flatnonzero(dark)
    for start, end in zip(strokes[:-1], strokes[1:]):
        if end > start + 1 and np.all(undecorated[start:end + 1]):
            selected[start:end + 1] = True
    selected &= flat
    selected &= np.mean(np.max(np.abs(region.astype(np.float32) - colours[:, None]), axis=2) <= 18, axis=1) >= .90
    if not np.any(selected):
        return region
    result = region.copy()
    result[selected] = colours[selected, None].astype(np.uint8)
    return result



def _stripe_corner_gaps(pixels, strip, period):
    """Retain flat source corner blocks omitted by the repeating middle strip."""
    if not period:
        return None
    variation = np.std(strip.astype(np.float32), axis=1).mean(axis=1)
    rows = np.flatnonzero(variation > max(2., variation.max() * .25))
    if not rows.size or np.any(np.diff(rows) > 1):
        return None
    start, end = int(rows[0]), int(rows[-1]) + 1
    if end - start < period or np.mean(np.std(strip[start:end].astype(np.float32), axis=0)) > 5:
        return None
    # A blank corner is evidenced by its original pixels, never invented for
    # every periodic ornament. Use the central portion to avoid JPEG edges.
    lo = start + max(1, (end - start) // 4)
    hi = start + max(2, (end - start) * 9 // 20)
    blocks = (pixels[lo:hi, lo:hi], pixels[lo:hi, -hi:-lo],
              pixels[-hi:-lo, -hi:-lo], pixels[-hi:-lo, lo:hi])
    colours = []
    for block in blocks:
        if not block.size:
            return None
        colour = np.median(block.reshape(-1, 3), axis=0)
        if np.mean(np.max(np.abs(block.astype(np.float32) - colour), axis=2) <= 8) < .95:
            return None
        # Corner colour must belong to the original strip, including its
        # background; unrelated artwork squares are not decorative gaps.
        if np.min(np.max(np.abs(strip[start:end].astype(np.float32) - colour), axis=2)) > 10:
            return None
        colours.append(tuple(int(v) for v in colour))
    return start, end, tuple(colours)

def _texture_layout(pixels):
    """Keep only the contiguous outer black stroke, never sparse stone veins."""
    height, width = pixels.shape[:2]

    def stroke(edge):
        limit = max(1, round(edge.shape[0] * .40))
        columns = np.linspace(edge.shape[1] * .25, edge.shape[1] * .75 - 1,
                              min(384, max(1, edge.shape[1] // 2))).astype(int)
        rows = edge[:limit, columns].astype(np.float32)
        colours = np.median(rows, axis=1)
        black = ((np.max(colours, axis=1) < 40) &
                 (np.mean(np.max(np.abs(rows - colours[:, None]), axis=2) <= 10, axis=1) >= .995))
        non_black = np.flatnonzero(~black)
        return int(non_black[0]) if non_black.size else limit

    top = stroke(pixels)
    bottom_depth = stroke(pixels[::-1])
    left = stroke(pixels.transpose(1, 0, 2))
    right_depth = stroke(pixels[:, ::-1].transpose(1, 0, 2))
    # A black stone edge can merge into dark veins. Keep the fine stroke rather
    # than stretching that uncertain dark run into a broad frame.
    positive = [value for value in (top, bottom_depth, left, right_depth) if value]
    depth = min(positive) if positive else 0
    right, bottom = width - right_depth, height - bottom_depth
    content = pixels[top:bottom, left:right]
    strip = np.zeros((max(1, depth), 1, 3), dtype=np.uint8)
    return SourceLayout(pixels, strip, depth, width, height,
                        '大理石纹理等比满铺，仅保留外沿细黑线，不扩展色带',
                        content, (left, top, right, bottom), texture_fill=True)


def _nested_pale_frame(pixels, bounds):
    """Extend a frame through proven nested pale strokes on a quiet background."""
    height, width = pixels.shape[:2]
    background = np.median(pixels[round(height*.35):round(height*.65),
                                  round(width*.35):round(width*.65)].reshape(-1, 3), axis=0).astype(np.float32)
    difference = np.max(np.abs(pixels.astype(np.int16)-background), axis=2)
    if np.mean(difference[round(height*.35):round(height*.65),
                          round(width*.35):round(width*.65)] <= 10) < .995:
        return None
    pale = (difference > 10) & (difference < 100) & (np.min(pixels, axis=2) > 110)
    limit = round(min(height, width)*.35)
    starts = (bounds[1], height-bounds[3], bounds[0], width-bounds[2])
    runs = []
    for side, start in zip((pale, pale[::-1], pale.T, pale[:, ::-1].T), starts):
        rows = np.mean(side[:limit, round(side.shape[1]*.30):round(side.shape[1]*.70)], axis=1) > .98
        changes = np.diff(np.r_[False, rows, False].astype(np.int8))
        pairs = [(int(a), int(b)) for a, b in zip(np.flatnonzero(changes == 1),
                                                np.flatnonzero(changes == -1))
                 if start+2 <= a < b < limit and b-a <= max(4, min(height, width)*.012)]
        runs.append(pairs)
    if len(runs[0]) < 2 or any(len(side) != len(runs[0]) for side in runs):
        return None
    covered = np.zeros(pale.shape, dtype=bool)
    for top, bottom, left, right in zip(*runs):
        t0, t1 = top
        b0, b1 = height-bottom[1], height-bottom[0]
        l0, l1 = left
        r0, r1 = width-right[1], width-right[0]
        sides = (pale[t0:t1, l0:r1], pale[b0:b1, l0:r1],
                 pale[t0:b1, l0:l1].T, pale[t0:b1, r0:r1].T)
        if any(not side.size or np.max(np.mean(side, axis=1)) < .98 for side in sides):
            return None
        # Include antialiased JPEG fringes, but no unrelated interior artwork.
        for a, b, c, d in ((l0, t0, r1, t1), (l0, b0, r1, b1),
                            (l0, t0, l1, b1), (r0, t0, r1, b1)):
            covered[max(0, b-2):min(height, d+2), max(0, a-2):min(width, c+2)] = True
    a, b, c, d = bounds
    # Existing outer-stroke refinement can include one antialiased edge row.
    # Assess unexplained artwork beyond that original separator's fringe.
    a, b, c, d = a+2, b+2, c-2, d-2
    unexplained = (difference[b:d, a:c] > 10) & ~covered[b:d, a:c]
    if np.mean(unexplained) > .005:
        return None
    return runs[2][-1][1], runs[0][-1][1], width-runs[3][-1][1], height-runs[1][-1][1]


def _closed_thin_frame(pixels, *, search_fraction=.12, outer_edge=False):
    """Prove a near-edge rectangular stroke before correcting scan overshoot."""
    height, width = pixels.shape[:2]
    dark = np.max(pixels, axis=2) < 80

    def inner_stroke(mask):
        h, w = mask.shape
        limit = max(3, round(h * search_fraction))
        rows = np.mean(mask[:limit, round(w * .30):round(w * .70)], axis=1) > .98
        changes = np.diff(np.r_[False, rows, False].astype(np.int8))
        starts, ends = np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)
        # A stroke touching the search limit has no proven end: it may be
        # a wide colour band truncated by the recognition window.
        runs = [(int(a), int(b)) for a, b in zip(starts, ends)
                if 0 < a < b < limit and
                b - a <= max(3, round(min(height, width) * .015))]
        # When locating the outside of a picture frame, black spaces between
        # flowers beyond the first line need not match on opposite sides.
        if outer_edge and runs:
            return runs[:1]
        return runs if runs else None

    strokes = (inner_stroke(dark), inner_stroke(dark[::-1]),
               inner_stroke(dark.T), inner_stroke(dark[:, ::-1].T))
    if any(stroke is None for stroke in strokes):
        return None
    # Do not combine one side's outer line with another side's inner line.
    if len({len(stroke) for stroke in strokes})!=1:
        return None
    (t0, t1), (b0, b1), (l0, l1), (r0, r1) = (stroke[-1] for stroke in strokes)
    # Projection peaks alone are insufficient: verify every side all the way
    # to both corners. Sparse flowers and dotted borders cannot prove a frame.
    sides = (dark[t0:t1, l1:width-r1], dark[height-b1:height-b0, l1:width-r1],
             dark[t1:height-b1, l0:l1].T, dark[t1:height-b1, width-r1:width-r0].T)
    if any(not side.size for side in sides):
        return None
    if any(np.max(np.mean(side, axis=1)) < .98 for side in sides):
        # Rounded corners shorten the straight strokes. Prove the remaining
        # straight spans and an actual connected turn in each small corner.
        corner = max(3, round(min(height,width)*.03))
        if any(side.shape[1]<=2*corner or
               np.max(np.mean(side[:,corner:-corner],axis=1))<.98 for side in sides):
            return None
        patches = (dark[t0:t0+corner,l0:l0+corner],
                   dark[t0:t0+corner,width-r0-corner:width-r0],
                   dark[height-b0-corner:height-b0,l0:l0+corner],
                   dark[height-b0-corner:height-b0,width-r0-corner:width-r0])
        for patch in patches:
            if not any(a==0 and b==0 and c==patch.shape[1] and d==patch.shape[0]
                       for (a,b,c,d),_ in _components(patch)):
                return None
    if outer_edge:
        return l0, t0, width - r0, height - b0
    return l1, t1, width - r1, height - b1


def _closed_textured_frame(pixels, bounds, max_fraction=.22):
    """Extend periodic ticks only to a proven, bounded light inner rectangle."""
    height, width = pixels.shape[:2]
    limit = round(min(height, width) * max_fraction)
    sides = (pixels, pixels.transpose(1, 0, 2), pixels[::-1],
             pixels[:, ::-1].transpose(1, 0, 2))
    starts = (bounds[1], bounds[0], height - bounds[3], width - bounds[2])
    found, colours = [], []
    for side, start in zip(sides, starts):
        rows = side[:limit + 8, round(side.shape[1] * .3):round(side.shape[1] * .7)].astype(np.float32)
        medians = np.median(rows, axis=1)
        uniform = np.mean(np.max(np.abs(rows - medians[:, None]), axis=2) <= 10, axis=1) >= .98
        bright = uniform & (np.min(medians, axis=1) > 120)
        candidates = []
        for begin in range(max(start + 3, 6), limit):
            if not bright[begin] or bright[begin - 1]:
                continue
            end = begin + 1
            while end < len(bright) and bright[end]:
                end += 1
            if end >= limit or end - begin > max(4, round(limit * .05)):
                continue
            before, after = medians[begin - 5], medians[end + 4]
            colour = np.median(medians[begin:end], axis=0)
            if (np.max(np.abs(before - after)) <= 20 and
                    min(np.max(np.abs(colour - before)), np.max(np.abs(colour - after))) > 25):
                candidates.append((begin, end, colour))
        if len(candidates) != 1:
            return None
        begin, end, colour = candidates[0]
        found.append((begin, end))
        colours.append(colour)
    if np.max(np.ptp(np.asarray(colours), axis=0)) > 25:
        return None
    top, left, bottom, right = found
    # Verify the entire rectangle, not just the central projection.
    bands = (pixels[top[0]:top[1], left[1]:width-right[1]],
             pixels[height-bottom[1]:height-bottom[0], left[1]:width-right[1]],
             pixels[top[1]:height-bottom[1], left[0]:left[1]],
             pixels[top[1]:height-bottom[1], width-right[1]:width-right[0]])
    for index, band in enumerate(bands):
        if not band.size:
            return None
        matches = np.max(np.abs(band.astype(np.float32) - np.median(colours, axis=0)), axis=2) <= 25
        if np.mean(np.any(matches, axis=0 if index < 2 else 1)) < .98:
            return None
    return left[1], top[1], width-right[1], height-bottom[1]


def _enclosed_ornament_depth(pixels, outer_top, inner_top):
    """Verify a shallow periodic ornament hidden just inside a plain rim."""
    height, width = pixels.shape[:2]
    limit = min(inner_top, round(height*.18))
    region = pixels[:limit, round(width*.3):round(width*.7)]
    ink = np.mean(np.max(region, axis=2)<40, axis=1)
    active = np.flatnonzero((ink>.02)&(ink<.98))
    if (len(active)<3 or active[0]>outer_top+max(3,round(height*.01)) or
            active[-1]>=limit-2 or np.any(np.diff(active)>2) or
            active[-1]-active[0]>height*.08):
        return None
    end = int(active[-1])+2
    _, period = extract_dark_period(region[:end])
    return end if period else None


def _gallery_content_bounds(pixels, frame, artwork, background, padding):
    """Exclude measured source strokes and interpolation fringes from gallery fill."""
    height, width = pixels.shape[:2]
    left, top, right, bottom = (round(value) for value in frame)
    a, b, c, d = (round(value) for value in artwork)
    fallback = (left+padding, top+padding, right-padding, bottom-padding)
    if background is None:
        return fallback
    limit = max(padding, round(min(height,width)*.02))
    def inset(rows):
        values = rows[:limit].astype(np.float32)
        occupied = np.mean(np.max(np.abs(values-background),axis=2)>10,axis=1)>.7
        ink = np.flatnonzero(occupied)
        # Two clean rows isolate the old stroke from bilinear interpolation.
        return int(ink[-1])+3 if ink.size and ink[-1]>=padding-1 else padding
    top_pad = inset(pixels[top:b,a:c])
    bottom_pad = inset(pixels[d:bottom,a:c][::-1])
    left_pad = inset(pixels[b:d,left:a].transpose(1,0,2))
    right_pad = inset(pixels[b:d,c:right][:,::-1].transpose(1,0,2))
    return (min(a-1,left+left_pad), min(b-1,top+top_pad),
            max(c+1,right-right_pad), max(d+1,bottom-bottom_pad))


def analyze_layout(image, *, texture_fill=False, composition_hint=None):
    if image.height > image.width:
        image = image.transpose(Image.Transpose.ROTATE_90)
    pixels = np.asarray(image)
    height, width = pixels.shape[:2]
    if texture_fill:
        return _texture_layout(pixels)
    if composition_hint:
        detected = (detect_patterned_inset(image) if composition_hint == 'patterned_inset'
                    else detect_corner_composition(image))
        if detected is not None:
            composition, frame = detected[:2]
            left, top, right, bottom = frame
            region = (detected[2] if len(detected) == 3 else
                      pixels[:max(1, top), left + 1:right - 1])
            strip, period = extract_period(_straight_outline_rows(region))
            kwargs = {composition_hint: composition}
            report = ('中央花纹平滑随弧，中央保持比例，保留原留白与边框' if composition_hint == 'patterned_inset'
                      else '角落花组完整等比适配，中间英文独立居中，保留原圆点边框')
            return SourceLayout(pixels, strip, top, width, height, report,
                                pixels[top:bottom, left:right], frame, period, **kwargs)
    # Scan at a bounded spatial scale. At print resolution thin floral strokes
    # leave many individually flat rows and can delay the transition by thousands
    # of pixels. Only recognition is reduced; all extracted pixels stay original.
    probe = image.copy() if max(width, height) > 2400 else image
    if probe is not image:
        probe.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
    detected = np.asarray(probe)

    def edge(full, small):
        found = boundary_depth(small)
        if not found:
            return 0
        ratio = full.shape[0] / small.shape[0]
        estimate = round(found * ratio)
        if ratio == 1:
            return estimate
        # Refine the flat-frame to artwork transition, not the strongest colour
        # jump: that jump can be the START of a thin black separator and would
        # exclude the entire line from the extracted frame.
        radius = max(2, int(np.ceil(2 * ratio)))
        lo, hi = max(1, estimate - radius), min(full.shape[0] - 1, estimate + radius)
        columns = np.linspace(full.shape[1] * .25, full.shape[1] * .75 - 1, 384).astype(int)
        rows = full[lo - 1:hi + 4, columns].astype(np.float32)
        colours = np.median(rows, axis=1)
        uniform = np.mean(np.max(np.abs(rows - colours[:, None, :]), axis=2) <= 10,
                          axis=1) >= .93
        transitions = [lo - 1 + index for index in range(1, len(uniform) - 2)
                       if uniform[index - 1] and not np.any(uniform[index:index + 3])]
        return min(transitions, key=lambda value: abs(value - estimate)) if transitions else estimate

    depth = edge(pixels, detected)
    bottom = height - edge(pixels[::-1], detected[::-1])
    left = edge(pixels.transpose(1, 0, 2), detected.transpose(1, 0, 2))
    right = width - edge(pixels[:, ::-1].transpose(1, 0, 2), detected[:, ::-1].transpose(1, 0, 2))
    top = depth
    frame = _closed_thin_frame(detected)
    if frame is not None:
        ratios = (width / probe.width, height / probe.height) * 2
        frame = tuple(round(value * ratio) for value, ratio in zip(frame, ratios))
        # Preserve established scans except for a large overshoot or a few
        # recognition pixels missing from a proven complete thin rectangle.
        overshoot = (left - frame[0], top - frame[1], frame[2] - right, frame[3] - bottom)
        fringe = max(2, int(np.ceil(3*max(width,height)/max(probe.size))))
        near_transition = min(overshoot)<0 and max(abs(value) for value in overshoot)<=fringe
        if max(overshoot) > min(width, height) * .12 or near_transition:
            left, top, right, bottom = frame
            depth = top
    ratios = (width / probe.width, height / probe.height) * 2
    nested = _nested_pale_frame(detected, tuple(round(value/ratio) for value, ratio in
                                zip((left, top, right, bottom), ratios)))
    if nested is not None:
        left, top, right, bottom = (round(value*ratio) for value, ratio in zip(nested, ratios))
        depth = top
    framed = detect_framed_artwork(image, (left, top, right, bottom))
    if framed is not None:
        left, top, right, bottom = (round(value) for value in framed.frame)
    # These closed strokes are already part of the outer frame. Detecting
    # them again as an independent pale panel would draw a second copy.
    panel = None if nested is not None else detect_inset_panel(image)
    floating = None
    if panel is None:
        floating = detect_floating_artwork(probe) or detect_neutral_background_artwork(probe)
    layered_depth = None
    if framed is None and floating is None and (panel is None or panel.artwork is None):
        # Genuine border ornaments retain their complete band and inner margin.
        probe_depth = max(1, round(depth * probe.height / height))
        probe_left = max(0, round(left * probe.width / width))
        probe_right = max(probe_left + 1, round(right * probe.width / width))
        frame_region = detected[:probe_depth, probe_left:probe_right]
        _, outer_period = extract_period(frame_region)
        # JPEG noise can have a tiny period on an otherwise flat frame.
        ornament_rows = np.max(np.std(frame_region.astype(np.float32), axis=1), axis=1) > 3
        has_ornament = np.count_nonzero(ornament_rows) >= max(2, len(frame_region) * .20)
        if outer_period and has_ornament:
            bounds = (probe_left, probe_depth, probe_right, round(bottom * probe.height / height))
            complete = _closed_textured_frame(detected, bounds)
            if complete is not None:
                panel = None
                layered_depth = depth
                ratios = (width / probe.width, height / probe.height) * 2
                left, top, right, bottom = (round(value * ratio) for value, ratio in zip(complete, ratios))
                depth = top
        if layered_depth is None:
            # A plain outer rim can stop the initial scan before the ticks.
            # Extend only after proving both a closed inner line and a bounded
            # periodic ornament outside it; the pattern name is irrelevant.
            bounds = (probe_left, probe_depth, probe_right, round(bottom*probe.height/height))
            complete = _closed_textured_frame(detected, bounds, max_fraction=.35)
            ornament_depth = (_enclosed_ornament_depth(detected, probe_depth, complete[1])
                              if complete is not None else None)
            if ornament_depth is not None:
                panel = None
                layered_depth = round(ornament_depth*height/probe.height)
                ratios = (width/probe.width, height/probe.height)*2
                left, top, right, bottom = (round(value*ratio) for value, ratio in zip(complete, ratios))
                depth = top
        if panel is None and (not outer_period or not has_ornament):
            if layered_depth is None:
                framed = detect_rectangular_artwork(image, (left, top, right, bottom))
        if framed is not None:
            left, top, right, bottom = (round(value) for value in framed.frame)
            depth = top
    contrasting = None
    if floating is None and panel is None and framed is None:
        contrasting = detect_contrasting_artwork(probe)
        floating = contrasting
    # The neutral-background detector has already verified all four strips;
    # grey veins are background variation, not sentence/ornament evidence.
    if floating is not None and depth and floating[2] is not None:
        # Check only the proven moat, never artwork reached by the edge scan.
        # Pale triangles and picture edges can otherwise resemble sentences
        # or periodic perimeter ornaments and disable the uniform fit.
        probe_depth = max(1, round(depth * probe.height / height))
        artwork_top = floating[0][1] - max(3, probe.height * .005)
        # Components near the outer edge may themselves be shallow border
        # ornaments. Keep their full scan so genuine repeats retain precedence.
        if floating[0][1] >= probe.height * .10:
            probe_depth = max(1, min(probe_depth, round(artwork_top)))
        probe_left = max(0, round(left * probe.width / width))
        probe_right = max(probe_left + 1, round(right * probe.width / width))
        frame_region = detected[:probe_depth, probe_left:probe_right]
        _, frame_period = extract_period(frame_region)
        # Small, disconnected letters fall below the gallery component area
        # threshold. Keep sentence precedence for the sparse gallery detector.
        # A verified contrasting filled panel may instead explain the apparent
        # sentence as a wavy outline; preserve that outline with its artwork.
        if (frame_period and frame_period >= 4) or (
            contrasting is None and _sentence_layer(frame_region) is not None
        ):
            floating = None
    if floating is not None:
        bounds, frame, background = floating
        ratios = (width / probe.width, height / probe.height) * 2
        bounds = tuple(float(value * ratio) for value, ratio in zip(bounds, ratios))
        frame = tuple(float(value * ratio) for value, ratio in zip(frame, ratios))
        floating = bounds, frame, background
        # Gallery whitespace is content. Extract just the actual rectangular
        # frame, including a small recognition margin for antialiased outlines.
        padding = max(1, round(3 * max(width, height) / min(800, max(width, height))))
        left, top, right, bottom = _gallery_content_bounds(pixels, frame, bounds, background, padding)
        depth = top
    if right <= left or bottom <= top:
        raise ValueError('原素材内容区识别失败，四边边框已占满图片')
    # Extract only the safe horizontal span. Side borders need not equal the top depth.
    safe_left, safe_right = min(left + 1, right - 1), max(left + 1, right - 1)
    region = _straight_outline_rows(pixels[:max(1, depth), safe_left:safe_right])
    if nested is not None:
        # Collapse only a proven uniform profile. Outer periodic ornaments
        # outside the nested-frame proof must keep their tangential pixels.
        profile = np.median(region, axis=1).astype(np.uint8)[:, None, :]
        if np.all(np.max(np.abs(region.astype(np.int16)-profile), axis=2) <= 10):
            region = profile
    periodic_region = region if layered_depth is None else region[:layered_depth]
    strip, period = extract_period(periodic_region)
    if not period:
        strip, period = extract_dark_period(periodic_region)
    if layered_depth is not None:
        strip = np.concatenate((strip, region[layered_depth:, :strip.shape[1]]), axis=0)
    layered_strip = (layered_depth, region) if layered_depth is not None else None
    sentence = False
    layers = ()
    if not period:
        top_layer = _sentence_layer(region)
        if top_layer is not None:
            sentence = True
            # Preserve each original edge separately in clockwise order. Their
            # anchors retain diagonal placement instead of inventing repeats.
            layers = (top_layer,
                _sentence_layer(pixels[top:bottom, right:][:, ::-1].transpose(1, 0, 2)),
                _sentence_layer(pixels[bottom:, safe_left:safe_right][::-1, ::-1]),
                _sentence_layer(pixels[top:bottom, :left].transpose(1, 0, 2)[:, ::-1]))
            # Use a continuous frame without the source sentence; original ink
            # is applied separately at its own source anchor on each edge.
            strip = np.repeat(np.median(region, axis=1).astype(np.uint8)[:, None, :],
                              region.shape[1], axis=1)
    # Sampling is read-only; a view avoids retaining a second near-full image.
    content = pixels[top:bottom, left:right]
    message = f'自动读取完整边框带：{depth / height * 100:.2f}% 短边，原色原层次' if depth else '未检测到稳定边框分隔线，保留原图填充；可用高级选区'
    if period:
        message += f'；装饰周期 {period}px'
    elif sentence:
        message += '；局部英文保留原位置'
    elif np.any(np.std(region.astype(np.float32), axis=1) > 2):
        message += '；满幅装饰带连续环绕'
    if floating is not None:
        message += '；独立图案留白类：完整图案组等比适配，保留原素材最小留白距离'
    if layered_strip is not None:
        message += '；内层织纹与细线完整随轮廓适配'
    gaps = _stripe_corner_gaps(pixels, strip, period)
    if gaps is not None:
        message += '；保留原条纹四角空隙'
    if panel is not None:
        message += '；中央浅色框随轮廓适配，保留原间距比例'
    if framed is not None:
        message += '；中央画框等比适配，保留原装饰背景及最小间距'
    return SourceLayout(pixels, strip, depth, width, height, message, content,
                        (left, top, right, bottom), period, sentence, layers, floating, panel, gaps, framed,
                        layered_strip=layered_strip)
