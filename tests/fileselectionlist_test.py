from __future__ import annotations

import shutil
import threading
import time

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")

from comicapi.archivers.rar import RarArchiver
from comictaggerlib.fileselectionlist import FileSelectionList, PreparedPathItem, prepare_path_item
from comictaggerlib.resulttypes import Action, OnlineMatchResults, Result, Status
from testing.filenames import cbz_path, datadir


def test_cancelling_archive_change_restores_selection(tmp_path, config, qtbot) -> None:
    allow_change = True

    def verify_change(_title, _description):
        return allow_change

    file_list = FileSelectionList(None, config[0], verify_change)
    qtbot.addWidget(file_list)
    paths = [tmp_path / name for name in ("first.cbz", "second.cbz")]
    for path in paths:
        shutil.copy(cbz_path, path)
        file_list.add_path_item(str(path))
    first_row, first_archive = file_list.get_current_list_row(str(paths[0]))
    second_row, second_archive = file_list.get_current_list_row(str(paths[1]))
    file_list.twList.selectRow(first_row)
    selected_archives = []
    file_list.selectionChanged.connect(selected_archives.append)

    allow_change = False
    file_list.twList.selectRow(second_row)

    qtbot.waitUntil(lambda: file_list.get_selected_archive_list() == [first_archive])
    assert file_list.get_current_archive() == first_archive
    assert selected_archives == []

    allow_change = True
    file_list.twList.selectRow(second_row)

    assert file_list.get_current_archive() == second_archive
    assert selected_archives == [second_archive]


def test_show_in_finder_reveals_selected_archive(monkeypatch, tmp_path, config, qtbot) -> None:
    monkeypatch.setattr("comictaggerlib.fileselectionlist.platform.system", lambda: "Darwin")
    source_path = tmp_path / cbz_path.name
    shutil.copy(cbz_path, source_path)
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    row, _archive = file_list.add_path_item(str(source_path))
    file_list.twList.selectRow(row)
    started_commands = []
    monkeypatch.setattr(
        "comictaggerlib.fileselectionlist.QtCore.QProcess.startDetached",
        lambda program, arguments: started_commands.append((program, arguments)),
    )

    action = next(action for action in file_list.actions() if action.text() == "Show in Finder")
    action.trigger()

    assert started_commands == [("open", ["-R", str(source_path)])]


def test_auto_tag_results_are_shown_in_file_list(tmp_path, config, qtbot) -> None:
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    paths = [source_dir / name for name in ("multiple.cbz", "uncertain.cbz", "missing.cbz")]

    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    for path in paths:
        shutil.copy(cbz_path, path)
        file_list.add_path_item(str(path))

    def result(path):
        return Result(Action.gui, Status.match_failure, path)

    file_list.show_auto_tag_results(
        OnlineMatchResults(
            multiple_matches=[result(paths[0])],
            low_confidence_matches=[result(paths[1])],
            no_matches=[result(paths[2])],
        )
    )

    outcomes = {
        file_list.get_archive_by_row(row).path.name: file_list.twList.item(row, FileSelectionList.matchColNum).text()
        for row in range(file_list.twList.rowCount())
    }
    assert outcomes == {
        "missing.cbz": "No match",
        "multiple.cbz": "Multiple",
        "uncertain.cbz": "Low confidence",
    }
    low_confidence_row, _archive = file_list.get_current_list_row(str(paths[1]))
    assert (
        "none were confident enough"
        in file_list.twList.item(low_confidence_row, FileSelectionList.matchColNum).toolTip()
    )

    file_list.clear_auto_tag_results([file_list.get_archive_by_row(low_confidence_row)])
    assert file_list.twList.item(low_confidence_row, FileSelectionList.matchColNum).text() == ""

    manual_archive = file_list.get_archive_by_row(low_confidence_row)
    file_list.show_manual_matches([manual_archive])
    manual_item = file_list.twList.item(low_confidence_row, FileSelectionList.matchColNum)
    assert manual_item.text() == "Manual match"
    assert manual_item.toolTip() == "The match was selected manually after Auto-Tag."

    file_list.show_search_match(manual_archive)
    assert manual_item.text() == "Search match"
    assert manual_item.toolTip() == "The match was selected through Search Online."


