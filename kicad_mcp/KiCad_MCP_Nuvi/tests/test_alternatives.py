"""Tests for component alternative finder: same-footprint drop-ins and cost-effective cross-footprint options."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from kicad_mcp import core_server, server  # noqa: E402
from kicad_mcp.parts import alternatives, library_db  # noqa: E402


def _seed_parts_db(db_path: Path) -> None:
    with library_db.connect(db_path) as conn:
        parts = [
            # Baseline 0603 10k resistor (Extended -> $3.00 feeder fee, $0.005/pc)
            {
                "lcsc_code": "C100001",
                "mpn": "RC0603FR-0710KL",
                "manufacturer": "YAGEO",
                "package": "0603",
                "description": "10kΩ ±1% 100mW 0603 Thick Film Resistor",
                "category": "Chip Resistor - Surface Mount",
                "jlcpcb_class": "Extended",
                "jlcpcb_stock": 5000,
                "jlcpcb_price_usd": 0.005,
                "lcsc_stock": 5000,
                "lcsc_moq": 10,
                "price_usd": 0.005,
                "price_tiers_json": json.dumps([{"min_qty": 10, "price": 0.005}]),
            },
            # Same-footprint 0603 10k Basic resistor ($0.002/pc, $0 feeder fee)
            {
                "lcsc_code": "C25804",
                "mpn": "0603WAF1002T5E",
                "manufacturer": "UNI-ROYAL",
                "package": "0603",
                "description": "10kΩ ±1% 100mW 0603 Thick Film Resistor",
                "category": "Chip Resistor - Surface Mount",
                "jlcpcb_class": "Basic",
                "jlcpcb_stock": 500000,
                "jlcpcb_price_usd": 0.002,
                "lcsc_stock": 500000,
                "lcsc_moq": 10,
                "price_usd": 0.002,
                "price_tiers_json": json.dumps([{"min_qty": 10, "price": 0.002}]),
            },
            # Cross-footprint 0402 10k Basic resistor (even cheaper: $0.001/pc, $0 feeder fee)
            {
                "lcsc_code": "C25744",
                "mpn": "0402WGF1002TCE",
                "manufacturer": "UNI-ROYAL",
                "package": "0402",
                "description": "10kΩ ±1% 62.5mW 0402 Thick Film Resistor",
                "category": "Chip Resistor - Surface Mount",
                "jlcpcb_class": "Basic",
                "jlcpcb_stock": 900000,
                "jlcpcb_price_usd": 0.001,
                "lcsc_stock": 900000,
                "lcsc_moq": 10,
                "price_usd": 0.001,
                "price_tiers_json": json.dumps([{"min_qty": 10, "price": 0.001}]),
            },
            # Expensive 0805 10k Extended resistor ($0.02/pc + $3 feeder fee -> NOT cost-effective)
            {
                "lcsc_code": "C999001",
                "mpn": "EXP0805-10K",
                "manufacturer": "Other",
                "package": "0805",
                "description": "10kΩ ±1% 125mW 0805 Thick Film Resistor",
                "category": "Chip Resistor - Surface Mount",
                "jlcpcb_class": "Extended",
                "jlcpcb_stock": 1000,
                "jlcpcb_price_usd": 0.02,
                "lcsc_stock": 1000,
                "lcsc_moq": 10,
                "price_usd": 0.02,
                "price_tiers_json": json.dumps([{"min_qty": 10, "price": 0.02}]),
            },
            # Unrelated 10k capacitor (must be rejected by parametric filter)
            {
                "lcsc_code": "C888001",
                "mpn": "CAP0603-10NF",
                "manufacturer": "Samsung",
                "package": "0603",
                "description": "10nF 50V X7R 0603 Ceramic Capacitor",
                "category": "Multilayer Ceramic Capacitors",
                "jlcpcb_class": "Basic",
                "jlcpcb_stock": 100000,
                "jlcpcb_price_usd": 0.001,
                "lcsc_stock": 100000,
                "lcsc_moq": 10,
                "price_usd": 0.001,
                "price_tiers_json": json.dumps([{"min_qty": 10, "price": 0.001}]),
            },
            # Out-of-stock SOIC-8 opamp vs in-stock TSSOP-8 opamp (cross-footprint IC replacement)
            {
                "lcsc_code": "C500001",
                "mpn": "LM358DR",
                "manufacturer": "TI",
                "package": "SOIC-8",
                "description": "LM358 Dual OpAmp SOIC-8",
                "category": "Operational Amplifier",
                "jlcpcb_class": "Extended",
                "jlcpcb_stock": 0,
                "jlcpcb_price_usd": 0.35,
                "lcsc_stock": 0,
                "lcsc_moq": 1,
                "price_usd": 0.35,
                "price_tiers_json": json.dumps([{"min_qty": 1, "price": 0.35}]),
            },
            {
                "lcsc_code": "C500002",
                "mpn": "LM358PWR",
                "manufacturer": "TI",
                "package": "TSSOP-8",
                "description": "LM358 Dual OpAmp TSSOP-8",
                "category": "Operational Amplifier",
                "jlcpcb_class": "Basic",
                "jlcpcb_stock": 12000,
                "jlcpcb_price_usd": 0.12,
                "lcsc_stock": 12000,
                "lcsc_moq": 1,
                "price_usd": 0.12,
                "price_tiers_json": json.dumps([{"min_qty": 1, "price": 0.12}]),
            },
        ]
        for p in parts:
            code = p["lcsc_code"]
            tiers = json.loads(p["price_tiers_json"])
            library_db.upsert_jlcpcb_part(
                conn,
                {
                    "code": code,
                    "mpn": p["mpn"],
                    "manufacturer": p["manufacturer"],
                    "package": p["package"],
                    "description": p["description"],
                    "category": p["category"],
                    "library_type": p["jlcpcb_class"],
                    "stock": p["jlcpcb_stock"],
                    "price": p["jlcpcb_price_usd"],
                    "price_tiers": tiers,
                    "min_purchase": p["lcsc_moq"],
                },
            )
            library_db.upsert_lcsc_part(
                conn,
                {
                    "code": code,
                    "model": p["mpn"],
                    "brand": p["manufacturer"],
                    "package": p["package"],
                    "description": p["description"],
                    "category": p["category"],
                    "stock": p["lcsc_stock"],
                    "min_qty": p["lcsc_moq"],
                    "price_usd": p["price_usd"],
                    "price_tiers": tiers,
                },
            )
        conn.commit()


def test_single_component_same_and_cross_footprint_alternatives(tmp_path):
    db_path = tmp_path / "parts.sqlite3"
    _seed_parts_db(db_path)

    # 1. Resistor C100001 (0603 Extended) -> finds C25804 (0603 Basic) + C25744 (0402 Basic)
    res = core_server.parts_alternatives(
        lcsc_code="C100001",
        value="10k",
        footprint="Resistor_SMD:R_0603_1608Metric",
        qty=20,
        include_other_footprints=True,
        cost_effective_only=True,
        sources=["db"],
        db_path=str(db_path),
    )
    assert res["ok"] is True
    same = res["same_footprint_alternatives"]
    other = res["other_footprint_alternatives"]
    assert [a["code"] for a in same] == ["C25804"]
    assert same[0]["footprint_change_required"] is False
    assert same[0]["feeder_fee_saved_usd"] == 3.0
    assert same[0]["cost_savings_usd"] > 3.0

    # Expensive 0805 Extended C999001 must be filtered out; cheaper 0402 Basic C25744 must appear!
    assert [a["code"] for a in other] == ["C25744"]
    assert other[0]["footprint_change_required"] is True
    assert other[0]["suggested_kicad_footprint"] == "Resistor_SMD:R_0402_1005Metric"
    assert other[0]["is_cost_effective"] is True
    assert "0603 -> 0402" in other[0]["migration_notes"]

    # 2. Out-of-stock SOIC-8 IC C500001 -> suggests TSSOP-8 Basic C500002
    ic_res = alternatives.find_alternatives(
        lcsc_code="C500001",
        mpn="LM358DR",
        footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
        qty=5,
        include_other_footprints=True,
        cost_effective_only=True,
        sources=("db",),
        db_path=str(db_path),
    )
    assert ic_res["same_footprint_alternatives"] == []
    assert [a["code"] for a in ic_res["other_footprint_alternatives"]] == ["C500002"]
    assert ic_res["other_footprint_alternatives"][0]["suggested_kicad_footprint"] == "Package_SO:TSSOP-8_4.4x3mm_P0.65mm"


def test_bom_alternatives_cost_savings_summary(tmp_path):
    db_path = tmp_path / "parts.sqlite3"
    _seed_parts_db(db_path)

    bom_csv = tmp_path / "bom.csv"
    bom_csv.write_text(
        "Designator,Footprint,Quantity,Value,MPN,LCSC\n"
        "R1 R2,Resistor_SMD:R_0603_1608Metric,2,10k,RC0603FR-0710KL,C100001\n"
        "U1,Package_SO:SOIC-8_3.9x4.9mm_P1.27mm,1,LM358,LM358DR,C500001\n",
        encoding="utf-8",
    )

    res = server.find_bom_alternatives(
        path=str(bom_csv),
        board_qty=5,
        include_other_footprints=True,
        cost_effective_only=True,
        sources=["db"],
        db_path=str(db_path),
    )
    assert res["ok"] is True
    summary = res["summary"]
    assert summary["total_groups"] == 2
    assert summary["groups_with_same_footprint_savings"] == 1
    assert summary["groups_with_other_footprint_savings"] == 2
    assert summary["extended_to_basic_opportunities"] == 2
    assert summary["savings_same_footprint_usd"] > 3.0
    assert summary["savings_with_footprint_changes_usd"] > summary["savings_same_footprint_usd"]
