"""An embeddable panel that finds a series and picks an issue in one place.

It replaces the two stacked windows (series, then issues) used by Search Online
for the Auto-Tag review flow. Network calls run on worker threads, and stale
replies are dropped when the user searches again before they arrive.
"""

from __future__ import annotations

import logging
import pathlib
from collections.abc import Callable
from typing import Any

from PyQt6 import QtCore, QtWidgets

from comicapi import utils
from comicapi.genericmetadata import ComicSeries, GenericMetadata
from comicapi.issuestring import IssueString
from comictaggerlib.coverimagewidget import CoverImageWidget
from comictaggerlib.ctsettings import ct_ns
from comictaggerlib.seriesmatch import sort_series_results
from comictalker.comictalker import ComicTalker, RLCallBack, TalkerError

logger = logging.getLogger(__name__)

SAVING_STATUS = "Saving tags to the archive. You can keep working while this finishes."


class BackgroundCall(QtCore.QThread):
    """Run one blocking call off the UI thread and report the outcome."""

    succeeded = QtCore.pyqtSignal(int, object)
    failed = QtCore.pyqtSignal(int, object)

    def __init__(self, token: int, fn: Callable[[], Any], parent: QtCore.QObject) -> None:
        super().__init__(parent)
        self.token = token
        self.fn = fn

    def run(self) -> None:
        try:
            value = self.fn()
        except Exception as e:  # reported to the user by the panel
            if not isinstance(e, TalkerError):
                logger.exception("Search failed")
            self.failed.emit(self.token, e)
        else:
            self.succeeded.emit(self.token, value)


def issue_sort_key(issue: GenericMetadata) -> tuple[float, str]:
    number = IssueString(issue.issue).as_float()
    return (number if number is not None else float("inf"), issue.issue or "")


def best_issue_row(issues: list[GenericMetadata], issue_number: str) -> int:
    """The row of the issue whose number matches the one being looked for, else the first row."""
    wanted = IssueString(issue_number).as_string().casefold() if issue_number else ""
    for row, issue in enumerate(issues):
        if wanted and IssueString(issue.issue).as_string().casefold() == wanted:
            return row
    return 0


_SORT_ROLE = QtCore.Qt.ItemDataRole.UserRole + 1


class _SortableItem(QtWidgets.QTableWidgetItem):
    """A cell that sorts by a typed key, so years and issue numbers sort as numbers."""

    def __init__(self, text: str, key: object) -> None:
        super().__init__(text)
        self.setToolTip(text)
        self.setData(_SORT_ROLE, key)

    def __lt__(self, other: QtWidgets.QTableWidgetItem) -> bool:
        mine, theirs = self.data(_SORT_ROLE), other.data(_SORT_ROLE)
        try:
            return bool(mine < theirs)
        except TypeError:
            return super().__lt__(other)


def filter_publishers(series: list[ComicSeries], publisher_filter: list[str]) -> list[ComicSeries]:
    """Drop series whose publisher is in the filter, ignoring case and surrounding spaces."""
    blocked = {p.strip().casefold() for p in publisher_filter if p.strip()}
    return [s for s in series if str(s.publisher or "").strip().casefold() not in blocked]


def _number_key(value: int | None) -> float:
    return float(value) if value is not None else float("-inf")