def test_loading_paths_does_not_block_the_gui_thread(monkeypatch, config, qtbot) -> None:
    scan_started = threading.Event()
    release_scan = threading.Event()
    gui_remained_responsive = []

    def blocking_cloud_scan(_paths):
        scan_started.set()
        release_scan.wait(timeout=1)
        return []

    monkeypatch.setattr("comictaggerlib.fileselectionlist.utils.get_recursive_filelist", blocking_cloud_scan)
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    QtCore.QTimer.singleShot(0, lambda: (gui_remained_responsive.append(True), release_scan.set()))

    before_load = time.monotonic()
    file_list.add_path_list(["/cloud/comics"])
    load_call_duration = time.monotonic() - before_load

    assert load_call_duration < 0.2
    qtbot.waitUntil(scan_started.is_set)
    qtbot.waitUntil(lambda: bool(gui_remained_responsive))
    qtbot.waitUntil(lambda: not file_list.path_load_threads)


def test_probing_cloud_archive_does_not_block_the_gui_thread(monkeypatch, config, qtbot) -> None:
    probe_started = threading.Event()
    release_probe = threading.Event()

    class NotAComic:
        def seems_to_be_a_comic_archive(self):
            return False

    def blocking_cloud_archive(*_args, **_kwargs):
        probe_started.set()
        release_probe.wait(timeout=1)
        return NotAComic()

    monkeypatch.setattr("comictaggerlib.fileselectionlist.utils.get_recursive_filelist", lambda _paths: ["cloud.cbz"])
    monkeypatch.setattr("comictaggerlib.fileselectionlist.ComicArchive", blocking_cloud_archive)
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    QtCore.QTimer.singleShot(0, release_probe.set)

    before_load = time.monotonic()
    file_list.add_path_list(["/cloud/comics"])

    assert time.monotonic() - before_load < 0.2
    qtbot.waitUntil(probe_started.is_set)
    qtbot.waitUntil(lambda: not file_list.path_load_threads)


def test_loading_paths_adds_archives_after_background_probe(tmp_path, config, qtbot) -> None:
    source_path = tmp_path / cbz_path.name
    shutil.copy(cbz_path, source_path)
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)

    file_list.add_path_list([str(source_path)])

    qtbot.waitUntil(lambda: not file_list.path_load_threads)
    assert file_list.twList.rowCount() == 1
    assert file_list.get_current_archive().path == source_path


def test_archive_column_keeps_manual_width_when_loading_archives(tmp_comic, tmp_path, config, qtbot):
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    file_list.set_card_view(False)
    file_list.show()
    file_list.add_path_list([str(tmp_comic.path)])
    qtbot.waitUntil(lambda: not file_list.path_load_threads)

    table = file_list.twList
    column = file_list.fileColNum
    assert table.horizontalHeader().sectionResizeMode(column) == QtWidgets.QHeaderView.ResizeMode.Interactive
    width = table.viewport().width() + 100
    table.setColumnWidth(column, width)

    second = tmp_path / "second.cbz"
    shutil.copy(tmp_comic.path, second)
    file_list.add_path_list([str(second)])
    qtbot.waitUntil(lambda: not file_list.path_load_threads)
    assert table.columnWidth(column) == width
    assert table.horizontalScrollBar().maximum() > 0


def test_tags_column_fits_all_detected_formats(tmp_comic, config, qtbot) -> None:
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    file_list.set_card_view(False)
    file_list.show()
    formats = ("cr", "cbl", "comet")
    file_list._finish_path_load([PreparedPathItem(tmp_comic, "ZIP", formats, True)])
    table = file_list.twList
    column = file_list.MDFlagColNum
    assert table.item(0, column).text() == ", ".join(formats)
    assert table.columnWidth(column) >= table.sizeHintForColumn(column)


def test_moved_archive_refreshes_file_list_paths(tmp_path, config) -> None:
    application = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source_path = source_dir / cbz_path.name
    shutil.copy(cbz_path, source_path)

    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    row, archive = file_list.add_path_item(str(source_path))
    file_list.twList.selectRow(row)
    destination = tmp_path / "library" / "renamed.cbz"
    archive.rename(destination)

    file_list.update_selected_rows()

    assert file_list.loaded_paths == {destination}
    assert file_list.get_current_archive().path == destination
    application.quit()


