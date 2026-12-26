"""Trace raster images (PNG/JPEG) and SVG artwork into KiCad footprints or PCB graphics."""

from __future__ import annotations

import math
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from PIL import Image, ImageOps

from .. import paths

Point = Tuple[float, float]
Polygon = List[Point]

_FOOTPRINT_VERSION = "20241229"
_MAX_PIXELS = 16_000_000
_MAX_RUNS = 100_000

_TOKEN_RE = re.compile(r"([MmZzLlHhVvCcSsQqTtAa])|([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")
_ARC_FLAG_RE = re.compile(r"[\s,]*([01])")
_ARC_ARG_COUNT = 7
_ARC_FLAG_POSITIONS = (3, 4)
_SVG_NS = re.compile(r"\{[^}]+\}")


def _tokenize_path(d: str) -> List[str]:
    tokens: List[str] = []
    in_arc = False
    arg_index = 0
    pos = 0
    while True:
        if in_arc and arg_index % _ARC_ARG_COUNT in _ARC_FLAG_POSITIONS:
            flag = _ARC_FLAG_RE.match(d, pos)
            if not flag:
                raise ValueError(
                    f"Invalid SVG path: expected arc flag 0 or 1 at {d[pos:pos + 20]!r}"
                )
            tokens.append(flag.group(1))
            arg_index += 1
            pos = flag.end()
            continue
        match = _TOKEN_RE.search(d, pos)
        if not match:
            return tokens
        tokens.append(match.group())
        pos = match.end()
        if match.group(1):
            in_arc = match.group(1) in "Aa"
            arg_index = 0
        else:
            arg_index += 1


