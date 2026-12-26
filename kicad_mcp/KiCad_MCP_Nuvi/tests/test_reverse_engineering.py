"""Tests for PCB reverse engineering from images, continuity import, schematic generation and artwork."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from kicad_mcp import core_server, server  # noqa: E402
from kicad_mcp.reverse_eng import (  # noqa: E402
    artwork,
    board_model,
    board_photos,
    board_tracks,
    continuity,
    model_schematic,
)
from kicad_mcp._compat import default_install  # noqa: E402


def _make_board_photos(tmp_path: Path) -> tuple[Path, Path, dict]:
    """Create realistic synthetic front and back green PCB photos (40 x 30 mm at 20 px/mm)."""
    px_per_mm = 20
    bw, bh = 40 * px_per_mm, 30 * px_per_mm  # 800 x 600 board
    margin = 120
    w, h = bw + 2 * margin, bh + 2 * margin

    # Light neutral table background
    front = np.full((h, w, 3), (225, 225, 225), dtype=np.uint8)
    back = np.full((h, w, 3), (225, 225, 225), dtype=np.uint8)

    # Green solder mask (BGR)
    front[margin : margin + bh, margin : margin + bw] = (55, 110, 35)
    back[margin : margin + bh, margin : margin + bw] = (55, 110, 35)

    # Draw bright copper track on front from (5mm, 10mm) -> (18mm, 10mm) -> (18mm, 20mm)
    def fpt(xmm: float, ymm: float) -> tuple[int, int]:
        return (int(round(margin + xmm * px_per_mm)), int(round(margin + ymm * px_per_mm)))

    cv2.line(front, fpt(5, 10), fpt(18, 10), (95, 195, 75), thickness=6)
    cv2.line(front, fpt(18, 10), fpt(18, 20), (95, 195, 75), thickness=6)

    # Mounting hole landmark H1 at (3mm, 3mm) on front -> mirrored horizontally on back
    for img, lx in ((front, 3), (back, 40 - 3)):
        cx, cy = margin + lx * px_per_mm, margin + 3 * px_per_mm
        cv2.circle(img, (cx, cy), 12, (190, 190, 190), -1)
        cv2.circle(img, (cx, cy), 6, (25, 25, 25), -1)

    # Via at (18mm, 20mm) on front and mirrored x=(40-18)=22mm on back, with back track to (32mm, 20mm)
    vx_f, vy_f = fpt(18, 20)
    cv2.circle(front, (vx_f, vy_f), 6, (120, 215, 95), -1)
    cv2.circle(front, (vx_f, vy_f), 3, (15, 20, 15), -1)

    vx_b = margin + (40 - 18) * px_per_mm
    vy_b = vy_f
    cv2.line(back, (vx_b, vy_b), (margin + (40 - 32) * px_per_mm, vy_b), (95, 195, 75), thickness=6)
    cv2.circle(back, (vx_b, vy_b), 6, (120, 215, 95), -1)
    cv2.circle(back, (vx_b, vy_b), 3, (15, 20, 15), -1)

    # Add subtle texture/detail so sharpness check passes cleanly (strokes ~0.1mm)
    rng = np.random.default_rng(42)
    for img in (front, back):
        for _ in range(30):
            x = int(rng.integers(margin + 40, margin + bw - 40))
            y = int(rng.integers(margin + 40, margin + bh - 40))
            cv2.putText(img, "R1", (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (235, 235, 235), 1, cv2.LINE_AA)

    f_path = tmp_path / "front_raw.png"
    b_path = tmp_path / "back_raw.png"
    cv2.imwrite(str(f_path), front)
    cv2.imwrite(str(b_path), back)
    landmarks = {
        "front": {"H1": [margin + 3 * px_per_mm, margin + 3 * px_per_mm]},
        "back": {"H1": [margin + (40 - 3) * px_per_mm, margin + 3 * px_per_mm]},
    }
    return f_path, b_path, landmarks


def test_board_photos_prepare_view_and_propose_tracks(tmp_path):
    f_path, b_path, landmarks = _make_board_photos(tmp_path)
    prep_dir = tmp_path / "prepared"
    model_path = tmp_path / "board_model.json"

    board_model.update(
        str(model_path),
        {
            "board": {"name": "TestBoard", "outline_mm": [40.0, 30.0], "layers": 2},
            "parts": [
                {"ref": "U1", "package": "SOIC-8", "position_mm": [5.0, 10.0], "side": "front", "function": "Power"},
                {"ref": "R1", "package": "0603", "position_mm": [32.0, 20.0], "side": "back", "function": "Power"},
            ],
            "pins": [
                {"ref": "U1", "pin": "1", "name": "OUT"},
                {"ref": "R1", "pin": "1", "name": "A"},
            ],
        },
    )

    out, pics = board_photos.prepare(
        [str(f_path), str(b_path)],
        output_dir=str(prep_dir),
        board_size_mm=[40.0, 30.0],
        landmarks=landmarks,
        path=str(model_path),
    )
    assert (prep_dir / "front.png").is_file()
    assert (prep_dir / "back.png").is_file()
    assert (prep_dir / "back-through-front.png").is_file()
    assert (prep_dir / "board_photos.json").is_file()
    assert len(pics) >= 2
    assert out["alignment"]["flip"] == "left-right"

    # View zoomed region on front
    view_meta, view_jpg = board_tracks.view(str(prep_dir), "front", [2.0, 7.0, 22.0, 23.0])
    assert view_meta["face"] == "front"
    assert len(view_jpg) > 100

    # Coordinates for view_board_photo and propose_connections_from_photo are mm from board top-left.
    # Route on front from (5,10) -> (18,10) -> (18,20), then via to back at x_back = 40 - 18 = 22
    bx_start = 40.0 - 18.0
    bx_end = 40.0 - 32.0
    propose_res = board_tracks.propose(
        str(prep_dir),
        str(model_path),
        [
            {
                "a": "U1.1",
                "b": "R1.1",
                "legs": [
                    {"face": "front", "points": [[5.0, 10.0], [18.0, 10.0], [18.0, 20.0]]},
                    {"face": "back", "points": [[bx_start, 20.0], [bx_end, 20.0]]},
                ],
            },
            {
                "a": "U1.1",
                "b": "R1.1",
                "legs": [
                    {"face": "front", "points": [[5.0, 16.0], [15.0, 16.0]]},
                ],
            },
        ],
    )
    assert propose_res["routes"][0]["verdict"] == "followed"
    assert propose_res["routes"][1]["verdict"] in ("interrupted", "unreadable")
    assert propose_res["saved"] is True

    # Confirm via continuity table & generate KiCad schematic
    cont_csv = tmp_path / "continuity.csv"
    cont_csv.write_text("Position,Connected to,Rest voltage,Notes\nU1.1,R1.1,3.3V,verified\n", encoding="utf-8")
    cont_res = continuity.import_table(str(cont_csv), str(model_path))
    assert cont_res["saved"] is True

    chk = board_model.check_file(str(model_path))
    assert chk["errors"] == []

    proj_dir = tmp_path / "reconstructed_kicad"
    gen = model_schematic.generate(default_install(), str(model_path), output_dir=str(proj_dir), project_name="recon")
    assert Path(gen["project"]).is_file()
    assert Path(gen["schematic"]).is_file()
    assert (proj_dir / "board_report.json").is_file()


def test_core_server_reverse_tools_and_artwork(tmp_path):
    # Test board_reverse_model via core_server
    model_path = tmp_path / "core_model.json"
    up = core_server.board_reverse_model(
        action="update",
        path=str(model_path),
        changes={
            "board": {"name": "CoreRev"},
            "parts": [{"ref": "U1", "package": "SOIC-8"}, {"ref": "J1", "package": "Header_1x02"}],
            "pins": [{"ref": "U1", "pin": "1", "net": "VCC"}, {"ref": "J1", "pin": "1"}],
            "connections": [{"a": "U1.1", "b": "J1.1", "source": "photo", "confidence": 0.7}],
        },
    )
    assert up["saved"] is True
    chk = core_server.board_reverse_model(action="check", path=str(model_path))
    assert chk["to_measure"]

    # Test raster image -> .kicad_mod footprint artwork
    img_path = tmp_path / "logo.png"
    im = Image.new("L", (64, 32), 255)
    draw = ImageDraw.Draw(im)
    draw.rectangle([8, 6, 56, 26], fill=0)
    im.save(img_path)

    pretty_dir = tmp_path / "Logo.pretty"
    fp_res = core_server.import_artwork(
        source_path=str(img_path),
        target_path=str(pretty_dir),
        width_mm=15.0,
        name="TestLogo",
    )
    assert fp_res["ok"] is True
    assert Path(fp_res["path"]).is_file()
    assert "(fp_poly" in Path(fp_res["path"]).read_text(encoding="utf-8")

    # Test SVG -> .kicad_pcb gr_poly artwork
    pcb_path = tmp_path / "board.kicad_pcb"
    pcb_path.write_text('(kicad_pcb (version 20241229) (generator "test")\n)\n', encoding="utf-8")
    svg_path = tmp_path / "badge.svg"
    svg_path.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"><rect x="0" y="0" width="100" height="50"/></svg>', encoding="utf-8")
    svg_res = server.import_svg_to_pcb(str(pcb_path), str(svg_path), x_mm=10.0, y_mm=10.0, width_mm=20.0)
    assert svg_res["ok"] is True
    assert "(gr_poly" in pcb_path.read_text(encoding="utf-8")
