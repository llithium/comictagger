"""A PyQt6 widget for managing list of comic archive files"""

#
# Copyright 2012-2014 ComicTagger Authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
from __future__ import annotations

import functools
import logging
import os
import pathlib
import platform
import queue
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import cast

from PyQt6 import QtCore, QtGui, QtWidgets, uic

from comicapi import utils
from comicapi.comicarchive import ComicArchive, archivers, load_archive_plugins, load_tag_plugins
from comicapi.genericmetadata import GenericMetadata
from comictaggerlib.cbrconvert import can_save_tags
from comictaggerlib.ctsettings import ct_ns
from comictaggerlib.filerenamer import same_folder
from comictaggerlib.graphics import graphics_path
from comictaggerlib.optionalmsgdialog import OptionalMessageDialog
from comictaggerlib.resulttypes import OnlineMatchResults
from comictaggerlib.ui import qtutils, ui_path
from comictaggerlib.ui.rarhelp import LINUX_RAR_HELP, MAC_RAR_HELP, WINDOWS_RAR_HELP
from comictaggerlib.workspacestyle import DEFAULT_COLORS, ElidedLabel, Painter, ThumbnailCache

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreparedPathItem:
    archive: ComicArchive
    archive_type: str
    tags: tuple[str, ...]
    writable: bool


def prepare_path_item(path: str, nocover_path: str, preferred_hash: str) -> PreparedPathItem | None:
    archive = ComicArchive(os.path.abspath(path), nocover_path, hash_archive=preferred_hash)
    if not archive.seems_to_be_a_comic_archive():
        return None

    return PreparedPathItem(
        archive=archive,
        archive_type=archive.archiver.name(),
        tags=tuple(tag for tag in archive.get_supported_tags() if archive.has_tags(tag)),
        writable=archive.is_writable(),
    )


# Archives are read a few at a time, so files still in the cloud download side by side.
LOAD_WORKERS = 6
# How often (seconds) archives that have been read are handed to the list while a folder loads.
LOAD_BATCH_INTERVAL = 0.15

# Item data roles on a row's file name item. Rows still being read have no archive (UserRole is None);
# they keep their path here, and PENDING_ROLE says why they're waiting ("cloud" or "reading").
PATH_ROLE = QtCore.Qt.ItemDataRole.UserRole + 1
PENDING_ROLE = QtCore.Qt.ItemDataRole.UserRole + 2
# On a row's folder item: the folder the file was opened from, once a rename has moved it somewhere else.
MOVED_FROM_ROLE = QtCore.Qt.ItemDataRole.UserRole + 3


def comic_extensions() -> frozenset[str]:
    """File extensions the enabled archivers open, lower case."""
    load_archive_plugins()
    return frozenset(ext.lower() for archiver in archivers if archiver.enabled for ext in archiver.supported_extensions)


class PathLoadThread(QtCore.QThread):
    """Finds the files under the opened paths, then reads them a few at a time.

    ``found`` comes first, as soon as the folders have been listed, with the files that look like comics by
    their extension, so the list can show them before they're read (or downloaded from the cloud). ``prepared``
    then hands over batches of ``(index, path, PreparedPathItem | None)`` as files are read, in the order they
    finish; ``None`` means the file isn't a comic archive.
    """

    found = QtCore.pyqtSignal(object, int)  # [(path, in_cloud)], number of files found
    prepared = QtCore.pyqtSignal(object)
    error = QtCore.pyqtSignal(object)

    def __init__(self, paths: list[str], nocover_path: str, preferred_hash: str, recursive: bool) -> None:
        super().__init__()
        self.paths = paths
        self.nocover_path = nocover_path
        self.preferred_hash = preferred_hash
        self.recursive = recursive

    def run(self) -> None:
        try:
            files = utils.get_recursive_filelist(self.paths) if self.recursive else self.paths
            if self.isInterruptionRequested():
                return
            # Load plugins once here, before the readers below would race to do it.
            load_archive_plugins()
            load_tag_plugins()
            extensions = comic_extensions()
            self.found.emit(
                [
                    (path, utils.is_cloud_placeholder(path))
                    for path in files
                    if os.path.splitext(path)[1].lower() in extensions
                ],
                len(files),
            )
            self._prepare_all(files)
        except Exception as error:
            logger.exception("Failed while loading comic paths")
            if not self.isInterruptionRequested():
                self.error.emit(error)

    def _prepare(self, path: str) -> PreparedPathItem | None:
        if self.isInterruptionRequested():
            return None
        try:
            return prepare_path_item(path, self.nocover_path, self.preferred_hash)
        except Exception:
            logger.exception("Could not read %s", path)
            return None

    def _prepare_all(self, files: list[str]) -> None:
        if not files:
            return
        finished: queue.SimpleQueue[tuple[int, str, Future[PreparedPathItem | None]]] = queue.SimpleQueue()
        pool = ThreadPoolExecutor(max_workers=min(LOAD_WORKERS, len(files)), thread_name_prefix="comic-load")
        try:
            for index, path in enumerate(files):
                future = pool.submit(self._prepare, path)
                future.add_done_callback(functools.partial(lambda i, p, f: finished.put((i, p, f)), index, path))
            batch: list[tuple[int, str, PreparedPathItem | None]] = []
            last_sent = time.monotonic()
            remaining = len(files)
            while remaining:
                try:
                    index, path, future = finished.get(timeout=LOAD_BATCH_INTERVAL)
                except queue.Empty:
                    pass
                else:
                    remaining -= 1
                    batch.append((index, path, None if future.cancelled() else future.result()))
                if self.isInterruptionRequested():
                    return
                if batch and (not remaining or time.monotonic() - last_sent >= LOAD_BATCH_INTERVAL):
                    self.prepared.emit(batch)
                    batch = []
                    last_sent = time.monotonic()
        finally:
            # Don't wait for files still downloading: their results are dropped.
            pool.shutdown(wait=False, cancel_futures=True)


@dataclass
class _PathLoad:
    """Book-keeping for one File/Folder Open while it's being read."""

    total: int = 0
    done: int = 0
    added: int = 0
    # Results by the file's position in the request, until the first archive in that order is selected.
    results: dict[int, PreparedPathItem | None] = field(default_factory=dict)
    next_index: int = 0
    selected: bool = False
    stopped: bool = False
    failed: bool = False
    placeholders: set[pathlib.Path] = field(default_factory=set)


class _CardInfoSignals(QtCore.QObject):
    loaded = QtCore.pyqtSignal(str, str)


class _CardInfoJob(QtCore.QRunnable):
    """Reads an archive's tags off the main thread, for the series and issue a card shows."""

    def __init__(self, path: pathlib.Path, config: ct_ns, signals: _CardInfoSignals) -> None:
        super().__init__()
        self.path = path
        self.config = config
        self.signals = signals

    def run(self) -> None:
        title = ""
        try:
            from comictaggerlib.md import read_configured_tags

            archive = ComicArchive(self.path)
            tag_ids = [tag for tag in self.config.Runtime_Options__tags_read if archive.has_tags(tag)]
            if tag_ids:
                metadata, _, _error = read_configured_tags(archive, tag_ids, self.config)
                title = card_title(metadata)
        except Exception:
            logger.debug("Could not read tags for %s", self.path, exc_info=True)
        try:
            self.signals.loaded.emit(str(self.path), title)
        except RuntimeError:
            pass  # the list was closed while this archive was being read


