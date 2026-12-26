"""Component alternative finder: same-footprint drop-ins and cost-effective cross-footprint options."""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

from .. import board_parser, paths, sourcing
from . import library_db, parametric
from .http import RateLimitedSession
from .sites import digikey, icmart, jlcpcb, lcsc

JLCPCB_EXTENDED_FEEDER_FEE_USD = 3.0

# Compatible alternative packages ordered by migration proximity.
ALTERNATIVE_PACKAGES: dict[str, list[str]] = {
    "0201": ["0402", "0603"],
    "0402": ["0603", "0201", "0805"],
    "0603": ["0402", "0805", "1206"],
    "0805": ["0603", "1206", "0402"],
    "1206": ["0805", "1210", "0603"],
    "1210": ["1206", "1812", "0805"],
    "1812": ["1210", "2010", "1206"],
    "SOT-23": ["SOT-23-3", "SC-59", "SOT-323", "SC-70"],
    "SOT-23-3": ["SOT-23", "SC-59", "SOT-323", "SC-70"],
    "SOT-23-5": ["SC-70-5", "SOT-353", "TSOT-23-5"],
    "SOT-23-6": ["TSOT-23-6", "SOT-363", "SC-70-6"],
    "SOD-123": ["SOD-323", "SMA", "SOD-123FL"],
    "SOD-323": ["SOD-123", "SOD-523"],
    "SMA": ["SMB", "SOD-123"],
    "SMB": ["SMA", "SMC"],
    "SOIC-8": ["SOP-8", "TSSOP-8", "MSOP-8"],
    "SOP-8": ["SOIC-8", "TSSOP-8", "MSOP-8"],
    "TSSOP-8": ["MSOP-8", "SOIC-8", "SOP-8"],
    "MSOP-8": ["TSSOP-8", "SOIC-8"],
    "SOIC-14": ["TSSOP-14", "SOP-14"],
    "SOIC-16": ["TSSOP-16", "SOP-16", "SSOP-16"],
    "TSSOP-16": ["SOIC-16", "SSOP-16", "QFN-16"],
    "SOT-223": ["TO-252", "SOT-89"],
    "TO-252": ["TO-263", "SOT-223"],
    "QFN-16": ["TSSOP-16", "UQFN-16"],
    "QFN-20": ["TSSOP-20", "LQFP-20"],
    "QFN-32": ["LQFP-32"],
    "LQFP-32": ["QFN-32"],
    "QFN-48": ["LQFP-48"],
    "LQFP-48": ["QFN-48"],
}

# Packages that share the same physical pad pattern (no layout change needed).
_PAD_EQUIVALENT_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"SOT-23", "SOT-23-3"}),
    frozenset({"SOIC-8", "SOP-8"}),
    frozenset({"SOIC-14", "SOP-14"}),
    frozenset({"SOIC-16", "SOP-16"}),
)

_PACKAGE_FOOTPRINTS: dict[tuple[str, str], str] = {
    ("0201", "resistor"): "Resistor_SMD:R_0201_0603Metric",
    ("0402", "resistor"): "Resistor_SMD:R_0402_1005Metric",
    ("0603", "resistor"): "Resistor_SMD:R_0603_1608Metric",
    ("0805", "resistor"): "Resistor_SMD:R_0805_2012Metric",
    ("1206", "resistor"): "Resistor_SMD:R_1206_3216Metric",
    ("1210", "resistor"): "Resistor_SMD:R_1210_3225Metric",
    ("0201", "capacitor"): "Capacitor_SMD:C_0201_0603Metric",
    ("0402", "capacitor"): "Capacitor_SMD:C_0402_1005Metric",
    ("0603", "capacitor"): "Capacitor_SMD:C_0603_1608Metric",
    ("0805", "capacitor"): "Capacitor_SMD:C_0805_2012Metric",
    ("1206", "capacitor"): "Capacitor_SMD:C_1206_3216Metric",
    ("1210", "capacitor"): "Capacitor_SMD:C_1210_3225Metric",
    ("0402", "inductor"): "Inductor_SMD:L_0402_1005Metric",
    ("0603", "inductor"): "Inductor_SMD:L_0603_1608Metric",
    ("0805", "inductor"): "Inductor_SMD:L_0805_2012Metric",
    ("1206", "inductor"): "Inductor_SMD:L_1206_3216Metric",
    ("SOT-23", "any"): "Package_TO_SOT_SMD:SOT-23",
    ("SOT-23-3", "any"): "Package_TO_SOT_SMD:SOT-23",
    ("SOT-23-5", "any"): "Package_TO_SOT_SMD:SOT-23-5",
    ("SOT-23-6", "any"): "Package_TO_SOT_SMD:SOT-23-6",
    ("SC-70-5", "any"): "Package_TO_SOT_SMD:SOT-353_SC-70-5",
    ("SOD-123", "any"): "Diode_SMD:D_SOD-123",
    ("SOD-323", "any"): "Diode_SMD:D_SOD-323",
    ("SMA", "any"): "Diode_SMD:D_SMA",
    ("SMB", "any"): "Diode_SMD:D_SMB",
    ("SOIC-8", "any"): "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
    ("TSSOP-8", "any"): "Package_SO:TSSOP-8_4.4x3mm_P0.65mm",
    ("MSOP-8", "any"): "Package_SO:MSOP-8_3x3mm_P0.65mm",
    ("SOIC-16", "any"): "Package_SO:SOIC-16_3.9x9.9mm_P1.27mm",
    ("TSSOP-16", "any"): "Package_SO:TSSOP-16_4.4x5mm_P0.65mm",
    ("SOT-223", "any"): "Package_TO_SOT_SMD:SOT-223-3_TabPin2",
    ("TO-252", "any"): "Package_TO_SOT_SMD:TO-252-2",
}


