"""Resolve the desktop package selected by the serialized shell publisher."""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat
from uuid import uuid4

LEGACY_PACKAGE_NAME = "win-unpacked"
ACTIVE_PACKAGE_FILENAME = "active-package.txt"
PACKAGE_EXE_NAME = "Vibelution.exe"
PACKAGE_ASAR_RELATIVE = Path("resources/app.asar")
PACKAGE_PROVENANCE_RELATIVE = Path("resources/app.asar.unpacked/package-provenance.json")
PACKAGE_FRONTEND_RELATIVE = Path("resources/web-dist")
SLOT_NAME = re.compile(r"pkg-[0-9a-f]{8}")


def _plain_entry(path: Path, *, directory: bool) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if not check(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Invalid desktop package entry: {path}")
    return True


def active_package_dir(project_root: Path | str) -> Path:
    """A missing selector is the original layout. Never interpret its bytes as a path."""
    root = Path(project_root)
    desktop = root / "dist" / "desktop"
    marker = desktop / ACTIVE_PACKAGE_FILENAME
    name = LEGACY_PACKAGE_NAME
    _plain_entry(root / "dist", directory=True)
    _plain_entry(desktop, directory=True)
    if _plain_entry(marker, directory=False):
        with marker.open("rb") as stream:
            name = stream.read(13).decode("ascii")
        if name != LEGACY_PACKAGE_NAME and not SLOT_NAME.fullmatch(name):
            raise ValueError("Invalid desktop package selector")
    package = desktop / name
    if _plain_entry(package, directory=True):
        _plain_entry(package / PACKAGE_EXE_NAME, directory=False)
        if _plain_entry(package / "resources", directory=True):
            _plain_entry(package / PACKAGE_ASAR_RELATIVE, directory=False)
            _plain_entry(package / PACKAGE_FRONTEND_RELATIVE, directory=True)
            if _plain_entry(package / "resources/app.asar.unpacked", directory=True):
                _plain_entry(package / PACKAGE_PROVENANCE_RELATIVE, directory=False)
    return package


def fresh_slot(desktop: Path) -> Path:
    # Same depth and component length as win-unpacked, including on older Windows.
    while True:
        candidate = desktop / f"pkg-{uuid4().hex[:8]}"
        if not os.path.lexists(candidate):
            return candidate


def activate(package: Path) -> None:
    """Commit only after the verified build is in place. The old selection survives any error."""
    if not SLOT_NAME.fullmatch(package.name) or not _plain_entry(package, directory=True):
        raise ValueError("Invalid desktop package slot")
    if not _plain_entry(package / PACKAGE_EXE_NAME, directory=False):
        raise ValueError("Missing desktop executable")
    marker = package.parent / ACTIVE_PACKAGE_FILENAME
    _plain_entry(marker, directory=False)
    scratch = marker.with_suffix(f".{uuid4().hex}.tmp")
    stream = scratch.open("xb")
    try:
        with stream:
            stream.write(package.name.encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(scratch, marker)
    finally:
        scratch.unlink(missing_ok=True)