def _parse_path_tokens(tokens: List[str]) -> List[Polygon]:
    polygons: List[Polygon] = []
    current: Polygon = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    last_ctrl: Optional[Point] = None
    last_cmd = ""
    i = 0
    cmd = "M"

    def consume(n: int) -> List[float]:
        nonlocal i
        vals = [float(tokens[i + k]) for k in range(n)]
        i += n
        return vals

    def cubic_bezier_points(p0: Point, p1: Point, p2: Point, p3: Point, steps: int = 16) -> List[Point]:
        pts = []
        for k in range(1, steps + 1):
            t = k / steps
            mt = 1 - t
            pts.append(
                (
                    mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0],
                    mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1],
                )
            )
        return pts

    def quad_bezier_points(p0: Point, p1: Point, p2: Point, steps: int = 12) -> List[Point]:
        pts = []
        for k in range(1, steps + 1):
            t = k / steps
            mt = 1 - t
            pts.append(
                (
                    mt**2 * p0[0] + 2 * mt * t * p1[0] + t**2 * p2[0],
                    mt**2 * p0[1] + 2 * mt * t * p1[1] + t**2 * p2[1],
                )
            )
        return pts

    def arc_points(
        x1: float, y1: float, rx: float, ry: float, phi_deg: float,
        large_arc: int, sweep: int, x2: float, y2: float, steps: int = 20,
    ) -> List[Point]:
        if rx == 0 or ry == 0:
            return [(x2, y2)]
        phi = math.radians(phi_deg)
        cos_phi, sin_phi = math.cos(phi), math.sin(phi)
        dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
        x1p = cos_phi * dx + sin_phi * dy
        y1p = -sin_phi * dx + cos_phi * dy
        rx, ry = abs(rx), abs(ry)
        lam = (x1p / rx) ** 2 + (y1p / ry) ** 2
        if lam > 1:
            lam = math.sqrt(lam)
            rx *= lam
            ry *= lam
        num = max(0.0, (rx * ry) ** 2 - (rx * y1p) ** 2 - (ry * x1p) ** 2)
        den = (rx * y1p) ** 2 + (ry * x1p) ** 2
        sq = math.sqrt(num / den) if den != 0 else 0
        if large_arc == sweep:
            sq = -sq
        cxp = sq * rx * y1p / ry
        cyp = -sq * ry * x1p / rx
        cx_ = cos_phi * cxp - sin_phi * cyp + (x1 + x2) / 2
        cy_ = sin_phi * cxp + cos_phi * cyp + (y1 + y2) / 2

        def angle(ux: float, uy: float, vx: float, vy: float) -> float:
            denom = math.hypot(ux, uy) * math.hypot(vx, vy)
            a = math.acos(max(-1.0, min(1.0, (ux * vx + uy * vy) / denom))) if denom else 0.0
            return -a if (ux * vy - uy * vx < 0) else a

        theta1 = angle(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
        dtheta = angle((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
        if not sweep and dtheta > 0:
            dtheta -= 2 * math.pi
        elif sweep and dtheta < 0:
            dtheta += 2 * math.pi
        pts = []
        for k in range(1, steps + 1):
            ang = theta1 + (k / steps) * dtheta
            pts.append(
                (
                    cos_phi * rx * math.cos(ang) - sin_phi * ry * math.sin(ang) + cx_,
                    sin_phi * rx * math.cos(ang) + cos_phi * ry * math.sin(ang) + cy_,
                )
            )
        return pts

    while i < len(tokens):
        tok = tokens[i]
        if re.match(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$", tok):
            pass
        else:
            cmd = tok
            i += 1
        rel = cmd.islower()
        if cmd in ("M", "m"):
            x, y = consume(2)
            cx, cy = (cx + x, cy + y) if rel else (x, y)
            if current:
                polygons.append(current)
            current = [(cx, cy)]
            sx, sy = cx, cy
            cmd = "l" if rel else "L"
        elif cmd in ("L", "l"):
            x, y = consume(2)
            cx, cy = (cx + x, cy + y) if rel else (x, y)
            current.append((cx, cy))
        elif cmd in ("H", "h"):
            x = float(tokens[i])
            i += 1
            cx = cx + x if rel else x
            current.append((cx, cy))
        elif cmd in ("V", "v"):
            y = float(tokens[i])
            i += 1
            cy = cy + y if rel else y
            current.append((cx, cy))
        elif cmd in ("Z", "z"):
            current.append((sx, sy))
            polygons.append(current)
            current = []
            cx, cy = sx, sy
        elif cmd in ("C", "c"):
            x1, y1, x2, y2, x, y = consume(6)
            if rel:
                x1, y1, x2, y2, x, y = x1 + cx, y1 + cy, x2 + cx, y2 + cy, x + cx, y + cy
            current.extend(cubic_bezier_points((cx, cy), (x1, y1), (x2, y2), (x, y)))
            last_ctrl = (x2, y2)
            cx, cy = x, y
        elif cmd in ("S", "s"):
            x2, y2, x, y = consume(4)
            if rel:
                x2, y2, x, y = x2 + cx, y2 + cy, x + cx, y + cy
            if last_ctrl and last_cmd in ("C", "c", "S", "s"):
                x1, y1 = 2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]
            else:
                x1, y1 = cx, cy
            current.extend(cubic_bezier_points((cx, cy), (x1, y1), (x2, y2), (x, y)))
            last_ctrl = (x2, y2)
            cx, cy = x, y
        elif cmd in ("Q", "q"):
            x1, y1, x, y = consume(4)
            if rel:
                x1, y1, x, y = x1 + cx, y1 + cy, x + cx, y + cy
            current.extend(quad_bezier_points((cx, cy), (x1, y1), (x, y)))
            last_ctrl = (x1, y1)
            cx, cy = x, y
        elif cmd in ("T", "t"):
            x, y = consume(2)
            if rel:
                x, y = x + cx, y + cy
            if last_ctrl and last_cmd in ("Q", "q", "T", "t"):
                x1, y1 = 2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]
            else:
                x1, y1 = cx, cy
            current.extend(quad_bezier_points((cx, cy), (x1, y1), (x, y)))
            last_ctrl = (x1, y1)
            cx, cy = x, y
        elif cmd in ("A", "a"):
            rx, ry, phi, large, sweep, x, y = consume(7)
            if rel:
                x, y = x + cx, y + cy
            current.extend(arc_points(cx, cy, rx, ry, phi, int(large), int(sweep), x, y))
            cx, cy = x, y
        else:
            i += 1
        last_cmd = cmd.upper()
    if current:
        polygons.append(current)
    return [p for p in polygons if len(p) >= 2]


def _identity() -> List[List[float]]:
    return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


def _mat_mul(a: List[List[float]], b: List[List[float]]) -> List[List[float]]:
    return [[sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3)] for r in range(3)]


def _parse_transform(transform_str: str) -> List[List[float]]:
    result = _identity()
    for m in re.finditer(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)", transform_str):
        func = m.group(1)
        args = [float(v) for v in re.split(r"[\s,]+", m.group(2).strip()) if v]
        mat = _identity()
        if func == "matrix" and len(args) == 6:
            a, b, c, d, e, f = args
            mat = [[a, c, e], [b, d, f], [0.0, 0.0, 1.0]]
        elif func == "translate":
            mat = [[1.0, 0.0, args[0]], [0.0, 1.0, args[1] if len(args) > 1 else 0.0], [0.0, 0.0, 1.0]]
        elif func == "scale":
            sx = args[0]
            sy = args[1] if len(args) > 1 else sx
            mat = [[sx, 0.0, 0.0], [0.0, sy, 0.0], [0.0, 0.0, 1.0]]
        elif func == "rotate":
            ang = math.radians(args[0])
            cos, sin = math.cos(ang), math.sin(ang)
            if len(args) == 3:
                cx_, cy_ = args[1], args[2]
                t1 = [[1.0, 0.0, cx_], [0.0, 1.0, cy_], [0.0, 0.0, 1.0]]
                r = [[cos, -sin, 0.0], [sin, cos, 0.0], [0.0, 0.0, 1.0]]
                t2 = [[1.0, 0.0, -cx_], [0.0, 1.0, -cy_], [0.0, 0.0, 1.0]]
                mat = _mat_mul(_mat_mul(t1, r), t2)
            else:
                mat = [[cos, -sin, 0.0], [sin, cos, 0.0], [0.0, 0.0, 1.0]]
        elif func == "skewX":
            mat = [[1.0, math.tan(math.radians(args[0])), 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        elif func == "skewY":
            mat = [[1.0, 0.0, 0.0], [math.tan(math.radians(args[0])), 1.0, 0.0], [0.0, 0.0, 1.0]]
        result = _mat_mul(result, mat)
    return result


def _apply_transform(pts: List[Point], mat: List[List[float]]) -> List[Point]:
    return [
        (mat[0][0] * x + mat[0][1] * y + mat[0][2], mat[1][0] * x + mat[1][1] * y + mat[1][2])
        for x, y in pts
    ]


def _tag(el: ET.Element) -> str:
    return _SVG_NS.sub("", el.tag)


def _get_attr(el: ET.Element, name: str, default: Optional[str] = None) -> Optional[str]:
    for key in el.attrib:
        if _SVG_NS.sub("", key) == name:
            return el.attrib[key]
    return default


def _extract_polygons_from_element(el: ET.Element, parent_mat: List[List[float]]) -> List[Polygon]:
    tag = _tag(el)
    if _get_attr(el, "display", "inline") == "none" or _get_attr(el, "visibility", "visible") == "hidden":
        return []
    transform_str = _get_attr(el, "transform", "")
    mat = _mat_mul(parent_mat, _parse_transform(transform_str)) if transform_str else parent_mat
    result: List[Polygon] = []
    if tag in ("g", "svg"):
        for child in el:
            result.extend(_extract_polygons_from_element(child, mat))
    elif tag == "path":
        d = _get_attr(el, "d", "")
        if d:
            for poly in _parse_path_tokens(_tokenize_path(d)):
                result.append(_apply_transform(poly, mat))
    elif tag == "rect":
        x = float(_get_attr(el, "x", "0") or 0)
        y = float(_get_attr(el, "y", "0") or 0)
        w = float(_get_attr(el, "width", "0") or 0)
        h = float(_get_attr(el, "height", "0") or 0)
        if w > 0 and h > 0:
            result.append(_apply_transform([(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)], mat))
    elif tag == "circle":
        cx_ = float(_get_attr(el, "cx", "0") or 0)
        cy_ = float(_get_attr(el, "cy", "0") or 0)
        r = float(_get_attr(el, "r", "0") or 0)
        if r > 0:
            steps = 36
            pts = [(cx_ + r * math.cos(2 * math.pi * k / steps), cy_ + r * math.sin(2 * math.pi * k / steps)) for k in range(steps + 1)]
            result.append(_apply_transform(pts, mat))
    elif tag == "ellipse":
        cx_ = float(_get_attr(el, "cx", "0") or 0)
        cy_ = float(_get_attr(el, "cy", "0") or 0)
        rx = float(_get_attr(el, "rx", "0") or 0)
        ry = float(_get_attr(el, "ry", "0") or 0)
        if rx > 0 and ry > 0:
            steps = 36
            pts = [(cx_ + rx * math.cos(2 * math.pi * k / steps), cy_ + ry * math.sin(2 * math.pi * k / steps)) for k in range(steps + 1)]
            result.append(_apply_transform(pts, mat))
    elif tag in ("polygon", "polyline"):
        points_str = _get_attr(el, "points", "")
        if points_str:
            nums = [float(v) for v in re.split(r"[\s,]+", points_str.strip()) if v]
            pts = [(nums[k], nums[k + 1]) for k in range(0, len(nums) - 1, 2)]
            if tag == "polygon" and pts:
                pts.append(pts[0])
            if pts:
                result.append(_apply_transform(pts, mat))
    elif tag == "line":
        x1 = float(_get_attr(el, "x1", "0") or 0)
        y1 = float(_get_attr(el, "y1", "0") or 0)
        x2 = float(_get_attr(el, "x2", "0") or 0)
        y2 = float(_get_attr(el, "y2", "0") or 0)
        result.append(_apply_transform([(x1, y1), (x2, y2)], mat))
    return result


def build_polygon(
    points: List[Point], layer: str, stroke_width: float, filled: bool, *, footprint: bool = False
) -> str:
    pts_lines: List[str] = []
    row: List[str] = []
    for i, (x, y) in enumerate(points):
        row.append(f"(xy {x:.6f} {y:.6f})")
        if len(row) == 4 or i == len(points) - 1:
            pts_lines.append("\t\t\t" + " ".join(row))
            row = []
    fill_str = "yes" if filled else "none"
    uid = str(uuid.uuid4())
    lines = (
        ["\t(fp_poly" if footprint else "\t(gr_poly", "\t\t(pts"]
        + pts_lines
        + [
            "\t\t)",
            "\t\t(stroke",
            f"\t\t\t(width {stroke_width:.4f})",
            "\t\t\t(type solid)",
            "\t\t)",
            f"\t\t(fill {fill_str})",
            f'\t\t(layer "{layer}")',
            f'\t\t(uuid "{uid}")',
            "\t)",
        ]
    )
    return "\n".join(lines)


def _mask(path: str | Path, threshold: int, invert: bool) -> Image.Image:
    with Image.open(path) as source:
        if source.width * source.height > _MAX_PIXELS:
            raise ValueError("Image exceeds 16 megapixels. Resize it before importing.")
        image = ImageOps.exif_transpose(source)

    ink = [255 if (value < threshold) != invert else 0 for value in range(256)]
    if image.mode in ("I", "I;16"):
        transparent = image.info.get("transparency")
        table = [0 if v == transparent else ink[v >> 8] for v in range(65536)]
        mask = image.convert("I").point(table, "L")
    else:
        rgba = image.convert("RGBA")
        alpha = rgba.getchannel("A")
        gray = Image.new("L", rgba.size, 0 if invert else 255)
        gray.paste(rgba.convert("L"), mask=alpha)
        mask = gray.point(ink)
        mask.paste(0, mask=alpha.point(lambda a: 255 if a == 0 else 0))
    box = mask.getbbox()
    if not box:
        raise ValueError("No foreground pixels. Adjust threshold or invert the image.")
    return mask.crop(box)


def _simplify(points: Polygon) -> Polygon:
    result = [points[0]]
    pending = [(0, len(points) - 1)]
    while pending:
        start, end = pending.pop()
        x, y = points[start]
        dx, dy = points[end][0] - x, points[end][1] - y
        farthest = 0.25 * math.hypot(dx, dy)
        split = None
        for i in range(start + 1, end):
            px, py = points[i]
            distance = abs(dx * (py - y) - dy * (px - x))
            if distance > farthest:
                split, farthest = i, distance
        if split is None:
            if len(result) >= 2:
                px, py = result[-2]
                if dx * (y - py) == dy * (x - px):
                    result.pop()
            result.append(points[end])
        else:
            if end - start > 256 and min(split - start, end - split) < (end - start) / 4:
                split = (start + end) // 2
            pending.extend([(split, end), (start, split)])
    return result


def _extend(edge: Polygon, x: int, y: int) -> None:
    old_x = edge[-1][0]
    if x == old_x:
        return
    if edge[-1][1] != y - 0.5:
        edge.append((old_x, y - 0.5))
    if abs(x - old_x) > 1:
        half = 0.5 if x > old_x else -0.5
        edge.extend([(old_x + half, y), (x - half, y)])
    edge.append((x, y + 0.5))


def _trace(mask: Image.Image) -> Iterator[Polygon]:
    data = mask.tobytes()
    active: Dict[Tuple[int, int], Tuple[Polygon, Polygon]] = {}
    count = 0
    for y in range(mask.height + 1):
        offset = y * mask.width
        row = data[offset : offset + mask.width]
        runs = []
        for match in re.finditer(b"\xff+", row):
            count += 1
            if count > _MAX_RUNS:
                raise ValueError("Image too complex. Resize it or reduce noise before importing.")
            runs.append(match.span())
        previous = list(active)
        current = {}
        j = 0
        for i, (left, right) in enumerate(runs):
            while j < len(previous) and previous[j][1] <= left:
                j += 1
            if (
                j < len(previous)
                and previous[j][0] < right
                and (j + 1 == len(previous) or previous[j + 1][0] >= right)
                and (i == 0 or runs[i - 1][1] <= previous[j][0])
                and (i + 1 == len(runs) or runs[i + 1][0] >= previous[j][1])
            ):
                a, b = active.pop(previous[j])
                _extend(a, left, y)
                _extend(b, right, y)
            else:
                a, b = [(left, y)], [(right, y)]
            current[left, right] = a, b
        for (left, right), (a, b) in active.items():
            a.append((left, y))
            b.append((right, y))
            yield _simplify(a) + _simplify(b)[::-1]
        active = current


def create_footprint_from_image(
    image_path: str,
    library_path: str,
    name: str,
    width_mm: float,
    threshold: int = 128,
    invert: bool = False,
    layer: str = "F.SilkS",
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Trace a raster image (PNG/JPEG/BMP/WebP) into a KiCad ``.kicad_mod`` artwork footprint."""
    if not isinstance(name, str) or not name.strip(" .") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
        raise ValueError("name must be a footprint name without path or reserved characters.")
    if not 0 < width_mm <= 2000:
        raise ValueError("width_mm must be positive and at most 2000 mm.")
    if not 0 <= int(threshold) <= 255:
        raise ValueError("threshold must be an integer from 0 to 255.")
    if layer not in ("F.SilkS", "B.SilkS", "F.Cu", "B.Cu"):
        raise ValueError("layer must be F.SilkS, B.SilkS, F.Cu or B.Cu.")

    library = paths.normalize_path(library_path)
    if library.suffix.lower() != ".pretty":
        library = library.with_name(library.name + ".pretty")
    out_path = library / f"{name}.kicad_mod"
    if out_path.exists() and not overwrite:
        raise ValueError(f"Footprint already exists: {out_path}. Use overwrite=True to replace.")

    mask = _mask(paths.normalize_path(image_path), int(threshold), bool(invert))
    if layer in ("B.SilkS", "B.Cu"):
        mask = ImageOps.mirror(mask)
    scale = width_mm / mask.width
    height_mm = scale * mask.height
    if scale < 0.000002 or height_mm > 2000:
        raise ValueError("Scaled artwork exceeds KiCad's coordinate range or resolution.")

    lines = [
        f'(footprint "{name}"',
        f"  (version {_FOOTPRINT_VERSION})",
        '  (generator "kicad-mcp")',
        '  (layer "F.Cu")',
        "  (attr board_only exclude_from_pos_files exclude_from_bom)",
        '  (property "Reference" "G***" (at 0 0) (layer "F.SilkS") (hide yes))',
        f'  (property "Value" "{name}" (at 0 0) (layer "F.Fab") (hide yes))',
    ]
    polygons = 0
    for outline in _trace(mask):
        pts = [((x - mask.width / 2) * scale, (y - mask.height / 2) * scale) for x, y in outline]
        lines.append(build_polygon(pts, layer, 0.0, True, footprint=True))
        polygons += 1
    lines.append(")")
    content = "\n".join(lines) + "\n"
    paths.atomic_write_text(out_path, content)
    return {
        "ok": True,
        "path": str(out_path),
        "name": name,
        "width_mm": round(width_mm, 4),
        "height_mm": round(height_mm, 4),
        "layer": layer,
        "polygon_count": polygons,
    }


def import_svg_to_pcb(
    pcb_path: str,
    svg_path: str,
    x_mm: float,
    y_mm: float,
    width_mm: float,
    layer: str = "F.SilkS",
    stroke_width: float = 0.0,
    filled: bool = True,
) -> Dict[str, Any]:
    """Import an SVG file as graphic polygons (``gr_poly``) into a ``.kicad_pcb``."""
    pcb = paths.normalize_path(pcb_path)
    svg = paths.normalize_path(svg_path)
    if not pcb.is_file():
        raise FileNotFoundError(f"PCB file not found: {pcb}")
    if not svg.is_file():
        raise FileNotFoundError(f"SVG file not found: {svg}")

    root = ET.parse(svg).getroot()
    polygons = _extract_polygons_from_element(root, _identity())
    if not polygons:
        raise ValueError("No drawable shapes found in SVG")
    all_x = [p[0] for poly in polygons for p in poly]
    all_y = [p[1] for poly in polygons for p in poly]
    bx_min, by_min, bx_max, by_max = min(all_x), min(all_y), max(all_x), max(all_y)
    poly_w = bx_max - bx_min
    poly_h = by_max - by_min
    if poly_w <= 0:
        raise ValueError("SVG shapes have zero width")
    scale = width_mm / poly_w
    height_mm = poly_h * scale
    gr_lines = []
    for poly in polygons:
        if len(poly) < 2:
            continue
        pts = [(x_mm + (px - bx_min) * scale, y_mm + (py - by_min) * scale) for px, py in poly]
        gr_lines.append(build_polygon(pts, layer, stroke_width, filled, footprint=False))
    if not gr_lines:
        raise ValueError("No valid polygons after scaling")

    pcb_content = pcb.read_text(encoding="utf-8")
    last_paren = pcb_content.rfind(")")
    if last_paren == -1:
        raise ValueError("PCB file format error: no closing parenthesis found")
    backup_path = paths.backup_file(pcb)
    new_content = pcb_content[:last_paren] + "\n" + "\n".join(gr_lines) + "\n" + pcb_content[last_paren:]
    paths.atomic_write_text(pcb, new_content)
    return {
        "ok": True,
        "pcb_path": str(pcb),
        "backup": backup_path,
        "polygon_count": len(gr_lines),
        "logo_width_mm": round(width_mm, 4),
        "logo_height_mm": round(height_mm, 4),
        "position": {"x": x_mm, "y": y_mm},
        "layer": layer,
    }