def normalize_package(package: str | None) -> str:
    """Normalize a KiCad footprint or vendor package string into a canonical package tag."""
    raw = str(package or "").strip()
    if not raw:
        return ""
    tail = raw.split(":")[-1]
    upper = tail.upper()
    for size in ("01005", "0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512"):
        if re.search(rf"(?<![\dX]){size}(?![\dX])", upper) or re.match(rf"^[RCL]_{size}", upper):
            return size
    for pattern, canonical in (
        (r"SOT[-_]?23[-_]?6", "SOT-23-6"),
        (r"SOT[-_]?23[-_]?5", "SOT-23-5"),
        (r"SOT[-_]?23[-_]?3", "SOT-23-3"),
        (r"SOT[-_]?23\b", "SOT-23"),
        (r"TSOT[-_]?23[-_]?6", "TSOT-23-6"),
        (r"TSOT[-_]?23[-_]?5", "TSOT-23-5"),
        (r"SOT[-_]?353|SC[-_]?70[-_]?5", "SC-70-5"),
        (r"SOT[-_]?363|SC[-_]?70[-_]?6", "SOT-363"),
        (r"SOT[-_]?323", "SOT-323"),
        (r"SC[-_]?70", "SC-70"),
        (r"SC[-_]?59", "SC-59"),
        (r"SOT[-_]?223", "SOT-223"),
        (r"SOT[-_]?89", "SOT-89"),
        (r"SOD[-_]?123FL", "SOD-123FL"),
        (r"SOD[-_]?123", "SOD-123"),
        (r"SOD[-_]?323", "SOD-323"),
        (r"SOD[-_]?523", "SOD-523"),
        (r"TSSOP[-_]?(\d+)", "TSSOP"),
        (r"MSOP[-_]?(\d+)", "MSOP"),
        (r"SSOP[-_]?(\d+)", "SSOP"),
        (r"SOIC[-_]?(\d+)", "SOIC"),
        (r"SOP[-_]?(\d+)", "SOP"),
        (r"LQFP[-_]?(\d+)", "LQFP"),
        (r"UQFN[-_]?(\d+)", "UQFN"),
        (r"QFN[-_]?(\d+)", "QFN"),
        (r"TO[-_]?252|DPAK", "TO-252"),
        (r"TO[-_]?263|D2PAK", "TO-263"),
        (r"SMA\b|DO[-_]?214AC", "SMA"),
        (r"SMB\b|DO[-_]?214AA", "SMB"),
        (r"SMC\b|DO[-_]?214AB", "SMC"),
    ):
        m = re.search(pattern, upper)
        if m:
            if canonical in ("TSSOP", "MSOP", "SSOP", "SOIC", "SOP", "LQFP", "UQFN", "QFN"):
                return f"{canonical}-{m.group(1)}"
            return canonical
    return upper


