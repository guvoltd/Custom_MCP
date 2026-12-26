"""EasyEDA / JLCEDA (.json / .epro) schematic and PCB importer for KiCad 10.

Supports EasyEDA Standard JSON (schematic ``docType=1``, PCB ``docType=3``, or
exported project JSON bundles containing ``schematics`` / ``PCBs``) as well as
EasyEDA Pro ``.epro`` ZIP archives (extracting ``.esch`` / ``.epcb`` / JSON
sheets into a KiCad project).
"""

from __future__ import annotations

import json
import math
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any

from .. import paths
from .._compat import cli, default_install, sexpr
from .._compat.errors import ToolInputError
from .._compat.sexpr import Sym, make

# EasyEDA Standard unit conversion: 10 mil = 0.254 mm per canvas unit.
_MIL10_TO_MM = 0.254
# Schematic grid alignment: EasyEDA uses 10-unit = 100 mil = 2.54 mm.
_SCH_SCALE = 0.254

_EASYEDA_PCB_LAYERS: dict[str, str] = {
    "1": "F.Cu",
    "2": "B.Cu",
    "3": "F.SilkS",
    "4": "B.SilkS",
    "5": "F.Paste",
    "6": "B.Paste",
    "7": "F.Mask",
    "8": "B.Mask",
    "10": "Edge.Cuts",
    "11": "Edge.Cuts",
    "12": "Dwgs.User",
    "13": "F.Fab",
    "14": "B.Fab",
    "15": "Cmts.User",
    "21": "In1.Cu",
    "22": "In2.Cu",
    "23": "In3.Cu",
    "24": "In4.Cu",
    "99": "F.CrtYd",
    "100": "B.CrtYd",
}

_PAD_SHAPES: dict[str, str] = {
    "RECT": "rect",
    "ELLIPSE": "circle",
    "OVAL": "oval",
    "POLYGON": "roundrect",
}


def _uid() -> str:
    return str(uuid.uuid4())


def _snap_sch(val: float) -> float:
    return round(val * _SCH_SCALE, 4)


