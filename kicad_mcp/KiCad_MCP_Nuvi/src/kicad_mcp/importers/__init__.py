"""Unified non-KiCad EDA importers (Altium, OrCAD, Eagle, EasyEDA, PDF, Image, kicad-cli boards)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import kicad_cli, paths
from .._compat import default_install
from .._compat.errors import ToolInputError
from .altium import importer as altium_importer
from .eagle import import_eagle
from .easyeda import import_easyeda
from .image import importer as image_importer
from .orcad import importer as orcad_importer
from .pdf import importer as pdf_importer

SUPPORTED_FORMATS = (
    "auto",
    "altium",
    "orcad",
    "eagle",
    "easyeda",
    "pdf",
    "image",
    "pdf_image",
    "pads",
    "cadstar",
    "fabmaster",
    "pcad",
    "solidworks",
    "allegro",
)

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
_CLI_BOARD_FORMATS = {"pads", "cadstar", "fabmaster", "pcad", "solidworks"}


def detect_format(sources: str | list[str]) -> str:
    """Infer EDA source format from file extension(s) or directory contents."""
    items = [sources] if isinstance(sources, (str, Path)) else list(sources or [])
    if not items:
        raise ToolInputError("No input sources provided.")
    all_files: list[Path] = []
    for raw in items:
        p = Path(raw).expanduser()
        if p.is_dir():
            all_files.extend(f for f in sorted(p.iterdir()) if f.is_file())
        else:
            all_files.append(p)
    suffixes = {f.suffix.lower() for f in all_files}
    if suffixes & {".schdoc", ".pcbdoc", ".prjpcb"}:
        return "altium"
    if suffixes & {".dsn", ".max"}:
        return "orcad"
    if suffixes & {".sch", ".brd"}:
        # Distinguish Eagle XML .sch/.brd from binary Allegro .brd
        for f in all_files:
            if f.suffix.lower() == ".brd" and f.is_file():
                head = f.read_bytes()[:64].lstrip()
                if not head.startswith(b"<"):
                    return "allegro"
        return "eagle"
    if suffixes & {".epro", ".json"}:
        return "easyeda"
    if ".pdf" in suffixes:
        return "pdf"
    if suffixes & _IMAGE_SUFFIXES:
        return "image"
    if ".pcb" in suffixes or ".asc" in suffixes:
        return "pads"
    raise ToolInputError(
        f"Cannot auto-detect EDA format from {[f.name for f in all_files[:5]]}.",
        remedy=f"Pass format explicitly: {', '.join(SUPPORTED_FORMATS)}.",
    )


def import_project(
    sources: str | list[str],
    format: str = "auto",
    output_dir: str | None = None,
    project_name: str | None = None,
    overwrite: bool = False,
    board: str | bool | None = None,
    schematic: str | None = None,
    pages: list[int] | None = None,
    net_scope: str = "global",
    mode: str = "auto",
    project: str | None = None,
    dpi: float | None = None,
    circuit: dict | None = None,
) -> dict[str, Any] | list[Any]:
    """Import a project, schematic, or board from non-KiCad EDA tools into KiCad."""
    fmt = (format or "auto").strip().lower()
    if fmt not in SUPPORTED_FORMATS:
        raise ToolInputError(
            f"Unsupported import format {format!r}.",
            remedy=f"Use one of: {', '.join(SUPPORTED_FORMATS)}.",
        )
    if fmt == "auto":
        fmt = detect_format(sources)

    first = sources[0] if isinstance(sources, list) else sources

    if fmt == "altium":
        inputs = altium_importer.check_inputs(
            sources,
            output_dir=output_dir,
            project_name=project_name,
            overwrite=overwrite,
        )
        res = altium_importer.convert(default_install(), inputs)
        return {"ok": True, "format": "altium", **res}

    if fmt == "orcad":
        res = orcad_importer.convert(
            default_install(),
            first,
            output_dir=output_dir,
            project_name=project_name,
            overwrite=overwrite,
            board=board,
            schematic=schematic,
        )
        return {"ok": True, "format": "orcad", **res}

    if fmt == "eagle":
        return import_eagle(
            first,
            schematic_file=schematic,
            output_dir=output_dir,
            project_name=project_name,
            overwrite=overwrite,
        )

    if fmt == "easyeda":
        return import_easyeda(
            first,
            output_dir=output_dir,
            project_name=project_name,
            overwrite=overwrite,
        )

    if fmt == "pdf":
        res = pdf_importer.convert(
            default_install(),
            first,
            output_dir=output_dir,
            project_name=project_name,
            overwrite=overwrite,
            pages=pages,
            net_scope=net_scope,
            mode=mode,
            project=project,
        )
        return {"ok": True, "format": "pdf", **res}

    if fmt == "image":
        res = image_importer.convert_image(
            default_install(),
            first,
            output_dir=output_dir,
            project_name=project_name,
            overwrite=overwrite,
            net_scope=net_scope,
            circuit=circuit,
            mode=mode,
            project=project,
            dpi=dpi,
        )
        if isinstance(res, dict):
            return {"ok": True, "format": "image", **res}
        return res

    if fmt == "pdf_image":
        res = image_importer.convert_pdf_image(
            default_install(),
            first,
            output_dir=output_dir,
            project_name=project_name,
            overwrite=overwrite,
            pages=pages,
            net_scope=net_scope,
            dpi=dpi or 300,
            circuit=circuit,
            mode=mode,
            project=project,
        )
        if isinstance(res, dict):
            return {"ok": True, "format": "pdf_image", **res}
        return res

    # Board-only kicad-cli formats (pads, cadstar, fabmaster, pcad, solidworks, allegro)
    cli_fmt = "auto" if fmt == "allegro" else fmt
    src_path = paths.normalize_path(first)
    out_pcb = (
        paths.normalize_path(output_dir) / f"{project_name or src_path.stem}.kicad_pcb"
        if output_dir
        else src_path.with_suffix(".kicad_pcb")
    )
    res = kicad_cli.import_pcb(src_path, output_path=out_pcb, format=cli_fmt)
    return {"ok": bool(res.get("exists")), "requested_format": fmt, **res}