def card_title(metadata: GenericMetadata) -> str:
    """'Series #Issue of Count', the way the editor's header names a comic."""
    if not metadata.series:
        return ""
    title = metadata.series
    if metadata.issue:
        title += f" #{metadata.issue}"
        if metadata.issue_count:
            title += f" of {metadata.issue_count}"
    elif metadata.volume:
        title += f" v{metadata.volume}"
    return title


# Auto-Tag outcomes shown in the Match column, and the chip colour each gets in the card view.
MATCH_TONES = {
    "Matched": "ok",
    "Manual match": "ok",
    "Search match": "ok",
    "Fixed by hand": "ok",
    "Multiple": "warn",
    "Low confidence": "warn",
    "No match": "bad",
    "Fetch error": "bad",
    "Write error": "bad",
    "Read error": "bad",
}


def wrap_lines(text: str, metrics: QtGui.QFontMetrics, width: int, limit: int) -> list[str]:
    """Break text into at most ``limit`` lines that fit ``width``, eliding the end of the last one."""
    lines: list[str] = []
    words = text.split(" ")
    current = ""
    while words:
        candidate = f"{current} {words[0]}".strip()
        if metrics.horizontalAdvance(candidate) <= width or not current:
            current = candidate
            words.pop(0)
            continue
        lines.append(current)
        current = ""
        if len(lines) == limit - 1:
            break
    rest = " ".join(([current] if current else []) + words).strip()
    if rest:
        lines.append(metrics.elidedText(rest, QtCore.Qt.TextElideMode.ElideRight, width))
    return [metrics.elidedText(line, QtCore.Qt.TextElideMode.ElideRight, width) for line in lines[:limit]]