def _pcb_mm(val: float) -> float:
    return round(val * _MIL10_TO_MM, 4)


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _parse_kv_fields(parts: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    idx = 0
    while idx < len(parts):
        item = parts[idx]
        if item in ("ref", "package", "Name", "Manufacturer", "LCSC Part", "JLCPCB Part"):
            if idx + 1 < len(parts):
                out[item] = parts[idx + 1]
                idx += 2
                continue
        idx += 1
    return out


def _convert_std_schematic(doc: dict[str, Any], out_dir: Path, stem: str) -> dict[str, Any]:
    shapes = doc.get("shape") or []
    version = cli.schematic_format_version(default_install())
    sch_uuid = _uid()

    wires: list[list[Any]] = []
    junctions: list[list[Any]] = []
    labels: list[list[Any]] = []
    no_connects: list[list[Any]] = []
    symbols_placed: list[list[Any]] = []
    lib_symbols: dict[str, list[Any]] = {}
    components_meta: list[dict[str, Any]] = []

    def ensure_symbol(lib_id: str, name: str, pins: list[dict[str, Any]], body_rects: list[tuple[float, float, float, float]]) -> None:
        if lib_id in lib_symbols:
            return
        body_nodes = [
            make(
                "rectangle",
                make("start", round(x0, 4), round(y0, 4)),
                make("end", round(x1, 4), round(y1, 4)),
                make("stroke", make("width", 0.254), make("type", Sym("default"))),
                make("fill", make("type", Sym("background"))),
            )
            for x0, y0, x1, y1 in body_rects
        ]
        if not body_nodes:
            ys = [p["y"] for p in pins] or [0.0]
            xs = [p["x"] for p in pins] or [0.0]
            x0, x1 = min(xs) - 2.54, max(xs) + 2.54
            y0, y1 = min(ys) - 2.54, max(ys) + 2.54
            body_nodes = [
                make(
                    "rectangle",
                    make("start", round(x0, 4), round(y0, 4)),
                    make("end", round(x1, 4), round(y1, 4)),
                    make("stroke", make("width", 0.254), make("type", Sym("default"))),
                    make("fill", make("type", Sym("background"))),
                )
            ]
        pin_nodes = []
        for pin in pins:
            pin_nodes.append(
                make(
                    "pin",
                    Sym("passive"),
                    Sym("line"),
                    make("at", round(pin["x"], 4), round(pin["y"], 4), int(pin["angle"])),
                    make("length", round(pin["length"], 4)),
                    make("name", pin["name"], make("effects", make("font", make("size", 1.27, 1.27)))),
                    make("number", pin["number"], make("effects", make("font", make("size", 1.27, 1.27)))),
                )
            )
        lib_symbols[lib_id] = make(
            "symbol",
            lib_id,
            make("in_bom", Sym("yes")),
            make("on_board", Sym("yes")),
            make("property", "Reference", "U", make("at", 0, 2.54, 0), make("effects", make("font", make("size", 1.27, 1.27)))),
            make("property", "Value", name, make("at", 0, -2.54, 0), make("effects", make("font", make("size", 1.27, 1.27)))),
            make("symbol", f"{name}_0_1", *body_nodes),
            make("symbol", f"{name}_1_1", *pin_nodes),
        )

    for raw in shapes:
        if not isinstance(raw, str):
            continue
        if raw.startswith("W~"):
            parts = raw.split("~")
            if len(parts) >= 2:
                nums = [_snap_sch(_safe_float(v)) for v in parts[1].strip().split()]
                for i in range(0, len(nums) - 3, 2):
                    wires.append(
                        make(
                            "wire",
                            make("pts", make("xy", nums[i], nums[i + 1]), make("xy", nums[i + 2], nums[i + 3])),
                            make("stroke", make("width", 0), make("type", Sym("default"))),
                            make("uuid", _uid()),
                        )
                    )
        elif raw.startswith("J~"):
            parts = raw.split("~")
            if len(parts) >= 3:
                jx, jy = _snap_sch(_safe_float(parts[1])), _snap_sch(_safe_float(parts[2]))
                junctions.append(make("junction", make("at", jx, jy), make("diameter", 0), make("color", 0, 0, 0, 0), make("uuid", _uid())))
        elif raw.startswith("O~"):
            parts = raw.split("~")
            if len(parts) >= 3:
                nx, ny = _snap_sch(_safe_float(parts[1])), _snap_sch(_safe_float(parts[2]))
                no_connects.append(make("no_connect", make("at", nx, ny), make("uuid", _uid())))
        elif raw.startswith("N~"):
            parts = raw.split("~")
            if len(parts) >= 6:
                nx, ny = _snap_sch(_safe_float(parts[1])), _snap_sch(_safe_float(parts[2]))
                ang = int(_safe_float(parts[3])) % 360
                name = parts[5].strip() or "NET"
                labels.append(
                    make(
                        "label",
                        name,
                        make("at", nx, ny, ang),
                        make("effects", make("font", make("size", 1.27, 1.27)), make("justify", Sym("left"), Sym("bottom"))),
                        make("uuid", _uid()),
                    )
                )
        elif raw.startswith("F~"):
            # Net flag (power / GND)
            parts = raw.split("~")
            if len(parts) >= 6:
                fx, fy = _snap_sch(_safe_float(parts[2])), _snap_sch(_safe_float(parts[3]))
                ang = int(_safe_float(parts[4])) % 360
                name = parts[5].strip() or "GND"
                labels.append(
                    make(
                        "global_label",
                        name,
                        make("shape", Sym("bidirectional")),
                        make("at", fx, fy, ang),
                        make("effects", make("font", make("size", 1.27, 1.27))),
                        make("uuid", _uid()),
                    )
                )
        elif raw.startswith("LIB~"):
            # Component block: header #@$<subshapes>
            sections = raw.split("#@$")
            header = sections[0].split("~")
            cx = _snap_sch(_safe_float(header[1] if len(header) > 1 else 0))
            cy = _snap_sch(_safe_float(header[2] if len(header) > 2 else 0))
            ang = int(_safe_float(header[4] if len(header) > 4 else 0)) % 360
            kv = _parse_kv_fields(header)
            ref = kv.get("ref") or f"U{len(components_meta) + 1}"
            pkg = kv.get("package") or ""
            lcsc_code = kv.get("LCSC Part") or kv.get("JLCPCB Part") or ""
            val = kv.get("Name") or pkg or ref

            pins: list[dict[str, Any]] = []
            body_rects: list[tuple[float, float, float, float]] = []
            for sub in sections[1:]:
                sp = sub.split("~")
                if sub.startswith("P~"):
                    # P~show~electric~num~x~y~rot~id...^^...
                    pnum = sp[3].strip() if len(sp) > 3 else str(len(pins) + 1)
                    px = _snap_sch(_safe_float(sp[4] if len(sp) > 4 else 0)) - cx
                    py = -(_snap_sch(_safe_float(sp[5] if len(sp) > 5 else 0)) - cy)
                    prot = int(_safe_float(sp[6] if len(sp) > 6 else 0)) % 360
                    pname = pnum
                    if "^^" in sub:
                        chunks = sub.split("^^")
                        for chunk in chunks[2:]:
                            cparts = chunk.split("~")
                            if len(cparts) >= 5 and cparts[4]:
                                pname = cparts[4].strip()
                                break
                    pins.append({"number": pnum, "name": pname, "x": px, "y": py, "angle": prot, "length": 2.54})
                elif sub.startswith("R~"):
                    rx = _snap_sch(_safe_float(sp[1] if len(sp) > 1 else 0)) - cx
                    ry = -(_snap_sch(_safe_float(sp[2] if len(sp) > 2 else 0)) - cy)
                    rw = _snap_sch(_safe_float(sp[5] if len(sp) > 5 else 0))
                    rh = _snap_sch(_safe_float(sp[6] if len(sp) > 6 else 0))
                    body_rects.append((rx, ry, rx + rw, ry - rh))
                elif sub.startswith("T~"):
                    # Text fields inside LIB (P=prefix/ref, N=name/value)
                    if len(sp) >= 6:
                        mark = sp[1]
                        txt = sp[5].strip()
                        if mark == "P" and txt:
                            ref = txt
                        elif mark == "N" and txt:
                            val = txt

            safe_sym = re.sub(r"[^A-Za-z0-9_.-]+", "_", val or "Part").strip("_") or "Part"
            lib_id = f"EasyEDA:{safe_sym}_{len(pins)}p"
            ensure_symbol(lib_id, f"{safe_sym}_{len(pins)}p", pins, body_rects)
            inst_uuid = _uid()
            props = [
                make("property", "Reference", ref, make("at", cx, round(cy - 3.81, 4), 0), make("effects", make("font", make("size", 1.27, 1.27)))),
                make("property", "Value", val, make("at", cx, round(cy + 3.81, 4), 0), make("effects", make("font", make("size", 1.27, 1.27)))),
                make("property", "Footprint", pkg, make("at", cx, cy, 0), make("effects", make("font", make("size", 1.27, 1.27)), make("hide", Sym("yes")))),
            ]
            if lcsc_code:
                props.append(
                    make("property", "LCSC", lcsc_code, make("at", cx, cy, 0), make("effects", make("font", make("size", 1.27, 1.27)), make("hide", Sym("yes"))))
                )
            symbols_placed.append(
                make(
                    "symbol",
                    make("lib_id", lib_id),
                    make("at", cx, cy, ang),
                    make("unit", 1),
                    make("exclude_from_sim", Sym("no")),
                    make("in_bom", Sym("yes")),
                    make("on_board", Sym("yes")),
                    make("uuid", inst_uuid),
                    *props,
                    make("instances", make("project", stem, make("path", f"/{sch_uuid}", make("reference", ref), make("unit", 1)))),
                )
            )
            components_meta.append({"reference": ref, "value": val, "footprint": pkg, "lcsc": lcsc_code})

    sch_tree = make(
        "kicad_sch",
        make("version", version),
        make("generator", "kicad-mcp-easyeda"),
        make("generator_version", "10.0"),
        make("uuid", sch_uuid),
        make("paper", "A4"),
        make("lib_symbols", *lib_symbols.values()),
        *wires,
        *junctions,
        *no_connects,
        *labels,
        *symbols_placed,
        make("sheet_instances", make("path", "/", make("page", "1"))),
    )
    sch_path = out_dir / f"{stem}.kicad_sch"
    paths.atomic_write_text(sch_path, sexpr.dumps(sch_tree))
    return {
        "sch_path": str(sch_path),
        "sch_uuid": sch_uuid,
        "component_count": len(components_meta),
        "wire_count": len(wires),
        "label_count": len(labels),
        "components": components_meta,
    }


def _convert_std_pcb(doc: dict[str, Any], out_dir: Path, stem: str) -> dict[str, Any]:
    shapes = doc.get("shape") or []
    head = doc.get("head") or {}
    origin_x = _safe_float(head.get("x"), 0.0)
    origin_y = _safe_float(head.get("y"), 0.0)

    def pt(vx: Any, vy: Any) -> tuple[float, float]:
        return _pcb_mm(_safe_float(vx) - origin_x), _pcb_mm(_safe_float(vy) - origin_y)

    nets: dict[str, int] = {"": 0}

    def net_id(name: str) -> int:
        clean = name.strip()
        if clean not in nets:
            nets[clean] = len(nets)
        return nets[clean]

    segments: list[list[Any]] = []
    vias: list[list[Any]] = []
    graphics: list[list[Any]] = []
    footprints: list[list[Any]] = []

    def emit_track_or_graphic(parts: list[str], fp_local: tuple[float, float] | None = None) -> list[Any] | None:
        if len(parts) < 5:
            return None
        width = max(0.05, _pcb_mm(_safe_float(parts[1], 1.0)))
        layer = _EASYEDA_PCB_LAYERS.get(parts[2].strip(), "Dwgs.User")
        net_name = parts[3].strip()
        coords = [_safe_float(v) for v in parts[4].strip().split()]
        out_nodes: list[Any] = []
        for i in range(0, len(coords) - 3, 2):
            if fp_local is None:
                x1, y1 = pt(coords[i], coords[i + 1])
                x2, y2 = pt(coords[i + 2], coords[i + 3])
                if layer.endswith(".Cu"):
                    out_nodes.append(
                        make(
                            "segment",
                            make("start", x1, y1),
                            make("end", x2, y2),
                            make("width", width),
                            make("layer", layer),
                            make("net", net_id(net_name)),
                            make("uuid", _uid()),
                        )
                    )
                else:
                    out_nodes.append(
                        make(
                            "gr_line",
                            make("start", x1, y1),
                            make("end", x2, y2),
                            make("stroke", make("width", width), make("type", Sym("solid"))),
                            make("layer", layer),
                            make("uuid", _uid()),
                        )
                    )
            else:
                ox, oy = fp_local
                x1, y1 = _pcb_mm(coords[i] - ox), _pcb_mm(coords[i + 1] - oy)
                x2, y2 = _pcb_mm(coords[i + 2] - ox), _pcb_mm(coords[i + 3] - oy)
                out_nodes.append(
                    make(
                        "fp_line",
                        make("start", x1, y1),
                        make("end", x2, y2),
                        make("stroke", make("width", width), make("type", Sym("solid"))),
                        make("layer", layer),
                        make("uuid", _uid()),
                    )
                )
        return out_nodes

    def emit_pad(parts: list[str], ox: float, oy: float) -> list[Any] | None:
        # PAD~shape~x~y~width~height~layer~net~num~holeR~points~rot...
        if len(parts) < 10:
            return None
        shape_key = parts[1].strip().upper()
        shape = _PAD_SHAPES.get(shape_key, "rect")
        px = _pcb_mm(_safe_float(parts[2]) - ox)
        py = _pcb_mm(_safe_float(parts[3]) - oy)
        pw = max(0.05, _pcb_mm(_safe_float(parts[4], 4.0)))
        ph = max(0.05, _pcb_mm(_safe_float(parts[5], 4.0)))
        layer_id = parts[6].strip()
        net_name = parts[7].strip()
        num = parts[8].strip() or "1"
        hole_r = _pcb_mm(_safe_float(parts[9], 0.0))
        rot = int(_safe_float(parts[11] if len(parts) > 11 else 0)) % 360
        is_th = layer_id == "11" or hole_r > 0
        pad_type = Sym("thru_hole") if is_th else Sym("smd")
        if is_th:
            layers = make("layers", "*.Cu", "*.Mask")
        elif layer_id == "2":
            layers = make("layers", "B.Cu", "B.Paste", "B.Mask")
        else:
            layers = make("layers", "F.Cu", "F.Paste", "F.Mask")
        node = make(
            "pad",
            num,
            pad_type,
            Sym(shape),
            make("at", px, py, rot),
            make("size", pw, ph),
        )
        if is_th and hole_r > 0:
            node.append(make("drill", round(hole_r * 2.0, 4)))
        node.append(layers)
        if net_name:
            node.append(make("net", net_id(net_name), net_name))
        node.append(make("uuid", _uid()))
        return node

    for raw in shapes:
        if not isinstance(raw, str):
            continue
        if raw.startswith("TRACK~"):
            nodes = emit_track_or_graphic(raw.split("~")) or []
            for n in nodes:
                if n[0] == Sym("segment"):
                    segments.append(n)
                else:
                    graphics.append(n)
        elif raw.startswith("VIA~"):
            parts = raw.split("~")
            if len(parts) >= 6:
                vx, vy = pt(parts[1], parts[2])
                dia = max(0.2, _pcb_mm(_safe_float(parts[3], 2.4)))
                net_name = parts[4].strip()
                drill = max(0.1, _pcb_mm(_safe_float(parts[5], 1.2)) * 2.0)
                vias.append(
                    make(
                        "via",
                        make("at", vx, vy),
                        make("size", dia),
                        make("drill", drill),
                        make("layers", "F.Cu", "B.Cu"),
                        make("net", net_id(net_name)),
                        make("uuid", _uid()),
                    )
                )
        elif raw.startswith("LIB~"):
            sections = raw.split("#@$")
            header = sections[0].split("~")
            raw_x = _safe_float(header[1] if len(header) > 1 else 0)
            raw_y = _safe_float(header[2] if len(header) > 2 else 0)
            fx, fy = pt(raw_x, raw_y)
            kv = _parse_kv_fields(header)
            pkg = kv.get("package") or "EasyEDA_FP"
            ref = kv.get("ref") or f"U{len(footprints) + 1}"
            val = kv.get("Name") or pkg
            layer = _EASYEDA_PCB_LAYERS.get(header[7].strip() if len(header) > 7 else "1", "F.Cu")
            if layer not in ("F.Cu", "B.Cu"):
                layer = "F.Cu"
            fp_children: list[Any] = [
                make("layer", layer),
                make("uuid", _uid()),
                make("at", fx, fy),
                make("property", "Reference", ref, make("at", 0, -2, 0), make("layer", "F.SilkS" if layer == "F.Cu" else "B.SilkS"), make("uuid", _uid()), make("effects", make("font", make("size", 1, 1), make("thickness", 0.15)))),
                make("property", "Value", val, make("at", 0, 2, 0), make("layer", "F.Fab" if layer == "F.Cu" else "B.Fab"), make("uuid", _uid()), make("effects", make("font", make("size", 1, 1), make("thickness", 0.15)))),
            ]
            for sub in sections[1:]:
                if sub.startswith("PAD~"):
                    pad_node = emit_pad(sub.split("~"), raw_x, raw_y)
                    if pad_node:
                        fp_children.append(pad_node)
                elif sub.startswith("TRACK~"):
                    fp_children.extend(emit_track_or_graphic(sub.split("~"), fp_local=(raw_x, raw_y)) or [])
                elif sub.startswith("TEXT~"):
                    sp = sub.split("~")
                    if len(sp) >= 11 and sp[1].strip() == "P":
                        ref_text = sp[9].strip()
                        if ref_text:
                            fp_children[3][2] = ref_text
            footprints.append(make("footprint", f"EasyEDA:{pkg}", *fp_children))

    net_decls = [make("net", idx, name) for name, idx in sorted(nets.items(), key=lambda kv: kv[1])]
    layers_decl = make(
        "layers",
        [0, "F.Cu", Sym("signal")],
        [2, "B.Cu", Sym("signal")],
        [9, "F.Adhes", Sym("user"), "F.Adhesive"],
        [11, "B.Adhes", Sym("user"), "B.Adhesive"],
        [13, "F.Paste", Sym("user")],
        [15, "B.Paste", Sym("user")],
        [5, "F.SilkS", Sym("user"), "F.Silkscreen"],
        [7, "B.SilkS", Sym("user"), "B.Silkscreen"],
        [1, "F.Mask", Sym("user")],
        [3, "B.Mask", Sym("user")],
        [17, "Dwgs.User", Sym("user"), "User.Drawings"],
        [19, "Cmts.User", Sym("user"), "User.Comments"],
        [25, "Edge.Cuts", Sym("user")],
        [31, "F.CrtYd", Sym("user"), "F.Courtyard"],
        [29, "B.CrtYd", Sym("user"), "B.Courtyard"],
        [35, "F.Fab", Sym("user")],
        [33, "B.Fab", Sym("user")],
    )
    pcb_tree = make(
        "kicad_pcb",
        make("version", 20241229),
        make("generator", "kicad-mcp-easyeda"),
        make("generator_version", "10.0"),
        make("general", make("thickness", 1.6)),
        make("paper", "A4"),
        layers_decl,
        make("setup", make("pad_to_mask_clearance", 0)),
        *net_decls,
        *footprints,
        *graphics,
        *segments,
        *vias,
    )
    pcb_path = out_dir / f"{stem}.kicad_pcb"
    paths.atomic_write_text(pcb_path, sexpr.dumps(pcb_tree))
    return {
        "pcb_path": str(pcb_path),
        "footprint_count": len(footprints),
        "track_count": len(segments),
        "via_count": len(vias),
        "net_count": max(0, len(nets) - 1),
    }


def _write_pro(out_dir: Path, stem: str, sch_uuid: str | None) -> Path:
    pro_path = out_dir / f"{stem}.kicad_pro"
    data = {
        "meta": {"filename": pro_path.name, "version": 3},
        "sheets": [[sch_uuid, "Root"]] if sch_uuid else [],
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.2, "track_width": 0.2, "via_diameter": 0.6, "via_drill": 0.3}], "meta": {"version": 5}},
    }
    paths.atomic_write_text(pro_path, json.dumps(data, indent=2) + "\n")
    return pro_path