def test_moved_archive_is_marked_until_it_returns(tmp_path, config, qtbot) -> None:
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source_path = source_dir / cbz_path.name
    shutil.copy(cbz_path, source_path)
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    row, archive = file_list.add_path_item(str(source_path))
    file_list.twList.selectRow(row)
    name_item = file_list.twList.item(row, file_list.fileColNum)
    folder_item = file_list.twList.item(row, file_list.folderColNum)

    # A new name in the same folder isn't a move.
    archive.rename(source_dir / "renamed.cbz")
    file_list.update_selected_rows()
    assert ("Moved", "acc") not in file_list.statuses(row)
    assert folder_item.icon().isNull()

    library = tmp_path / "library"
    archive.rename(library / "renamed.cbz")
    file_list.update_selected_rows()
    moved_text = f"Moved from {source_dir}\nto {library}"
    assert ("Moved", "acc") in file_list.statuses(row)
    assert folder_item.toolTip() == moved_text
    assert not folder_item.icon().isNull()
    assert name_item.toolTip() == f"renamed.cbz\n{moved_text}"

    # Later refreshes, such as saving tags, keep the mark.
    file_list.update_selected_rows()
    assert ("Moved", "acc") in file_list.statuses(row)

    archive.rename(source_dir / "renamed.cbz")
    file_list.update_selected_rows()
    assert ("Moved", "acc") not in file_list.statuses(row)
    assert folder_item.icon().isNull()
    assert folder_item.toolTip() == str(source_dir)
    assert name_item.toolTip() == "renamed.cbz"


@pytest.mark.parametrize("confirm", [True, False])
def test_remove_moved_keeps_other_files_and_the_moved_ones_on_disk(tmp_path, config, qtbot, confirm) -> None:
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    prompts = []

    def verify(title: str, _description: str) -> bool:
        prompts.append(title)
        return confirm

    file_list = FileSelectionList(None, config[0], verify)
    qtbot.addWidget(file_list)
    archives = {}
    for name in ("a", "b", "c", "d"):
        shutil.copy(cbz_path, source_dir / f"{name}.cbz")
        _row, archives[name] = file_list.add_path_item(str(source_dir / f"{name}.cbz"))
    assert file_list.btnRemoveMoved.isHidden()
    assert not file_list.removeMovedAction.isEnabled()

    library = tmp_path / "library"
    for name in ("a", "c"):
        archives[name].rename(library / f"{name}.cbz")
    archives["d"].rename(source_dir / "renamed.cbz")
    file_list.update_selected_rows(also=archives.values())
    qtbot.waitUntil(lambda: not file_list.btnRemoveMoved.isHidden())
    assert file_list.btnRemoveMoved.text() == "Remove moved · 2"
    assert file_list.removeMovedAction.isEnabled()

    # The open file is one of the moved ones, so unsaved edits get a say first.
    file_list.twList.selectRow(file_list._find_archive_row(archives["a"]))
    prompts.clear()
    selected = []
    file_list.selectionChanged.connect(selected.append)
    file_list.btnRemoveMoved.click()

    assert prompts == ["Remove Archive"]
    assert (library / "a.cbz").exists() and (library / "c.cbz").exists()
    if not confirm:
        assert file_list.twList.rowCount() == 4
        return
    left = {file_list.get_archive_by_row(row) for row in range(file_list.twList.rowCount())}
    assert left == {archives["b"], archives["d"]}
    assert file_list.loaded_paths == {source_dir / "b.cbz", source_dir / "renamed.cbz"}
    assert selected == [file_list.get_current_archive()]
    qtbot.waitUntil(lambda: file_list.btnRemoveMoved.isHidden())
    assert not file_list.removeMovedAction.isEnabled()


def test_selecting_moved_archive_removes_it_without_reentrant_selection(tmp_path, config, qtbot) -> None:
    class TrackingFileSelectionList(FileSelectionList):
        def __init__(self, *args, **kwargs):
            self.callback_depth = 0
            self.max_callback_depth = 0
            self.callback_events = []
            super().__init__(*args, **kwargs)

        def current_item_changed_cb(self, curr, prev):
            self.callback_depth += 1
            self.max_callback_depth = max(self.max_callback_depth, self.callback_depth)
            self.callback_events.append(
                (
                    self.callback_depth,
                    curr.row() if curr is not None else None,
                    prev.row() if prev is not None else None,
                    self.twList.rowCount(),
                    self.twList.currentRow(),
                )
            )
            try:
                super().current_item_changed_cb(curr, prev)
            finally:
                self.callback_depth -= 1

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    first_path = source_dir / "first.cbz"
    second_path = source_dir / "second.cbz"
    shutil.copy(cbz_path, first_path)
    shutil.copy(cbz_path, second_path)

    file_list = TrackingFileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    selected_archives = []
    file_list.selectionChanged.connect(selected_archives.append)
    file_list.resize(600, 240)
    file_list.show()
    qtbot.wait(10)
    first_row, _ = file_list.add_path_item(str(first_path))
    second_row, _ = file_list.add_path_item(str(second_path))
    second_index = file_list.twList.model().index(second_row, FileSelectionList.fileColNum)
    qtbot.mouseClick(
        file_list.twList.viewport(),
        QtCore.Qt.MouseButton.LeftButton,
        pos=file_list.twList.visualRect(second_index).center(),
    )

    (tmp_path / "library").mkdir()
    shutil.move(first_path, tmp_path / "library" / "first.cbz")
    first_index = file_list.twList.model().index(first_row, FileSelectionList.fileColNum)
    qtbot.mouseClick(
        file_list.twList.viewport(),
        QtCore.Qt.MouseButton.LeftButton,
        pos=file_list.twList.visualRect(first_index).center(),
    )

    assert file_list.twList.rowCount() == 1
    assert file_list.get_current_archive().path == second_path
    assert selected_archives[-1].path == second_path
    assert file_list.max_callback_depth == 1, file_list.callback_events