class FileCardDelegate(QtWidgets.QStyledItemDelegate):
    """Card rows for the file list: a cover thumbnail, the file name and status chips."""

    def __init__(self, file_list: FileSelectionList) -> None:
        super().__init__(file_list)
        self.file_list = file_list
        self.draw = Painter(file_list)

    def sizeHint(self, option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> QtCore.QSize:
        return QtCore.QSize(220, self.file_list.card_height())

    def paint(self, painter: QtGui.QPainter, option: QtWidgets.QStyleOptionViewItem, index: QtCore.QModelIndex) -> None:
        archive: ComicArchive | None = index.data(QtCore.Qt.ItemDataRole.UserRole)
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(option.rect, self.draw.color("surface"))
        self.draw.background(painter, option, 4)
        rect = option.rect.adjusted(12, 7, -10, -7)
        thumb = QtCore.QRect(rect.left(), rect.top(), int(rect.height() * 2 / 3), rect.height())
        self.draw.thumbnail(painter, thumb, self.file_list.thumbs.get(archive.path) if archive else None)
        left = thumb.right() + 10
        width = rect.right() - left
        title, filename = self.file_list.card_text(index.row())

        # Series and issue first, on up to two lines so the issue number at the end stays visible.
        # When that fits on one line, the file name fills the second, so similar files stay distinguishable.
        bold = QtGui.QFont(option.font)
        bold.setWeight(QtGui.QFont.Weight.DemiBold)
        bold_metrics = QtGui.QFontMetrics(bold)
        painter.setFont(bold)
        painter.setPen(self.draw.color("ink"))
        lines = wrap_lines(title, bold_metrics, width, 2)
        y = rect.top() + bold_metrics.ascent()
        for number, line in enumerate(lines):
            painter.drawText(left, y, line)
            if number + 1 < len(lines):
                y += bold_metrics.lineSpacing()
        small = QtGui.QFont(option.font)
        small.setPointSizeF(max(option.font.pointSizeF() * 0.88, 7))
        small_metrics = QtGui.QFontMetrics(small)
        if len(lines) < 2 and filename != title:
            painter.setFont(small)
            painter.setPen(self.draw.color("muted"))
            y += bold_metrics.descent() + 2 + small_metrics.ascent()
            painter.drawText(left, y, small_metrics.elidedText(filename, QtCore.Qt.TextElideMode.ElideMiddle, width))
            y += small_metrics.descent()
        else:
            y += bold_metrics.descent()

        x = float(left)
        chip_top = y + 5
        for text, tone in self.file_list.statuses(index.row()):
            if x > rect.right() - 30:
                break
            x += self.draw.chip(painter, x, chip_top, text, tone, option.font) + 6
        painter.restore()


class FileSelectionList(QtWidgets.QWidget):
    selectionChanged = QtCore.pyqtSignal(QtCore.QVariant)
    listCleared = QtCore.pyqtSignal()

    fileColNum = 0
    MDFlagColNum = 1
    typeColNum = 2
    readonlyColNum = 3
    matchColNum = 4
    folderColNum = 5
    dataColNum = fileColNum

    def __init__(
        self,
        parent: QtWidgets.QWidget,
        config: ct_ns,
        dirty_flag_verification: Callable[[str, str], bool],
        review_blank_draft: Callable[[ComicArchive], bool] | None = None,
    ) -> None:
        super().__init__(parent)

        with (ui_path / "fileselectionlist.ui").open(encoding="utf-8") as uifile:
            uic.loadUi(uifile, self)

        self.config = config
        self.twList: QtWidgets.QTableWidget
        self.twList.verticalHeader().hide()
        self.twList.setShowGrid(False)
        header = self.twList.horizontalHeader()
        header.setMinimumSectionSize(54)
        self.twList.setColumnWidth(self.fileColNum, 70 * self.twList.fontMetrics().averageCharWidth())
        header.setSectionResizeMode(self.MDFlagColNum, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setDefaultAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.twList.setColumnWidth(self.folderColNum, 260)
        self.twList.currentItemChanged.connect(self.current_item_changed_cb)
        self.twList.horizontalScrollBar().rangeChanged.connect(self.update_minimum_height)

        self.currentItem = None
        self.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.ActionsContextMenu)
        self.dirty_flag = False

        select_all_action = QtGui.QAction("Select All", self)
        remove_action = QtGui.QAction("Remove Selected Items", self)
        self.removeMovedAction = QtGui.QAction("Remove Moved Items", self)
        self.removeMovedAction.setEnabled(False)
        reveal_action = QtGui.QAction(self.reveal_action_text(), self)
        self.separator = QtGui.QAction("", self)
        self.separator.setSeparator(True)

        select_all_action.setShortcut("Ctrl+A")
        remove_action.setShortcut("Backspace" if platform.system() == "Darwin" else "Delete")

        select_all_action.triggered.connect(self.select_all)
        remove_action.triggered.connect(self.remove_selection)
        self.removeMovedAction.triggered.connect(self.remove_moved)
        reveal_action.triggered.connect(self.reveal_current_archive)

        self.addAction(select_all_action)
        self.addAction(remove_action)
        self.addAction(self.removeMovedAction)
        self.addAction(reveal_action)
        self.addAction(self.separator)

        self.loaded_paths: set[pathlib.Path] = set()

        self.dirty_flag_verification = dirty_flag_verification
        self.review_blank_draft = review_blank_draft
        self.rar_ro_shown = False
        self.path_load_threads: set[PathLoadThread] = set()
        self._loads: dict[PathLoadThread, _PathLoad] = {}
        # Rows shown for files that are still being read (or downloaded), by path.
        self._pending: dict[pathlib.Path, QtWidgets.QTableWidgetItem] = {}
        self._pending_cloud: set[pathlib.Path] = set()
        # Fitting columns measures every row, so during a big load do it at most about once a second.
        self._fit_timer = QtCore.QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(1000)
        self._fit_timer.timeout.connect(self._fit_columns)
        # The data item of each loaded archive's row, by path, so finding a row
        # doesn't scan the whole list. Checked on use; a miss falls back to a scan.
        self._row_items: dict[pathlib.Path, QtWidgets.QTableWidgetItem] = {}
        self._auto_selecting = False
        self._verifying_draft_transition = False
        self._deferred_path_loads: list[Callable[[], None]] = []
        self._setup_card_view()

    # ----- card view -----

    SORT_CHOICES = (
        ("Name", fileColNum),
        ("Folder", folderColNum),
        ("Tags", MDFlagColNum),
        ("Type", typeColNum),
        ("Read-only", readonlyColNum),
        ("Auto-Tag result", matchColNum),
    )

    def _setup_card_view(self) -> None:
        self.colors = dict(DEFAULT_COLORS)
        self.thumbs = ThumbnailCache(self, 112)
        self.thumbs.changed.connect(self.twList.viewport().update)
        self.card_delegate = FileCardDelegate(self)
        self.table_delegate = QtWidgets.QStyledItemDelegate(self)
        self.twList.setMouseTracking(True)

        self.listTitle = ElidedLabel()
        self.listTitle.setObjectName("fileListTitle")
        self.listTitle.set_full_text("FILES")
        # A menu button rather than a combo box: a native combo pops up over the toolbar and clips its items.
        self.sortButton = QtWidgets.QToolButton()
        self.sortButton.setObjectName("fileSort")
        self.sortButton.setAccessibleName("Sort files")
        self.sortButton.setToolTip("Sort files")
        self.sortButton.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.sortButton.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.sortMenu = QtWidgets.QMenu(self.sortButton)
        self.sortMenu.addSection("Sort by")
        self.sortActions = QtGui.QActionGroup(self)
        for label, column in self.SORT_CHOICES:
            action = self.sortMenu.addAction(label)
            action.setCheckable(True)
            action.setData(column)
            self.sortActions.addAction(action)
        self.sortMenu.addSeparator()
        self.descendingAction = self.sortMenu.addAction("Descending")
        self.descendingAction.setCheckable(True)
        self.sortActions.triggered.connect(lambda action: self.sort_by(int(action.data())))
        self.descendingAction.triggered.connect(self._descending_toggled)
        self.sortButton.setMenu(self.sortMenu)
        self.twList.horizontalHeader().sortIndicatorChanged.connect(self._sort_indicator_changed)

        self.filterEdit = QtWidgets.QLineEdit()
        self.filterEdit.setObjectName("fileFilter")
        self.filterEdit.setPlaceholderText("Filter files")
        self.filterEdit.setClearButtonEnabled(True)
        self.filterEdit.setAccessibleName("Filter files")
        self.filterEdit.textChanged.connect(self.apply_filter)

        self.btnCards = QtWidgets.QToolButton()
        self.btnTable = QtWidgets.QToolButton()
        group = QtWidgets.QButtonGroup(self)
        for button, text, tip in (
            (self.btnCards, "Cards", "Show files as cards with covers"),
            (self.btnTable, "Table", "Show files as a table with columns"),
        ):
            button.setText(text)
            button.setToolTip(tip)
            button.setCheckable(True)
            button.setObjectName("viewToggle")
            group.addButton(button)
        self.btnCards.toggled.connect(self._view_toggled)

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        top.addWidget(self.listTitle, 1)
        top.addWidget(self.sortButton)
        tools = QtWidgets.QHBoxLayout()
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(6)
        tools.addWidget(self.filterEdit, 1)
        toggle = QtWidgets.QHBoxLayout()
        toggle.setSpacing(0)
        toggle.addWidget(self.btnCards)
        toggle.addWidget(self.btnTable)
        tools.addLayout(toggle)

        # Only there once a rename has moved files out of the folder they were opened from.
        self.btnRemoveMoved = QtWidgets.QToolButton()
        self.btnRemoveMoved.setObjectName("removeMoved")
        self.btnRemoveMoved.setToolTip("Take moved files out of this list. The files stay where they were moved to.")
        self.btnRemoveMoved.clicked.connect(self.remove_moved)
        self.btnRemoveMoved.hide()

        outer = self.layout()
        assert outer is not None
        outer.removeWidget(self.twList)
        column = QtWidgets.QVBoxLayout()
        column.setSpacing(8)
        column.addLayout(top)
        column.addLayout(tools)
        column.addWidget(self.btnRemoveMoved, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
        column.addWidget(self._make_load_bar())
        column.addWidget(self.twList, 1)
        cast(QtWidgets.QBoxLayout, outer).addLayout(column)

        self._card_titles: dict[str, str] = {}
        self._card_pool = QtCore.QThreadPool(self)
        self._card_pool.setMaxThreadCount(1)
        self._card_signals = _CardInfoSignals(self)
        self._card_signals.loaded.connect(self._card_title_loaded)
        self._sort_indicator_changed(*self.get_sorting())

        self.card_view = False
        cards = getattr(self.config, "internal__file_list_view", "cards") != "table"
        (self.btnCards if cards else self.btnTable).setChecked(True)
        self.set_card_view(cards)
        # Rows are filled in after they're inserted, so update the title once the batch is done.
        self._title_timer = QtCore.QTimer(self)
        self._title_timer.setSingleShot(True)
        self._title_timer.setInterval(0)
        self._title_timer.timeout.connect(self._rows_changed)
        self.twList.model().rowsInserted.connect(self._title_timer.start)
        self.twList.model().rowsRemoved.connect(self._title_timer.start)
        # A rename refreshes its rows one at a time, so count the moved ones once at the end.
        self._moved_timer = QtCore.QTimer(self)
        self._moved_timer.setSingleShot(True)
        self._moved_timer.setInterval(0)
        self._moved_timer.timeout.connect(self._moved_changed)
        self.twList.model().rowsRemoved.connect(self._moved_timer.start)

    def _make_load_bar(self) -> QtWidgets.QWidget:
        """A slim "Reading 12 of 340" line with a Stop button, shown while files are being read."""
        self.loadBar = QtWidgets.QWidget()
        self.loadBar.setObjectName("fileLoadBar")
        self.loadLabel = ElidedLabel()
        self.loadLabel.setObjectName("fileLoadLabel")
        self.loadProgress = QtWidgets.QProgressBar()
        self.loadProgress.setObjectName("fileLoadProgress")
        self.loadProgress.setTextVisible(False)
        self.loadProgress.setFixedHeight(6)
        self.loadProgress.setAccessibleName("Reading files")
        self.loadStop = QtWidgets.QToolButton()
        self.loadStop.setText("Stop")
        self.loadStop.setToolTip("Stop reading files; the ones already read stay in the list")
        self.loadStop.clicked.connect(self.stop_loading)
        layout = QtWidgets.QGridLayout(self.loadBar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(6)
        layout.setVerticalSpacing(3)
        layout.addWidget(self.loadLabel, 0, 0)
        layout.addWidget(self.loadStop, 0, 1, 2, 1)
        layout.addWidget(self.loadProgress, 1, 0)
        self.loadBar.hide()
        return self.loadBar

    def _view_toggled(self, cards: bool) -> None:
        self.set_card_view(cards)

    def card_height(self) -> int:
        return max(74, round(self.twList.fontMetrics().height() * 3.3) + 24)

    def set_colors(self, colors: dict[str, str]) -> None:
        self.colors = dict(colors)
        self.twList.viewport().update()

    def set_card_view(self, cards: bool) -> None:
        """Switch between cover cards (one column) and the full table of columns."""
        if cards == self.card_view and self.twList.itemDelegateForColumn(self.fileColNum) is not None:
            return
        self.card_view = cards
        if hasattr(self.config, "internal__file_list_view"):
            self.config.internal__file_list_view = "cards" if cards else "table"
        header = self.twList.horizontalHeader()
        rows = self.twList.verticalHeader()
        for column in range(1, self.twList.columnCount()):
            self.twList.setColumnHidden(column, cards)
        header.setVisible(not cards)
        if cards:
            self.twList.setItemDelegateForColumn(self.fileColNum, self.card_delegate)
            header.setSectionResizeMode(self.fileColNum, QtWidgets.QHeaderView.ResizeMode.Stretch)
            rows.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Fixed)
            rows.setDefaultSectionSize(self.card_height())
            self.twList.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        else:
            self.twList.setItemDelegateForColumn(self.fileColNum, self.table_delegate)
            header.setSectionResizeMode(self.fileColNum, QtWidgets.QHeaderView.ResizeMode.Interactive)
            self.twList.setColumnWidth(self.fileColNum, 70 * self.twList.fontMetrics().averageCharWidth())
            rows.setDefaultSectionSize(self.twList.fontMetrics().height() + 10)
            self.twList.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.twList.setProperty("cards", cards)
        style = self.twList.style()
        if style is not None:
            style.unpolish(self.twList)
            style.polish(self.twList)
        self.update_minimum_height()

    def statuses(self, row: int) -> list[tuple[str, str]]:
        """The chips a card shows for a row: unsaved edits, read-only, moved, the Auto-Tag result and tags."""
        chips: list[tuple[str, str]] = []
        pending = self.row_pending(row)
        if pending:
            return [("In cloud" if pending == "cloud" else "Reading…", "muted")]
        if self.dirty_flag and row == self.twList.currentRow():
            chips.append(("Unsaved", "acc"))
        readonly = self.twList.item(row, self.readonlyColNum)
        if readonly is not None and readonly.data(QtCore.Qt.ItemDataRole.UserRole):
            chips.append(("Read-only", "bad"))
        if self.row_moved(row):
            chips.append(("Moved", "acc"))
        match = self.twList.item(row, self.matchColNum)
        match_text = match.text() if match is not None else ""
        if match_text:
            chips.append((match_text, MATCH_TONES.get(match_text, "warn")))
        tagged = self.twList.item(row, self.MDFlagColNum)
        if tagged is not None and tagged.text().strip():
            if MATCH_TONES.get(match_text) != "ok":
                chips.append(("Tagged", "ok"))
        else:
            chips.append(("No tags", "muted"))
        return chips

    def apply_filter(self, text: str | None = None) -> None:
        needle = (self.filterEdit.text() if text is None else text).casefold().strip()
        for row in range(self.twList.rowCount()):
            item = self.twList.item(row, self.fileColNum)
            archive = self.get_archive_by_row(row)
            title = self._card_titles.get(str(archive.path), "") if archive is not None else ""
            text = f"{item.text() if item is not None else ''} {title}".casefold()
            hidden = bool(needle) and needle not in text
            self.twList.setRowHidden(row, hidden)

    def row_moved(self, row: int) -> bool:
        """Whether a rename moved the row's file out of the folder it was opened from."""
        folder = self.twList.item(row, self.folderColNum)
        return folder is not None and bool(folder.data(MOVED_FROM_ROLE))

    def get_moved_archive_list(self) -> list[ComicArchive]:
        return [
            ca
            for row in range(self.twList.rowCount())
            if self.row_moved(row) and (ca := self.get_archive_by_row(row)) is not None
        ]

    def _moved_changed(self) -> None:
        count = len(self.get_moved_archive_list())
        self.btnRemoveMoved.setText(f"Remove moved · {count}")
        self.btnRemoveMoved.setVisible(count > 0)
        self.removeMovedAction.setEnabled(count > 0)

    def _rows_changed(self) -> None:
        paths = [path for row in range(self.twList.rowCount()) if (path := self.row_path(row)) is not None]
        folders = {path.parent for path in paths}
        name = next(iter(folders)).name if len(folders) == 1 else "Files"
        self.listTitle.set_full_text(f"{name} · {len(paths)}".upper() if paths else "FILES")
        self.listTitle.setToolTip(str(next(iter(folders))) if len(folders) == 1 else "")
        if self.filterEdit.text():
            self.apply_filter()

    def sort_by(self, column: int) -> None:
        # A newly chosen column starts in ascending order; the Descending item flips the current one.
        descending = self.descendingAction.isChecked() and column == self.get_sorting()[0]
        self.set_sorting(
            column, QtCore.Qt.SortOrder.DescendingOrder if descending else QtCore.Qt.SortOrder.AscendingOrder
        )

    def _descending_toggled(self, descending: bool) -> None:
        order = QtCore.Qt.SortOrder.DescendingOrder if descending else QtCore.Qt.SortOrder.AscendingOrder
        self.set_sorting(self.get_sorting()[0], order)

    def _sort_indicator_changed(self, column: int, order: QtCore.Qt.SortOrder | int) -> None:
        label = "Name"
        for action in self.sortActions.actions():
            if action.data() == column:
                action.setChecked(True)
                label = action.text()
        descending = QtCore.Qt.SortOrder(order) == QtCore.Qt.SortOrder.DescendingOrder
        self.descendingAction.setChecked(descending)
        self.sortButton.setText(f"Sort: {label} {'↓' if descending else '↑'}")

    def card_text(self, row: int) -> tuple[str, str]:
        """The two lines a card shows: series and issue (from the tags, else the file name), and the file name."""
        archive = self.get_archive_by_row(row)
        if archive is None:
            path = self.row_path(row)
            return (path.name, path.name) if path is not None else ("", "")
        key = str(archive.path)
        filename = archive.path.name
        if key not in self._card_titles:
            self._card_titles[key] = self._title_from_filename(archive)
            tagged = self.twList.item(row, self.MDFlagColNum)
            if tagged is not None and tagged.text().strip():
                self._card_pool.start(_CardInfoJob(archive.path, self.config, self._card_signals))
        return self._card_titles[key] or archive.path.stem, filename

    def _title_from_filename(self, archive: ComicArchive) -> str:
        try:
            from comictaggerlib.md import parse_archive_filename

            return card_title(parse_archive_filename(archive, self.config))
        except Exception:
            logger.debug("Could not parse %s", archive.path, exc_info=True)
            return ""

    def _card_title_loaded(self, key: str, title: str) -> None:
        if title and key in self._card_titles:
            self._card_titles[key] = title
            self.twList.viewport().update()

    def forget_card(self, archive: ComicArchive) -> None:
        """Drop the cached card title and cover, after the archive's tags or pages change."""
        self._card_titles.pop(str(archive.path), None)
        self.thumbs.forget(archive.path)

    def update_minimum_height(self) -> None:
        table = self.twList
        scrollbar = table.horizontalScrollBar()
        height = (
            2 * table.frameWidth()
            + (0 if table.horizontalHeader().isHidden() else table.horizontalHeader().sizeHint().height())
            + table.verticalHeader().defaultSectionSize()
        )
        if scrollbar.maximum() > 0:
            height += scrollbar.sizeHint().height()
        table.setMinimumHeight(height)

    @staticmethod
    def reveal_action_text() -> str:
        if platform.system() == "Darwin":
            return "Show in Finder"
        if platform.system() == "Windows":
            return "Show in File Explorer"
        return "Show in File Manager"

    def reveal_current_archive(self) -> None:
        archive = self.get_current_archive()
        if archive is not None:
            self.reveal_path(archive.path)

    @staticmethod
    def reveal_path(path: pathlib.Path) -> None:
        if platform.system() == "Darwin":
            QtCore.QProcess.startDetached("open", ["-R", str(path)])
        elif platform.system() == "Windows":
            QtCore.QProcess.startDetached("explorer.exe", [f"/select,{path}"])
        else:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path.parent)))

    def show_auto_tag_results(self, match_results: OnlineMatchResults) -> None:
        """Show the outcome of the latest Auto-Tag run beside each loaded archive."""
        outcomes = (
            (match_results.good_matches, "Matched", "Auto-Tag found and wrote a confident match."),
            (match_results.multiple_matches, "Multiple", "Auto-Tag found multiple likely matches."),
            (
                match_results.low_confidence_matches,
                "Low confidence",
                "Auto-Tag found one or more matches, but none were confident enough.",
            ),
            (match_results.no_matches, "No match", "Auto-Tag did not find a match."),
            (match_results.fetch_data_failures, "Fetch error", "Auto-Tag could not fetch the selected metadata."),
            (match_results.write_failures, "Write error", "Auto-Tag found a match but could not write its tags."),
            (match_results.read_failures, "Read error", "Auto-Tag could not read the archive's tags."),
        )

        self.twList.setSortingEnabled(False)
        try:
            for results, label, tooltip in outcomes:
                for result in results:
                    row, _archive = self.get_current_list_row(str(result.current_path))
                    if row < 0:
                        continue
                    item = self.twList.item(row, FileSelectionList.matchColNum)
                    if item is not None:
                        item.setText(label)
                        item.setToolTip(tooltip)
        finally:
            self.twList.setSortingEnabled(True)
        self.twList.resizeColumnToContents(FileSelectionList.matchColNum)

    def clear_auto_tag_results(self, archives: list[ComicArchive]) -> None:
        """Clear stale outcomes for archives about to be Auto-Tagged again."""
        for archive in archives:
            row, _archive = self.get_current_list_row(str(archive.path))
            if row < 0:
                continue
            item = self.twList.item(row, FileSelectionList.matchColNum)
            if item is not None:
                item.setText("")
                item.setToolTip("")

    def show_manual_matches(self, archives: list[ComicArchive]) -> None:
        """Distinguish archives resolved in the manual Auto-Tag match picker."""
        for archive in archives:
            self._show_match_label(archive, "Manual match", "The match was selected manually after Auto-Tag.")
        self.twList.resizeColumnToContents(FileSelectionList.matchColNum)

    def show_search_match(self, archive: ComicArchive) -> None:
        """Distinguish metadata selected through Search Online."""
        self._show_match_label(archive, "Search match", "The match was selected through Search Online.")
        self.twList.resizeColumnToContents(FileSelectionList.matchColNum)

    def _show_match_label(self, archive: ComicArchive, label: str, tooltip: str) -> None:
        row, _archive = self.get_current_list_row(str(archive.path))
        if row < 0:
            return
        item = self.twList.item(row, FileSelectionList.matchColNum)
        if item is not None:
            item.setText(label)
            item.setToolTip(tooltip)

    def get_sorting(self) -> tuple[int, int]:
        col = self.twList.horizontalHeader().sortIndicatorSection()
        order = self.twList.horizontalHeader().sortIndicatorOrder().value
        return int(col), int(order)

    def set_sorting(self, col: int, order: QtCore.Qt.SortOrder) -> None:
        self.twList.horizontalHeader().setSortIndicator(col, order)

    def add_app_action(self, action: QtGui.QAction) -> None:
        self.insertAction(QtGui.QAction(), action)

    def set_modified_flag(self, modified: bool) -> None:
        self.dirty_flag = modified
        self.twList.viewport().update()

    def select_all(self) -> None:
        self.twList.setRangeSelected(
            QtWidgets.QTableWidgetSelectionRange(0, 0, self.twList.rowCount() - 1, self.twList.columnCount() - 1), True
        )

    def remove_deleted(self) -> None:
        deleted = []
        for row in range(self.twList.rowCount()):
            row_ca = self.get_archive_by_row(row)
            if not row_ca:
                continue
            if not row_ca.path.exists():
                deleted.append(row_ca)

        self.remove_archive_list(deleted)

    def remove_archive_list(self, ca_list: list[ComicArchive]) -> None:
        self.twList.currentItemChanged.disconnect(self.current_item_changed_cb)
        current_removed = False
        try:
            self.twList.setSortingEnabled(False)
            for ca in ca_list:
                row = self._find_archive_row(ca)
                if row < 0:
                    continue
                if row == self.twList.currentRow():
                    current_removed = True
                self.twList.removeRow(row)
                self.loaded_paths -= {ca.path}
                self._row_items.pop(ca.path, None)
            if self.twList.rowCount() > 0 and current_removed:
                self.twList.selectRow(0)
        finally:
            self.twList.setSortingEnabled(True)
            self.twList.currentItemChanged.connect(self.current_item_changed_cb)

        if self.twList.rowCount() > 0 and current_removed:
            # currentItemChanged was disconnected while selecting row 0, so notify
            # listeners directly without re-entering the callback that removed the row.
            current_ca = self.get_current_archive()
            if current_ca is not None:
                self.selectionChanged.emit(QtCore.QVariant(current_ca))
        elif self.twList.rowCount() <= 0:
            self.listCleared.emit()

    def get_archive_by_row(self, row: int) -> ComicArchive | None:
        if row >= 0:
            item = self.twList.item(row, FileSelectionList.dataColNum)
            if item is not None:
                return item.data(QtCore.Qt.ItemDataRole.UserRole)
        return None

    def row_path(self, row: int) -> pathlib.Path | None:
        """The file a row shows, including rows whose archive is still being read."""
        archive = self.get_archive_by_row(row)
        if archive is not None:
            return archive.path
        item = self.twList.item(row, FileSelectionList.dataColNum) if row >= 0 else None
        path = item.data(PATH_ROLE) if item is not None else None
        return pathlib.Path(path) if path else None

    def row_pending(self, row: int) -> str:
        """Why a row's file isn't ready yet ("cloud" or "reading"), or "" once it has been read."""
        item = self.twList.item(row, FileSelectionList.dataColNum) if row >= 0 else None
        return (item.data(PENDING_ROLE) or "") if item is not None else ""

    def get_current_archive(self) -> ComicArchive | None:
        return self.get_archive_by_row(self.twList.currentRow())

    @contextmanager
    def defer_path_loads(self) -> Iterator[None]:
        already_deferred = self._verifying_draft_transition
        self._verifying_draft_transition = True
        try:
            yield
        finally:
            self._verifying_draft_transition = already_deferred
            if not already_deferred and self._deferred_path_loads:
                # Resume after the caller accepts the transition or restores the selection.
                QtCore.QTimer.singleShot(0, self._finish_deferred_path_loads)

    def _verify_draft_transition(self, title: str, description: str) -> bool:
        with self.defer_path_loads():
            return self.dirty_flag_verification(title, description)

    def _finish_deferred_path_loads(self) -> None:
        pending_loads, self._deferred_path_loads = self._deferred_path_loads, []
        for step in pending_loads:
            step()

    def _run_or_defer(self, step: Callable[[], None]) -> None:
        """Run a step of a load now, or after the draft prompt that's open has been answered."""
        if self._verifying_draft_transition:
            self._deferred_path_loads.append(step)
        else:
            step()

    def remove_selection(self) -> None:
        self._remove_archives(self.get_selected_archive_list())

    def remove_moved(self) -> None:
        """Take the files a rename moved to another folder out of the list, leaving them on disk."""
        self._remove_archives(self.get_moved_archive_list())

    def _remove_archives(self, archives: list[ComicArchive]) -> None:
        if not archives:
            return

        if self.get_current_archive() in archives and not self._verify_draft_transition(
            "Remove Archive", "If you close this archive, data in the form will be lost.  Are you sure?"
        ):
            return

        self.remove_archive_list(archives)

    def add_path_list(self, pathlist: list[str], recursive: bool = True) -> None:
        if not pathlist:
            return
        thread = PathLoadThread(
            pathlist,
            str(graphics_path / "nocover.png"),
            self.config.Runtime_Options__preferred_hash,
            recursive,
        )
        self.path_load_threads.add(thread)
        self._loads[thread] = _PathLoad()
        thread.found.connect(self._path_load_found)
        thread.prepared.connect(self._path_load_prepared)
        thread.error.connect(self._path_load_error)
        thread.finished.connect(self._path_load_finished)
        self._update_load_bar()
        thread.start()

    def stop_loading(self) -> None:
        """Stop reading the files being opened. Files already read stay; the rest are dropped."""
        for load in self._loads.values():
            load.stopped = True
        for thread in self.path_load_threads:
            thread.requestInterruption()
        self._update_load_bar()

    def _sender_load(self) -> tuple[PathLoadThread, _PathLoad] | None:
        thread = self.sender()
        if isinstance(thread, PathLoadThread) and thread in self._loads:
            return thread, self._loads[thread]
        return None

    def _path_load_found(self, candidates: list[tuple[str, bool]], total: int) -> None:
        if (sender := self._sender_load()) is not None:
            self._run_or_defer(functools.partial(self._show_found, *sender, candidates, total))

    def _path_load_prepared(self, batch: list[tuple[int, str, PreparedPathItem | None]]) -> None:
        if (sender := self._sender_load()) is not None:
            self._run_or_defer(functools.partial(self._apply_prepared, *sender, batch))

    def _path_load_error(self, error: Exception) -> None:
        if (sender := self._sender_load()) is not None:
            sender[1].failed = True
        OptionalMessageDialog.critical(self, "File/Folder Open", f"Failed to load comic archives: {error}")

    def _path_load_finished(self) -> None:
        thread = self.sender()
        if not isinstance(thread, PathLoadThread):
            return
        self.path_load_threads.discard(thread)
        load = self._loads.get(thread)
        if load is not None:
            self._run_or_defer(functools.partial(self._end_load, thread, load))
        thread.deleteLater()

    def _show_found(
        self, thread: PathLoadThread, load: _PathLoad, candidates: list[tuple[str, bool]], total: int
    ) -> None:
        """List the files that look like comics right away, before they're read or downloaded."""
        load.total = total
        if load.stopped or (self.twList.rowCount() == 0 and self.dirty_flag):
            # With a blank draft open, the first archive read asks what to do with it; show nothing before that.
            self._update_load_bar()
            return
        self.twList.setSortingEnabled(False)
        try:
            for name, in_cloud in candidates:
                path = pathlib.Path(os.path.abspath(name))
                if path in self.loaded_paths or path in self._pending:
                    continue
                self._add_placeholder(path, in_cloud)
                load.placeholders.add(path)
        finally:
            self.twList.setSortingEnabled(True)
        self._update_load_bar()

    def _apply_prepared(
        self, thread: PathLoadThread, load: _PathLoad, batch: list[tuple[int, str, PreparedPathItem | None]]
    ) -> None:
        if load.stopped:
            return
        load.done += len(batch)
        if not load.selected:
            load.results.update((index, prepared) for index, _path, prepared in batch)
        rejected = {pathlib.Path(os.path.abspath(path)) for _index, path, prepared in batch if prepared is None}
        self._remove_placeholders(load, rejected)
        prepared_items = [prepared for _index, _path, prepared in sorted(batch, key=lambda r: r[0]) if prepared]
        if prepared_items and not self._add_prepared_items(prepared_items, load):
            self.stop_loading_one(thread, load)
            return
        self._select_first_ready(load)
        self._update_load_bar()

    def stop_loading_one(self, thread: PathLoadThread, load: _PathLoad) -> None:
        load.stopped = True
        if thread in self.path_load_threads:
            thread.requestInterruption()
        self._remove_placeholders(load, set(load.placeholders))
        self._update_load_bar()

    def _end_load(self, thread: PathLoadThread, load: _PathLoad) -> None:
        self._loads.pop(thread, None)
        self._remove_placeholders(load, set(load.placeholders))
        if load.added and self._fit_timer.isActive():
            self._fit_columns()
        self._update_load_bar()
        if not load.added and not load.stopped and not load.failed:
            OptionalMessageDialog.information(self, "File/Folder Open", "No readable comic archives were found.")

    def _update_load_bar(self) -> None:
        loads = [load for load in self._loads.values() if not load.stopped]
        if not loads:
            self.loadBar.hide()
            return
        total = sum(load.total for load in loads)
        done = sum(load.done for load in loads)
        cloud = len(self._pending_cloud)
        text = f"Reading {done:,} of {total:,} files" if total else "Finding comics…"
        if cloud:
            text += f" · {cloud:,} still in the cloud"
        self.loadLabel.set_full_text(text)
        self.loadProgress.setRange(0, max(total, 0))
        self.loadProgress.setValue(done)
        self.loadBar.show()

    def _add_placeholder(self, path: pathlib.Path, in_cloud: bool) -> None:
        row = self.twList.rowCount()
        self.twList.insertRow(row)
        items = self._insert_row_items(row)
        for item in items:
            item.setFlags(QtCore.Qt.ItemFlag.NoItemFlags)
        name_item = items[FileSelectionList.fileColNum]
        name_item.setText(path.name)
        name_item.setData(PATH_ROLE, str(path))
        name_item.setData(PENDING_ROLE, "cloud" if in_cloud else "reading")
        name_item.setToolTip(f"{path.name}\nDownloading from the cloud…" if in_cloud else f"{path.name}\nReading…")
        items[FileSelectionList.folderColNum].setText(str(path.parent))
        self._pending[path] = name_item
        if in_cloud:
            self._pending_cloud.add(path)

    def _remove_placeholders(self, load: _PathLoad, paths: set[pathlib.Path]) -> None:
        """Drop the rows of files that turned out not to be comics, or weren't read before a Stop."""
        rows = []
        for path in paths & load.placeholders:
            load.placeholders.discard(path)
            item = self._pending.pop(path, None)
            self._pending_cloud.discard(path)
            if item is not None and item.tableWidget() is self.twList:
                rows.append(item.row())
        if not rows:
            return
        self.twList.setSortingEnabled(False)
        try:
            for row in sorted(rows, reverse=True):
                self.twList.removeRow(row)
        finally:
            self.twList.setSortingEnabled(True)

    def _select_first_ready(self, load: _PathLoad) -> None:
        """Select the first requested archive once everything before it has been read, unless a file was picked."""
        while not load.selected and load.next_index in load.results:
            prepared = load.results.pop(load.next_index)
            load.next_index += 1
            if prepared is None:
                continue
            row, _archive = self.get_current_list_row(str(prepared.archive.path))
            if row < 0:
                continue
            load.selected = True
            load.results.clear()
            self._auto_selecting = True
            try:
                self.twList.selectRow(row)
            finally:
                self._auto_selecting = False

    def _finish_path_load(self, prepared_items: list[PreparedPathItem]) -> None:
        """Add archives that have already been read, and select the first."""
        if self._verifying_draft_transition:
            self._deferred_path_loads.append(functools.partial(self._finish_path_load, prepared_items))
            return
        if not prepared_items:
            OptionalMessageDialog.information(self, "File/Folder Open", "No readable comic archives were found.")
            return
        load = _PathLoad(results=dict(enumerate(prepared_items)))
        if self._add_prepared_items(prepared_items, load):
            self._select_first_ready(load)

    def _add_prepared_items(self, prepared_items: list[PreparedPathItem], load: _PathLoad) -> bool:
        """Put read archives in the list, filling in their placeholder rows. False if the user declined."""
        if self.twList.rowCount() == 0 and self.dirty_flag:
            with self.defer_path_loads():
                target = prepared_items[0].archive
                if self.review_blank_draft is not None:
                    if not self.review_blank_draft(target) or not target.path.exists():
                        return False
                elif not self.dirty_flag_verification(
                    "Open Archive", "Discard your blank metadata draft and open the archive?"
                ):
                    return False

        rar_tool_missing = False
        first_batch = load.added == 0
        self.twList.setSortingEnabled(False)
        try:
            for prepared in prepared_items:
                placeholder = self._pending.pop(prepared.archive.path, None)
                self._pending_cloud.discard(prepared.archive.path)
                load.placeholders.discard(prepared.archive.path)
                if placeholder is not None and placeholder.tableWidget() is self.twList:
                    self.loaded_paths.add(prepared.archive.path)
                    self._fill_row(placeholder.row(), prepared)
                else:
                    self._add_prepared_path_item(prepared)
                load.added += 1
                # A file that is only locked on disk is marked read-only, but the rar tool wouldn't help it.
                if (
                    prepared.archive_type == "RAR"
                    and not self.config.General__convert_cbr_to_cbz
                    and not prepared.archive.archiver.is_writable()
                ):
                    rar_tool_missing = True
        finally:
            self.twList.setSortingEnabled(True)

        if rar_tool_missing:
            self.rar_ro_message()

        if first_batch or not self._loads:
            self._fit_columns()
        elif not self._fit_timer.isActive():
            self._fit_timer.start()
        return True

    def _fit_columns(self) -> None:
        self._fit_timer.stop()
        self.twList.resizeColumnToContents(FileSelectionList.readonlyColNum)
        self.twList.setColumnWidth(FileSelectionList.typeColNum, 45)
        self.twList.resizeColumnToContents(FileSelectionList.matchColNum)
        self.twList.resizeColumnToContents(FileSelectionList.folderColNum)
        if self.twList.columnWidth(FileSelectionList.folderColNum) > 250:
            self.twList.setColumnWidth(FileSelectionList.folderColNum, 250)

    def rar_ro_message(self) -> None:
        if self.rar_ro_shown:
            return
        if platform.system() == "Windows":
            rar_help = WINDOWS_RAR_HELP

        elif platform.system() == "Darwin":
            rar_help = MAC_RAR_HELP

        else:
            rar_help = LINUX_RAR_HELP

        settings = "Preferences" if platform.system() == "Darwin" else "Settings"
        OptionalMessageDialog.msg_no_checkbox(
            self,
            "RAR Files are Read-Only",
            "ComicTagger can't find a working rar program, so it can read RAR/CBR archives but not save tags to them.\n\n"
            f"To tag these comics without rar, turn on **Convert CBR files to CBZ when saving tags** in {settings}. "
            "Saving tags then makes a CBZ with the same pages and moves the CBR to the Trash.\n\n"
            f"{rar_help}",
        )
        self.rar_ro_shown = True

    def get_current_list_row(self, path: str) -> tuple[int, ComicArchive]:
        pl = pathlib.Path(path)
        if pl not in self.loaded_paths:
            return -1, None  # type: ignore[return-value]

        item = self._row_items.get(pl)
        if item is not None:
            try:
                in_list = item.tableWidget() is self.twList
            except RuntimeError:  # the row was removed and Qt deleted its items
                in_list = False
            if in_list:
                row = item.row()
                ca = self.get_archive_by_row(row)
                if ca is not None and ca.path == pl:
                    return row, ca

        for r in range(self.twList.rowCount()):
            ca = self.get_archive_by_row(r)
            if ca is not None and ca.path == pl:
                data_item = self.twList.item(r, FileSelectionList.dataColNum)
                if data_item is not None:
                    self._row_items[pl] = data_item
                return r, ca

        self._row_items.pop(pl, None)
        return -1, None  # type: ignore[return-value]

    def _find_archive_row(self, ca: ComicArchive) -> int:
        row, row_ca = self.get_current_list_row(str(ca.path))
        if row >= 0 and row_ca == ca:
            return row
        for r in range(self.twList.rowCount()):
            if self.get_archive_by_row(r) == ca:
                return r
        return -1

    def add_path_item(self, path: str) -> tuple[int, ComicArchive]:
        path = str(path)
        path = os.path.abspath(path)

        current_row, ca = self.get_current_list_row(path)
        if current_row >= 0:
            return current_row, ca

        prepared = prepare_path_item(
            path, str(graphics_path / "nocover.png"), self.config.Runtime_Options__preferred_hash
        )
        if prepared is None:
            return -1, None  # type: ignore[return-value]
        return self._add_prepared_path_item(prepared)

    def _add_prepared_path_item(self, prepared: PreparedPathItem) -> tuple[int, ComicArchive]:
        ca = prepared.archive
        current_row, current_archive = self.get_current_list_row(str(ca.path))
        if current_row >= 0:
            return current_row, current_archive

        if ca:
            self.loaded_paths.add(ca.path)
            row: int = self.twList.rowCount()
            self.twList.insertRow(row)
            self._insert_row_items(row)
            self._fill_row(row, prepared)
            return row, ca
        return -1, None  # type: ignore[return-value]

    def _insert_row_items(self, row: int) -> list[QtWidgets.QTableWidgetItem]:
        items = [QtWidgets.QTableWidgetItem() for _ in range(self.twList.columnCount())]
        for column, item in enumerate(items):
            self.twList.setItem(row, column, item)
        return items

    def _fill_row(self, row: int, prepared: PreparedPathItem) -> None:
        """Show a read archive in its row (a new row, or the placeholder it had while being read)."""
        ca = prepared.archive
        enabled = QtCore.Qt.ItemFlag.ItemIsSelectable | QtCore.Qt.ItemFlag.ItemIsEnabled
        items = [self.twList.item(row, column) or QtWidgets.QTableWidgetItem() for column in range(6)]
        for item in items:
            item.setFlags(enabled)
        filename_item = items[FileSelectionList.fileColNum]
        folder_item = items[FileSelectionList.folderColNum]
        md_item = items[FileSelectionList.MDFlagColNum]
        readonly_item = items[FileSelectionList.readonlyColNum]
        type_item = items[FileSelectionList.typeColNum]

        item_text = os.path.split(ca.path)[1]
        filename_item.setData(PENDING_ROLE, None)
        filename_item.setData(PATH_ROLE, str(ca.path))
        filename_item.setData(QtCore.Qt.ItemDataRole.UserRole, ca)
        self._row_items[ca.path] = filename_item
        filename_item.setText(item_text)
        filename_item.setData(QtCore.Qt.ItemDataRole.ToolTipRole, item_text)

        item_text = os.path.split(ca.path)[0]
        folder_item.setText(item_text)
        folder_item.setData(QtCore.Qt.ItemDataRole.ToolTipRole, item_text)

        item_text = prepared.archive_type
        type_item.setText(item_text)
        type_item.setData(QtCore.Qt.ItemDataRole.ToolTipRole, item_text)

        md_item.setText(", ".join(prepared.tags))
        md_item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignHCenter)

        if not prepared.writable and not can_save_tags(ca, self.config):
            readonly_item.setData(QtCore.Qt.ItemDataRole.UserRole, True)
            readonly_item.setCheckState(QtCore.Qt.CheckState.Checked)
            readonly_item.setText(" ")
        else:
            readonly_item.setData(QtCore.Qt.ItemDataRole.UserRole, False)
            readonly_item.setCheckState(QtCore.Qt.CheckState.Unchecked)
            # This is a nbsp it sorts after a space ' '
            readonly_item.setText("\xa0")
        readonly_item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignHCenter)

    def update_row(self, row: int) -> None:
        if row >= 0:
            ca: ComicArchive = self.twList.item(row, FileSelectionList.dataColNum).data(QtCore.Qt.ItemDataRole.UserRole)
            self.forget_card(ca)

            filename_item = self.twList.item(row, FileSelectionList.fileColNum)
            assert filename_item
            folder_item = self.twList.item(row, FileSelectionList.folderColNum)
            assert folder_item
            md_item = self.twList.item(row, FileSelectionList.MDFlagColNum)
            assert md_item
            type_item = self.twList.item(row, FileSelectionList.typeColNum)
            assert type_item
            readonly_item = self.twList.item(row, FileSelectionList.readonlyColNum)
            assert readonly_item

            old_path = filename_item.data(PATH_ROLE)
            if old_path and old_path != str(ca.path):
                # A rename or a conversion to CBZ gave the archive another file.
                self.loaded_paths.discard(pathlib.Path(old_path))
                self._row_items.pop(pathlib.Path(old_path), None)
                self._card_titles.pop(old_path, None)
                self.thumbs.forget(pathlib.Path(old_path))
                self.loaded_paths.add(ca.path)
                self._row_items[ca.path] = filename_item
                filename_item.setData(PATH_ROLE, str(ca.path))

            item_text = os.path.split(ca.path)[1]
            filename_item.setText(item_text)
            filename_item.setData(QtCore.Qt.ItemDataRole.ToolTipRole, item_text)

            item_text = os.path.split(ca.path)[0]
            # An archive only changes folder in the list when a rename moves it.
            moved_from = folder_item.data(MOVED_FROM_ROLE) or folder_item.text()
            folder_item.setText(item_text)
            if same_folder(moved_from, item_text):
                folder_item.setData(MOVED_FROM_ROLE, None)
                qtutils.clear_moved(folder_item, item_text)
            else:
                moved_text = f"Moved from {moved_from}\nto {item_text}"
                folder_item.setData(MOVED_FROM_ROLE, moved_from)
                qtutils.mark_moved(folder_item, moved_text)
                # The card view only has the file name's tooltip.
                filename_item.setToolTip(f"{filename_item.text()}\n{moved_text}")
            self._moved_timer.start()

            item_text = ca.archiver.name()
            type_item.setText(item_text)
            type_item.setData(QtCore.Qt.ItemDataRole.ToolTipRole, item_text)

            md_item.setText(", ".join(x for x in ca.get_supported_tags() if ca.has_tags(x)))

            if not can_save_tags(ca, self.config):
                readonly_item.setCheckState(QtCore.Qt.CheckState.Checked)
                readonly_item.setData(QtCore.Qt.ItemDataRole.UserRole, True)
                readonly_item.setText(" ")
            else:
                readonly_item.setData(QtCore.Qt.ItemDataRole.UserRole, False)
                readonly_item.setCheckState(QtCore.Qt.CheckState.Unchecked)
                # This is a nbsp it sorts after a space ' '
                readonly_item.setText("\xa0")

    def update_archive(self, ca: ComicArchive) -> None:
        """Refresh an archive's row, even if its file has a new name."""
        self.update_row(self._find_archive_row(ca))

    def update_rar_rows(self) -> None:
        """Refresh the CBR rows after a setting changed whether tags can be saved to them."""
        self.twList.setSortingEnabled(False)
        for row in range(self.twList.rowCount()):
            ca = self.get_archive_by_row(row)
            if ca is not None and ca.archiver.name() == "RAR":
                self.update_row(row)
        self.twList.setSortingEnabled(True)

    def get_selected_archive_list(self) -> list[ComicArchive]:
        ca_list: list[ComicArchive] = []
        for r in range(self.twList.rowCount()):
            item = self.twList.item(r, FileSelectionList.dataColNum)
            if item.isSelected():
                ca: ComicArchive = item.data(QtCore.Qt.ItemDataRole.UserRole)
                ca_list.append(ca)

        return ca_list

    def update_current_row(self) -> None:
        self.update_row(self.twList.currentRow())

    def update_selected_rows(self, also: Iterable[ComicArchive] = ()) -> None:
        """Refresh the selected rows, plus the rows of any other archives that changed."""
        changed = {id(ca) for ca in also}
        self.remove_deleted()
        self.twList.setSortingEnabled(False)
        for r in range(self.twList.rowCount()):
            item = self.twList.item(r, FileSelectionList.dataColNum)
            if item.isSelected() or id(self.get_archive_by_row(r)) in changed:
                self.update_row(r)
        self.twList.setSortingEnabled(True)
        self.loaded_paths = {
            ca.path for row in range(self.twList.rowCount()) if (ca := self.get_archive_by_row(row)) is not None
        }

    def current_item_changed_cb(
        self, curr: QtWidgets.QTableWidgetItem | None, prev: QtWidgets.QTableWidgetItem | None
    ) -> None:
        if curr is not None:
            if self.row_pending(curr.row()):
                return  # still being read; it can't be opened yet
            if not self._auto_selecting:
                # Someone picked a file, so a load still in progress shouldn't change the selection.
                for load in self._loads.values():
                    load.selected = True
                    load.results.clear()
            new_idx = curr.row()
            old_idx = -1
            if prev is not None:
                old_idx = prev.row()

            if old_idx == new_idx:
                return
            ca = self.get_archive_by_row(new_idx)
            if not ca or not ca.path.exists():
                if prev is not None and ca is not None:
                    self._restore_current_item(prev)
                    self.remove_archive_list([ca])
                else:
                    self.remove_deleted()
                return

            # don't allow change if modified
            if prev is not None and new_idx != old_idx:
                if not self._verify_draft_transition(
                    "Change Archive", "If you change archives now, data in the form will be lost.  Are you sure?"
                ):
                    self._restore_current_item(prev)
                    return

            self.selectionChanged.emit(QtCore.QVariant(ca))

    def _restore_current_item(self, item: QtWidgets.QTableWidgetItem) -> None:
        self.twList.currentItemChanged.disconnect(self.current_item_changed_cb)
        self.twList.setCurrentItem(item)
        self.twList.currentItemChanged.connect(self.current_item_changed_cb)
        # Restore the row selection after Qt finishes handling the original selection.
        index = QtCore.QPersistentModelIndex(self.twList.currentIndex())

        def restore_selection() -> None:
            if index.isValid() and self.twList.currentIndex() == index:
                self.twList.selectRow(index.row())

        QtCore.QTimer.singleShot(0, restore_selection)
