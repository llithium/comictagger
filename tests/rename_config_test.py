from __future__ import annotations

import pathlib
import shutil
from unittest.mock import Mock

import pytest

pytest.importorskip("PyQt6")

from PyQt6 import QtWidgets

from comicapi.comicarchive import ComicArchive
from comicapi.genericmetadata import GenericMetadata
from comictaggerlib.cli import CLI
from comictaggerlib.filerenamer import same_folder
from comictaggerlib.renamewindow import OptionalMessageDialog, RenameWindow
from comictaggerlib.resulttypes import Status
from comictaggerlib.settingswindow import SettingsWindow


def test_settings_gui_and_cli_preview_the_same_rename(config, tmp_path, tmp_comic, qtbot):
    settings = config.values
    settings.File_Rename__template = "{series} #{issue}"
    settings.File_Rename__issue_number_padding = 2
    settings.File_Rename__move = True
    settings.File_Rename__dir = str(tmp_path / "library")
    settings.Runtime_Options__tags_read = ["cr"]
    settings.Runtime_Options__dryrun = True
    original_path = tmp_comic.path
    metadata = GenericMetadata(series="Sample Comic", issue="3")
    assert tmp_comic.write_tags(metadata, "cr")

    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    preview = SettingsWindow(parent, config, {}, rename_example=lambda: (metadata, original_path.name))
    rename = RenameWindow(parent, [tmp_comic], ["cr"], config, {})
    expected = tmp_path / "library" / "Sample Comic #03.cbz"

    assert preview.rename_test_name == expected.name
    assert rename.twList.item(0, 0).text() == str(expected.parent)
    assert rename.twList.item(0, 2).text() == expected.name
    result = CLI(settings, {}).rename(tmp_comic)
    assert result.status == Status.success
    assert result.renamed_path == expected
    assert original_path.is_file()
    assert not expected.exists()

    rename.accept()
    assert expected.is_file()
    assert not original_path.exists()


def test_rename_target_lookup_failure_is_reported_without_stopping_other_archives(
    config, tmp_path, tmp_comic, qtbot, monkeypatch
):
    settings = config.values
    settings.File_Rename__template = "{series}"
    settings.File_Rename__move = True
    library = tmp_path / "library"
    settings.File_Rename__dir = str(library)
    settings.Runtime_Options__tags_read = ["cr"]
    second_path = tmp_path / "second.cbz"
    shutil.copyfile(tmp_comic.path, second_path)
    second = ComicArchive(second_path)
    assert tmp_comic.write_tags(GenericMetadata(series="Blocked"), "cr")
    assert second.write_tags(GenericMetadata(series="Allowed"), "cr")
    blocked_target = library / "Blocked.cbz"
    allowed_target = library / "Allowed.cbz"
    original_path = tmp_comic.path

    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    dialog = RenameWindow(parent, [tmp_comic, second], ["cr"], config, {})
    critical = Mock()
    monkeypatch.setattr(OptionalMessageDialog, "critical", critical)
    exists = pathlib.Path.exists

    def check_exists(path):
        if path == blocked_target:
            raise PermissionError("Cannot inspect rename destination")
        return exists(path)

    monkeypatch.setattr(pathlib.Path, "exists", check_exists)

    dialog.accept()

    assert original_path.is_file()
    assert allowed_target.is_file()
    assert not second_path.exists()
    message = critical.call_args.args[2]
    assert original_path.name in message
    assert blocked_target.name in message
    assert "Cannot inspect rename destination" in message
    assert CLI(settings, {}).rename(tmp_comic).status == Status.write_failure


