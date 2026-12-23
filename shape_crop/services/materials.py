"""File I/O and source-region extraction; no UI dependencies."""
from dataclasses import dataclass, replace
from pathlib import Path
from collections import OrderedDict
from threading import RLock
import re
import numpy as np
from PIL import Image, ImageOps
from shape_crop.models.design import MaterialSpec
from shape_crop.services.layout_analysis import SourceLayout, analyze_layout, _straight_outline_rows, _closed_thin_frame
from shape_crop.services.texture_period import extract_period
from shape_crop.services.inset_panel import _partial_fade_edges
from shape_crop.services.filename_parser import parse_filename
from shape_crop.services.framed_artwork import FramedArtwork
from shape_crop.services.contoured_frame import (ContouredFrame, adapt_contoured_frame, adapt_texture_inset, adapt_enamel_inset,
                                                adapt_outlined_texture_inset, adapt_oat_panel, detect_louis_panel)


@dataclass(frozen=True)
class PreparedMaterial:
    content: np.ndarray
    strip: np.ndarray
    spec: MaterialSpec
    source_layout: object = None


PREVIEW_SOURCE_SIDE = 2400


def load_image(path, max_side=None):
    try:
        source = Image.open(Path(path))
    except FileNotFoundError:
        raise ValueError(f'素材文件不存在：{path}')
    except PermissionError:
        raise ValueError(f'素材文件无读取权限：{path}')
    except Exception:
        raise ValueError(f'素材文件无法打开，可能已损坏：{path}')
    with source:
        if max_side:
            # JPEG draft reduces pixels in the decoder, before allocating a
            # full print-resolution image. Other formats use bounded resizing.
            scale = min(1, max_side / max(source.size))
            source.draft('RGB', tuple(max(1, round(value * scale)) for value in source.size))
        ImageOps.exif_transpose(source, in_place=True)
        if max_side:
            source.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        # The context closes the file, not the loaded pixel buffer. Avoid the
        # old EXIF copy + unconditional RGB copy for an already RGB image.
        return source if source.mode == 'RGB' else source.convert('RGB')


def extract(image, box):
    box.validate()
    w, h = image.size
    left, top = min(w - 1, round(box.left * w)), min(h - 1, round(box.top * h))
    right, bottom = max(left + 1, round(box.right * w)), max(top + 1, round(box.bottom * h))
    return image.crop((left, top, right, bottom))


_prepared = OrderedDict()
_cache_lock = RLock()
_cache_bytes = 0
_MAX_CACHE_BYTES = 256 * 1024 * 1024


def prepare(material, preview=False):
    """Share immutable source analysis between orders and preview/full-size render.

    File identity/timestamps invalidate edited or replaced images. The LRU is
    bounded by bytes as well as entries so large print sources cannot accumulate.
    """
    if not material.path:
        return None
    path = Path(material.path).resolve()
    info = path.stat()
    identity = (material, str(path), info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_ino)
    # Reuse a full material for a small source. A large cached print source must
    # not force later previews back onto the expensive full-resolution analysis.
    with _cache_lock:
        full = _prepared.get(identity + (False,))
        if full and preview and material.layout == 'source' and max(
                full[0].source_layout.width_px, full[0].source_layout.height_px) <= PREVIEW_SOURCE_SIDE:
            return full[0]
    key = identity + (preview,)
    with _cache_lock:
        if key in _prepared:
            _prepared.move_to_end(key)
            return _prepared[key][0]
    result = _prepare(material, preview)
    arrays = [result.content, result.strip]
    if result.source_layout:
        arrays.extend((result.source_layout.image, result.source_layout.content))
        if result.source_layout.layered_strip is not None:
            arrays.append(result.source_layout.layered_strip[1])
        if result.source_layout.contoured_frame is not None:
            arrays.append(result.source_layout.contoured_frame.stroke)
        if result.source_layout.framed_artwork is not None:
            arrays.append(result.source_layout.framed_artwork.tile)
        if result.source_layout.corner_composition is not None:
            arrays.extend(group.alpha for group in result.source_layout.corner_composition.groups)
        arrays.extend(entry[0] for entry in result.source_layout.sentence_layers if entry is not None)
    arrays = {id(array): array for array in arrays}.values()
    size = 0
    owners = set()
    for array in arrays:
        array.setflags(write=False)
        root = array
        while isinstance(root.base, np.ndarray):
            root = root.base
        if id(root) not in owners:
            size += root.nbytes
            owners.add(id(root))
    global _cache_bytes
    if size <= _MAX_CACHE_BYTES:
        with _cache_lock:
            # Another worker may have prepared the same file concurrently.
            if key in _prepared:
                return _prepared[key][0]
            while _prepared and (_cache_bytes + size > _MAX_CACHE_BYTES or len(_prepared) >= 8):
                _, (_, removed) = _prepared.popitem(last=False)
                _cache_bytes -= removed
            _prepared[key] = result, size
            # Small automatic sources are identical in both paths.
            if preview and material.layout == 'source' and max(result.source_layout.width_px,
                    result.source_layout.height_px) < PREVIEW_SOURCE_SIDE:
                # Share the key instead of storing/accounting the entry twice.
                del _prepared[key]
                _prepared[identity + (False,)] = result, size
            _cache_bytes += size
    return result