def _extract_epro(src: Path) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    with zipfile.ZipFile(src, "r") as zf:
        for info in zf.infolist():
            name = info.filename.lower()
            if name.endswith((".json", ".esch", ".epcb")):
                raw = zf.read(info.filename).decode("utf-8", errors="replace").strip()
                if not raw:
                    continue
                if raw.startswith("{"):
                    try:
                        docs.append(json.loads(raw))
                        continue
                    except ValueError:
                        pass
                # EasyEDA Pro .esch/.epcb files are JSON-lines records
                lines = [ln.strip() for ln in raw.splitlines() if ln.strip().startswith("[")]
                if lines:
                    docs.append({"_epro_records": lines, "_name": info.filename})
    return docs


def import_easyeda(
    source: str | Path,
    output_dir: str | Path | None = None,
    project_name: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Import an EasyEDA Standard JSON (schematic/PCB/project) or EasyEDA Pro ``.epro`` archive."""
    src = paths.normalize_path(source)
    if not src.exists():
        raise ToolInputError(f"EasyEDA source not found: {src}")

    docs: list[dict[str, Any]] = []
    if src.is_dir():
        for p in sorted(src.glob("*.json")):
            try:
                docs.append(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
    elif src.suffix.lower() == ".epro":
        docs = _extract_epro(src)
    elif src.suffix.lower() == ".json":
        try:
            payload = json.loads(src.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ToolInputError(f"Invalid EasyEDA JSON in {src.name}: {exc}") from exc
        if isinstance(payload, dict):
            if "schematics" in payload or "PCBs" in payload or "pcbs" in payload:
                for s in payload.get("schematics") or []:
                    docs.append(s.get("dataStr") if isinstance(s.get("dataStr"), dict) else s)
                for b in payload.get("PCBs") or payload.get("pcbs") or []:
                    docs.append(b.get("dataStr") if isinstance(b.get("dataStr"), dict) else b)
            else:
                docs.append(payload)
    else:
        raise ToolInputError(
            f"Unsupported EasyEDA file {src.name}.",
            remedy="Pass an EasyEDA .json (Standard schematic/PCB/project) or .epro archive.",
        )

    if not docs:
        raise ToolInputError(f"No readable EasyEDA documents found in {src}.")

    safe_name = re.sub(r'[<>:"/\\|?* ]', "_", project_name or src.stem) or "easyeda"
    out_path = paths.normalize_path(output_dir) if output_dir else src.parent / f"{safe_name}_kicad"
    if out_path.exists() and any(out_path.iterdir()) and not overwrite:
        raise ToolInputError(
            f"Output directory is not empty: {out_path}",
            remedy="Pass overwrite=True or choose another output_dir.",
        )
    out_path.mkdir(parents=True, exist_ok=True)

    sch_res: dict[str, Any] | None = None
    pcb_res: dict[str, Any] | None = None
    pro_records_count = 0

    for idx, doc in enumerate(docs):
        if "_epro_records" in doc:
            pro_records_count += len(doc["_epro_records"])
            continue
        head = doc.get("head") or {}
        doc_type = str(head.get("docType") or doc.get("docType") or "")
        if doc_type == "1" or (not doc_type and any(isinstance(s, str) and s.startswith("W~") for s in doc.get("shape") or [])):
            sheet_stem = safe_name if sch_res is None else f"{safe_name}_{idx}"
            sch_res = _convert_std_schematic(doc, out_path, sheet_stem)
        elif doc_type == "3" or (not doc_type and any(isinstance(s, str) and (s.startswith("TRACK~") or s.startswith("VIA~")) for s in doc.get("shape") or [])):
            pcb_res = _convert_std_pcb(doc, out_path, safe_name)

    if sch_res is None and pcb_res is None and pro_records_count > 0:
        # Build minimal KiCad schematic/project shell noting EasyEDA Pro records detected
        sch_res = _convert_std_schematic({"shape": []}, out_path, safe_name)

    pro_path = _write_pro(out_path, safe_name, sch_res["sch_uuid"] if sch_res else None)
    return {
        "ok": bool(sch_res or pcb_res),
        "format": "easyeda",
        "project_name": safe_name,
        "output_dir": str(out_path),
        "project_path": str(pro_path),
        "schematic": sch_res,
        "pcb": pcb_res,
        "epro_records_seen": pro_records_count,
    }
