from __future__ import annotations

import hashlib
import os
import pathlib
import zipfile

import pytest

from comicapi.archivers.rar import RarArchiver, rar_support
from comicapi.comicarchive import ComicArchive
from comicapi.genericmetadata import GenericMetadata
from comictaggerlib import cbrconvert, cli
from comictaggerlib.md import write_selected_tags
from comictaggerlib.resulttypes import Action, Status

pytestmark = pytest.mark.skipif(not rar_support, reason="rar support")


@pytest.fixture
def convert_config(config):
    config[0].General__convert_cbr_to_cbz = True
    config[0].Runtime_Options__tags_write = ["cr"]
    return config[0]


def names(folder: pathlib.Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def tags_to_write() -> GenericMetadata:
    return GenericMetadata(series="Saga", issue="1", is_empty=False)


def test_saving_tags_replaces_the_cbr_with_a_tagged_cbz(library, trash, convert_config):
    archive = ComicArchive(library / "comic.cbr", hash_archive="md5")
    files, pages = set(archive.archiver.get_filename_list()), archive.get_page_name_list()
    original = (library / "comic.cbr").read_bytes()
    md = tags_to_write()

    assert cbrconvert.can_save_tags(archive, convert_config)
    assert write_selected_tags(archive, md, ["cr"], convert_config) == (["cr"], None)

    assert names(library) == ["comic.cbz"]
    assert (trash / "comic.cbr").read_bytes() == original
    # The open comic carries on as the CBZ.
    assert archive.path == library / "comic.cbz"
    assert archive.is_zip() and archive.is_writable()
    assert archive.get_page_name_list() == pages
    assert archive.read_tags("cr").series == "Saga"
    assert md.original_hash is not None and md.original_hash.hash == hashlib.md5(original).hexdigest()
    with zipfile.ZipFile(archive.path) as cbz:
        assert set(cbz.namelist()) == files | {"ComicInfo.xml"}


def test_nothing_is_converted_while_the_option_is_off(library, trash, config, monkeypatch):
    monkeypatch.setattr(RarArchiver, "exe", "")
    archive = ComicArchive(library / "comic.cbr")

    assert not config[0].General__convert_cbr_to_cbz
    assert not cbrconvert.can_save_tags(archive, config[0])
    assert write_selected_tags(archive, tags_to_write(), ["cr"], config[0])[1] == "cr"
    assert names(library) == ["comic.cbr"]


def test_locked_cbr_is_left_alone(library, convert_config, monkeypatch):
    archive = ComicArchive(library / "comic.cbr")
    monkeypatch.setattr("comicapi.comicarchive.os.access", lambda path, mode: pathlib.Path(path) != archive.path)

    assert not cbrconvert.can_save_tags(archive, convert_config)
    assert archive.read_only_reason() == "This file is locked (read-only) on disk."


@pytest.mark.parametrize("failure", ["read", "listing", "write", "write_error"])
def test_failed_conversion_keeps_only_the_cbr(library, trash, convert_config, monkeypatch, failure):
    archive = ComicArchive(library / "comic.cbr")
    original = archive.path.read_bytes()
    assert archive.get_number_of_pages()

    if failure == "read":

        def unreadable(self, name):
            raise OSError("bad page")

        monkeypatch.setattr(RarArchiver, "read_file", unreadable)
    elif failure == "listing":
        # RarArchiver reports a listing that failed as an empty archive.
        monkeypatch.setattr(RarArchiver, "get_filename_list", lambda self: [])
    elif failure == "write":
        monkeypatch.setattr(ComicArchive, "write_tags", lambda self, md, tag_id: False)
    else:

        def broken(self, md, tag_id):
            raise ValueError("bad tags")

        monkeypatch.setattr(ComicArchive, "write_tags", broken)

    if failure == "write_error":
        with pytest.raises(ValueError, match="bad tags"):
            write_selected_tags(archive, tags_to_write(), ["cr"], convert_config)
    else:
        assert write_selected_tags(archive, tags_to_write(), ["cr"], convert_config) == ([], "cr")

    assert names(library) == ["comic.cbr"]
    assert names(trash) == []
    assert archive.path == library / "comic.cbr"
    assert archive.path.read_bytes() == original


def test_existing_cbz_is_not_overwritten(library, trash, convert_config):
    (library / "comic.cbz").write_bytes(b"another file")
    archive = ComicArchive(library / "comic.cbr")

    assert write_selected_tags(archive, tags_to_write(), ["cr"], convert_config)[1] is None

    assert names(library) == ["comic (1).cbz", "comic.cbz"]
    assert (library / "comic.cbz").read_bytes() == b"another file"
    assert archive.path.name == "comic (1).cbz"


def test_rar_misnamed_as_cbz_keeps_its_name(library, trash, convert_config):
    os.rename(library / "comic.cbr", library / "comic.cbz")
    archive = ComicArchive(library / "comic.cbz")
    assert archive.archiver.name() == "RAR"

    assert write_selected_tags(archive, tags_to_write(), ["cr"], convert_config)[1] is None

    assert names(library) == ["comic.cbz"]
    assert archive.is_zip()
    assert archive.read_tags("cr").series == "Saga"


def test_cbr_that_cannot_be_trashed_is_kept_and_reported(library, convert_config, monkeypatch):
    monkeypatch.setattr(cbrconvert, "move_to_trash", lambda path: False)
    archive = ComicArchive(library / "comic.cbr")

    assert write_selected_tags(archive, tags_to_write(), ["cr"], convert_config)[1] is None

    assert names(library) == ["comic.cbr", "comic.cbz"]
    note = cbrconvert.conversion_note(library / "comic.cbr", archive.path)
    assert note == "converted to CBZ, but comic.cbr couldn't be moved to the Trash"


def test_command_line_save_converts(library, trash, convert_config, capsys):
    convert_config.Commands__command = Action.save
    convert_config.Auto_Tag__metadata = tags_to_write()

    result = cli.CLI(convert_config, {}).process_file_cli(Action.save, str(library / "comic.cbr"))

    assert result.status == Status.success
    assert result.original_path == library / "comic.cbr"
    assert result.renamed_path == library / "comic.cbz"
    assert names(library) == ["comic.cbz"]
    assert "converted to CBZ" in capsys.readouterr().out