def packages_share_footprint(pkg_a: str | None, pkg_b: str | None) -> bool:
    """True when two normalized packages fit the same PCB land pattern without layout edits."""
    na, nb = normalize_package(pkg_a), normalize_package(pkg_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    return any(na in group and nb in group for group in _PAD_EQUIVALENT_GROUPS)


def suggested_kicad_footprint(package: str | None, kind: str | None = None) -> str | None:
    norm = normalize_package(package)
    if not norm:
        return None
    k = (kind or "any").lower()
    return _PACKAGE_FOOTPRINTS.get((norm, k)) or _PACKAGE_FOOTPRINTS.get((norm, "any"))


def _unit_price_at_qty(part: dict[str, Any], qty: int) -> float | None:
    tiers = part.get("price_tiers") or part.get("price_breaks") or []
    best: float | None = None
    best_min = -1
    for tier in tiers:
        if not isinstance(tier, dict):
            continue
        p = tier.get("price")
        if p is None:
            p = tier.get("usdPrice")
        if p is None:
            continue
        try:
            pval = float(p)
            mq = int(tier.get("min_qty") or tier.get("qty") or tier.get("ladder") or 1)
        except (TypeError, ValueError):
            continue
        if qty >= mq and mq >= best_min:
            best = pval
            best_min = mq
        elif best is None:
            best = pval
            best_min = mq
    if best is not None:
        return best
    for key in ("price_usd", "jlcpcb_price_usd", "price", "unit_price"):
        v = part.get(key)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return None


def _is_basic_or_preferred(part: dict[str, Any]) -> bool:
    cls = str(part.get("jlcpcb_class") or "").strip().lower()
    if cls in ("basic", "preferred"):
        return True
    if part.get("jlcpcb_basic") is True or part.get("is_basic") is True or part.get("is_preferred") is True:
        return True
    return False


def cost_breakdown(
    part: dict[str, Any],
    qty: int = 1,
    *,
    fabricator: str = "jlcpcb",
    include_assembly_fee: bool = True,
) -> dict[str, Any]:
    """Compute unit price, order quantity (respecting MOQ), assembly feeder fee, and total cost."""
    req_qty = max(1, int(qty))
    raw_moq = part.get("min_qty") or part.get("moq") or part.get("lcsc_moq") or part.get("jlcpcb_min_purchase") or 1
    try:
        moq = max(1, int(raw_moq))
    except (TypeError, ValueError):
        moq = 1
    order_qty = max(req_qty, moq)
    unit_price = _unit_price_at_qty(part, order_qty)
    parts_cost = round(unit_price * order_qty, 6) if unit_price is not None else None
    is_basic = _is_basic_or_preferred(part)
    fab = (fabricator or "jlcpcb").strip().lower()
    feeder_fee = 0.0
    if include_assembly_fee and fab == "jlcpcb" and not is_basic:
        feeder_fee = JLCPCB_EXTENDED_FEEDER_FEE_USD
    effective_total = round(parts_cost + feeder_fee, 6) if parts_cost is not None else None
    effective_unit = round(effective_total / req_qty, 6) if effective_total is not None else None
    stock_raw = part.get("stock")
    if stock_raw is None:
        stock_raw = part.get("lcsc_stock") if part.get("lcsc_stock") is not None else part.get("jlcpcb_stock")
    try:
        stock = int(stock_raw) if stock_raw is not None else 0
    except (TypeError, ValueError):
        stock = 0
    return {
        "requested_qty": req_qty,
        "moq": moq,
        "order_qty": order_qty,
        "stock": stock,
        "in_stock_for_qty": stock >= order_qty,
        "unit_price_usd": round(unit_price, 6) if unit_price is not None else None,
        "parts_cost_usd": parts_cost,
        "jlcpcb_class": part.get("jlcpcb_class") or ("Basic" if is_basic else "Extended"),
        "is_basic_or_preferred": is_basic,
        "assembly_feeder_fee_usd": feeder_fee,
        "effective_total_usd": effective_total,
        "effective_unit_usd": effective_unit,
    }


def _candidate_code(part: dict[str, Any]) -> str:
    return str(part.get("code") or part.get("lcsc_code") or part.get("part_number") or "").strip().upper()


def _annotate_db_classes(candidates: list[dict[str, Any]], db_path: str | None = None) -> list[dict[str, Any]]:
    codes = [_candidate_code(c) for c in candidates if re.fullmatch(r"C\d{4,}", _candidate_code(c))]
    class_map = library_db.part_class_map(codes, db_path=db_path) if codes else {}
    out: list[dict[str, Any]] = []
    for c in candidates:
        entry = dict(c)
        code = _candidate_code(c)
        info = class_map.get(code)
        if info:
            entry.setdefault("jlcpcb_class", info.get("jlcpcb_class"))
            if entry.get("jlcpcb_stock") is None:
                entry["jlcpcb_stock"] = info.get("jlcpcb_stock")
            if entry.get("stock") is None and info.get("lcsc_stock") is not None:
                entry["stock"] = info.get("lcsc_stock")
            if entry.get("price_usd") is None and info.get("jlcpcb_price_usd") is not None:
                entry["price_usd"] = info.get("jlcpcb_price_usd")
        out.append(entry)
    return out


def _mpn_family_prefix(mpn: str | None) -> str:
    s = re.sub(r"[^A-Za-z0-9]", "", str(mpn or "").upper())
    m = re.match(r"^([A-Z]{2,}\d{2,})", s)
    return m.group(1) if m else s[:6]


def _candidate_electrically_compatible(
    candidate: dict[str, Any],
    *,
    kind: str | None,
    si_value: float | None,
    voltage_v: float | None,
    power_w: float | None,
    current_a: float | None,
    tolerance_pct: float | None,
    mpn: str | None,
    from_lcsc_alternates: bool,
    strict_power: bool = False,
) -> tuple[bool, str, str | None]:
    if from_lcsc_alternates:
        # LCSC curated alternative list is already functionally equivalent, still guard passive value if known.
        if kind and si_value is not None:
            ok, reason, _ = parametric.evaluate_candidate(candidate, kind=kind, value=si_value, package=None)
            return ok, reason, None
        return True, "lcsc_curated_alternate", None

    if kind and si_value is not None:
        ok, reason, _ = parametric.evaluate_candidate(candidate, kind=kind, value=si_value, package=None)
        if not ok:
            return False, reason, None
        req: dict[str, Any] = {}
        if voltage_v is not None:
            req["voltage_v"] = voltage_v
        if current_a is not None:
            req["current_a"] = current_a
        if tolerance_pct is not None:
            req["tolerance_pct"] = tolerance_pct
        if strict_power and power_w is not None:
            req["power_w"] = power_w
        if req and not parametric.matches_requirements(candidate, req):
            return False, "rating_or_tolerance_mismatch", None
        rating_note: str | None = None
        if not strict_power and power_w is not None:
            cand_powers = parametric.parse_power(
                f"{candidate.get('description') or ''} {candidate.get('model') or candidate.get('mpn') or ''}"
            )
            if cand_powers and max(cand_powers) < power_w * 0.99:
                rating_note = f"Lower power rating ({max(cand_powers):g}W vs {power_w:g}W); verify dissipation"
        return True, "parametric_match", rating_note

    if mpn:
        cand_mpn = str(candidate.get("model") or candidate.get("mpn") or "")
        fam = _mpn_family_prefix(mpn)
        if cand_mpn and fam and fam in re.sub(r"[^A-Za-z0-9]", "", cand_mpn.upper()):
            return True, "mpn_family_match", None
        return False, "mpn_mismatch", None

    return True, "keyword_match", None


def find_alternatives(
    *,
    lcsc_code: str | None = None,
    mpn: str | None = None,
    query: str = "",
    value: str = "",
    footprint: str = "",
    package: str | None = None,
    category: str | None = None,
    qty: int = 1,
    include_other_footprints: bool = True,
    cost_effective_only: bool = True,
    fabricator: str = "jlcpcb",
    include_assembly_fee: bool = True,
    min_stock: int = 0,
    sources: tuple[str, ...] = ("db", "lcsc"),
    db_path: str | None = None,
    limit: int = 10,
    lcsc_session: RateLimitedSession | None = None,
    dk_session: RateLimitedSession | None = None,
    ic_session: RateLimitedSession | None = None,
) -> dict[str, Any]:
    """Find same-footprint drop-in alternatives and cost-effective other-footprint replacements."""
    code_norm = library_db.normalize_code(lcsc_code) if lcsc_code else None
    src_set = {s.lower().strip() for s in sources}
    session = lcsc_session or lcsc.make_session()
    baseline: dict[str, Any] | None = None
    warnings: list[str] = []

    if code_norm:
        db_part = library_db.get_part(code_norm, db_path=db_path)
        if db_part:
            baseline = db_part
        if "lcsc" in src_set:
            try:
                live_part = lcsc.product(session, code_norm)
                baseline = {**(baseline or {}), **live_part}
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"LCSC product lookup failed for {code_norm}: {exc}")

    eff_package = package or (baseline.get("package") if baseline else None) or sourcing._package_from_footprint(footprint)
    orig_pkg_norm = normalize_package(eff_package or footprint)
    eff_mpn = mpn or (baseline.get("mpn") or baseline.get("model") if baseline else None) or sourcing._value_as_mpn(value, footprint)
    eff_kind = category or parametric.component_kind(footprint, "") or (
        parametric.component_kind(eff_package or "", (baseline or {}).get("description") or "")
    )
    si_value = parametric.parse_value(value, eff_kind) if (eff_kind and value) else None
    if si_value is None and baseline and eff_kind in ("resistor", "capacitor", "inductor"):
        desc = f"{baseline.get('description') or ''} {baseline.get('model') or ''}"
        vals = parametric.parse_quantities(desc, eff_kind)
        if vals:
            si_value = vals[0]

    # Extract baseline electrical ratings when present.
    base_text = " ".join(
        str(x or "")
        for x in (value, (baseline or {}).get("description"), (baseline or {}).get("mpn"), (baseline or {}).get("model"))
    )
    voltage_v = max(parametric.parse_voltage(base_text), default=None)
    power_w = max(parametric.parse_power(base_text), default=None)
    current_a = max(parametric.parse_current(base_text), default=None)
    tol_pct = parametric.parse_tolerance(base_text)

    if baseline:
        baseline = _annotate_db_classes([baseline], db_path=db_path)[0]
        baseline_cost = cost_breakdown(
            baseline, qty, fabricator=fabricator, include_assembly_fee=include_assembly_fee
        )
    else:
        baseline_cost = None

    raw_candidates: list[tuple[dict[str, Any], bool, str]] = []  # (item, from_lcsc_alt, origin)

    # 1. Local SQLite parts_db (works offline and knows JLCPCB Basic catalog).
    if "db" in src_set:
        req: dict[str, Any] = {}
        if eff_kind in ("resistor", "capacitor", "inductor"):
            req["category"] = eff_kind
            if si_value is not None:
                key_map = {"resistor": "resistance", "capacitor": "capacitance", "inductor": "inductance"}
                req[key_map[eff_kind]] = si_value
        db_queries: list[str] = []
        if req:
            db_queries.append("")
        else:
            for candidate_q in (query, value, eff_mpn, _mpn_family_prefix(eff_mpn) if eff_mpn else ""):
                q_clean = str(candidate_q or "").strip()
                if q_clean and q_clean not in db_queries:
                    db_queries.append(q_clean)
        for dq in db_queries:
            hits = library_db.search_parts(
                query=dq,
                db_path=db_path,
                requirements=req or None,
                in_stock=False,
                limit=max(40, limit * 4),
            )
            for h in hits.get("items") or []:
                raw_candidates.append((h, False, "parts_db"))

    # 2. LCSC curated alternate list.
    if code_norm and "lcsc" in src_set:
        try:
            alt_res = lcsc.alternatives(session, code_norm, limit=max(20, limit * 2))
            for item in alt_res.get("items") or []:
                raw_candidates.append((item, True, "lcsc_alternatives"))
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"LCSC alternatives API unavailable: {exc}")

    # 3. LCSC keyword/value search (without locking package so cross-footprint candidates appear).
    search_q = (query or " ".join(x for x in (value, eff_kind or "", eff_mpn or "") if x)).strip()
    lcsc_queries = [search_q] if search_q else []
    if include_other_footprints and eff_mpn and not query:
        fam_q = _mpn_family_prefix(eff_mpn)
        if fam_q and fam_q not in lcsc_queries and len(fam_q) >= 4:
            lcsc_queries.append(fam_q)
    for lq in lcsc_queries:
        if "lcsc" in src_set:
            try:
                res = lcsc.search(session, lq, limit=max(30, limit * 3))
                for item in res.get("items") or []:
                    raw_candidates.append((item, False, "lcsc_search"))
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"LCSC search unavailable: {exc}")

    # 4. Optional DigiKey / IC Mart searches.
    if search_q and "digikey" in src_set:
        try:
            res = digikey.search(dk_session or digikey.make_session(), search_q, limit=limit)
            for item in res.get("items") or []:
                raw_candidates.append((item, False, "digikey"))
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"DigiKey search unavailable: {exc}")
    if search_q and "icmart" in src_set:
        try:
            res = icmart.search(ic_session or icmart.make_session(), search_q, limit=limit)
            for item in res.get("items") or []:
                raw_candidates.append((item, False, "icmart"))
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"IC Mart search unavailable: {exc}")

    # Deduplicate by candidate code / MPN, preferring LCSC curated alternates & richer records.
    merged_by_key: dict[str, tuple[dict[str, Any], bool, str]] = {}
    for item, is_alt, origin in raw_candidates:
        c_code = _candidate_code(item)
        c_mpn = str(item.get("model") or item.get("mpn") or "").strip().upper()
        key = c_code or c_mpn
        if not key or (code_norm and c_code == code_norm):
            continue
        if key not in merged_by_key or is_alt:
            merged_by_key[key] = (item, is_alt, origin)

    annotated_list = _annotate_db_classes([v[0] for v in merged_by_key.values()], db_path=db_path)
    meta_list = [(ann, merged_by_key[k][1], merged_by_key[k][2]) for ann, k in zip(annotated_list, merged_by_key.keys())]

    same_fp: list[dict[str, Any]] = []
    other_fp: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    compatible_alt_pkgs = set(ALTERNATIVE_PACKAGES.get(orig_pkg_norm, []))

    base_total = baseline_cost["effective_total_usd"] if baseline_cost else None
    base_oos = bool(baseline_cost and not baseline_cost["in_stock_for_qty"])
    base_feeder_fee = baseline_cost["assembly_feeder_fee_usd"] if baseline_cost else 0.0

    for cand, is_alt, origin in meta_list:
        cand_pkg_raw = str(cand.get("package") or "")
        cand_pkg_norm = normalize_package(cand_pkg_raw)
        is_same_fp = (not orig_pkg_norm) or packages_share_footprint(orig_pkg_norm, cand_pkg_norm)
        ok, reason, rating_note = _candidate_electrically_compatible(
            cand,
            kind=eff_kind,
            si_value=si_value,
            voltage_v=voltage_v,
            power_w=power_w,
            current_a=current_a,
            tolerance_pct=tol_pct,
            mpn=eff_mpn,
            from_lcsc_alternates=is_alt,
            strict_power=is_same_fp,
        )
        if not ok:
            rejected.append({"code": _candidate_code(cand), "mpn": cand.get("model") or cand.get("mpn"), "reason": reason})
            continue

        cb = cost_breakdown(cand, qty, fabricator=fabricator, include_assembly_fee=include_assembly_fee)
        if min_stock > 0 and cb["stock"] < min_stock:
            continue

        cand_total = cb["effective_total_usd"]
        savings_usd = round(base_total - cand_total, 6) if (base_total is not None and cand_total is not None) else None
        savings_pct = (
            round((savings_usd / base_total) * 100.0, 2)
            if (savings_usd is not None and base_total and base_total > 0)
            else None
        )
        feeder_saved = round(max(0.0, base_feeder_fee - cb["assembly_feeder_fee_usd"]), 2)
        is_cost_effective = (
            (savings_usd is not None and savings_usd > 0)
            or (base_oos and cb["in_stock_for_qty"])
            or (base_total is None and cb["is_basic_or_preferred"])
        )

        entry = {
            "code": _candidate_code(cand),
            "mpn": cand.get("model") or cand.get("mpn") or "",
            "manufacturer": cand.get("brand") or cand.get("manufacturer") or "",
            "package": cand_pkg_raw or cand_pkg_norm,
            "normalized_package": cand_pkg_norm,
            "description": cand.get("description") or "",
            "source": origin,
            "match_reason": reason,
            "placement_mode": "same_footprint" if is_same_fp else "other_footprint",
            "footprint_change_required": not is_same_fp,
            "suggested_kicad_footprint": (
                None if is_same_fp else suggested_kicad_footprint(cand_pkg_norm, eff_kind)
            ),
            "cost": cb,
            "cost_savings_usd": savings_usd,
            "cost_savings_pct": savings_pct,
            "feeder_fee_saved_usd": feeder_saved,
            "is_cost_effective": is_cost_effective,
            "url": cand.get("url") or cand.get("lcsc_url") or "",
            "datasheet": cand.get("datasheet") or cand.get("datasheet_url") or "",
        }
        if not is_same_fp:
            notes: list[str] = [f"Requires PCB footprint change ({orig_pkg_norm or '?'} -> {cand_pkg_norm or '?'})"]
            if feeder_saved > 0:
                notes.append(f"Saves ${feeder_saved:.2f} JLCPCB Extended feeder fee (switches to Basic/Preferred)")
            if savings_usd is not None and savings_usd > 0:
                notes.append(f"Total cost reduction ${savings_usd:.4f} ({savings_pct}%) for qty {qty}")
            elif base_oos and cb["in_stock_for_qty"]:
                notes.append("Available in stock while current footprint has insufficient stock")
            if rating_note:
                notes.append(rating_note)
            entry["migration_notes"] = "; ".join(notes)

        if is_same_fp:
            same_fp.append(entry)
        elif include_other_footprints:
            if compatible_alt_pkgs and cand_pkg_norm and cand_pkg_norm not in compatible_alt_pkgs:
                # Still allow non-listed packages if genuinely cost-effective, just flag lower priority.
                entry["package_family_match"] = False
            else:
                entry["package_family_match"] = True
            if not cost_effective_only or is_cost_effective:
                other_fp.append(entry)

    def _sort_same(item: dict[str, Any]) -> tuple[int, float, int, int]:
        cb = item["cost"]
        total = cb["effective_total_usd"] if cb["effective_total_usd"] is not None else 1e9
        return (
            0 if cb["in_stock_for_qty"] else 1,
            total,
            0 if cb["is_basic_or_preferred"] else 1,
            -cb["stock"],
        )

    def _sort_other(item: dict[str, Any]) -> tuple[int, int, float, int, int]:
        cb = item["cost"]
        sav = item["cost_savings_usd"] if item["cost_savings_usd"] is not None else 0.0
        total = cb["effective_total_usd"] if cb["effective_total_usd"] is not None else 1e9
        return (
            0 if cb["in_stock_for_qty"] else 1,
            0 if item.get("package_family_match", True) else 1,
            -sav if item["cost_savings_usd"] is not None else total,
            0 if cb["is_basic_or_preferred"] else 1,
            -cb["stock"],
        )

    same_fp.sort(key=_sort_same)
    other_fp.sort(key=_sort_other)

    return {
        "ok": True,
        "query": {
            "lcsc_code": code_norm,
            "mpn": eff_mpn,
            "value": value,
            "package": orig_pkg_norm or eff_package,
            "category": eff_kind,
            "qty": qty,
            "fabricator": fabricator,
            "include_assembly_fee": include_assembly_fee,
        },
        "baseline": {
            "part": baseline,
            "cost": baseline_cost,
        } if baseline else None,
        "same_footprint_count": len(same_fp[:limit]),
        "same_footprint_alternatives": same_fp[:limit],
        "other_footprint_count": len(other_fp[:limit]),
        "other_footprint_alternatives": other_fp[:limit],
        "rejected_count": len(rejected),
        "warnings": warnings,
    }


