"""kicad-cli wrapper functions compatible with imported Altium/OrCAD/PDF/Image pipelines."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from .. import kicad_cli
from .errors import CliError, ToolInputError

DEFAULT_TIMEOUT = 180
FALLBACK_SCH_VERSION = 20260306

_MINIMAL_SCH = (
    '(kicad_sch (version 20231120) (generator "kicad-mcp") '
    '(uuid "00000000-0000-0000-0000-000000000000") (paper "A4") (lib_symbols) '
    '(sheet_instances (path "/" (page "1"))))\n'
)


def _cli_path(install) -> Path:
    if install is not None and getattr(install, "cli_path", None):
        return Path(install.cli_path)
    try:
        return kicad_cli.find_kicad_cli()
    except FileNotFoundError as exc:
        raise CliError(
            str(exc),
            remedy="Install KiCad 10 or set the KICAD_CLI environment variable.",
        ) from exc


def run_cli(install, args: list[str], timeout: int = DEFAULT_TIMEOUT) -> dict:
    cli_path = _cli_path(install)
    cmd = [str(cli_path), *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise CliError(
            f"kicad-cli timed out after {timeout}s: {' '.join(args)}",
            remedy="Increase the timeout, or check the file is not corrupt.",
        ) from exc
    except OSError as exc:
        raise CliError(f"Could not run kicad-cli: {exc}") from exc

    return {
        "command": " ".join(args),
        "returncode": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def schematic_format_version(install=None) -> int:
    try:
        cli_path = _cli_path(install)
        stamp = cli_path.stat().st_mtime_ns
    except (OSError, CliError):
        return FALLBACK_SCH_VERSION
    return _format_version_cached(str(cli_path), stamp)


@lru_cache(maxsize=4)
def _format_version_cached(cli_path: str, stamp: int) -> int:
    with tempfile.TemporaryDirectory(prefix="kicad-mcp-") as tmp:
        probe = Path(tmp) / "probe.kicad_sch"
        probe.write_text(_MINIMAL_SCH, encoding="utf-8")
        try:
            result = run_cli(
                SimpleNamespace(cli_path=Path(cli_path)),
                ["sch", "upgrade", "--force", str(probe)],
                timeout=60,
            )
        except CliError:
            return FALLBACK_SCH_VERSION
        match = re.search(r"\(version (\d+)\)", probe.read_text(encoding="utf-8"))
    if result["returncode"] != 0 or not match:
        return FALLBACK_SCH_VERSION
    return int(match.group(1))


def _require_file(path: str | Path, suffix: str) -> Path:
    p = Path(path)
    if not p.is_file():
        raise ToolInputError(
            f"File not found: {p}", remedy=f"Pass a full path to a {suffix} file."
        )
    if p.suffix != suffix:
        raise ToolInputError(
            f"Expected a {suffix} file, got {p.name}",
            remedy=f"Pass a {suffix} file.",
        )
    return p


def _staging(out: Path) -> Path:
    return out.with_name(f"{out.stem}.{os.getpid()}-{uuid.uuid4().hex[:8]}.part{out.suffix}")


def _publish(staged: Path, out: Path, check=None) -> bool:
    try:
        ok = staged.is_file() and staged.stat().st_size > 0 and (check is None or check(staged))
        if ok:
            if out.is_file():
                shutil.copymode(out, staged)
            os.replace(staged, out)
        return ok
    finally:
        staged.unlink(missing_ok=True)


def export_netlist(
    install,
    schematic: str | Path,
    output: str | Path | None = None,
    fmt: str = "kicadxml",
    variant: str | None = None,
) -> dict:
    src = _require_file(schematic, ".kicad_sch")
    out = Path(output) if output else src.with_suffix(".net.xml" if fmt == "kicadxml" else ".net")
    staged = _staging(out)
    args = ["sch", "export", "netlist", "--format", fmt]
    if variant:
        args.extend(["--variant", variant])
    args.extend(["-o", str(staged), str(src)])
    result = run_cli(install, args)
    result["output_file"] = str(out) if _publish(staged, out) else None
    return result


def parse_kicadxml_netlist(path: str | Path) -> dict:
    p = Path(path)
    if not p.is_file():
        raise ToolInputError(f"Netlist not found: {p}")
    root = ET.parse(p).getroot()

    components = []
    for comp in root.findall("./components/comp"):
        fields = {
            f.get("name", ""): (f.text or "")
            for f in comp.findall("./fields/field")
        }
        libsource = comp.find("./libsource")
        components.append(
            {
                "reference": comp.get("ref", ""),
                "value": (comp.findtext("value") or "").strip(),
                "footprint": (comp.findtext("footprint") or "").strip(),
                "datasheet": (comp.findtext("datasheet") or "").strip(),
                "library": libsource.get("lib", "") if libsource is not None else "",
                "part": libsource.get("part", "") if libsource is not None else "",
                "fields": fields,
            }
        )

    nets = []
    for net in root.findall("./nets/net"):
        nodes = [
            {"reference": n.get("ref", ""), "pin": n.get("pin", ""), "function": n.get("pinfunction", "")}
            for n in net.findall("node")
        ]
        nets.append(
            {
                "name": net.get("name", ""),
                "code": net.get("code", ""),
                "node_count": len(nodes),
                "nodes": nodes,
            }
        )

    return {
        "source": str(p),
        "component_count": len(components),
        "net_count": len(nets),
        "components": components,
        "nets": nets,
    }


def erc_violation_count(install, schematic: str | Path) -> int:
    src = _require_file(schematic, ".kicad_sch")
    out = src.with_suffix(".erc.json")
    result = run_cli(install, ["sch", "erc", "--format", "json", "-o", str(out), str(src)])
    try:
        report = json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CliError(
            f"ERC produced no readable report for {src.name}: {result.get('stderr') or exc}"
        ) from exc
    return sum(len(sheet.get("violations", [])) for sheet in report.get("sheets", []))