def test_opening_files_selects_first_requested_archive_after_sorting(tmp_path, config, qtbot):
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    file_list.set_sorting(file_list.fileColNum, QtCore.Qt.SortOrder.AscendingOrder)
    paths = [tmp_path / name for name in ("z.cbz", "a.cbz")]
    for path in paths:
        shutil.copy(cbz_path, path)
    file_list.add_path_list([str(path) for path in paths], recursive=False)
    qtbot.waitUntil(lambda: not file_list.path_load_threads)
    assert file_list.get_current_archive().path == paths[0]


@pytest.mark.parametrize("active_deleted", [False, True])
def test_selecting_deleted_archive_preserves_active_draft(tmp_path, config, qtbot, active_deleted) -> None:
    file_list = FileSelectionList(None, config[0], lambda _title, _description: pytest.fail("Unexpected draft prompt"))
    qtbot.addWidget(file_list)
    paths = [tmp_path / name for name in ("fallback.cbz", "active.cbz", "deleted.cbz")]
    rows = []
    for path in paths:
        shutil.copy(cbz_path, path)
        row, _ = file_list.add_path_item(str(path))
        rows.append(row)
    file_list.twList.selectRow(rows[1])
    file_list.set_modified_flag(True)
    selected_archives = []
    file_list.selectionChanged.connect(selected_archives.append)

    paths[2].unlink()
    if active_deleted:
        paths[1].unlink()
    file_list.twList.selectRow(rows[2])

    assert file_list.loaded_paths == set(paths[:2])
    assert file_list.get_current_archive().path == paths[1]
    qtbot.waitUntil(lambda: [archive.path for archive in file_list.get_selected_archive_list()] == [paths[1]])
    assert file_list.dirty_flag
    assert not selected_archives


def test_cancelling_load_during_final_archive_probe(monkeypatch, tmp_comic, config, qtbot) -> None:
    probe_started = threading.Event()
    release_probe = threading.Event()
    prepared = PreparedPathItem(tmp_comic, "ZIP", (), True)

    def blocking_probe(*_args):
        probe_started.set()
        release_probe.wait(timeout=2)
        return prepared

    monkeypatch.setattr("comictaggerlib.fileselectionlist.prepare_path_item", blocking_probe)
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    file_list.add_path_list([str(tmp_comic.path)], recursive=False)
    qtbot.waitUntil(probe_started.is_set)
    assert not file_list.loadBar.isHidden()
    file_list.loadStop.click()
    release_probe.set()
    qtbot.waitUntil(lambda: not file_list.path_load_threads)

    assert file_list.twList.rowCount() == 0
    file_list.add_path_list([str(tmp_comic.path)], recursive=False)
    qtbot.waitUntil(lambda: not file_list.path_load_threads)
    assert file_list.get_current_archive() is tmp_comic


def test_removing_multiple_archives_after_save_reorders_rows(tmp_path, config, qtbot) -> None:
    paths = [tmp_path / name for name in ("a.cbz", "b.cbz", "c.cbz", "d.cbz")]
    for path in paths:
        shutil.copy(cbz_path, path)

    def save_draft(_title, _description):
        current_row = file_list.twList.currentRow()
        file_list.twList.item(current_row, file_list.MDFlagColNum).setText("cr, newly written tags")
        assert file_list.twList.currentRow() != current_row
        file_list.set_modified_flag(False)
        return True

    file_list = FileSelectionList(None, config[0], save_draft)
    qtbot.addWidget(file_list)
    file_list.set_sorting(file_list.MDFlagColNum, QtCore.Qt.SortOrder.AscendingOrder)
    file_list.add_path_list([str(path) for path in paths], recursive=False)
    qtbot.waitUntil(lambda: not file_list.path_load_threads)
    selected_rows = [file_list.get_current_list_row(str(path))[0] for path in (paths[0], paths[2])]
    file_list.twList.selectRow(selected_rows[0])
    file_list.twList.setRangeSelected(
        QtWidgets.QTableWidgetSelectionRange(selected_rows[1], 0, selected_rows[1], file_list.twList.columnCount() - 1),
        True,
    )
    file_list.set_modified_flag(True)
    file_list.remove_selection()

    assert file_list.loaded_paths == {paths[1], paths[3]}
    assert file_list.get_current_archive().path in file_list.loaded_paths