def _prepare(material, preview):
    image = load_image(material.path, PREVIEW_SOURCE_SIDE if preview else None)
    if material.layout == 'source':
        try:
            pattern = parse_filename(Path(material.path).name).pattern
        except ValueError:
            pattern = ''
        # Plain colour marble has veins all the way to a single black outline.
        # Crowned/framed marble designs must keep normal structural analysis.
        texture_fill = bool(re.fullmatch(r'(?:浅|深)?(?:白|灰|黑|褐|棕|米|黄|绿|蓝|红|粉)(?:色)?大理石\d*(?:号)?(?:方形)?', pattern))
        composition_hints = {'素缕花肆': 'patterned_inset', '牡丹织锦': 'patterned_inset',
                             '花漾之约': 'corner_composition'}
        # Standard library names can contain an earlier size token, e.g.
        # 双面格-标准-40x60-牡丹织锦;40x60.jpg. Keep the composition hint tied
        # to the actual pattern name rather than that first dimension pair.
        source_pattern = re.split(r'[;；]', Path(material.path).stem)[0].rsplit('-', 1)[-1]
        hint = composition_hints.get(source_pattern, composition_hints.get(pattern))
        if pattern == '路易花坊':
            layout = detect_louis_panel(image) or analyze_layout(image)
        elif pattern in ('绽蔓', '罗马假日'):
            layout = _detect_checker_border(image, pattern) or analyze_layout(image)
        elif hint:
            layout = analyze_layout(image, composition_hint=hint)
        else:
            layout = analyze_layout(image, texture_fill=True) if texture_fill else analyze_layout(image)
        if (not preview and max(image.size) > PREVIEW_SOURCE_SIDE and
                layout.inset_panel is not None and layout.inset_panel.translucent is not None):
            reference = analyze_layout(load_image(material.path, PREVIEW_SOURCE_SIDE))
            layout = _align_translucent_layout(layout, reference)
        if pattern == '哥特玫瑰':
            layout = adapt_contoured_frame(layout)
        elif pattern == '卢浮梦境':
            layout = _align_louvre_frame(layout)
        elif pattern == '花幔':
            layout = _align_huaman_frame(layout)
        elif pattern == '岁月珐琅':
            layout = adapt_enamel_inset(layout)
        elif pattern == '闲叙燕麦':
            layout = adapt_oat_panel(layout)
        elif pattern in ('闲叙青釉', '闲叙邂逅'):
            layout = adapt_texture_inset(layout,dark_panel_fallback=pattern=='闲叙青釉')
        elif pattern == '青禾四锦' or source_pattern == '青禾四锦':
            layout = adapt_outlined_texture_inset(layout, probe_side=2400, dark_texture=True)
        elif pattern in ('闲叙浅川', '闲叙素年'):
            layout = adapt_outlined_texture_inset(layout)
        return PreparedMaterial(layout.image, layout.strip, material, layout)
    content = extract(image, material.content_box)
    strip = extract(image, material.strip_box)
    if preview:
        content.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
        strip.thumbnail((1800, 500), Image.Resampling.LANCZOS)
    return PreparedMaterial(np.asarray(content), np.asarray(strip), material)


