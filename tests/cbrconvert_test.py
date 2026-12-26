from __future__ import annotations

import hashlib
import os
import pathlib
import shutil
import zipfile

import pytest

from comicapi.archivers.rar import RarArchiver, rar_support
from comicapi.comicarchive import ComicArchive
from comicapi.genericmetadata import GenericMetadata
from comictaggerlib import cbrconvert, cli
from comictaggerlib.md import write_selected_tags
from comictaggerlib.resulttypes import Action, MatchStatus, Result, Status
from testing.filenames import datadir

pytestmark = pytest.mark.skipif(not rar_support, reason="rar support")


@pytest.fixture
def trash(tmp_path, monkeypatch):
    folder = tmp_path / "trash"
    folder.mkdir()

    def move(path: pathlib.Path) -> bool:
        shutil.move(path, folder / path.name)
        return True

    monkeypatch.setattr(cbrconvert, "move_to_trash", move)
    return folder


@pytest.fixture
def library(tmp_path, monkeypatch):
    """A folder with one CBR, on a computer without the rar program."""
    monkeypatch.setattr(RarArchiver, "is_writable", lambda self: False)
    folder = tmp_path / "library"
    folder.mkdir()
    shutil.copy(datadir / "fake_cbr.cbr", folder / "comic.cbr")
    return folder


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


@pytest.fixture
def window(workspace, library, qtbot):
    """The app with the CBR open, and rar's setup help already seen."""
    workspace.config[0].Runtime_Options__tags_write = ["cr"]
    workspace.config[0].Runtime_Options__tags_read = ["cr"]
    workspace.config[0].General__convert_cbr_to_cbz = True
    workspace.fileSelectionList.add_path_list([str(library)])
    qtbot.waitUntil(lambda: workspace.comic_archive is not None)
    return workspace


def row_state(window, name: str) -> list[str]:
    files = window.fileSelectionList
    rows = [row for row in range(files.twList.rowCount()) if files.row_path(row).name == name]
    assert len(rows) == 1
    return [label for label, _tone in files.statuses(rows[0])]


def test_editor_save_converts_the_open_comic(window, library, trash):
    files = window.fileSelectionList
    assert "Read-only" not in row_state(window, "comic.cbr")
    assert "[read only]" not in window.windowTitle()
    window.leSeries.setText("Saga")

    assert window.write_tags()

    assert names(library) == ["comic.cbz"]
    assert row_state(window, "comic.cbz") == ["Tagged"]
    assert files.get_current_list_row(str(library / "comic.cbz"))[1] is window.comic_archive
    assert files.get_current_list_row(str(library / "comic.cbr"))[0] == -1
    assert "comic.cbz" in window.windowTitle()
    assert window.leSeries.text() == "Saga"
    assert window.statusBar().currentMessage() == "comic.cbr was converted to CBZ"

    # Opening the folder again doesn't list the comic twice.
    files.add_path_item(str(library / "comic.cbz"))
    assert files.twList.rowCount() == 1


def test_auto_tag_converts_and_the_review_follows(window, library, trash, qtbot, monkeypatch):
    from comictaggerlib import autotagprogresswindow
    from comictaggerlib.autotagreview import Outcome
    from comictaggerlib.autotagstartwindow import AutoTagSettings

    def identify(ca, *args, **kwargs):
        return Result(Action.save, Status.success, ca.path, match_status=MatchStatus.good_match, md=tags_to_write())

    monkeypatch.setattr(autotagprogresswindow, "identify_comic", identify)
    window.fileSelectionList.select_all()
    assert window.conversion_notice(window.fileSelectionList.get_selected_archive_list())

    window._start_auto_tag(AutoTagSettings(remove_after_success=False, clear_tags=False, search_string=""))
    qtbot.waitUntil(lambda: not window.autoTagReview.running)

    assert names(library) == ["comic.cbz"]
    (item,) = window.autoTagReview.items
    assert (item.outcome, item.name, item.reason) == (Outcome.tagged, "comic.cbz", "Tagged, converted to CBZ")
    assert row_state(window, "comic.cbz") == ["Matched"]
    assert window.comic_archive.path == library / "comic.cbz"
    assert window.leSeries.text() == "Saga"


def test_review_save_converts_and_updates_the_list(window, library, trash, qtbot, monkeypatch):
    from comictaggerlib.resulttypes import OnlineMatchResults

    archive = window.comic_archive
    results = OnlineMatchResults()
    results.record(Result(Action.save, Status.write_failure, archive.path, md=tags_to_write()))
    window.show_auto_tag_review(results, config=window.config[0], archives=[archive])
    review = window.autoTagReview

    with qtbot.waitSignal(review.matchesWritten):
        review.accept_current()

    assert names(library) == ["comic.cbz"]
    assert [(item.name, item.reason) for item in review.items] == [("comic.cbz", "Written on retry, converted to CBZ")]
    assert row_state(window, "comic.cbz") == ["Manual match"]


def test_turning_the_option_on_in_settings_unlocks_open_cbrs(window):
    from comictaggerlib.settingswindow import SettingsWindow

    def accept_with(checked: bool) -> None:
        window.settingswin = SettingsWindow(window, window.config, window.talkers)
        window.settingswin.cbxConvertCbr.setChecked(checked)
        window.settingswin.accept()
        window.settings_accept()

    accept_with(False)
    assert "Read-only" in row_state(window, "comic.cbr")
    assert "[read only]" in window.windowTitle()

    accept_with(True)
    assert "Read-only" not in row_state(window, "comic.cbr")
    assert "[read only]" not in window.windowTitle()