def _groups_from_pcb(pcb_path: Path) -> list[dict[str, Any]]:
    board = board_parser.read_board(pcb_path)
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for fp in board.get("footprints") or []:
        ref = fp.get("reference") or ""
        if not ref or ref.startswith("#"):
            continue
        val = (fp.get("value") or "").strip()
        fpid = (fp.get("library_id") or "").strip()
        key = (val, fpid)
        entry = grouped.setdefault(
            key,
            {"refs": [], "value": val, "footprint": fpid, "package": normalize_package(fpid), "lcsc_code": None, "mpn": None},
        )
        entry["refs"].append(ref)
    return list(grouped.values())


def _groups_from_csv(csv_path: Path) -> list[dict[str, Any]]:
    raw = csv_path.read_text(encoding="utf-8-sig")
    reader = csv.DictReader(raw.splitlines())
    groups: list[dict[str, Any]] = []
    for row in reader:
        norm = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
        refs_str = norm.get("designator") or norm.get("reference") or norm.get("references") or norm.get("refs") or ""
        refs = [r.strip() for r in re.split(r"[,;\s]+", refs_str) if r.strip()]
        qty_raw = norm.get("quantity") or norm.get("qty") or ""
        try:
            qty = int(qty_raw) if qty_raw else max(1, len(refs))
        except ValueError:
            qty = max(1, len(refs))
        val = norm.get("value") or norm.get("comment") or ""
        fp = norm.get("footprint") or norm.get("package") or ""
        lcsc_code = norm.get("lcsc") or norm.get("lcsc part") or norm.get("lcsc part #") or None
        mpn = norm.get("mpn") or norm.get("manufacturer part number") or None
        groups.append(
            {
                "refs": refs or [f"ROW{len(groups) + 1}"],
                "qty": qty,
                "value": val,
                "footprint": fp,
                "package": normalize_package(fp),
                "lcsc_code": library_db.normalize_code(lcsc_code) if lcsc_code else None,
                "mpn": mpn,
            }
        )
    return groups


