"""Retain complete periodic ornaments and a contour-following textured inset."""
from dataclasses import dataclass, replace
import numpy as np
from PIL import Image, ImageFilter
from shape_crop.services.texture_period import extract_period, extract_dark_period
from shape_crop.services.layout_analysis import SourceLayout, analyze_layout, _closed_thin_frame
from shape_crop.services.framed_artwork import FramedArtwork, detect_rectangular_artwork, _textured_rectangle
from shape_crop.services.floating_artwork import _components


@dataclass(frozen=True)
class ContouredFrame:
    box: tuple
    stroke: np.ndarray
    inset_px: float
    uniform_texture: bool = False
    repeat_stroke: bool = False
    native_margins: bool = False
    preserve_rim_width: bool = False
    bottom_aligned: bool = False


def detect_louis_panel(image):
    """Measure the flat coffee panel and black rim independently of the flowers."""
    if image.height > image.width:
        image = image.transpose(Image.Transpose.ROTATE_90)
    pixels = np.asarray(image)
    h, w = pixels.shape[:2]
    colour = np.median(pixels[h//2, w//3:2*w//3], axis=0)
    if not (70 < colour[2] < colour[1] < colour[0] < 210):
        return None

    def bounds(rows):
        # Sparse columns keep the scan bounded even for print-resolution files.
        length, span = rows.shape[:2]
        samples = rows[:, span//5:4*span//5:max(1, span//180)]
        dark = np.mean(np.max(samples, axis=2) < 80, axis=1)
        light = np.flatnonzero(dark < .9)
        middle = rows[:, span//3:2*span//3:max(1, span//180)]
        matches = np.mean(np.max(np.abs(middle - colour), axis=2) < 14, axis=1)
        # A single antialiased row on the outer rim can match the panel colour.
        filled = matches > .65
        panel = np.flatnonzero(filled[:-2] & filled[1:-1] & filled[2:])
        if not light.size or not panel.size:
            return None
        start, end = int(panel[0]), int(panel[-1]) + 3
        outer, limit = int(light[0]), int(light[-1]) + 1
        if not (0 < outer < start < length//2 < end < limit < length):
            return None
        if min(start-outer, limit-end) < h*.02 or matches[start:end].mean() < .9:
            return None
        return outer, start, end, limit

    horizontal = bounds(pixels.transpose(1, 0, 2))
    vertical = bounds(pixels)
    if not horizontal or not vertical:
        return None
    left, a, c, right = horizontal
    top, b, d, bottom = vertical
    frame = (left, top, right, bottom)
    box = (a, b, c, d)
    artwork = FramedArtwork(box, frame, pixels[:1, :1], (0, 0), native_background=True)
    panel = ContouredFrame(box, np.empty((0, 1, 3), dtype=np.uint8), (b+h-d)/2,
                           uniform_texture=True, native_margins=True,
                           preserve_rim_width=True, bottom_aligned=True)
    strip = np.median(pixels[:top, w//3:2*w//3], axis=1).astype(np.uint8)[:, None, :]
    return SourceLayout(pixels, strip, top, w, h, '咖色内框随轮廓，保留四侧花卉和底部文字',
                        pixels[top:bottom, left:right], frame,
                        framed_artwork=artwork, contoured_frame=panel)


def _texture_content_box(layout, artwork):
    """Exclude the background padding used by rectangular-picture recognition."""
    box = tuple(round(value) for value in artwork.box)
    a, b, c, d = box
    if not (0 < a < c < layout.width_px and 0 < b < d < layout.height_px):
        return box
    pixels = layout.image[b:d, a:c]
    h, w = pixels.shape[:2]
    centre = np.mean(pixels[h//4:3*h//4, w//4:3*w//4], axis=(0, 1))
    background = np.median(artwork.tile.reshape(-1, 3), axis=0)
    contrast = np.max(np.abs(centre-background))
    if contrast < 24:
        return box
    tolerance = max(12, min(30, contrast*.4))
    limit = max(3, round(min(layout.width_px, layout.height_px)*.015))
    sides = (pixels, pixels[::-1], pixels.transpose(1, 0, 2), pixels[:, ::-1].transpose(1, 0, 2))
    trims = []
    for side in sides:
        rows = side[:min(limit, side.shape[0]//4), side.shape[1]//4:3*side.shape[1]//4]
        colours = np.mean(rows, axis=1)
        matches = np.flatnonzero(np.max(np.abs(colours-centre), axis=1) < tolerance)
        if not matches.size:
            return box
        trims.append(int(matches[0]))
    top, bottom, left, right = trims
    return a+left, b+top, c-right, d-bottom


def adapt_texture_inset(layout, *, dark_panel_fallback=False):
    """Curve a verified texture rectangle and retain its clean source pixels."""
    artwork = layout.framed_artwork
    if artwork is None and max(layout.width_px, layout.height_px) > 2400:
        # Native JPEG noise can hide a repeat accepted at preview resolution.
        # Recheck structure at the same bounded size, then keep native pixels.
        probe = Image.fromarray(layout.image)
        probe.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
        recognized = analyze_layout(probe).framed_artwork
        if recognized is not None:
            sx, sy = layout.width_px / probe.width, layout.height_px / probe.height
            ox, oy = (round(v * r) for v, r in zip(recognized.origin, (sx, sy)))
            h, w = recognized.tile.shape[:2]
            tile = (recognized.tile if recognized.background_colour is not None else
                    layout.image[oy:oy + max(1, round(h * sy)), ox:ox + max(1, round(w * sx))])
            artwork = replace(recognized,
                box=tuple(v * r for v, r in zip(recognized.box, (sx, sy, sx, sy))),
                frame=tuple(v * r for v, r in zip(recognized.frame, (sx, sy, sx, sy))),
                origin=(ox, oy), tile=tile)
            layout = replace(layout, framed_artwork=artwork)
    if artwork is None:
        # Called only for the two named texture insets. A long source may have
        # no single clear margin large enough for the complete background tile.
        artwork = detect_rectangular_artwork(Image.fromarray(layout.image),
                                             layout.content_box_px, split_texture=True)
        if artwork is None:
            if dark_panel_fallback:
                return _adapt_dark_texture_panel(layout)
            return layout
        layout = replace(layout, framed_artwork=artwork)
    box = _texture_content_box(layout, artwork)
    left, top, right, bottom = box
    if not (0 < left < right < layout.width_px and 0 < top < bottom < layout.height_px):
        return layout
    inset = (top + layout.height_px - bottom) / 2
    # These textures meet without an inner outline. An empty stroke preserves
    # their original boundary instead of inventing a line from the fill.
    frame = ContouredFrame(box, np.empty((0, 1, 3), dtype=np.uint8), inset, uniform_texture=True)
    return replace(layout, contoured_frame=frame,
        report=layout.report + '；中央色块随弧形，纹理等比铺入，保留浅色外层间距')


def adapt_enamel_inset(layout):
    """Keep a verified complete ornamental background around the curved panel."""
    if layout.framed_artwork is None:
        return layout
    box = _texture_content_box(layout, layout.framed_artwork)
    image = Image.fromarray(layout.image)
    probe = image.copy()
    probe.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
    sx, sy = layout.width_px / probe.width, layout.height_px / probe.height
    pixels = np.asarray(probe)
    h, w = pixels.shape[:2]
    sides = (pixels[:, w//4:3*w//4], pixels[::-1, w//4:3*w//4],
             pixels[h//4:3*h//4].transpose(1, 0, 2),
             pixels[h//4:3*h//4, ::-1].transpose(1, 0, 2))
    widths = []
    for side, ratio in zip(sides, (sy, sy, sx, sx)):
        ends = np.flatnonzero(np.mean(np.max(side, axis=2) < 35, axis=1) < .9)
        widths.append(round(ends[0] * ratio) if ends.size else 0)
    edge = min(widths)
    clean_edge = (edge > 0 and max(widths) <= edge * 1.15 + 2 and
                  edge <= layout.strip.shape[0])
    a, b, c, d = (round(v / r) for v, r in zip(box, (sx, sy, sx, sy)))
    # Exclude antialiased panel-edge pixels when collecting periodic phases.
    padding = 4
    artwork = _textured_rectangle(image, pixels,
        (a-padding, b-padding, c+padding, d+padding), layout.content_box_px,
        sx, sy, split_texture=True, verify_ink=True)
    if artwork is None:
        return layout
    artwork = replace(artwork, box=box)
    if clean_edge:
        layout = replace(layout, border_depth_px=edge, strip=layout.strip[:edge],
            content_box_px=(edge, edge, layout.width_px-edge, layout.height_px-edge))
    return adapt_texture_inset(replace(layout, framed_artwork=artwork))


def adapt_oat_panel(layout):
    """Separate the two light weaves by relative brightness without adding a stroke."""
    adapted = _adapt_dark_texture_panel(layout, relative_brightness=True)
    if adapted is layout:
        return layout
    return replace(adapted, contoured_frame=replace(adapted.contoured_frame, preserve_rim_width=True))


def _adapt_dark_texture_panel(layout, *, relative_brightness=False):
    """Recognize a filled dark panel over four verified light source margins."""
    probe = Image.fromarray(layout.image)
    probe.thumbnail((1200,1200),Image.Resampling.LANCZOS)
    pixels = np.asarray(probe)
    h,w = pixels.shape[:2]
    sx,sy = layout.width_px/w,layout.height_px/h
    left,top,right,bottom = (round(v/r) for v,r in zip(layout.content_box_px,(sx,sy,sx,sy)))
    pad = max(2,round(min(w,h)*.005))
    if relative_brightness:
        # Average the weave only for detection. Rendering uses the original pixels.
        lightness = np.asarray(probe.convert('L').filter(ImageFilter.BoxBlur(1)))
        centre = np.median(lightness[h//3:2*h//3, w//3:2*w//3])
        rim = lightness[top+pad:top+3*pad, w//3:2*w//3]
        if not rim.size or np.median(rim) - centre < 30:
            return layout
        dark = lightness < (centre + np.median(rim)) / 2
    else:
        dark = np.max(pixels,axis=2)<150
    found=[]
    for (a,b,c,d),count in _components(dark):
        if not (w*.4<c-a<w and h*.3<d-b<h and
                min(a-left,b-top,right-c,bottom-d)>max(2*pad,min(w,h)*.025) and
                count/((c-a)*(d-b))>.9):
            continue
        bands=(dark[b:b+pad,a+pad:c-pad],dark[d-pad:d,a+pad:c-pad],
               dark[b+pad:d-pad,a:a+pad].T,dark[b+pad:d-pad,c-pad:c].T)
        if any(not band.size or band.mean(axis=1).max()<.9 for band in bands):
            continue
        margins=(pixels[top+pad:b-pad,a:c],pixels[d+pad:bottom-pad,a:c],
                 pixels[b:d,left+pad:a-pad],pixels[b:d,c+pad:right-pad])
        if any(not margin.size for margin in margins):
            continue
        outer=np.array([np.median(m.reshape(-1,3),axis=0) for m in margins])
        centre=np.median(pixels[b+pad:d-pad,a+pad:c-pad].reshape(-1,3),axis=0)
        if np.max(np.ptp(outer,axis=0))>35 or np.min(np.max(outer-centre,axis=1))<45:
            continue
        box=tuple(round(v*r) for v,r in zip((a,b,c,d),(sx,sy,sx,sy)))
        artwork=_textured_rectangle(Image.fromarray(layout.image),pixels,(a,b,c,d),
                                    layout.content_box_px,sx,sy,split_texture=True)
        native_margins=artwork is None
        if artwork is None:
            artwork=FramedArtwork(box,layout.content_box_px,layout.image[:1,:1],(0,0),native_background=True)
        inset=(box[1]+layout.height_px-box[3])/2
        frame=ContouredFrame(box,np.empty((0,1,3),dtype=np.uint8),inset,
                             uniform_texture=True,native_margins=native_margins)
        found.append(replace(layout,framed_artwork=artwork,contoured_frame=frame,
            report=layout.report+'；中央色块随弧形，纹理等比铺入，保留原四侧背景'))
    return found[0] if len(found)==1 else layout


def adapt_outlined_texture_inset(layout, *, probe_side=1200, dark_texture=False):
    """Curve a verified textured panel and its complete dark inner trim."""
    image = Image.fromarray(layout.image)
    probe = image.copy()
    probe.thumbnail((probe_side,probe_side),Image.Resampling.LANCZOS)
    pixels = np.asarray(probe)
    h,w = pixels.shape[:2]
    sx,sy = layout.width_px/w,layout.height_px/h
    candidates = []
    for (a,b,c,d),_ in _components(np.max(pixels,axis=2)<100):
        if not (w*.4<c-a<w*.96 and h*.3<d-b<h*.92 and
                min(a,b,w-c,h-d)>min(w,h)*.025):
            continue
        # Connected corners alone are insufficient: prove a full dark line
        # on each side, with only a thin ornament footprint around it.
        aa,bb,cc,dd = (round(v*r) for v,r in zip((a,b,c,d),(sx,sy,sx,sy)))
        native = layout.image
        limit = max(4,round(min(layout.width_px,layout.height_px)*.035))
        rows = (native[bb:bb+limit,aa+(cc-aa)//4:cc-(cc-aa)//4],
                native[dd-limit:dd,aa+(cc-aa)//4:cc-(cc-aa)//4][::-1],
                native[bb+(dd-bb)//4:dd-(dd-bb)//4,aa:aa+limit].transpose(1,0,2),
                native[bb+(dd-bb)//4:dd-(dd-bb)//4,cc-limit:cc][:,::-1].transpose(1,0,2))
        extents = []
        for region in rows:
            coverage = np.mean(np.max(region,axis=2)<120,axis=1)
            core = np.flatnonzero(coverage>.9)
            # Dark patterned fill can extend below the line threshold; use
            # the continuous core only for the explicitly selected design.
            active = np.flatnonzero(coverage>.9 if dark_texture else coverage>.02)
            if not core.size or not active.size or active[-1]>=limit-2:
                break
            extents.append((max(0,int(active[0])-1),int(active[-1])+2))
        if len(extents)!=4:
            continue
        artwork = _textured_rectangle(image,pixels,(a,b,c,d),layout.content_box_px,sx,sy,
                                      split_texture=True)
        native_margins = artwork is None
        if artwork is None:
            # The pale herringbone can have a repeat taller than the exposed
            # moat. Retain all four native margins instead of fabricating a tile.
            artwork = FramedArtwork((aa,bb,cc,dd),layout.content_box_px,
                                    native[:1,:1],(0,0),native_background=True)
        top,bottom,left,right = extents
        box = (aa+left[1],bb+top[1],cc-right[1],dd-bottom[1])
        if box[2]<=box[0] or box[3]<=box[1]:
            continue
        stroke_start = bb+top[0]
        region = native[stroke_start:box[1],aa+(cc-aa)//5:cc-(cc-aa)//5]
        if dark_texture:
            # Exclude the first patterned row after the continuous outline.
            region = region[:-1]
        stroke,period = extract_dark_period(region)
        if not period:
            # Use the same ink threshold as the connected frame. A resampled
            # grey fringe can straddle 120 without containing any ornament.
            ink = np.max(region,axis=2)<100
            if not dark_texture and np.any(np.std(ink,axis=1)>.1):
                continue
            stroke = np.median(region,axis=1).astype(np.uint8)[:,None,:]
        inset = (stroke_start+layout.height_px-(dd-bottom[0]))/2
        frame = ContouredFrame(box,stroke,inset,uniform_texture=True,
                               repeat_stroke=bool(period),native_margins=native_margins)
        candidates.append(replace(layout,framed_artwork=artwork,contoured_frame=frame,
            report=layout.report+'；中央纹理等比铺入弧形内框，保留原细线及周期装饰'))
    return candidates[0] if len(candidates)==1 else layout


def adapt_contoured_frame(layout):
    artwork = layout.framed_artwork
    native_margins = artwork is None or artwork.native_background
    if native_margins:
        # The plaid may not expose a complete repeat. Require a closed ink
        # frame before mapping its four original margins around the roses.
        bounds = _closed_thin_frame(layout.image, search_fraction=.35, outer_edge=True)
        if not bounds:
            return layout
        artwork = FramedArtwork(bounds, layout.content_box_px, layout.image[:1, :1],
                                (0, 0), native_background=True)
    probe = Image.fromarray(layout.image)
    probe.thumbnail((1200,1200),Image.Resampling.LANCZOS)
    pixels = np.asarray(probe)
    h,w = pixels.shape[:2]
    sx,sy = layout.width_px/w,layout.height_px/h
    a,b,c,d = [round(v/r) for v,r in zip(artwork.box,(sx,sy,sx,sy))]
    # Background plaid is dark; the original pale ornaments have a bounded
    # shallow footprint on every edge. Never search into the floral picture.
    sides=(pixels,pixels.transpose(1,0,2),pixels[::-1],pixels[:,::-1].transpose(1,0,2))
    limits=(b,a,h-d,w-c)
    depths=[]
    for side,limit in zip(sides,limits):
        band=side[:max(1,round(limit*.8)),round(side.shape[1]*.3):round(side.shape[1]*.7)]
        bright=np.mean(np.min(band,axis=2)>170,axis=1)
        ink=np.flatnonzero((bright>.02)&(bright<.95))
        if not ink.size:
            return layout
        depths.append(int(ink[-1])+3)
    top,left,bottom,right=depths
    region=pixels[b:min(d,b+max(12,round(h*.03))),round(w*.3):round(w*.7)].astype(np.float32)
    median=np.median(region,axis=1)
    quiet=np.mean(np.max(np.abs(region-median[:,None]),axis=2)<12,axis=1)>.95
    dark=np.flatnonzero(quiet & (np.max(median,axis=1)<60))
    if not dark.size:
        return layout
    start=int(dark[0])
    while start and np.max(median[start-1])<110:
        start-=1
    end=start+1
    while end<len(quiet) and quiet[end]:
        end+=1
    # The inner black line can touch the roses. Preserve its antialias row too.
    end=min(end+2,len(quiet))
    if end-start>h*.025 or end<=start:
        return layout
    stroke_start=round((b+start)*sy)
    stroke_end=round((b+end)*sy)
    native=layout.image
    stroke=np.median(native[stroke_start:stroke_end,round(w*.3*sx):round(w*.7*sx)],axis=1).astype(np.uint8)[:,None,:]
    pad_x=round(end*sx)
    pad_y=round(end*sy)
    box=(round(artwork.box[0])+pad_x,round(artwork.box[1])+pad_y,
         round(artwork.box[2])-pad_x,round(artwork.box[3])-pad_y)
    if box[2]<=box[0] or box[3]<=box[1]:
        return layout
    top,left,bottom,right=[round(v*r) for v,r in zip(depths,(sy,sx,sy,sx))]
    bounds=(left,top,layout.width_px-right,layout.height_px-bottom)
    if native_margins:
        plaid = _textured_rectangle(Image.fromarray(native), pixels, (a,b,c,d),
                                    bounds, sx, sy, split_texture=True)
        if plaid is not None:
            artwork = plaid
            native_margins = False
    full_strip=native[:top,left+1:layout.width_px-right-1]
    strip,period=extract_period(full_strip)
    if not period:
        strip,period=extract_dark_period(full_strip)
    if not period:
        return layout
    inset=(stroke_start+layout.height_px-(round(artwork.box[3])-round(start*sy)))/2
    return replace(layout,strip=strip,border_depth_px=top,content_box_px=bounds,
        content=native[top:bounds[3],left:bounds[2]],strip_period_px=period,
        framed_artwork=artwork,
        contoured_frame=ContouredFrame(box,stroke,inset,native_margins=native_margins,
                                      preserve_rim_width=native_margins),
        report='完整菱形装饰沿轮廓排列；内侧双线框随侧弧适配，玫瑰花纹等比满铺')
