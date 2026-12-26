"""Schematic sheet hierarchy helpers used by importers."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from . import sexpr

PROJECT_SEARCH_DEPTH = 3


@dataclass
class SheetPlace:
    path: Path
    project: str
    paths: list[str]
    root: Path | None = None
    others: dict[Path, sexpr.SExpr] = field(default_factory=dict)

    def taken_references(self) -> set[str]:
        out: set[str] = set()
        for tree in self.others.values():
            out |= symbol_references(tree, self.project)
        return out


def find_project_dir(path: str | Path) -> Path | None:
    path = Path(os.path.abspath(path))
    start = path if path.is_dir() else path.parent
    for folder in [start, *start.parents][: PROJECT_SEARCH_DEPTH + 1]:
        if any(folder.glob("*.kicad_pro")):
            return folder
    return None


def _walk(root: Path) -> tuple[dict[str, list[str]], dict[str, tuple[Path, sexpr.SExpr | None]]]:
    uses: dict[str, list[str]] = {}
    trees: dict[str, tuple[Path, sexpr.SExpr | None]] = {}

    def load(file: Path) -> sexpr.SExpr | None:
        key = _norm(file)
        if key not in trees:
            try:
                trees[key] = (file, sexpr.parse(file.read_text(encoding="utf-8")))
            except (OSError, SyntaxError, UnicodeDecodeError):
                trees[key] = (file, None)
        return trees[key][1]

    def visit(file: Path, prefix: str, chain: tuple[str, ...]) -> None:
        tree = load(file)
        for sheet in sexpr.children(tree or [], "sheet"):
            name = _property(sheet, "Sheetfile") or _property(sheet, "Sheet file")
            uid = sexpr.value(sheet, "uuid")
            if not name or not uid:
                continue
            child = Path(os.path.abspath(file.parent / name))
            if _norm(child) in chain:
                continue
            sheet_path = f"{prefix}/{uid}"
            uses.setdefault(_norm(child), []).append(sheet_path)
            visit(child, sheet_path, chain + (_norm(child),))

    root_tree = load(root)
    if root_tree is None:
        return {}, {}
    root_path = f"/{sexpr.value(root_tree, 'uuid', '')}"
    uses[_norm(root)] = [root_path]
    visit(root, root_path, (_norm(root),))
    return uses, trees


def symbol_references(tree: sexpr.SExpr, project: str) -> set[str]:
    out: set[str] = set()
    for symbol in sexpr.children(tree, "symbol"):
        ref = _property(symbol, "Reference")
        if ref:
            out.add(ref)
        for node in sexpr.children(sexpr.child(symbol, "instances") or [], "project"):
            if len(node) > 1 and node[1] == project:
                for p in sexpr.children(node, "path"):
                    value = sexpr.value(p, "reference")
                    if value is not None:
                        out.add(str(value))
    return out


def power_nets(tree: sexpr.SExpr) -> dict[str, str]:
    definitions = {
        str(node[1]): node
        for node in sexpr.children(sexpr.child(tree, "lib_symbols") or [], "symbol")
        if len(node) > 1
    }
    out: dict[str, str] = {}
    for symbol in sexpr.children(tree, "symbol"):
        lib_id = str(sexpr.value(symbol, "lib_id", ""))
        definition = definitions.get(lib_id)
        if definition is not None and is_global_power(definition):
            value = _property(symbol, "Value")
            if value and value != "PWR_FLAG":
                out.setdefault(value, lib_id)
    return out


def is_global_power(definition: sexpr.SExpr) -> bool:
    flag = sexpr.child(definition, "power")
    return flag is not None and not (len(flag) > 1 and sexpr.as_text(flag[1]) == "local")


def label_names(tree: sexpr.SExpr, kind: str) -> set[str]:
    return {str(n[1]) for n in sexpr.children(tree, kind) if len(n) > 1}


def _property(node: sexpr.SExpr, name: str) -> str:
    for prop in sexpr.children(node, "property"):
        if len(prop) >= 3 and prop[1] == name:
            return str(prop[2])
    return ""


def _norm(path: Path) -> str:
    return os.path.normcase(str(path))