def test_open_finishing_during_draft_prompt_waits_for_the_decision(tmp_path, config, qtbot) -> None:
    paths = [tmp_path / name for name in ("active.cbz", "first-open.cbz", "second-open.cbz")]
    for path in paths:
        shutil.copy(cbz_path, path)
    prompts = []
    selected_archives = []

    def verify_change(title, _description):
        prompts.append(title)
        if len(prompts) == 1:
            file_list.add_path_list([str(paths[2])], recursive=False)
            qtbot.waitUntil(lambda: all(str(paths[2]) not in thread.paths for thread in file_list.path_load_threads))
            return False
        return True

    file_list = FileSelectionList(None, config[0], verify_change)
    qtbot.addWidget(file_list)
    file_list.set_sorting(file_list.fileColNum, QtCore.Qt.SortOrder.DescendingOrder)
    file_list.add_path_list([str(paths[0])], recursive=False)
    qtbot.waitUntil(lambda: not file_list.path_load_threads)
    file_list.selectionChanged.connect(selected_archives.append)
    file_list.set_modified_flag(True)

    file_list.add_path_list([str(paths[1])], recursive=False)
    qtbot.waitUntil(lambda: not file_list.path_load_threads and len(prompts) == 2)

    assert [archive.path for archive in selected_archives] == [paths[2]]
    assert file_list.get_current_archive() is selected_archives[0]
    assert file_list.get_selected_archive_list() == selected_archives


def test_rows_are_found_after_sorting_and_removing(tmp_path, config, qtbot) -> None:
    paths = [tmp_path / f"{name}.cbz" for name in ("d", "b", "e", "a", "c")]
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)
    for path in paths:
        shutil.copy(cbz_path, path)
        file_list.add_path_item(str(path))

    def check() -> None:
        for path in file_list.loaded_paths:
            row, archive = file_list.get_current_list_row(str(path))
            assert row >= 0
            assert archive.path == path
            assert file_list.get_archive_by_row(row) is archive

    check()
    file_list.twList.sortItems(FileSelectionList.fileColNum, QtCore.Qt.SortOrder.DescendingOrder)
    check()
    file_list.remove_archive_list([file_list.get_archive_by_row(0), file_list.get_archive_by_row(2)])
    assert file_list.loaded_paths == {tmp_path / "d.cbz", tmp_path / "b.cbz", tmp_path / "a.cbz"}
    assert file_list.twList.rowCount() == 3
    check()
    assert file_list.get_current_list_row(str(tmp_path / "e.cbz")) == (-1, None)

    # Re-adding a removed file gives it a fresh row that can be found too.
    _row, archive = file_list.add_path_item(str(tmp_path / "e.cbz"))
    row, found = file_list.get_current_list_row(str(tmp_path / "e.cbz"))
    assert found is archive
    assert file_list.get_archive_by_row(row) is archive
    check()


@pytest.mark.parametrize("rar_works, locked, warned", [(True, False, 0), (True, True, 0), (False, False, 1)])
def test_rar_warning_only_shows_without_a_working_rar(
    monkeypatch, tmp_path, config, qtbot, rar_works, locked, warned
) -> None:
    pytest.importorskip("rarfile")
    monkeypatch.setattr(RarArchiver, "is_writable", lambda self: rar_works)
    monkeypatch.setattr("comicapi.comicarchive.os.access", lambda path, mode: not locked)
    dialogs = []
    monkeypatch.setattr(
        "comictaggerlib.fileselectionlist.OptionalMessageDialog.msg_no_checkbox",
        lambda parent, title, message: dialogs.append(message),
    )
    path = tmp_path / "comic.cbr"
    shutil.copy(datadir / "fake_cbr.cbr", path)
    file_list = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(file_list)

    file_list._finish_path_load([prepare_path_item(str(path), "", "")])

    row, archive = file_list.get_current_list_row(str(path))
    assert file_list.twList.item(row, FileSelectionList.readonlyColNum).data(QtCore.Qt.ItemDataRole.UserRole) is (
        locked or not rar_works
    )
    assert len(dialogs) == warned
    assert not any("brew install" in message for message in dialogs)