@pytest.mark.parametrize("move", [False, True])
def test_kapowarr_naming_only_moves_files_when_move_is_checked(config, tmp_path, tmp_comic, qtbot, move):
    settings = config.values
    settings.File_Rename__kapowarr_naming = True
    settings.File_Rename__move = move
    settings.File_Rename__only_move = False
    library = tmp_path / "library"
    settings.File_Rename__dir = str(library)
    settings.Runtime_Options__tags_read = ["cr"]
    settings.Runtime_Options__dryrun = True
    original_path = tmp_comic.path
    metadata = GenericMetadata(series="Vampirella", issue="12", year=1971, volume=1)
    assert tmp_comic.write_tags(metadata, "cr")

    expected_name = "Vampirella (1971) Volume 01 Issue 012.cbz"
    expected = (library if move else original_path.parent) / expected_name

    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    preview = SettingsWindow(parent, config, {}, rename_example=lambda: (metadata, original_path.name))
    assert preview.rename_test_name == expected_name
    assert preview.lblDir.text() == (str(library.resolve()) if move else "")

    rename = RenameWindow(parent, [tmp_comic], ["cr"], config, {})
    assert rename.twList.item(0, 0).text() == str(expected.parent)
    assert rename.twList.item(0, 2).text() == expected_name

    result = CLI(settings, {}).rename(tmp_comic)
    assert result.status == Status.success
    assert result.renamed_path == expected

    rename.accept()
    assert expected.is_file()
    assert not original_path.exists()
    assert library.exists() == move


def test_kapowarr_naming_without_move_does_not_need_a_destination(config, tmp_path, tmp_comic, qtbot):
    settings = config.values
    settings.File_Rename__kapowarr_naming = True
    settings.File_Rename__move = False
    settings.File_Rename__only_move = False
    settings.File_Rename__dir = ""
    settings.Runtime_Options__tags_read = ["cr"]
    settings.Runtime_Options__dryrun = True
    assert tmp_comic.write_tags(GenericMetadata(series="Vampirella", issue="12", year=1971), "cr")

    result = CLI(settings, {}).rename(tmp_comic)

    assert result.status == Status.success
    assert result.renamed_path == tmp_comic.path.parent / "Vampirella (1971) Volume 01 Issue 012.cbz"


def test_moving_kapowarr_renames_still_requires_a_destination(config, tmp_comic):
    settings = config.values
    settings.File_Rename__kapowarr_naming = True
    settings.File_Rename__move = True
    settings.File_Rename__only_move = False
    settings.File_Rename__dir = ""
    settings.Runtime_Options__tags_read = ["cr"]
    settings.Runtime_Options__dryrun = True
    assert tmp_comic.write_tags(GenericMetadata(series="Vampirella", issue="12", year=1971), "cr")

    assert CLI(settings, {}).rename(tmp_comic).status == Status.rename_failure


def test_rename_window_quick_toggles_update_settings_and_preview(config, tmp_path, tmp_comic, qtbot):
    settings = config.values
    settings.File_Rename__template = "{series} #{issue}"
    settings.File_Rename__issue_number_padding = 3
    settings.File_Rename__kapowarr_naming = False
    settings.File_Rename__move = False
    settings.File_Rename__only_move = False
    library = tmp_path / "library"
    settings.File_Rename__dir = str(library)
    settings.Runtime_Options__tags_read = ["cr"]
    original_path = tmp_comic.path
    assert tmp_comic.write_tags(GenericMetadata(series="Vampirella", issue="12", year=1971), "cr")

    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    rename = RenameWindow(parent, [tmp_comic], ["cr"], config, {})
    assert not rename.cbxMoveFiles.isChecked()
    assert not rename.cbxKapowarrNaming.isChecked()
    assert str(library) in rename.cbxMoveFiles.toolTip()
    assert rename.twList.item(0, 0).text() == str(original_path.parent)
    assert rename.twList.item(0, 2).text() == "Vampirella #012.cbz"

    rename.cbxMoveFiles.setChecked(True)
    assert settings.File_Rename__move
    assert rename.twList.item(0, 0).text() == str(library)

    rename.cbxKapowarrNaming.setChecked(True)
    assert settings.File_Rename__kapowarr_naming
    assert rename.twList.item(0, 2).text() == "Vampirella (1971) Volume 01 Issue 012.cbz"

    rename.cbxMoveFiles.setChecked(False)
    assert not settings.File_Rename__move
    assert rename.twList.item(0, 0).text() == str(original_path.parent)

    rename.accept()
    assert (original_path.parent / "Vampirella (1971) Volume 01 Issue 012.cbz").is_file()
    assert not library.exists()


