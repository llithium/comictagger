"""Save tags to a RAR comic by turning it into a CBZ, for people who don't have (or want) the rar program."""

from __future__ import annotations

import logging
import os
import pathlib
from collections.abc import Callable

from comicapi.archivers import ZipArchiver
from comicapi.comicarchive import ComicArchive
from comicapi.genericmetadata import GenericMetadata
from comictaggerlib.ctsettings.settngs_namespace import SettngsNS

logger = logging.getLogger(__name__)


def will_convert(ca: ComicArchive, config: SettngsNS) -> bool:
    """Whether saving tags to the archive replaces it with a CBZ. Files locked on disk are left alone."""
    return (
        config.General__convert_cbr_to_cbz
        and ca.archiver.name() == "RAR"
        and ca.is_writable(check_archive_status=False)
    )


def can_save_tags(ca: ComicArchive, config: SettngsNS) -> bool:
    return will_convert(ca, config) or ca.is_writable()


def move_to_trash(path: pathlib.Path) -> bool:
    try:
        from PyQt6.QtCore import QFile
    except ImportError:
        logger.warning("Moving files to the Trash needs PyQt6, so %s was kept", path)
        return False
    moved, _ = QFile.moveToTrash(str(path))
    if not moved:
        logger.warning("Could not move %s to the Trash", path)
    return moved


def _export_cbz(ca: ComicArchive) -> pathlib.Path | None:
    """Copy the archive to a new CBZ in the same folder, checking that nothing was left out."""
    exported = ca.export_as_new_zip(ca.path.with_suffix(".cbz"), unique=True)
    if exported is None:
        return None
    if exported.parent != ca.path.parent:
        # Some network drives can't publish the file directly, so the export is in a folder of its own.
        target = ca.path.parent / exported.name
        if not os.path.lexists(target):
            exported.rename(target)
            exported.parent.rmdir()
            exported = target

    pages = ca.get_page_name_list()
    copied = set(ZipArchiver.open(exported).get_filename_list())
    # The original is about to be thrown away. A failed listing would look like an empty archive.
    if not pages or not copied.issuperset(pages) or copied != set(ca.archiver.get_filename_list()):
        logger.error("%s is missing files from %s, so the original was kept", exported, ca.path)
        exported.unlink(missing_ok=True)
        return None
    return exported


def save_as_cbz(ca: ComicArchive, md: GenericMetadata, write: Callable[[ComicArchive], bool]) -> bool:
    """Replace a RAR comic with a CBZ holding the same files plus the tags that write() adds.

    The original goes to the Trash only once the CBZ is complete and tagged. If anything fails before that, the CBZ
    is removed and the original is untouched. Afterwards ca refers to the CBZ.
    """
    original = ca.path
    # The hash identifies the file the comic came from, so take it before there is a new file.
    ca.apply_archive_info_to_metadata(md, hash_archive=ca.hash_archive)
    exported = _export_cbz(ca)
    if exported is None:
        return False
    cbz = ZipArchiver.open(exported)
    try:
        saved = write(ComicArchive(cbz))
    except BaseException:
        exported.unlink(missing_ok=True)
        raise
    if not saved:
        exported.unlink(missing_ok=True)
        return False

    # Switch first: the window drops comics whose file is gone.
    ca.switch_file(cbz)
    if move_to_trash(original) and original.suffix.casefold() == ".cbz" and not os.path.lexists(original):
        # A RAR that was misnamed .cbz had the name the new file wanted.
        ca.rename(original)
    logger.info("Converted %s to %s", original, ca.path)
    return True


def conversion_note(before: pathlib.Path, after: pathlib.Path) -> str:
    """Describe what a save did to a comic's file, or "" if it kept its file."""
    if before == after:
        return ""
    if os.path.lexists(before):
        return f"converted to CBZ, but {before.name} couldn't be moved to the Trash"
    return "converted to CBZ"
