"""Exact-hash privacy controls for public Notion-exported image assets."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import List
from urllib.parse import quote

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


def remove_suppressed_public_assets_recursively(content_root: Path) -> List[Path]:
    """Remove reviewed private images from every historical Notion asset folder.

    Also remove the corresponding image-only Markdown line from the sibling
    exported post, so stale duplicate exports do not retain broken or sensitive
    image references after their exact image blobs have been removed.
    """
    root = Path(content_root)
    if not root.is_dir():
        return []

    removed_all: List[Path] = []
    asset_dirs = sorted(
        (
            path for path in root.rglob("*")
            if path.is_dir()
            and not path.is_symlink()
            and path.name.lower().endswith("_assets")
        ),
        key=lambda item: item.as_posix().casefold(),
    )

    for asset_dir in asset_dirs:
        removed = remove_suppressed_public_assets(asset_dir)
        if not removed:
            continue
        removed_all.extend(removed)

        tokens = set()
        filenames = {image_path.name for image_path in removed}
        for image_path in removed:
            tokens.add(f"{asset_dir.name}/{image_path.name}")
            tokens.add(
                f"{quote(asset_dir.name, safe='')}/{quote(image_path.name, safe='')}"
            )

        # Remove the exact image block from the sibling exported article.
        markdown_path = asset_dir.with_name(asset_dir.name[:-len("_assets")] + ".md")
        if markdown_path.is_file():
            try:
                original = markdown_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                original = None
            if original is not None:
                kept_lines = []
                changed = False
                for line in original.splitlines(keepends=True):
                    references_removed_image = any(token in line for token in tokens)
                    is_image_block_line = (
                        "notion-image" in line
                        or line.lstrip().startswith("![")
                        or line.lstrip().startswith("[![")
                        or '<image source="' in line
                    )
                    if references_removed_image and is_image_block_line:
                        changed = True
                        continue
                    kept_lines.append(line)
                if changed:
                    markdown_path.write_text("".join(kept_lines), encoding="utf-8", newline="")

        # Asset gallery READMEs contain a heading, image preview link, and filename
        # per asset. Remove the whole gallery section for each denied image while
        # leaving all other gallery entries and the introductory text intact.
        gallery_path = asset_dir / "README.md"
        if gallery_path.is_file():
            try:
                gallery_lines = gallery_path.read_text(encoding="utf-8").splitlines(keepends=True)
            except (OSError, UnicodeError):
                gallery_lines = None
            if gallery_lines is not None:
                preamble = []
                sections = []
                current = None
                for line in gallery_lines:
                    if line.startswith("## "):
                        if current is not None:
                            sections.append(current)
                        current = [line]
                    elif current is not None:
                        current.append(line)
                    else:
                        preamble.append(line)
                if current is not None:
                    sections.append(current)

                kept_sections = []
                removed_section = False
                for section in sections:
                    section_text = "".join(section)
                    if any(filename in section_text for filename in filenames):
                        removed_section = True
                        continue
                    kept_sections.append(section)

                if removed_section:
                    updated_gallery = "".join(preamble + [line for section in kept_sections for line in section])
                    gallery_path.write_text(updated_gallery, encoding="utf-8", newline="")

    return removed_all