class SearchPanel(QtWidgets.QWidget):
    """Search a series name, pick a series, then pick an issue, without leaving the panel."""

    issueChosen = QtCore.pyqtSignal(object, object)  # GenericMetadata (issue), ComicSeries
    coverChanged = QtCore.pyqtSignal(list, str)  # cover URLs (main cover first, then variants), caption
    canceled = QtCore.pyqtSignal()
    ratelimit = QtCore.pyqtSignal(float, float)

    def __init__(
        self,
        parent: QtWidgets.QWidget | None,
        cache_dir: pathlib.Path | None,
        cancel_text: str = "Back to matches",
        show_cover: bool = True,
        stack_lists: bool = False,
    ) -> None:
        """``show_cover=False`` leaves the cover to the host, which listens to ``coverChanged``.

        ``stack_lists`` puts the issue list under the series list instead of beside it,
        for a host that gives the panel a narrow, tall space.
        """
        super().__init__(parent)
        self.show_cover = show_cover
        self.setObjectName("searchPanel")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.literal = False
        self._loaded_series_id: str | None = None
        self.config: ct_ns | None = None
        self.talker: ComicTalker | None = None
        self.year: int | None = None
        self.series_year: int | None = None
        self.series: list[ComicSeries] = []
        self._found: list[ComicSeries] = []  # every result, before the publisher filter
        self._hidden = 0  # results the publisher filter is hiding
        self.issues: list[GenericMetadata] = []
        self._token = 0
        self._calls: set[BackgroundCall] = set()
        self._saving = False
        self._status_before_save = ""

        self.leSeries = QtWidgets.QLineEdit()
        self.leSeries.setPlaceholderText("Series name")
        self.leSeries.setAccessibleName("Series name")
        self.leIssue = QtWidgets.QLineEdit()
        self.leIssue.setPlaceholderText("Issue")
        self.leIssue.setAccessibleName("Issue number")
        self.leIssue.setMaximumWidth(80)
        self.btnSearch = QtWidgets.QPushButton("Search")
        self.leSeries.returnPressed.connect(self.search)
        self.leIssue.returnPressed.connect(self._issue_number_changed)
        self.btnSearch.clicked.connect(self.search)
        self.cbxPublisherFilter = QtWidgets.QCheckBox("Filter publishers")
        self.cbxPublisherFilter.setToolTip("Hide series from the publishers listed in Settings › Auto-Tag")
        self.cbxPublisherFilter.toggled.connect(self._show_series)

        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)

        self.seriesTable = self._table(["Series", "Year", "Issues", "Publisher"], "Series results")
        self.seriesTable.currentCellChanged.connect(self._series_changed)
        self.issueTable = self._table(["Issue", "Date", "Title"], "Issues in series")
        self.issueTable.currentCellChanged.connect(self._issue_changed)
        self.issueTable.cellDoubleClicked.connect(lambda _r, _c: self.choose())

        self.cover = CoverImageWidget(None, CoverImageWidget.AltCoverMode, cache_dir, expand_on_click=False)
        self.cover.setMinimumSize(110, 165)

        self.btnUse = QtWidgets.QPushButton("Use this issue")
        self.btnUse.setDefault(True)
        self.btnUse.setProperty("primary", True)
        self.btnUse.setEnabled(False)
        self.btnUse.clicked.connect(self.choose)
        self.btnCancel = QtWidgets.QPushButton(cancel_text)
        self.btnCancel.clicked.connect(self.cancel)

        query = QtWidgets.QHBoxLayout()
        query.addWidget(self.leSeries, 1)
        query.addWidget(self.leIssue)
        query.addWidget(self.btnSearch)
        query.addWidget(self.cbxPublisherFilter)

        orientation = QtCore.Qt.Orientation.Vertical if stack_lists else QtCore.Qt.Orientation.Horizontal
        lists = QtWidgets.QSplitter(orientation)
        lists.setObjectName("searchLists")
        lists.setChildrenCollapsible(False)
        lists.addWidget(self.seriesTable)
        lists.addWidget(self.issueTable)
        lists.setStretchFactor(0, 3)
        lists.setStretchFactor(1, 2)
        self.lists = lists

        body = QtWidgets.QHBoxLayout()
        body.addWidget(lists, 1)
        body.addWidget(self.cover)
        self.cover.setVisible(show_cover)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.btnUse)
        buttons.addWidget(self.btnCancel)
        buttons.addStretch(1)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addLayout(query)
        layout.addWidget(self.status)
        layout.addLayout(body, 1)
        layout.addLayout(buttons)

    @staticmethod
    def _table(headers: list[str], name: str) -> QtWidgets.QTableWidget:
        table = QtWidgets.QTableWidget(0, len(headers))
        table.setAccessibleName(name)
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.horizontalHeader().setStretchLastSection(True)
        table.horizontalHeader().setSortIndicatorShown(True)
        table.setSortingEnabled(True)
        return table

    @staticmethod
    def _fill(table: QtWidgets.QTableWidget, rows: list[tuple[object, list[tuple[str, object]]]]) -> None:
        """Fill a table in the given order; clicking a header sorts it afterwards."""
        table.blockSignals(True)
        table.setSortingEnabled(False)
        table.setRowCount(len(rows))
        for row, (value, cells) in enumerate(rows):
            for col, (text, key) in enumerate(cells):
                cell = _SortableItem(text, key)
                if col == 0:
                    cell.setData(QtCore.Qt.ItemDataRole.UserRole, value)
                table.setItem(row, col, cell)
        # No sort column, so the list keeps its best-match-first order until the user picks one.
        table.horizontalHeader().setSortIndicator(-1, QtCore.Qt.SortOrder.AscendingOrder)
        table.setSortingEnabled(True)
        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)
        table.blockSignals(False)

    @staticmethod
    def _value(table: QtWidgets.QTableWidget, row: int) -> Any:
        cell = table.item(row, 0) if row >= 0 else None
        return cell.data(QtCore.Qt.ItemDataRole.UserRole) if cell is not None else None

    # ----- public -----

    def start(
        self,
        series_name: str,
        issue_number: str,
        year: int | None,
        config: ct_ns,
        talker: ComicTalker,
        literal: bool = False,
        series_year: int | None = None,
    ) -> None:
        """Fill the query from what's known about the archive and search right away."""
        self.literal = literal
        self.config = config
        self.talker = talker
        self.year = year
        self.series_year = series_year
        self.leSeries.setText(series_name)
        self.leIssue.setText(issue_number)
        self.cbxPublisherFilter.blockSignals(True)
        self.cbxPublisherFilter.setChecked(config.Auto_Tag__use_publisher_filter)
        self.cbxPublisherFilter.blockSignals(False)
        self._clear_results()
        if series_name.strip():
            self.search()
        else:
            self.status.setText("Type a series name and press Enter.")
            self.leSeries.setFocus()

    def search(self) -> None:
        name = self.leSeries.text().strip()
        if not name or self.talker is None:
            self.status.setText("Type a series name to search.")
            return
        talker = self.talker
        self._clear_results()
        self.status.setText(f"Searching {talker.name} for “{name}”…")
        self._run(
            lambda: talker.search_for_series(
                name,
                literal=self.literal,
                on_rate_limit=RLCallBack(lambda full, sleep: self.ratelimit.emit(full, sleep), 10),
            ),
            self._series_found,
        )

    def choose(self) -> None:
        if self._saving:
            return
        series = self.current_series()
        issue = self.current_issue()
        if series is not None and issue is not None:
            self.issueChosen.emit(issue, series)

    def cancel(self) -> None:
        self._token += 1  # drop replies still in flight
        self.canceled.emit()

    def current_series(self) -> ComicSeries | None:
        return self._value(self.seriesTable, self.seriesTable.currentRow())

    def current_issue(self) -> GenericMetadata | None:
        return self._value(self.issueTable, self.issueTable.currentRow())

    def set_saving(self, saving: bool) -> None:
        """Hold the Use button while the chosen issue is being written, so it can't be sent twice."""
        if saving == self._saving:
            return
        self._saving = saving
        if saving:
            self._status_before_save = self.status.text()
            self.status.setText(SAVING_STATUS)
        elif self.status.text() == SAVING_STATUS:
            self.status.setText(self._status_before_save)
        self._label_use()

    def wait_for_idle(self, ms: int = 5000) -> None:
        for call in list(self._calls):
            call.wait(ms)

    # ----- results -----

    def _run(self, fn: Callable[[], Any], done: Callable[[Any], None]) -> None:
        self._token += 1
        call = BackgroundCall(self._token, fn, self)
        self._calls.add(call)

        def finished(token: int, value: object) -> None:
            if token == self._token:
                done(value)

        def failed(token: int, error: object) -> None:
            if token == self._token:
                self._show_error(error)

        call.succeeded.connect(finished)
        call.failed.connect(failed)
        call.finished.connect(lambda: self._calls.discard(call))
        call.finished.connect(call.deleteLater)
        call.start()

    def _show_error(self, error: object) -> None:
        if isinstance(error, TalkerError):
            self.status.setText(f"{error.source} couldn't search: {error}")
        else:
            self.status.setText(f"Search failed: {error}")

    def _clear_results(self) -> None:
        self.series = []
        self._found = []
        self._hidden = 0
        self.issues = []
        self._loaded_series_id = None
        self.seriesTable.setRowCount(0)
        self.issueTable.setRowCount(0)
        self._show_cover([], "")
        self.btnUse.setEnabled(False)

    def _series_found(self, results: object) -> None:
        assert isinstance(results, list)
        series: list[ComicSeries] = results
        if self.config is not None:
            series = sort_series_results(
                series,
                self.leSeries.text().strip(),
                self.year,
                sort_by_year=self.config.Issue_Identifier__sort_series_by_year,
                exact_matches_first=self.config.Issue_Identifier__exact_series_matches_first,
                series_year=self.series_year,
            )
        self._found = series
        self._show_series()

    def _show_series(self) -> None:
        """List the results, leaving out filtered publishers while the filter is ticked."""
        series = self._found
        if self.cbxPublisherFilter.isChecked() and self.config is not None:
            series = filter_publishers(series, self.config.Auto_Tag__publisher_filter)
        found_all = self._found
        if found_all:
            self._token += 1  # an issue list still loading belongs to the old rows
        self._clear_results()
        self._found = found_all
        self.series = series
        hidden = self._hidden = len(found_all) - len(series)
        if not found_all:
            self.status.setText("No series found. Try a shorter or different name.")
            return
        if not series:
            self.status.setText(
                f"All {hidden} series found are from filtered publishers. Untick “Filter publishers” to see them."
            )
            return
        self.status.setText(f"{len(series)} series found. Pick one, then pick the issue.{self._hidden_note()}")
        self._fill(
            self.seriesTable,
            [
                (
                    s,
                    [
                        (s.name, s.name.casefold()),
                        (str(s.start_year or ""), _number_key(s.start_year)),
                        (str(s.count_of_issues or ""), _number_key(s.count_of_issues)),
                        (str(s.publisher or ""), str(s.publisher or "").casefold()),
                    ],
                )
                for s in series
            ],
        )
        self.seriesTable.setCurrentCell(0, 0)

    def _hidden_note(self) -> str:
        if not self._hidden:
            return ""
        return f" {self._hidden} series hidden by the publisher filter."

    def _series_changed(self, row: int, _col: int, prev_row: int, _prev_col: int) -> None:
        series = self.current_series()
        # Sorting moves rows around without changing the selected series.
        if series is None or self.talker is None or series.id == self._loaded_series_id:
            return
        self._loaded_series_id = series.id
        talker = self.talker
        self.issues = []
        self.issueTable.setRowCount(0)
        self.btnUse.setEnabled(False)
        year = f" ({series.start_year})" if series.start_year else ""
        self._show_cover([series.image_url] if series.image_url else [], f"{series.name}{year} · series cover")
        self.status.setText(f"Loading issues of {series.name}…")
        self._run(
            lambda: [
                issue
                for issue in talker.fetch_issues_in_series(
                    series.id, on_rate_limit=RLCallBack(lambda full, sleep: self.ratelimit.emit(full, sleep), 10)
                )
                if issue.issue_id is not None
            ],
            self._issues_found,
        )

    def _issues_found(self, results: object) -> None:
        assert isinstance(results, list)
        issues: list[GenericMetadata] = sorted(results, key=issue_sort_key)
        self.issues = issues
        series = self.current_series()
        if not issues:
            self.status.setText(f"This series has no issues listed. Pick another series.{self._hidden_note()}")
            return
        name = series.name if series else "this series"
        self.status.setText(f"{len(issues)} issues in {name}.{self._hidden_note()}")
        rows: list[tuple[object, list[tuple[str, object]]]] = []
        for issue in issues:
            date = f"{issue.year or '????'}" + (f"-{int(issue.month):02d}" if issue.month else "")
            date_key = (issue.year or 0, issue.month or 0, issue.day or 0)
            title = issue.title or ""
            rows.append(
                (issue, [(issue.issue or "", issue_sort_key(issue)), (date, date_key), (title, title.casefold())])
            )
        self._fill(self.issueTable, rows)
        self._select_issue_number()

    def _issue_number_changed(self) -> None:
        if self.issues:
            self._select_issue_number()
        else:
            self.search()

    def _select_issue_number(self) -> None:
        wanted = self.issues[best_issue_row(self.issues, self.leIssue.text().strip())]
        row = next(r for r in range(self.issueTable.rowCount()) if self._value(self.issueTable, r) is wanted)
        self.issueTable.setCurrentCell(row, 0)
        self._issue_changed(row, 0, -1, -1)

    def _issue_changed(self, row: int, _col: int, prev_row: int, _prev_col: int) -> None:
        issue = self.current_issue()
        if issue is not None:
            urls = [image.URL for image in [issue._cover_image, *issue._alternate_images] if image and image.URL]
            self._show_cover(urls, issue_caption(issue, self.current_series()))
        self._label_use()

    def _show_cover(self, urls: list[str], caption: str) -> None:
        if self.show_cover:
            self.cover.set_url_list(urls)
        self.coverChanged.emit(urls, caption if urls else "")

    def _label_use(self) -> None:
        issue = self.current_issue()
        self.btnUse.setEnabled(issue is not None and not self._saving)
        if self._saving:
            self.btnUse.setText("Saving tags…")
        elif issue is not None:
            self.btnUse.setText(f"Use issue #{issue.issue}" if issue.issue else "Use this issue")


def issue_caption(issue: GenericMetadata, series: ComicSeries | None = None) -> str:
    """“Saga #54 (2018)”, naming the series from the issue, else from the series it was picked in."""
    name = issue.series or (series.name if series is not None else "")
    title = f"{name} #{issue.issue}" if issue.issue else name
    year = f"({issue.year})" if issue.year else ""
    return " ".join(x for x in (title, year) if x)


def query_from_metadata(md: GenericMetadata) -> tuple[str, str, int | None]:
    """The series, issue and year to search with, taken from what's in or parsed from an archive."""
    return md.series or "", md.issue or "", utils.xlate_int(md.year)
