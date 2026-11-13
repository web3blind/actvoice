from __future__ import annotations

import unicodedata
from pathlib import Path


def path_component(value: str) -> str:
    """Reject unsafe components without rewriting callers' custom identifiers."""
    if (not value or value in {".", ".."} or "/" in value or "\\" in value
            or any(unicodedata.category(char) == "Cc" for char in value)):
        raise ValueError("unsafe path component")
    return value


def checked_path(parent: Path, name: str) -> Path:
    """Reject pre-existing redirects; this is preflight, not a race-proof open."""
    path = parent / name
    if path.resolve() != path:
        raise ValueError("render path redirects outside its expected location")
    return path