def _align_louvre_frame(layout):
    """Keep the full checker repeat between the outer rim and inner black line."""
    bounds = _closed_thin_frame(layout.image, search_fraction=.3)
    if not bounds:
        return layout
    return _checker_layout(layout.image, bounds) or layout


def _detect_checker_border(image, pattern):
    """Find both checker rows without relying on a separate inner outline."""
    if image.height > image.width:
        image = image.transpose(Image.Transpose.ROTATE_90)
    pixels = np.asarray(image)
    h, w = pixels.shape[:2]
    sides = (pixels, pixels[::-1], pixels.transpose(1, 0, 2), pixels[:, ::-1].transpose(1, 0, 2))
    ends = []
    for side in sides:
        span = side.shape[1]
        band = side[:round(h*.32), span//5:4*span//5]
        ink = np.mean(band.max(axis=2) < 100, axis=1)
        rows = np.flatnonzero(np.abs(ink - .5) < .08)
        # Ignore isolated antialias rows and later flowers with similar coverage.
        # At print resolution the antialiased seam spans several source rows.
        gap = max(2, round(h*.002))
        groups = np.split(rows, np.flatnonzero(np.diff(rows) > gap) + 1)
        run = next((g for g in groups if len(g) >= max(4, h*.01)), None)
        if run is None:
            return None
        first, second = band[run[len(run)//4]], band[run[3*len(run)//4]]
        if np.mean((first.max(axis=1) < 100) != (second.max(axis=1) < 100)) < .85:
            return None
        ends.append(int(run[-1]) + 1)
    pad = max(1, round(h*.001))
    depth = max(ends) + pad
    bounds = (depth, depth, w-depth, h-depth)
    layout = _checker_layout(pixels, bounds, repeat_end=ends[0])
    if layout is None or pattern == '罗马假日':
        return layout

    # The floral panel is separated from the checks by a plain cream margin.
    colour = np.median(pixels[depth, w//3:2*w//3], axis=0)
    offsets = []
    for side in sides:
        span = side.shape[1]
        band = side[depth:round(h*.45), span//3:2*span//3:max(1, span//300)]
        changed = np.max(np.abs(band - colour), axis=2) > 22
        rows = np.flatnonzero(changed.mean(axis=1) > .95)
        if not rows.size or rows[0] < pad:
            return None
        offsets.append(depth + int(rows[0]))
    top, bottom, left, right = offsets
    box = (left, top, w-right, h-bottom)
    artwork = FramedArtwork(box, bounds, colour.astype(np.uint8).reshape(1, 1, 3), (0, 0))
    frame = ContouredFrame(box, np.empty((0, 1, 3), dtype=np.uint8), (top+bottom)/2,
                           uniform_texture=True)
    return replace(layout, framed_artwork=artwork, contoured_frame=frame,
                   report=layout.report + '；中央花纹随轮廓，保留浅色间距')


def _checker_layout(pixels, bounds, repeat_end=None):
    left, top, right, bottom = bounds
    region = pixels[:top, left+1:right-1]
    strip, period = extract_period(region[:repeat_end])
    if not period:
        return None
    # Verify two alternating half-black rows before enabling checker joints.
    ink = strip.max(axis=2) < 100
    rows = np.flatnonzero(np.abs(ink.mean(axis=1) - .5) < .08)
    if not rows.size or np.mean(ink[rows[0]] != ink[rows[-1]]) < .85:
        return None
    row = strip[rows[len(rows)//4]].mean(axis=1)
    origin = float(np.argmax(np.roll(row, 1) - row)) - .5 + period / 4
    if repeat_end is not None:
        start = (region.shape[1] - period) // 2
        strip = region[:, start:start+period].copy()
    return SourceLayout(pixels, strip, top, pixels.shape[1], pixels.shape[0],
                        f'棋盘格沿轮廓连续排列；装饰周期 {period}px',
                        pixels[top:bottom, left:right], bounds,
                        strip_period_px=period, checker_origin_px=origin)


def _align_huaman_frame(layout):
    """Use the proven closed outline when a plain frame scan includes flowers."""
    if (layout.strip_period_px or layout.strip_is_sentence or layout.corner_gaps is not None or
            layout.layered_strip is not None or layout.framed_artwork is not None or
            layout.inset_panel is not None or layout.floating_artwork is not None):
        return layout
    image = Image.fromarray(layout.image)
    probe = image.copy()
    probe.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
    frame = _closed_thin_frame(np.asarray(probe))
    if frame is None:
        return layout
    sx, sy = layout.width_px / probe.width, layout.height_px / probe.height
    left, top, right, bottom = (round(v * r) for v, r in zip(frame, (sx, sy, sx, sy)))
    if not (0 < top < layout.border_depth_px - max(2, round(sy * 2)) and
            0 < left < right <= layout.width_px and top < bottom <= layout.height_px):
        return layout
    region = _straight_outline_rows(layout.image[:top, left:right])
    strip, period = extract_period(region)
    if period:
        return layout
    return replace(layout, strip=strip, border_depth_px=top,
                   content=layout.image[top:bottom, left:right],
                   content_box_px=(left, top, right, bottom),
                   report='读取原素材闭合细线边框；中央文字及花纹保留原比例')


def _align_translucent_layout(layout, reference):
    """Use preview structure for the same translucent source, retaining native ink."""
    panel = reference.inset_panel
    if panel is None or panel.translucent is None:
        return layout
    # Sentence ink and split/gapped strips have associated anchors and masks.
    # Keep their established preparation rather than reread ink into the base.
    if any(item.strip_is_sentence or item.corner_gaps is not None or item.layered_strip is not None
           for item in (layout, reference)):
        return layout
    sx, sy = layout.width_px/reference.width_px, layout.height_px/reference.height_px
    def box(values):
        return tuple(v*r for v, r in zip(values, (sx, sy, sx, sy)))
    bounds = tuple(round(v) for v in box(reference.content_box_px))
    left, top, right, bottom = bounds
    depth = round(reference.border_depth_px*sy)
    region = _straight_outline_rows(layout.image[:max(1, depth), left+1:right-1])
    strip, period = extract_period(region)
    if not period and reference.strip_period_px:
        period = max(1, round(reference.strip_period_px*sx))
        start = max(0, (region.shape[1]-period)//2)
        strip = region[:, start:start+period].copy()
    fade, opacity, background, thickness, colour = panel.translucent
    native_panel = layout.inset_panel
    native_fade = (native_panel.translucent[0] if native_panel is not None and
                   native_panel.translucent is not None else box(fade))
    native_thickness = thickness*max(sx,sy)
    panel_bounds = box(panel.box)
    # JPEG preview filtering can underestimate a solid native outline by a
    # few pixels. Measure its horizontal runs before interpolating over it,
    # so the interpolation endpoints cannot sample the old black stroke.
    centre_left, centre_right = round(layout.width_px*.35), round(layout.width_px*.65)
    for edge in (panel_bounds[1], panel_bounds[3]):
        lo = max(0, round(edge-4*native_thickness))
        hi = min(layout.height_px, round(edge+4*native_thickness)+1)
        dark_rows = np.mean(np.max(layout.image[lo:hi,centre_left:centre_right], axis=2) < 90, axis=1) > .95
        native_thickness = max(native_thickness, float(np.count_nonzero(dark_rows)+2))
    panel = replace(panel, box=box(panel.box),
        translucent=(native_fade, opacity, background, native_thickness, colour),
        stroke_repeat_px=panel.stroke_repeat_px*sx,
        partial_fade_edges=_partial_fade_edges(layout.image,native_fade,panel_bounds,
                                             background,panel.translucent_levels[0]))
    return replace(layout, content_box_px=bounds, border_depth_px=depth, strip=strip,
        strip_period_px=period, content=layout.image[top:bottom,left:right], inset_panel=panel)
