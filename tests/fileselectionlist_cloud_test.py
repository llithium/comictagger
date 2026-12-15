"""Opening folders whose files are still in the cloud: list them first, read (download) them in the background."""

from __future__ import annotations

import shutil
import threading

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")

import comictaggerlib.fileselectionlist as fsl
from comictaggerlib.fileselectionlist import FileSelectionList
from testing.filenames import cbz_path


def make_comics(tmp_path, *names):
    paths = []
    for name in names:
        path = tmp_path / name
        shutil.copy(cbz_path, path)
        paths.append(path)
    return paths


class SlowCloud:
    """Stands in for files macOS must download first: reading one waits until it's released."""

    def __init__(self, monkeypatch, cloud: bool = True) -> None:
        self.released: set[str] = set()
        self.release_all = threading.Event()
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.in_flight = 0
        self.max_in_flight = 0
        self.real_prepare = fsl.prepare_path_item
        monkeypatch.setattr(fsl, "prepare_path_item", self.prepare)
        monkeypatch.setattr(fsl.utils, "is_cloud_placeholder", lambda _path: cloud)

    def prepare(self, path, *args):
        with self.cond:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            self.cond.wait_for(lambda: self.release_all.is_set() or path in self.released, timeout=5)
            self.in_flight -= 1
        return self.real_prepare(path, *args)

    def release(self, path=None) -> None:
        with self.cond:
            if path is None:
                self.release_all.set()
            else:
                self.released.add(str(path))
            self.cond.notify_all()


@pytest.fixture
def file_list(config, qtbot):
    widget = FileSelectionList(None, config[0], lambda _title, _description: True)
    qtbot.addWidget(widget)
    yield widget
    widget.stop_loading()
    qtbot.waitUntil(lambda: not widget.path_load_threads)


def pending_names(file_list):
    return sorted(
        file_list.row_path(row).name for row in range(file_list.twList.rowCount()) if file_list.row_pending(row)
    )


def test_cloud_files_are_listed_before_they_download(tmp_path, file_list, monkeypatch, qtbot):
    paths = make_comics(tmp_path, "a.cbz", "b.cbz", "c.cbz")
    (tmp_path / "notes.txt").write_text("not a comic")
    cloud = SlowCloud(monkeypatch)

    file_list.add_path_list([str(tmp_path)])

    qtbot.waitUntil(lambda: file_list.twList.rowCount() == 3)
    assert pending_names(file_list) == ["a.cbz", "b.cbz", "c.cbz"]
    assert file_list.statuses(0) == [("In cloud", "muted")]
    assert file_list.card_text(0)[0].endswith(".cbz")
    assert not file_list.loadBar.isHidden()
    assert "3 still in the cloud" in file_list.loadLabel.full_text
    # Rows still downloading can't be selected or opened.
    file_list.select_all()
    assert file_list.get_selected_archive_list() == []
    assert file_list.get_current_archive() is None
    # Several files download at once instead of one after another.
    qtbot.waitUntil(lambda: cloud.max_in_flight >= 3)

    cloud.release(paths[1])
    qtbot.waitUntil(lambda: pending_names(file_list) == ["a.cbz", "c.cbz"])
    # b is ready, but a was asked for first and isn't, so nothing is selected yet.
    assert file_list.get_current_archive() is None

    cloud.release()
    qtbot.waitUntil(lambda: not file_list.path_load_threads and file_list.loadBar.isHidden())
    assert pending_names(file_list) == []
    assert sorted(p.name for p in file_list.loaded_paths) == ["a.cbz", "b.cbz", "c.cbz"]
    assert file_list.get_current_archive().path == paths[0]
    assert file_list.statuses(0)[-1] != ("In cloud", "muted")


def test_files_that_are_not_comics_drop_out_after_reading(tmp_path, file_list, qtbot):
    (real,) = make_comics(tmp_path, "real.cbz")
    (tmp_path / "broken.cbz").write_bytes(b"not a zip")

    file_list.add_path_list([str(tmp_path)])

    qtbot.waitUntil(lambda: not file_list.path_load_threads and file_list.loadBar.isHidden())
    assert file_list.twList.rowCount() == 1
    assert file_list.get_current_archive().path == real


def test_stop_keeps_what_was_read_and_drops_the_rest(tmp_path, file_list, monkeypatch, qtbot):
    paths = make_comics(tmp_path, "a.cbz", "b.cbz", "c.cbz")
    cloud = SlowCloud(monkeypatch)
    file_list.add_path_list([str(tmp_path)])
    qtbot.waitUntil(lambda: len(pending_names(file_list)) == 3)
    cloud.release(paths[0])
    qtbot.waitUntil(lambda: len(pending_names(file_list)) == 2)

    file_list.loadStop.click()
    cloud.release()
    qtbot.waitUntil(lambda: not file_list.path_load_threads)
    qtbot.wait(50)

    assert file_list.twList.rowCount() == 1
    assert file_list.loaded_paths == {paths[0]}
    assert file_list.loadBar.isHidden()


def test_picking_a_file_while_loading_keeps_that_choice(tmp_path, file_list, monkeypatch, qtbot):
    (existing,) = make_comics(tmp_path, "existing.cbz")
    row, _archive = file_list.add_path_item(str(existing))
    folder = tmp_path / "more"
    folder.mkdir()
    paths = make_comics(folder, "a.cbz", "b.cbz")
    cloud = SlowCloud(monkeypatch)
    file_list.add_path_list([str(folder)])
    qtbot.waitUntil(lambda: len(pending_names(file_list)) == 2)

    file_list.twList.selectRow(file_list.get_current_list_row(str(existing))[0])
    cloud.release()
    qtbot.waitUntil(lambda: not file_list.path_load_threads and file_list.loadBar.isHidden())

    assert file_list.get_current_archive().path == existing
    assert {p.name for p in file_list.loaded_paths} == {"existing.cbz", *(p.name for p in paths)}
