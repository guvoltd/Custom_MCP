"""Tests for Altium, OrCAD, Eagle, EasyEDA, PDF, Image and Allegro import workflows."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from kicad_mcp import board_parser, core_server, importers, kicad_cli, server  # noqa: E402
from kicad_mcp.importers.orcad import footprints as orcad_footprints, importer as orcad_importer  # noqa: E402


def test_detect_format_variants(tmp_path):
    (tmp_path / "a.SchDoc").write_bytes(b"")
    assert importers.detect_format(str(tmp_path / "a.SchDoc")) == "altium"

    (tmp_path / "b.DSN").write_bytes(b"")
    assert importers.detect_format(str(tmp_path / "b.DSN")) == "orcad"

    (tmp_path / "c.brd").write_text("<eagle version='9.6.2'></eagle>", encoding="utf-8")
    assert importers.detect_format(str(tmp_path / "c.brd")) == "eagle"

    (tmp_path / "allegro.brd").write_bytes(b"\x00\x01\x02ALLEGRO_BINARY")
    assert importers.detect_format(str(tmp_path / "allegro.brd")) == "allegro"

    (tmp_path / "d.epro").write_bytes(b"PK\x03\x04")
    assert importers.detect_format(str(tmp_path / "d.epro")) == "easyeda"

    (tmp_path / "e.pdf").write_bytes(b"%PDF-1.4")
    assert importers.detect_format(str(tmp_path / "e.pdf")) == "pdf"

    (tmp_path / "f.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    assert importers.detect_format(str(tmp_path / "f.png")) == "image"


def test_eagle_schematic_import_end_to_end(tmp_path):
    eagle_sch = tmp_path / "blink.sch"
    eagle_sch.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE eagle SYSTEM "eagle.dtd">
<eagle version="9.6.2">
<drawing>
<schematic xreflabel="%F%N/%S.%C%R" xrefpart="/%S.%C%R">
<libraries>
<library name="rcl">
<packages><package name="R0603"><smd name="1" x="-0.8" y="0" dx="0.8" dy="0.8" layer="1"/><smd name="2" x="0.8" y="0" dx="0.8" dy="0.8" layer="1"/></package></packages>
<symbols>
<symbol name="R-US">
<wire x1="-2.54" y1="0.889" x2="2.54" y2="0.889" width="0.254" layer="94"/>
<wire x1="2.54" y1="-0.889" x2="-2.54" y2="-0.889" width="0.254" layer="94"/>
<pin name="1" x="-5.08" y="0" visible="off" length="short" direction="pas"/>
<pin name="2" x="5.08" y="0" visible="off" length="short" direction="pas" rot="R180"/>
<text x="-2.54" y="2.54" size="1.778" layer="95">&gt;NAME</text>
<text x="-2.54" y="-3.81" size="1.778" layer="96">&gt;VALUE</text>
</symbol>
</symbols>
<devicesets>
<deviceset name="R-US_" prefix="R" uservalue="yes">
<gates><gate name="G$1" symbol="R-US" x="0" y="0"/></gates>
<devices><device name="0603" package="R0603"><connects><connect gate="G$1" pin="1" pad="1"/><connect gate="G$1" pin="2" pad="2"/></connects></device></devices>
</deviceset>
</devicesets>
</library>
</libraries>
<parts>
<part name="R1" library="rcl" deviceset="R-US_" device="0603" value="10k"/>
<part name="R2" library="rcl" deviceset="R-US_" device="0603" value="10k"/>
</parts>
<sheets>
<sheet>
<instances>
<instance part="R1" gate="G$1" x="25.4" y="50.8"/>
<instance part="R2" gate="G$1" x="50.8" y="50.8"/>
</instances>
<nets>
<net name="SIG" class="0">
<segment>
<pinref part="R1" gate="G$1" pin="2"/>
<pinref part="R2" gate="G$1" pin="1"/>
<wire x1="30.48" y1="50.8" x2="45.72" y2="50.8" width="0.1524" layer="91"/>
<label x="38.1" y="50.8" size="1.778" layer="95"/>
</segment>
</net>
</nets>
</sheet>
</sheets>
</schematic>
</drawing>
</eagle>
""",
        encoding="utf-8",
    )
    out_dir = tmp_path / "eagle_kicad"
    res = core_server.import_project(str(eagle_sch), format="eagle", output_dir=str(out_dir), project_name="blink")
    assert res["ok"] is True
    assert Path(res["project_path"]).is_file()
    assert Path(res["sch_path"]).is_file()
    assert (out_dir / "blink_eagle.kicad_sym").is_file()
    assert res["erc"]["ran"] is True