def find_bom_alternatives(
    path: str | Path = "",
    *,
    items: list[dict[str, Any]] | None = None,
    refs: list[str] | None = None,
    board_qty: int = 1,
    include_other_footprints: bool = True,
    cost_effective_only: bool = True,
    fabricator: str = "jlcpcb",
    include_assembly_fee: bool = True,
    sources: tuple[str, ...] = ("db", "lcsc"),
    db_path: str | None = None,
    limit_per_part: int = 5,
    lcsc_session: RateLimitedSession | None = None,
) -> dict[str, Any]:
    """Scan a schematic, PCB, BOM CSV, or explicit item list for same- and cross-footprint cost-effective alternatives."""
    if items is not None:
        groups = [
            {
                "refs": list(it.get("refs") or [it.get("ref") or f"ITEM{i + 1}"]),
                "qty": int(it.get("qty") or len(it.get("refs") or [1])),
                "value": str(it.get("value") or ""),
                "footprint": str(it.get("footprint") or ""),
                "package": str(it.get("package") or normalize_package(it.get("footprint"))),
                "lcsc_code": library_db.normalize_code(it.get("lcsc_code") or it.get("lcsc")),
                "mpn": it.get("mpn"),
            }
            for i, it in enumerate(items)
        ]
    else:
        target = paths.normalize_path(path)
        if not target.is_file():
            raise FileNotFoundError(f"BOM/schematic/PCB file not found: {target}")
        suf = target.suffix.lower()
        if suf == ".kicad_sch":
            groups = sourcing.extract_schematic_bom(target)["groups"]
        elif suf == ".kicad_pcb":
            groups = _groups_from_pcb(target)
        elif suf == ".csv":
            groups = _groups_from_csv(target)
        else:
            raise ValueError(f"Expected .kicad_sch, .kicad_pcb or .csv, got {target.name}")

    wanted_refs = {r.strip() for r in (refs or []) if r and r.strip()}
    if wanted_refs:
        groups = [g for g in groups if any(r in wanted_refs for r in g.get("refs") or [])]

    b_qty = max(1, int(board_qty))
    results: list[dict[str, Any]] = []
    baseline_total = 0.0
    same_opt_total = 0.0
    cross_opt_total = 0.0
    groups_same_sav = 0
    groups_cross_sav = 0
    extended_to_basic_count = 0

    for g in groups:
        per_board_qty = int(g.get("qty") or len(g.get("refs") or []) or 1)
        total_qty = per_board_qty * b_qty
        res = find_alternatives(
            lcsc_code=g.get("lcsc_code"),
            mpn=g.get("mpn"),
            value=str(g.get("value") or ""),
            footprint=str(g.get("footprint") or ""),
            package=g.get("package"),
            qty=total_qty,
            include_other_footprints=include_other_footprints,
            cost_effective_only=cost_effective_only,
            fabricator=fabricator,
            include_assembly_fee=include_assembly_fee,
            sources=sources,
            db_path=db_path,
            limit=limit_per_part,
            lcsc_session=lcsc_session,
        )
        base_cost_info = (res.get("baseline") or {}).get("cost")
        base_usd = (base_cost_info or {}).get("effective_total_usd")
        same_alts = res["same_footprint_alternatives"]
        other_alts = res["other_footprint_alternatives"]
        best_same = next((a for a in same_alts if a["cost"]["effective_total_usd"] is not None), same_alts[0] if same_alts else None)
        best_other = next((a for a in other_alts if a["cost"]["effective_total_usd"] is not None), other_alts[0] if other_alts else None)

        if base_usd is None and best_same and best_same["cost"]["effective_total_usd"] is not None:
            # Estimate baseline as the first valid same-footprint part if no baseline LCSC was tagged yet.
            base_usd = best_same["cost"]["effective_total_usd"]

        if base_usd is not None:
            baseline_total += base_usd
            same_best_usd = (
                best_same["cost"]["effective_total_usd"]
                if best_same and best_same["cost"]["effective_total_usd"] is not None and best_same["cost"]["effective_total_usd"] < base_usd
                else base_usd
            )
            same_opt_total += same_best_usd
            if same_best_usd < base_usd:
                groups_same_sav += 1
            cross_cand_usd = (
                best_other["cost"]["effective_total_usd"]
                if best_other and best_other["cost"]["effective_total_usd"] is not None
                else same_best_usd
            )
            cross_best_usd = min(same_best_usd, cross_cand_usd)
            cross_opt_total += cross_best_usd
            if cross_best_usd < same_best_usd:
                groups_cross_sav += 1

        if any(a.get("feeder_fee_saved_usd", 0) > 0 for a in (same_alts + other_alts)):
            extended_to_basic_count += 1

        results.append(
            {
                "refs": g.get("refs") or [],
                "qty_per_board": per_board_qty,
                "total_qty": total_qty,
                "value": g.get("value"),
                "footprint": g.get("footprint"),
                "package": g.get("package"),
                "lcsc_code": g.get("lcsc_code"),
                "mpn": g.get("mpn"),
                "baseline": res.get("baseline"),
                "best_same_footprint": best_same,
                "best_other_footprint": best_other,
                "same_footprint_alternatives": same_alts,
                "other_footprint_alternatives": other_alts,
            }
        )

    return {
        "ok": True,
        "board_qty": b_qty,
        "fabricator": fabricator,
        "include_assembly_fee": include_assembly_fee,
        "summary": {
            "total_groups": len(results),
            "groups_with_same_footprint_savings": groups_same_sav,
            "groups_with_other_footprint_savings": groups_cross_sav,
            "extended_to_basic_opportunities": extended_to_basic_count,
            "baseline_total_usd": round(baseline_total, 4),
            "same_footprint_optimized_usd": round(same_opt_total, 4),
            "cross_footprint_optimized_usd": round(cross_opt_total, 4),
            "savings_same_footprint_usd": round(max(0.0, baseline_total - same_opt_total), 4),
            "savings_with_footprint_changes_usd": round(max(0.0, baseline_total - cross_opt_total), 4),
        },
        "items": results,
    }
