"""Compatibility helpers bridging ported importers and reverse-engineering modules to kicad_mcp."""

from __future__ import annotations

from types import SimpleNamespace

from .. import kicad_cli


def default_install() -> SimpleNamespace:
    """Return an install descriptor pointing at the resolved ``kicad-cli`` binary."""
    return SimpleNamespace(cli_path=kicad_cli.find_kicad_cli())