def test_easyeda_json_and_epro_import(tmp_path):
    # EasyEDA Standard Project JSON containing schematic + PCB
    easy_json = tmp_path / "demo_easyeda.json"
    payload = {
        "schematics": [
            {
                "dataStr": {
                    "head": {"docType": "1"},
                    "shape": [
                        "LIB~100~100~0~0~package~R0603~ref~R1~Name~10k~LCSC Part~C25804#@$P~show~0~1~80~100~180~gge1^^0~0^^0~0~1^^0~0~1#@$P~show~0~2~120~100~0~gge2^^0~0^^0~0~2^^0~0~2#@$R~90~95~0~0~20~10",
                        "W~120 100 180 100~#008800~1~0~none~gge3~0",
                        "N~150~100~0~#0000FF~VIN~gge4",
                        "F~part_netLabel_GND~80~100~0~GND~gge5",
                        "J~150~100~2~gge6",
                    ],
                }
            }
        ],
        "PCBs": [
            {
                "dataStr": {
                    "head": {"docType": "3", "x": 0, "y": 0},
                    "shape": [
                        "TRACK~1~10~~0 0 100 0 100 80 0 80 0 0~gge10",
                        "LIB~40~40~0~0~package~R0603~ref~R1~Name~10k~1~#@$PAD~RECT~36~40~4~4~1~GND~1~0~0~0#@$PAD~RECT~44~40~4~4~1~VIN~2~0~0~0",
                        "TRACK~1~1~VIN~44 40 70 40~gge11",
                        "VIA~70~40~2.4~VIN~1.2~gge12",
                    ],
                }
            }
        ],
    }
    easy_json.write_text(json.dumps(payload), encoding="utf-8")
    out_dir = tmp_path / "easy_out"
    res = core_server.import_project(str(easy_json), format="easyeda", output_dir=str(out_dir), project_name="demo")
    assert res["ok"] is True
    assert Path(res["project_path"]).is_file()
    assert Path(res["schematic"]["sch_path"]).is_file()
    assert res["schematic"]["component_count"] == 1
    assert Path(res["pcb"]["pcb_path"]).is_file()
    board = board_parser.read_board(res["pcb"]["pcb_path"])
    assert len(board["footprints"]) == 1
    assert board["footprints"][0]["reference"] == "R1"

    # Also test EasyEDA Pro .epro archive
    epro_path = tmp_path / "pro_proj.epro"
    with zipfile.ZipFile(epro_path, "w") as zf:
        zf.writestr("SCH1.esch", '["HEAD",{"docType":1}]\n["WIRE",1,0,0,100,0]\n')
    res_epro = server.import_easyeda(str(epro_path), output_dir=str(tmp_path / "epro_out"))
    assert res_epro["ok"] is True
    assert res_epro["epro_records_seen"] >= 1


def test_schematic_image_ai_reading_import(tmp_path):
    img_path = tmp_path / "hand_sch.png"
    Image.new("RGB", (400, 300), "white").save(img_path)

    # First call without circuit returns needs_reading + image
    first = core_server.import_project(str(img_path), format="image", output_dir=str(tmp_path / "img_kicad"))
    assert isinstance(first, list)
    assert "needs_reading" in first[0]

    # Second call with AI-extracted circuit writes a valid KiCad project
    circuit = {
        "pages": [
            {
                "page": 1,
                "parts": [
                    {
                        "ref": "R1",
                        "value": "10k",
                        "pins": [
                            {"number": "1", "name": "1", "net": "VCC"},
                            {"number": "2", "name": "2", "net": "OUT"},
                        ],
                    },
                    {
                        "ref": "C1",
                        "value": "100n",
                        "pins": [
                            {"number": "1", "name": "1", "net": "OUT"},
                            {"number": "2", "name": "2", "net": "GND"},
                        ],
                    },
                ],
            }
        ]
    }
    second = core_server.import_project(
        str(img_path),
        format="image",
        output_dir=str(tmp_path / "img_kicad"),
        circuit=circuit,
        overwrite=True,
    )
    assert isinstance(second, dict)
    assert second["ok"] is True
    assert second["aligned"] is True
    assert Path(second["schematic"]).is_file()


def test_orcad_altium_helpers_and_allegro_cli(monkeypatch, tmp_path):
    # OrCAD footprint mapper & netlist comparator
    assert orcad_footprints.map_footprint("SM/R_0603", "R")[0] == "Resistor_SMD:R_0603_1608Metric"
    cmp = orcad_importer.compare(
        {"VCC": {("R1", "1"), ("U1", "8")}},
        {"VCC": {("R1", "1"), ("U1", "8")}},
    )
    assert cmp["mismatches"] == 0

    # Allegro alias routes to kicad-cli --format auto
    fake_brd = tmp_path / "cadence.brd"
    fake_brd.write_bytes(b"\x00\x01ALLEGRO")
    calls = []

    class _Proc:
        returncode = 0
        stdout = "using Allegro format"
        stderr = ""

    def fake_run(args, timeout=None):
        calls.append(list(args))
        out_idx = args.index("-o") + 1
        Path(args[out_idx]).write_text('(kicad_pcb (version 20241229))\n', encoding="utf-8")
        return _Proc()

    monkeypatch.setattr(kicad_cli, "run_cli", fake_run)
    res = core_server.import_board(str(fake_brd), format="allegro")
    assert res["exists"] is True
    assert "--format" in calls[-1]
    assert calls[-1][calls[-1].index("--format") + 1] == "auto"
