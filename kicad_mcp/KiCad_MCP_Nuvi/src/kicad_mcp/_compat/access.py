"""Access-policy checks for path roots and local-session operations."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Policy:
    roots: list[Path] = field(default_factory=list)
    local: bool = True


def _initial_roots() -> list[Path]:
    raw = os.environ.get("KICAD_MCP_ROOTS", "").strip()
    if not raw:
        return []
    out: list[Path] = []
    for entry in raw.split(os.pathsep):
        if entry.strip():
            out.append(Path(entry.strip()).expanduser().resolve())
    return out


POLICY = Policy(
    roots=_initial_roots(),
    local=os.environ.get("KICAD_MCP_TRANSPORT", "stdio").strip().lower() == "stdio",
)


def inside_roots(p: str | os.PathLike, base: Path | None = None) -> bool:
    if not POLICY.roots:
        return True
    q = Path(p).expanduser()
    if not q.is_absolute():
        q = (base or Path.cwd()) / q
    resolved = q.resolve()
    return any(resolved.is_relative_to(root) for root in POLICY.roots)
