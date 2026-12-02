"""Exact-hash privacy controls for public Notion-exported image assets."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import List

# Git blob SHA-1s for the three exact raster images visually confirmed to expose
# account-contact or workspace identifiers in the public archive.
SUPPRESSED_PUBLIC_IMAGE_BLOB_SHA1S = frozenset({
    "59b6159076f0cdbeb07356cc30836bc06de6ad1c",
    "6fdb44a264e5b2dfcf713e3200874126d7898cf6",
    "b8c1398c547a60af6a53d791f15b08a62a4b02e3",
})
SUPPRESSED_PUBLIC_ASSET = "__SSS_PUBLIC_ASSET_SUPPRESSED__"

_PUBLIC_IMAGE_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff",
})


def git_blob_sha1_from_file(path: Path, byte_length: int | None = None) -> str:
    """Return the SHA-1 Git uses for a blob, including the object header."""
    file_path = Path(path)
    if byte_length is None:
        byte_length = file_path.stat().st_size
    digest = hashlib.sha1()
    digest.update(f"blob {int(byte_length)}\0".encode("ascii"))
    with file_path.open("rb") as file_handle:
        for chunk in iter(lambda: file_handle.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def remove_suppressed_public_assets(asset_dir: Path) -> List[Path]:
    """Remove only exact previously reviewed image blobs from one page asset folder."""
    folder = Path(asset_dir)
    if not folder.is_dir():
        return []

    removed: List[Path] = []
    for candidate in sorted(folder.iterdir(), key=lambda item: item.name.casefold()):
        if (
            not candidate.is_file()
            or candidate.is_symlink()
            or candidate.name.lower() == "readme.md"
            or candidate.suffix.lower() not in _PUBLIC_IMAGE_EXTENSIONS
        ):
            continue
        try:
            digest = git_blob_sha1_from_file(candidate)
        except OSError:
            continue
        if digest in SUPPRESSED_PUBLIC_IMAGE_BLOB_SHA1S:
            candidate.unlink()
            removed.append(candidate)
    return removed
