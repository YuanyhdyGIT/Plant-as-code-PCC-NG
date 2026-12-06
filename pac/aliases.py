"""Party and technology names in the source package that this repository replaces.

curation/name_aliases.yaml maps each name (whole words, applied in file order) to its alias.
Every generated file is passed through `alias_tree` at the end of tools/build_plant.py, so a
rebuild from the package keeps the aliases. The source documents themselves are unchanged;
`resolve_source` finds a renamed document's real file by its document id.
"""
from __future__ import annotations

import pathlib
import re

import yaml


def load_aliases(root) -> dict:
    f = pathlib.Path(root) / "curation" / "name_aliases.yaml"
    if not f.exists():
        return {}
    return (yaml.safe_load(f.read_text()) or {}).get("aliases") or {}


def apply_text(s: str, aliases: dict) -> str:
    for old, new in aliases.items():
        s = re.sub(rf"\b{re.escape(old)}\b", new, s)
    return s


def apply_aliases(obj, aliases: dict):
    """Replace aliased names in every text value of a YAML-like object."""
    if isinstance(obj, dict):
        return {k: apply_aliases(v, aliases) for k, v in obj.items()}
    if isinstance(obj, list):
        return [apply_aliases(v, aliases) for v in obj]
    if isinstance(obj, str):
        return apply_text(obj, aliases)
    return obj


def alias_tree(root) -> int:
    """Apply the aliases to every generated file (areas/ and sources/documents.yaml)."""
    root = pathlib.Path(root)
    aliases = load_aliases(root)
    n = 0
    for f in [*root.glob("areas/**/*.yaml"), root / "sources" / "documents.yaml"]:
        if f.exists():
            s = f.read_text()
            t = apply_text(s, aliases)
            if t != s:
                f.write_text(t)
                n += 1
    return n


def resolve_source(pkg: pathlib.Path, rel: str, doc_id: str) -> pathlib.Path:
    """The package file for a document: its registered path, or (after aliasing) the file whose
    name starts with the same document id and revision."""
    f = pkg / rel
    if f.exists():
        return f
    stem = pathlib.Path(rel).name.split(" - ")[0]
    hits = sorted((pkg / rel).parent.glob(f"{stem} - *")) if (pkg / rel).parent.exists() else []
    return hits[0] if len(hits) == 1 else f