def test_rename_window_move_toggle_is_locked_on_with_only_move(config, tmp_path, tmp_comic, qtbot):
    settings = config.values
    settings.File_Rename__kapowarr_naming = False
    settings.File_Rename__move = False
    settings.File_Rename__only_move = True
    settings.File_Rename__dir = str(tmp_path / "library")
    settings.Runtime_Options__tags_read = ["cr"]
    assert tmp_comic.write_tags(GenericMetadata(series="Vampirella", issue="12"), "cr")

    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    rename = RenameWindow(parent, [tmp_comic], ["cr"], config, {})

    assert rename.cbxMoveFiles.isChecked()
    assert not rename.cbxMoveFiles.isEnabled()
    assert not rename.cbxKapowarrNaming.isEnabled()


def test_rename_window_marks_only_files_that_change_folder(config, tmp_path, tmp_comic, qtbot):
    settings = config.values
    settings.File_Rename__template = "{series}"
    settings.File_Rename__kapowarr_naming = False
    settings.File_Rename__move = False
    settings.File_Rename__only_move = False
    library = tmp_path / "library"
    library.mkdir()
    settings.File_Rename__dir = str(library)
    settings.Runtime_Options__tags_read = ["cr"]
    already_there = library / "second.cbz"
    shutil.copyfile(tmp_comic.path, already_there)
    second = ComicArchive(already_there)
    assert tmp_comic.write_tags(GenericMetadata(series="Moving"), "cr")
    assert second.write_tags(GenericMetadata(series="Staying"), "cr")
    source = tmp_comic.path.parent

    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    rename = RenameWindow(parent, [tmp_comic, second], ["cr"], config, {})

    def marked() -> dict[str, bool]:
        rows = range(rename.twList.rowCount())
        return {rename.twList.item(row, 2).text(): rename.twList.item(row, 0).font().bold() for row in rows}

    assert marked() == {"Moving.cbz": False, "Staying.cbz": False}
    assert rename.lblMoves.isHidden()

    rename.cbxMoveFiles.setChecked(True)
    assert marked() == {"Moving.cbz": True, "Staying.cbz": False}
    assert not rename.lblMoves.isHidden()
    assert rename.lblMoves.text() == "1 of 2 files will move to a different folder."
    tooltips = [rename.twList.item(row, 0).toolTip() for row in range(2)]
    assert f"Moves from {source}\nto {library}" in tooltips

    rename.accept()
    assert (library / "Moving.cbz").is_file()
    assert (library / "Staying.cbz").is_file()
    assert rename.move_summary() == f"Moved 1 file to {library}"


def test_template_subfolders_count_toward_a_move(config, tmp_path, tmp_comic, qtbot):
    settings = config.values
    settings.File_Rename__template = "{series}/{issue}"
    settings.File_Rename__issue_number_padding = 1
    settings.File_Rename__kapowarr_naming = False
    settings.File_Rename__move = True
    settings.File_Rename__only_move = False
    library = tmp_path / "library"
    settings.File_Rename__dir = str(library)
    settings.Runtime_Options__tags_read = ["cr"]
    assert tmp_comic.write_tags(GenericMetadata(series="Vampirella", issue="1"), "cr")
    filed_path = library / "Vampirella" / "one.cbz"
    filed_path.parent.mkdir(parents=True)
    shutil.copyfile(tmp_comic.path, filed_path)
    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)

    moving = RenameWindow(parent, [tmp_comic], ["cr"], config, {})
    assert moving.lblMoves.text() == "This file will move to a different folder."
    assert str(library / "Vampirella") in moving.twList.item(0, 0).toolTip()

    # This one is already in the folder its name asks for, so only its name changes.
    staying = RenameWindow(parent, [ComicArchive(filed_path)], ["cr"], config, {})
    assert staying.lblMoves.isHidden()
    assert not staying.twList.item(0, 0).font().bold()


def test_same_folder_sees_through_symlinks(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")

    assert same_folder(real, link)
    assert not same_folder(real, tmp_path)
    assert not same_folder(real, tmp_path / "missing")
