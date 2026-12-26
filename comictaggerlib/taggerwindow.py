"""The main window of the ComicTagger app"""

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
import hashlib
import json
import logging
import operator
import os
import platform
import queue
import sys
import threading
import time
import traceback
import webbrowser
from collections.abc import Iterable, Sequence
from typing import Any

import natsort
import settngs
from PyQt6 import QtCore, QtGui, QtNetwork, QtWidgets, uic

import comicapi.merge
from comicapi import utils
from comicapi.archivers.archiver import ArchiveExportCollision
from comicapi.comicarchive import ComicArchive, tags
from comicapi.filenameparser import FileNameParser
from comicapi.genericmetadata import ComicSeries, Credit, FileHash, GenericMetadata
from comicapi.issuestring import IssueString
from comictaggerlib import ctsettings, ctversion
from comictaggerlib.applicationlogwindow import ApplicationLogWindow, QTextEditLogger
from comictaggerlib.autotagprogresswindow import AutoTagProgressWindow, AutoTagThread
from comictaggerlib.autotagreview import AutoTagReviewPanel
from comictaggerlib.autotagstartwindow import AutoTagSettings, AutoTagStartWindow
from comictaggerlib.cbltransformer import CBLTransformer
from comictaggerlib.cbrconvert import can_save_tags, conversion_note, will_convert
from comictaggerlib.coverimagewidget import CoverImageWidget
from comictaggerlib.crediteditorwindow import CreditEditorWindow
from comictaggerlib.ctsettings import ct_ns
from comictaggerlib.draftreview import DraftReview
from comictaggerlib.editorchrome import EditorHeader, FormCards, SaveBar
from comictaggerlib.exportwindow import ExportConfig, ExportConflictOpts, ExportWindow
from comictaggerlib.fileselectionlist import FileSelectionList
from comictaggerlib.graphics import graphics_path
from comictaggerlib.gtinvalidator import is_valid_gtin
from comictaggerlib.logwindow import LogWindow
from comictaggerlib.md import parse_archive_filename, prepare_metadata, read_configured_tags, write_selected_tags
from comictaggerlib.optionalmsgdialog import OptionalMessageDialog
from comictaggerlib.pagebrowser import PageBrowserWindow
from comictaggerlib.pagelisteditor import PageListEditor
from comictaggerlib.renamewindow import RenameWindow
from comictaggerlib.resulttypes import OnlineMatchResults, Result
from comictaggerlib.searchpanel import SearchPanel
from comictaggerlib.seriesselectionwindow import SeriesSelectionWindow
from comictaggerlib.settingswindow import SettingsWindow
from comictaggerlib.ui import qtutils, ui_path
from comictaggerlib.ui.pyqttoast import Toast, ToastPreset
from comictaggerlib.ui.qtutils import center_window_on_parent, enable_widget
from comictaggerlib.versionchecker import VersionChecker
from comictalker.comictalker import ComicTalker, RLCallBack, TalkerError
from comictalker.talker_utils import format_wait

logger = logging.getLogger(__name__)

# Rate-limit waits at least this long (seconds) get a system notification, at most once per RATE_LIMIT_TOAST_GAP.
LONG_RATE_LIMIT_WAIT = 30
RATE_LIMIT_TOAST_GAP = 5 * 60


class IssueLookup(threading.Thread):
    """Run provider code independently of the lifetime of the Qt application."""

    def __init__(self, talker: ComicTalker, issue_id: str, series_id: str, issue_number: str) -> None:
        super().__init__(daemon=True)
        self.talker = talker
        self.issue_id = issue_id
        self.series_id = series_id
        self.issue_number = issue_number
        self.messages: queue.SimpleQueue[GenericMetadata | Exception | tuple[float, float]] = queue.SimpleQueue()

    def run(self) -> None:
        try:
            metadata = self.talker.fetch_comic_data(
                issue_id=self.issue_id,
                series_id=self.series_id,
                issue_number=self.issue_number,
                on_rate_limit=RLCallBack(lambda full, delay: self.messages.put((full, delay)), 5),
            )
            if not isinstance(metadata, GenericMetadata):
                raise ValueError("The metadata source returned an invalid issue.")
        except Exception as error:
            logger.exception("Failed to fetch issue metadata")
            self.messages.put(error)
        else:
            self.messages.put(metadata)


class TaggerWindow(QtWidgets.QMainWindow):
    appName = "ComicTagger"
    version = ctversion.version
    ratelimit = QtCore.pyqtSignal(float, float)
    versionChecked = QtCore.pyqtSignal(object)  # (version, name) of the latest release

    def __init__(
        self,
        config: settngs.Config[ct_ns],
        talkers: dict[str, ComicTalker],
        socket_server: QtNetwork.QLocalServer,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)

        with (ui_path / "taggerwindow.ui").open(encoding="utf-8") as uifile:
            uic.loadUi(uifile, self)

        self.md_attributes = {
            "data_origin": None,
            "issue_id": None,
            "original_hash": (self.cbHashName, self.leOriginalHash),
            "series": self.leSeries,
            "issue": self.leIssueNum,
            "title": self.leTitle,
            "publisher": self.lePublisher,
            "month": self.lePubMonth,
            "year": self.lePubYear,
            "day": self.lePubDay,
            "issue_count": self.leIssueCount,
            "volume": self.leVolumeNum,
            "genres": self.leGenre,
            "language": self.cbLanguage,
            "description": self.teComments,
            "volume_count": self.leVolumeCount,
            "critical_rating": self.dsbCriticalRating,
            "country": self.cbCountry,
            "alternate_series": self.leAltSeries,
            "alternate_number": self.leAltIssueNum,
            "alternate_count": self.leAltIssueCount,
            "gtin": self.leGtin,
            "imprint": self.leImprint,
            "notes": self.teNotes,
            "web_links": (self.leWebLink, self.btnOpenWebLink, self.btnAddWebLink, self.btnRemoveWebLink),
            "format": self.cbFormat,
            "manga": self.cbManga,
            "black_and_white": self.cbBW,
            "page_count": None,
            "maturity_rating": self.cbMaturityRating,
            "story_arcs": self.leStoryArc,
            "series_groups": self.leSeriesGroup,
            "scan_info": self.leScanInfo,
            "characters": self.teCharacters,
            "teams": self.teTeams,
            "locations": self.teLocations,
            "credits": (self.twCredits, self.btnAddCredit, self.btnEditCredit, self.btnRemoveCredit),
            "credits.person": 3,
            "credits.language": 2,
            "credits.role": 1,
            "credits.primary": 0,
            "tags": self.teTags,
            "pages": None,
            "page.type": None,
            "page.bookmark": None,
            "page.double_page": None,
            "page.image_index": None,
            "page.size": None,
            "page.height": None,
            "page.width": None,
            "price": None,
            "is_version_of": None,
            "rights": None,
            "identifier": None,
            "last_mark": None,
        }
        self.config = config
        self.talkers = talkers
        self.selector: SeriesSelectionWindow | None = None
        self._issue_lookup: IssueLookup | None = None
        self._lookup_timer = QtCore.QTimer(self)
        self._lookup_timer.setInterval(50)
        self._lookup_timer.timeout.connect(self._poll_issue_lookup)
        self.log_window = self.setup_logger()

        self.archiveCoverWidget = CoverImageWidget(self.coverImageContainer, CoverImageWidget.ArchiveMode, None)
        self.archiveCoverWidget.show_dimensions = True
        grid_layout = QtWidgets.QGridLayout(self.coverImageContainer)
        grid_layout.addWidget(self.archiveCoverWidget)
        grid_layout.setContentsMargins(0, 0, 0, 0)

        self.page_list_editor = PageListEditor(self.tabPages)
        grid_layout = QtWidgets.QGridLayout(self.tabPages)
        # Scroll the page editor when the form is narrow, so it doesn't set the whole window's minimum width.
        pages_scroll = QtWidgets.QScrollArea(self.tabPages)
        pages_scroll.setObjectName("pagesScroll")
        pages_scroll.setWidgetResizable(True)
        pages_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        pages_scroll.setWidget(self.page_list_editor)
        grid_layout.addWidget(pages_scroll)

        self.fileSelectionList = FileSelectionList(
            self.widgetListHolder, self.config[0], self.dirty_flag_verification, self.review_blank_draft
        )
        grid_layout = QtWidgets.QGridLayout(self.widgetListHolder)
        grid_layout.addWidget(self.fileSelectionList)

        self.fileSelectionList.selectionChanged.connect(self.load_archive)
        self.setup_auto_tag_review()
        self.setup_search_panel()
        self.fileSelectionList.listCleared.connect(self.file_list_cleared)
        self.fileSelectionList.set_sorting(
            self.config[0].internal__sort_column, QtCore.Qt.SortOrder(self.config[0].internal__sort_direction)
        )
        self.socket_server = socket_server
        self.socket_server.newConnection.connect(self.on_incoming_socket_connection)

        self.configure_workspace()

        self._last_rate_limit_toast = -float(RATE_LIMIT_TOAST_GAP)
        try:
            self.qicon = QtGui.QIcon(str(graphics_path / "app.png"))
            self.setWindowIcon(self.qicon)
            # See self._toast for more info
            self.tray = QtWidgets.QSystemTrayIcon(self)
            self.tray.show()
            self.tray.hide()
        except Exception:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            trace_back = "".join(traceback.format_tb(exc_traceback))
            logger.exception("Failed to create a tray icon")
            OptionalMessageDialog.critical(self, "Failed to create a tray icon", "", trace_back)

        # If no tags on CLI, use last tags
        if not config[0].Runtime_Options__tags_write:
            config[0].Runtime_Options__tags_write = config[0].internal__write_tags

        if not config[0].Runtime_Options__tags_read:
            config[0].Runtime_Options__tags_read = config[0].internal__read_tags

        # Ensure we have tags at all
        config[0].Runtime_Options__tags_write = config[0].Runtime_Options__tags_write or list(self.enabled_tags())
        config[0].Runtime_Options__tags_read = config[0].Runtime_Options__tags_read or list(self.enabled_tags())

        # Remove any tags we don't know about
        for tag_id in config[0].Runtime_Options__tags_write.copy():
            if tag_id not in self.enabled_tags():
                config[0].Runtime_Options__tags_write.remove(tag_id)

        for tag_id in config[0].Runtime_Options__tags_read.copy():
            if tag_id not in self.enabled_tags():
                config[0].Runtime_Options__tags_read.remove(tag_id)

        if not self.config[0].Runtime_Options__preferred_hash:
            self.config[0].Runtime_Options__preferred_hash = self.config[0].internal__embedded_hash_type

        self.setAcceptDrops(True)
        self.view_tag_actions, self.remove_tag_actions = self.tag_actions()
        try:
            self.config_menus()
            self.statusBar()
            self.populate_combo_boxes()
        except Exception:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            trace_back = "".join(traceback.format_tb(exc_traceback))
            logger.exception("Failed to populate forms")
            OptionalMessageDialog.critical(self, "Failed to populate forms", "", trace_back)

        self.page_browser: PageBrowserWindow | None = None
        self.comic_archive: ComicArchive | None = None
        self._reviewed_draft: tuple[ComicArchive, GenericMetadata] | None = None
        self.dirty_flag = False
        self.droppedFile = None
        self.page_loader = None
        self.droppedFiles: list[str] = []
        self.metadata = GenericMetadata()
        self.atprogdialog: AutoTagProgressWindow | None = None
        self.reset_app()

        # set up some basic field validators
        validator = QtGui.QIntValidator(1900, 2099, self)
        self.lePubYear.setValidator(validator)

        validator = QtGui.QIntValidator(1, 12, self)
        self.lePubMonth.setValidator(validator)

        # TODO: for now keep it simple, ideally we should check the full date
        validator = QtGui.QIntValidator(1, 31, self)
        self.lePubDay.setValidator(validator)

        validator = QtGui.QIntValidator(1, 99999, self)
        self.leIssueCount.setValidator(validator)
        self.leVolumeNum.setValidator(validator)
        self.leVolumeCount.setValidator(validator)
        self.leAltIssueNum.setValidator(validator)
        self.leAltIssueCount.setValidator(validator)

        # make sure some editable comboboxes don't take drop actions
        self.cbFormat.lineEdit().setAcceptDrops(False)
        self.cbMaturityRating.lineEdit().setAcceptDrops(False)

        # hook up the callbacks
        self.cbSelectedReadTags.dropdownClosed.connect(self.select_read_tags)
        self.cbSelectedWriteTags.itemChecked.connect(self.select_write_tags)
        self.cbx_sources.currentIndexChanged.connect(self.select_source)
        self.btnEditCredit.clicked.connect(self.edit_credit)
        self.btnAddCredit.clicked.connect(self.add_credit)
        self.btnRemoveCredit.clicked.connect(self.remove_credit)
        self.twCredits.cellDoubleClicked.connect(self.edit_credit)
        self.btnOpenWebLink.clicked.connect(self.open_web_link)
        self.connect_dirty_flag_signals()
        self.page_list_editor.modified.connect(self.set_dirty_flag)
        self.page_list_editor.firstFrontCoverChanged.connect(self.front_cover_changed)
        self.page_list_editor.listOrderChanged.connect(self.page_list_order_changed)
        self.page_list_editor.archiveChanged.connect(self.update_info_box)
        self.leGtin.textChanged.connect(self.gtin_changed)

        self.page_list_editor.set_blur(self.config[0].General__blur)

        self.ratelimit.connect(self.on_ratelimit)
        self.versionChecked.connect(self.version_check_complete)

        def _sync_blur(*args: Any) -> None:
            self.config[0].General__blur = self.page_list_editor.blur

        self.page_list_editor.cbxBlur.clicked.connect(_sync_blur)

        self.fileSelectionList.add_app_action(self.actionAutoIdentify)
        self.fileSelectionList.add_app_action(self.actionAutoTag)
        self.fileSelectionList.add_app_action(self.actionCopyTags)
        self.fileSelectionList.add_app_action(self.actionRename)
        self.fileSelectionList.add_app_action(self.actionRemoveAuto)
        self.fileSelectionList.add_app_action(self.actionRepackage)
        if self.enabled_tags():
            # This should never be false
            self.selected_write_tags = [self.enabled_tags()[0]]
            self.selected_read_tags = [self.enabled_tags()[0]]

    def _post_show(self, file_list: list[str]) -> None:
        self.export_window = ExportWindow(self)
        self.export_window.export.connect(self._repackage_archive)
        try:
            self.update_tag_tweaks()
        except Exception:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            trace_back = "".join(traceback.format_tb(exc_traceback))
            logger.exception("Failed to update form for current tags")
            OptionalMessageDialog.warning(self, "Failed to update form for current tags", "", trace_back)

        try:
            if file_list:
                self.fileSelectionList.add_path_list(file_list)
        except Exception:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            trace_back = "".join(traceback.format_tb(exc_traceback))
            logger.exception("Failed to load comics")
            OptionalMessageDialog.warning(self, "Failed to load comics", "", trace_back)

        self.set_app_position()
        list_width = self.config[0].internal__file_list_width
        self.splitter.setSizes([list_width, max(1, self.splitter.width() - list_width)])
        self.raise_()
        QtCore.QCoreApplication.processEvents()

        source = self.config[0].Sources__source
        if source in ("gcd", "metron") and source not in self.talkers:
            # Recover profiles that still select a source removed from the distribution.
            default_source = self.cbx_sources.findData("comicvine")
            self.cbx_sources.setCurrentIndex(max(0, default_source))
            if self.config[0].Dialog_Flags__notify_plugin_changes:
                message = (
                    "GCD is now a separate plugin. Install the GCD plugin to use it again."
                    if source == "gcd"
                    else "Metron is no longer available."
                )
                OptionalMessageDialog.information(
                    self,
                    "Metadata source changed",
                    f"{message} Your source is now {self.cbx_sources.currentText()}."
                    + ("\n\nhttps://github.com/comictagger/gcd_talker/releases" if source == "gcd" else ""),
                )

        try:
            if self.config[0].General__check_for_new_version:
                self.check_latest_version_online()
        except Exception:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            trace_back = "".join(traceback.format_tb(exc_traceback))
            logger.exception("Failed to check for new version")
            OptionalMessageDialog.critical(
                self, "Failed to check for new version", "Failed to check for new version", trace_back
            )

    def configure_workspace(self) -> None:
        self.coverImageContainer.setMinimumHeight(116)
        self.coverImageContainer.setMaximumHeight(480)
        self.verticalLayout.setContentsMargins(0, 0, 0, 0)
        self.verticalLayout.setStretch(0, 1)
        self.verticalLayout.setSpacing(8)
        self.editorSplitter.setChildrenCollapsible(False)
        self.editorSplitter.setStretchFactor(0, 0)
        self.editorSplitter.setStretchFactor(1, 1)
        self.editorSplitter.setHandleWidth(self.splitter.handleWidth())
        self.editorSplitter.setSizes([self.config[0].internal__cover_sidebar_width, 1])
        self.editorSplitter.splitterMoved.connect(self.remember_cover_sidebar_width)
        self.archiveCoverWidget.widthAtFullHeightChanged.connect(
            self.limit_cover_sidebar_width, QtCore.Qt.ConnectionType.QueuedConnection
        )
        self.field_labels = {
            label.buddy(): (label, label.text())
            for label in self.tabWidget.findChildren(QtWidgets.QLabel)
            if label.buddy() is not None
        }
        self.horizontalLayout_2.setContentsMargins(6, 0, 6, 4)
        self.gridLayout_5.setContentsMargins(5, 2, 5, 4)
        self.gridLayout.setContentsMargins(18, 12, 18, 8)
        self.gridLayout_6.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        for combo in (self.cbLanguage, self.cbCountry, self.cbx_sources):
            combo.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.currentTextChanged.connect(combo.setToolTip)
        # The file list sits on the left of the cover and form, the full height of the window.
        self.splitter.setOrientation(QtCore.Qt.Orientation.Horizontal)
        self.splitter.insertWidget(0, self.widgetListHolder)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.widgetListHolder.setMinimumWidth(220)
        self.widgetListHolder.layout().setContentsMargins(0, 0, 0, 0)
        self.fileSelectionList.layout().setContentsMargins(0, 0, 0, 0)
        self.tabWidget.tabBar().setDrawBase(False)
        self.tabWidget.tabBar().setExpanding(False)
        for button, text, name in (
            (self.archiveCoverWidget.btnLeft, "‹", "Previous page"),
            (self.archiveCoverWidget.btnRight, "›", "Next page"),
        ):
            button.setFixedWidth(30)
            button.setIcon(QtGui.QIcon())
            button.setText(text)
            button.setAccessibleName(name)
            button.setToolTip(name)
        self.toolBar.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextOnly)
        # Save tags lives in the save bar under the form (and the File menu), not the toolbar.
        self.toolBar.removeAction(self.actionWrite_Tags)
        self.setup_editor_chrome()
        self.toolBar.insertSeparator(self.actionSearchOnline)
        self.toolBar.insertSeparator(self.actionPageBrowser)
        for action in self.toolBar.actions():
            button = self.toolBar.widgetForAction(action)
            if isinstance(button, QtWidgets.QToolButton):
                button.setFocusPolicy(QtCore.Qt.FocusPolicy.TabFocus)

        self.welcome = QtWidgets.QWidget(self.centralWidget)
        self.welcome.setObjectName("welcome")
        welcome_layout = QtWidgets.QVBoxLayout(self.welcome)
        welcome_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        welcome_layout.setSpacing(12)
        mark = QtWidgets.QLabel()
        mark.setPixmap(QtGui.QIcon(str(graphics_path / "app.png")).pixmap(72, 72))
        title = QtWidgets.QLabel("Open a comic archive")
        title.setObjectName("welcomeTitle")
        description = QtWidgets.QLabel("Drop comic files or a folder here to view and edit their metadata.")
        for widget in (mark, title, description):
            welcome_layout.addWidget(widget, alignment=QtCore.Qt.AlignmentFlag.AlignHCenter)
        buttons = QtWidgets.QHBoxLayout()
        buttons.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        for text, action in (("Open archive", self.actionLoad), ("Open folder", self.actionLoadFolder)):
            button = QtWidgets.QPushButton(text)
            button.clicked.connect(action.trigger)
            buttons.addWidget(button)
            if action == self.actionLoad:
                button.setObjectName("openArchive")
        welcome_layout.addLayout(buttons)
        blank = QtWidgets.QPushButton("Edit blank metadata")
        blank.setObjectName("blankEditor")
        blank.clicked.connect(self.show_editor)
        welcome_layout.addWidget(blank, alignment=QtCore.Qt.AlignmentFlag.AlignHCenter)
        self.gridLayout.addWidget(self.welcome, 0, 0)
        self.apply_workspace_style()

    def setup_editor_chrome(self) -> None:
        """Put a header above the form tabs and a save bar below them, and split Details into cards."""
        self.editorPane = QtWidgets.QWidget()
        self.editorPane.setObjectName("editorPane")
        index = self.editorSplitter.indexOf(self.tabWidget)
        self.editorSplitter.replaceWidget(index, self.editorPane)
        pane = QtWidgets.QVBoxLayout(self.editorPane)
        pane.setContentsMargins(0, 0, 0, 0)
        pane.setSpacing(0)
        self.editorHeader = EditorHeader()
        self.saveBar = SaveBar(self.actionWrite_Tags)
        self.saveBar.btnRevert.clicked.connect(self.revert_form)
        pane.addWidget(self.editorHeader)
        pane.addWidget(self.tabWidget, 1)
        pane.addWidget(self.saveBar)
        self.editorSplitter.setStretchFactor(index, 1)

        self.formCards = FormCards(
            self.gridLayout_6,
            [self.issueHeading, self.publicationHeading, self.classificationHeading, self.alternateHeading],
            {field: label for field, (label, _text) in self.field_labels.items()},
            self.scrollArea,
        )
        self.formCards.changed.connect(self._update_form_summary)

        self.formSummary = QtWidgets.QLabel()
        self.formSummary.setObjectName("formSummary")
        # A tool button, not a checkbox, so clearing the form never resets it.
        self.btnHideEmpty = QtWidgets.QToolButton()
        self.btnHideEmpty.setObjectName("hideEmpty")
        self.btnHideEmpty.setText("Hide empty fields")
        self.btnHideEmpty.setCheckable(True)
        self.btnHideEmpty.setToolTip("Show only the fields that have a value")
        self.btnHideEmpty.toggled.connect(self.formCards.set_hide_empty)
        self.editorHeader.add_tools([self.formSummary, self.btnHideEmpty])

        def details_tools() -> None:
            on_details = self.tabWidget.currentWidget() is self.tab
            self.formSummary.setVisible(on_details)
            self.btnHideEmpty.setVisible(on_details)

        self.tabWidget.currentChanged.connect(lambda _index: details_tools())
        for field in (
            self.leSeries,
            self.leIssueNum,
            self.leIssueCount,
            self.leVolumeNum,
            self.lePubYear,
            self.leTitle,
        ):
            field.textChanged.connect(self.update_editor_header)

    def update_editor_header(self) -> None:
        if not hasattr(self, "editorHeader"):
            return
        ca = self.comic_archive
        series = self.leSeries.text().strip()
        issue = self.leIssueNum.text().strip()
        count = self.leIssueCount.text().strip()
        if series:
            title = f"{series} #{issue}" if issue else series
            if issue and count:
                title += f" of {count}"
        elif ca is not None:
            title = os.path.splitext(ca.path.name)[0]
        else:
            title = "New tags"
        details = [self.leTitle.text().strip()]
        if self.leVolumeNum.text().strip():
            details.append(f"Volume {self.leVolumeNum.text().strip()}")
        details.append(self.lePubYear.text().strip())
        tag_names = ", ".join(
            tags[tag].name() for tag in self.config[0].Runtime_Options__tags_write if tag in tags and tags[tag].enabled
        )
        read_only_reason = ca.read_only_reason() if ca is not None and not self.can_save(ca) else ""
        read_only = bool(read_only_reason)
        self.editorHeader.show_comic(title, " · ".join(d for d in details if d), read_only, tag_names)
        if read_only:
            hint = f"{read_only_reason} Tags can't be saved to it."
        elif self.dirty_flag:
            hint = f"Saving writes {tag_names} tags." if tag_names else ""
        else:
            hint = "All changes saved." if ca is not None else ""
        self.saveBar.set_state(self.dirty_flag, hint)

    def _update_form_summary(self) -> None:
        filled, total = self.formCards.totals()
        self.formSummary.setText(f"{filled} of {total} fields filled")

    def revert_form(self) -> None:
        """Throw away the form's edits and reload the current archive's tags."""
        archive = self.comic_archive
        if archive is None or not self.dirty_flag:
            return
        self.clear_dirty_flag()
        self.fileSelectionList.dirty_flag = False
        self.load_archive(archive)

    def remember_cover_sidebar_width(self) -> None:
        self.config[0].internal__cover_sidebar_width = self.editorSplitter.sizes()[0]

    def limit_cover_sidebar_width(self, width: int) -> None:
        limit = max(width, self.coverSidebar.minimumSizeHint().width())
        if self.coverSidebar.maximumWidth() != limit:
            self.coverSidebar.setMaximumWidth(limit)
            self.editorSplitter.setSizes([min(self.config[0].internal__cover_sidebar_width, limit), 1])

    def show_editor(self) -> None:
        entering_editor = not self.welcome.isHidden()
        if hasattr(self, "autoTagReview") and self.in_review():
            self.autoTagReview.hide()
            self.actionEditorView.setChecked(True)
        self.toolBar.show()
        self.welcome.hide()
        self.splitter.show()
        if entering_editor:
            self.tabWidget.setCurrentWidget(self.tab)
            self.leSeries.setFocus()

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.PaletteChange and hasattr(self, "welcome"):
            self.apply_workspace_style()
            if self.twCredits.rowCount():
                self.update_credit_colors()
        elif event.type() == QtCore.QEvent.Type.FontChange and hasattr(self, "welcome"):
            self.apply_workspace_style()

    def apply_workspace_style(self) -> None:
        dark = self.palette().window().color().lightness() < 128
        # Cool neutrals with a blue accent; status colours mark what needs attention in the review.
        colors = {
            "canvas": "#16181e" if dark else "#f1f2f5",
            "surface": "#1f222b" if dark else "#ffffff",
            "ink": "#e3e6ed" if dark else "#1f2330",
            "muted": "#a3aaba" if dark else "#5d6473",
            "edge": "#363b47" if dark else "#d9dce3",
            "accent": "#7d9cf5" if dark else "#2f5bd3",
            "onAccent": "#0e1426" if dark else "#ffffff",
            "fieldBorder": "#6b7282" if dark else "#8a91a0",
            "wash": "#2a2e38" if dark else "#e7e9ee",
            "selection": "#2d3c63" if dark else "#dbe5fb",
            "ok": "#4cc483" if dark else "#1f8a4c",
            "okSoft": "#173a28" if dark else "#e2f4ea",
            "warn": "#f0a93b" if dark else "#9a5c00",
            "warnSoft": "#3d2e12" if dark else "#fdf0d9",
            "bad": "#f07272" if dark else "#c23b3b",
            "badSoft": "#3f1c1c" if dark else "#fbe5e5",
            "accSoft": "#25305a" if dark else "#e3eafc",
        }
        with (ui_path / "workspace.qss").open(encoding="utf-8") as sheet:
            style = sheet.read()
        font_size = self.fontInfo().pixelSize()
        for name, scale in (
            ("bodyText", 1.0),
            ("smallText", 0.92),
            ("headingText", 1.23),
            ("titleText", 1.6),
            ("welcomeText", 2.15),
        ):
            style = style.replace("@" + name, f"{round(font_size * scale)}px")
        style = style.replace("@chevron", str(graphics_path / "dropdown.svg").replace(os.sep, "/"))
        # Longest names first, so "@okSoft" isn't half-replaced by "@ok".
        for role in sorted(colors, key=len, reverse=True):
            style = style.replace("@" + role, colors[role])
        self.centralWidget.setStyleSheet(style)
        self.toolBar.setStyleSheet(style)
        if hasattr(self, "searchDock"):
            self.searchDock.setStyleSheet(style)
        if hasattr(self, "autoTagReview"):
            self.autoTagReview.set_colors(colors)
        self.fileSelectionList.set_colors(colors)
        self.fileSelectionList.update_minimum_height()

    def enabled_tags(self) -> Sequence[str]:
        return [tag.id for tag in tags.values() if tag.enabled]

    def tag_actions(self) -> tuple[dict[str, QtGui.QAction], dict[str, QtGui.QAction]]:
        view_raw_tags: dict[str, QtGui.QAction] = {}
        remove_raw_tags: dict[str, QtGui.QAction] = {}
        for tag in tags.values():
            view_raw_tags[tag.id] = self.menuViewRawTags.addAction(f"View Raw {tag.name()} Tags")
            view_raw_tags[tag.id].setEnabled(tag.enabled)
            view_raw_tags[tag.id].setStatusTip(f"View raw {tag.name()} tag block from file")
            view_raw_tags[tag.id].triggered.connect(functools.partial(self.view_raw_tags, tag.id))

            remove_raw_tags[tag.id] = self.menuRemove.addAction(f"Remove Raw {tag.name()} Tags")
            remove_raw_tags[tag.id].setEnabled(tag.enabled)
            remove_raw_tags[tag.id].setStatusTip(f"Remove {tag.name()} tags from comic archive")
            remove_raw_tags[tag.id].triggered.connect(functools.partial(self.prompt_remove_tags, [tag.id]))

        return view_raw_tags, remove_raw_tags

    def current_talker(self) -> ComicTalker:
        if self.config[0].Sources__source in self.talkers:
            return self.talkers[self.config[0].Sources__source]
        logger.error("Could not find the '%s' talker", self.config[0].Sources__source)
        raise SystemExit(2)

    def open_file_event(self, url: QtCore.QUrl) -> None:
        logger.info(url.toLocalFile())
        self.fileSelectionList.add_path_list([url.toLocalFile()])

    def setup_logger(self) -> ApplicationLogWindow:
        try:
            current_logs = (self.config[0].Runtime_Options__config.user_log_dir / "ComicTagger.log").read_text("utf-8")
        except Exception:
            current_logs = ""
        root_logger = logging.getLogger()
        qapplogwindow = ApplicationLogWindow(
            self.config[0].Runtime_Options__config.user_log_dir,
            QTextEditLogger(logging.Formatter("%(asctime)s | %(name)s | %(levelname)s | %(message)s"), logging.DEBUG),
            parent=self,
        )
        qapplogwindow.textEdit.append(current_logs.strip())
        root_logger.addHandler(qapplogwindow.log_handler)
        return qapplogwindow

    def reset_app(self) -> None:
        if self.splitter.isVisible():
            self.config[0].internal__file_list_width = self.splitter.sizes()[0]
        self.archiveCoverWidget.clear()
        self.comic_archive = None
        self.dirty_flag = False
        self.clear_form()
        self.page_list_editor.reset_page()
        if self.page_browser is not None:
            self.page_browser.reset()
        self.update_app_title()
        self.update_menus()
        self.update_info_box()

        self.splitter.hide()
        if hasattr(self, "autoTagReview") and not self.autoTagReview.running:
            # The list was cleared, so the review's archives are gone too.
            self.autoTagReview.items = []
            self.autoTagReview.hide()
            self.autoTagReview._refresh()
        self.welcome.show()
        self.toolBar.hide()
        self.droppedFile = None
        self.page_loader = None

    def update_app_title(self) -> None:
        if self.comic_archive is None:
            self.setWindowTitle(self.appName)
            return

        mod_str = ""
        ro_str = ""

        if self.dirty_flag:
            mod_str = " [modified]"

        if not self.can_save(self.comic_archive):
            ro_str = " [read only]"

        self.setWindowTitle(f"{self.appName} - {self.comic_archive.path}{mod_str}{ro_str}")

    def toggle_enable_embedding_hashes(self) -> None:
        self.config[0].Runtime_Options__enable_embedding_hashes = self.actionEnableEmbeddingHashes.isChecked()
        enabled_widgets = set()
        for tag_id in self.config[0].Runtime_Options__tags_write:
            if not tags[tag_id].enabled:
                continue
            enabled_widgets.update(tags[tag_id].supported_attributes)
        enable_widget(
            self.md_attributes["original_hash"],
            self.config[0].Runtime_Options__enable_embedding_hashes and "original_hash" in enabled_widgets,
        )
        if not self.leOriginalHash.text().strip():
            self.cbHashName.setCurrentText(self.config[0].internal__embedded_hash_type)
        if self.config[0].Runtime_Options__enable_embedding_hashes:
            self.config[0].Runtime_Options__preferred_hash = self.config[0].internal__embedded_hash_type
        else:
            self.config[0].Runtime_Options__preferred_hash = ""

    def config_menus(self) -> None:
        # File Menu
        self.actionAutoTag.triggered.connect(self.auto_tag)
        self.actionCopyTags.triggered.connect(self.prompt_copy_tags)
        self.actionExit.triggered.connect(self.close)
        self.actionExit.setShortcutContext(QtCore.Qt.ShortcutContext.ApplicationShortcut)  # Doesn't work
        self.actionLoad.triggered.connect(self.select_file)
        self.actionLoadFolder.triggered.connect(self.select_folder)
        self.actionOpenFolderAsComic.triggered.connect(self.select_folder_archive)
        self.actionRemoveAuto.triggered.connect(self.remove_auto)
        self.actionRename.triggered.connect(self.rename_archive)
        self.actionRepackage.triggered.connect(self.repackage_archive)
        self.actionSettings.triggered.connect(self.show_settings)
        self.actionWrite_Tags.triggered.connect(self.prompt_write_tags)
        # Tag Menu
        self.actionApplyCBLTransform.triggered.connect(self.apply_cbl_transform)
        self.actionAutoIdentify.triggered.connect(self.auto_identify_search)
        self.actionAutoImprint.triggered.connect(self.auto_imprint)
        self.actionClearEntryForm.triggered.connect(self.clear_form)
        self.actionLiteralSearch.triggered.connect(self.literal_search)
        self.actionParse_Filename.triggered.connect(self.use_filename)
        self.actionParse_Filename_split_words.triggered.connect(self.use_filename_split)
        self.actionReCalcArchiveInfo.triggered.connect(self.recalc_archive_info)
        self.actionSearchOnline.triggered.connect(self.query_online)
        self.actionEnableEmbeddingHashes: QtGui.QAction
        self.actionEnableEmbeddingHashes.triggered.connect(self.toggle_enable_embedding_hashes)
        self.actionEnableEmbeddingHashes.setChecked(self.config[0].Runtime_Options__enable_embedding_hashes)
        # Window Menu
        self.actionLogWindow.triggered.connect(self.log_window.show)
        self.actionPageBrowser.triggered.connect(self.show_page_browser)
        # Help Menu
        self.actionAbout.triggered.connect(self.about_app)
        self.actionReportBug.triggered.connect(self.report_bug)
        self.actionWiki.triggered.connect(self.show_wiki)

        self.actionAddWebLink.triggered.connect(self.add_weblink_item)
        self.actionRemoveWebLink.triggered.connect(self.remove_weblink_item)

        self.leWebLink.addAction(self.actionAddWebLink)
        self.leWebLink.addAction(self.actionRemoveWebLink)

    def add_weblink_item(self, url: str = "") -> None:
        item = ""
        if isinstance(url, str):
            item = url
        self.leWebLink.addItem(item)
        self.leWebLink.item(self.leWebLink.count() - 1).setFlags(
            QtCore.Qt.ItemFlag.ItemIsEditable
            | QtCore.Qt.ItemFlag.ItemIsEnabled
            | QtCore.Qt.ItemFlag.ItemIsDragEnabled
            | QtCore.Qt.ItemFlag.ItemIsSelectable
        )
        self.leWebLink.item(self.leWebLink.count() - 1).setSelected(True)
        if not url:
            self.leWebLink.editItem(self.leWebLink.item(self.leWebLink.count() - 1))

    def remove_weblink_item(self) -> None:
        if self.leWebLink.takeItem(self.leWebLink.currentRow()) is not None:
            self.set_dirty_flag()

    def repackage_archive(self) -> None:
        ca_list = self.fileSelectionList.get_selected_archive_list()
        to_zip = [ca for ca in ca_list if not ca.is_zip()]

        if not to_zip:
            logger.warning("Export as Zip Archive. Only ZIP archives are selected")
            OptionalMessageDialog.information(self, "Export as Zip Archive", "Only ZIP archives are selected!")
            return

        if not self.dirty_flag_verification(
            "Export as Zip Archive",
            "If you export archives as Zip now, unsaved data in the form may be lost.  Are you sure?",
        ):
            return

        self.export_window.show(len(to_zip))

    def _repackage_archive(self, export_config: ExportConfig) -> None:
        largest_page_size = 0
        ca_list = self.fileSelectionList.get_selected_archive_list()
        to_zip = []
        for ca in ca_list:
            if not ca.is_zip():
                to_zip.append(ca)
            if ca.get_number_of_pages() > largest_page_size:
                largest_page_size = ca.get_number_of_pages()

        prog_dialog = None
        if len(to_zip) > 3 or largest_page_size > 24:
            prog_dialog = QtWidgets.QProgressDialog("", "Cancel", 0, len(to_zip), self)
            prog_dialog.setWindowTitle("Exporting as ZIP")
            prog_dialog.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
            prog_dialog.setMinimumDuration(300)
            center_window_on_parent(prog_dialog)
        QtCore.QCoreApplication.processEvents()

        new_archives_to_add = []
        archives_to_remove = []
        skipped_list = []
        failed_list = []
        failed_deletions = []
        folder_exports = []
        success_count = 0
        logger.debug("Exporting %d comics to zip", len(to_zip))

        for prog_idx, ca in enumerate(to_zip, 1):
            logger.debug("Exporting comic %d: %s", prog_idx, ca.path)
            if prog_dialog is not None:
                if prog_dialog.wasCanceled():
                    break
                if prog_idx % 10 == 0 or len(ca_list) < 50:
                    prog_dialog.setValue(prog_idx)
                    prog_dialog.setLabelText(str(ca.path))
                    QtCore.QCoreApplication.processEvents()

            export_name = ca.path.with_suffix(".cbz")
            unique = export_config.conflict == ExportConflictOpts.CREATE_UNIQUE
            if not unique and os.path.lexists(export_name):
                skipped_list.append(ca.path)
                continue
            logger.debug("Exporting %s to %s", ca.path, export_name)
            try:
                exported_path = ca.export_as_new_zip(export_name, unique=unique)
            except ArchiveExportCollision:
                skipped_list.append(ca.path)
                continue
            if exported_path is None:
                failed_list.append(ca.path)
                continue

            success_count += 1
            if exported_path.parent != export_name.parent:
                folder_exports.append(exported_path)
            if export_config.add_to_list:
                new_archives_to_add.append(str(exported_path))
            if export_config.delete_original:
                try:
                    ca.path.unlink(missing_ok=True)
                except OSError:
                    logger.exception("Created %s but could not delete the original %s", exported_path, ca.path)
                    failed_deletions.append((ca.path, exported_path))
                else:
                    archives_to_remove.append(ca)

        if prog_dialog is not None:
            prog_dialog.hide()
        self.fileSelectionList.remove_archive_list(archives_to_remove)

        summary = f"Successfully created {success_count} Zip archive(s)."
        if folder_exports:
            summary += "\n\nArchives exported to separate folders:\n"
            summary += "\n".join(f"\t{path}" for path in folder_exports)
        if skipped_list:
            summary += f"\n\nThe following {len(skipped_list)} archive(s) were skipped due to file name conflicts:\n"
            for f in skipped_list:
                summary += f"\t{f}\n"
        if failed_list:
            summary += f"\n\nThe following {len(failed_list)} archive(s) failed to export due to read/write errors:\n"
            for f in failed_list:
                summary += f"\t{f}\n"
        if failed_deletions:
            summary += "\n\nThe following original archives could not be deleted after export:\n"
            summary += "\n".join(f"\t{source} (CBZ created at {exported})" for source, exported in failed_deletions)

        logger.info(summary)
        dlg = LogWindow(self)
        dlg.set_text(summary)
        dlg.setWindowTitle("Archive Export to Zip Summary")
        dlg.show()
        self.fileSelectionList.add_path_list(new_archives_to_add)

    def about_app(self) -> None:
        website = "https://github.com/llithium/comictagger"
        license_link = "http://www.apache.org/licenses/LICENSE-2.0"
        license_name = "Apache License 2.0"

        msg_box = QtWidgets.QMessageBox(self)
        msg_box.setWindowTitle("About " + self.appName)
        msg_box.setTextFormat(QtCore.Qt.TextFormat.RichText)
        msg_box.setIconPixmap(QtGui.QPixmap(":/graphics/about.png"))
        msg_box.setText(
            "<br><br><br>"
            + self.appName
            + f" v{self.version}"
            + "<br>"
            + "&copy;2014-2022 ComicTagger Devs<br><br>"
            + f"<a href='{website}'>{website}</a><br><br>"
            + f"License: <a href='{license_link}'>{license_name}</a>"
        )
        msg_box.addAction(self.actionExit)

        msg_box.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Ok)
        msg_box.show()

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        self.droppedFiles = []
        if event.mimeData().hasUrls():
            # walk through the URL list and build a file list
            for url in event.mimeData().urls():
                if url.isValid() and url.scheme() == "file":
                    self.droppedFiles.append(url.toLocalFile())

            if self.droppedFiles is not None:
                event.accept()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        control_pressed = event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier

        if control_pressed:
            self.fileSelectionList.add_path_list(self.droppedFiles, recursive=False)
        else:
            self.fileSelectionList.add_path_list(self.droppedFiles)
        event.accept()

    def update_ui_for_archive(self, parse_filename: bool = True) -> None:
        if self.comic_archive is not None:
            if self.metadata.is_empty and parse_filename:
                self.use_filename()

            self.metadata.apply_default_page_list(self.comic_archive.get_page_name_list())

        self.update_cover_image()

        if self.page_browser is not None and self.comic_archive is not None:
            self.page_browser.set_comic_archive(self.comic_archive)
            self.page_browser.metadata = self.metadata

        self.metadata_to_form()
        self.clear_dirty_flag()  # also updates the app title
        self.update_info_box()
        self.update_menus()
        self.update_app_title()

    def update_cover_image(self) -> None:
        cover_idx = self.metadata.get_cover_page_index_list()[0]
        if self.comic_archive is not None:
            self.archiveCoverWidget.set_archive(self.comic_archive, cover_idx)

    def update_menus(self) -> None:
        enabled = self.comic_archive is not None
        writeable = self.comic_archive is not None and self.can_save(self.comic_archive)
        blank_draft = not enabled and self.dirty_flag
        self.actionWrite_Tags.setText("Choose archive…" if blank_draft else "Save tags")
        self.actionWrite_Tags.setEnabled(enabled or blank_draft)
        self.actionApplyCBLTransform.setEnabled(enabled)
        self.actionAutoIdentify.setEnabled(enabled)
        self.actionAutoTag.setEnabled(enabled)
        self.actionCopyTags.setEnabled(enabled)
        self.actionParse_Filename.setEnabled(enabled)
        self.actionParse_Filename_split_words.setEnabled(enabled)
        self.actionReCalcArchiveInfo.setEnabled(enabled)
        self.actionRemoveAuto.setEnabled(enabled)
        self.actionRename.setEnabled(enabled)
        self.actionRepackage.setEnabled(enabled)

        self.menuRemove.setEnabled(enabled)
        self.menuViewRawTags.setEnabled(enabled)
        if self.comic_archive is not None:
            for tag_id in tags:
                self.view_tag_actions[tag_id].setEnabled(tags[tag_id].enabled and self.comic_archive.has_tags(tag_id))
                self.remove_tag_actions[tag_id].setEnabled(tags[tag_id].enabled and self.comic_archive.has_tags(tag_id))

        save_hint = "Archive is not writeable" if enabled and not writeable else ""
        self.actionWrite_Tags.setToolTip(save_hint)
        self.actionWrite_Tags.setStatusTip(save_hint)

    def update_info_box(self) -> None:
        ca = self.comic_archive

        if ca is None:
            self.lblFilename.setText("No archive selected")
            self.lblFilename.setToolTip("")
            self.lblArchiveType.setText("")
            self.lblTagList.setText("")
            self.lblPageCount.setText("")
            self.lblPageCount.setToolTip("")
            return

        filename = os.path.basename(ca.path)
        filename = os.path.splitext(filename)[0]
        filename = FileNameParser().fix_spaces(filename, False)

        if not self.welcome.isHidden():
            self.show_editor()
        self.lblFilename.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.lblFilename.setText(self.metadata.title or filename)
        self.lblFilename.setToolTip(filename)

        self.lblArchiveType.setText(ca.archiver.name() + " archive")

        page_count = ca.get_number_of_pages()
        info = f"·  {page_count} pages"
        try:
            size = utils.path_size(ca.path)
        except OSError:
            size = None
        if size is not None:
            info += f"  ·  {utils.format_file_size(size)}"
            tip = f"{size:,} bytes"
            if page_count:
                tip += f"\nAbout {utils.format_file_size(size // page_count)} per page"
            self.lblPageCount.setToolTip(tip)
        else:
            self.lblPageCount.setToolTip("")
        self.lblPageCount.setText(info)

        tag_list = ", ".join(tags[tag].name() for tag in ca.get_supported_tags() if ca.has_tags(tag))
        self.lblTagList.setText(f"Tags: {tag_list}" if tag_list else "")
        self.update_editor_header()
        self.formCards.apply_visibility()

    def set_dirty_flag(self) -> None:
        if not self.dirty_flag:
            self.dirty_flag = True
            self.fileSelectionList.set_modified_flag(True)
            if self.comic_archive is None:
                self.update_menus()
            self.update_app_title()
            self.update_editor_header()

    def clear_dirty_flag(self) -> None:
        if self.dirty_flag:
            self.dirty_flag = False
            self.fileSelectionList.set_modified_flag(False)
            if self.comic_archive is None:
                self.update_menus()
            self.update_app_title()
            self.update_editor_header()

    def connect_dirty_flag_signals(self) -> None:
        # recursively connect the tab form child slots
        self.connect_child_dirty_flag_signals(self.tabWidget)

    def connect_child_dirty_flag_signals(self, widget: QtCore.QObject) -> None:
        if isinstance(widget, QtWidgets.QLineEdit):
            widget.textEdited.connect(self.set_dirty_flag)
        if isinstance(widget, QtWidgets.QTextEdit):
            widget.textChanged.connect(self.set_dirty_flag)
        if isinstance(widget, QtWidgets.QComboBox):
            widget.currentIndexChanged.connect(self.set_dirty_flag)
        if isinstance(widget, QtWidgets.QDoubleSpinBox):
            widget.valueChanged.connect(self.set_dirty_flag)
        if isinstance(widget, QtWidgets.QCheckBox):
            widget.stateChanged.connect(self.set_dirty_flag)
        if isinstance(widget, QtWidgets.QListWidget):
            widget.itemChanged.connect(self.set_dirty_flag)

        # recursive call on children
        for child in widget.children():
            if child != self.page_list_editor:
                self.connect_child_dirty_flag_signals(child)

    def clear_form(self) -> None:
        self._forget_issue_lookup()
        self.selector = None
        # get a minty fresh metadata object
        self.metadata = GenericMetadata()

        # recursively clear the tab form
        self.clear_children(self.tabWidget)

        # clear the dirty flag, since there is nothing in there now to lose
        self.clear_dirty_flag()
        self.update_ui_for_archive(parse_filename=False)

    def clear_children(self, widget: QtCore.QObject) -> None:
        if isinstance(widget, (QtWidgets.QLineEdit, QtWidgets.QTextEdit)):
            widget.setText("")
        if isinstance(widget, QtWidgets.QComboBox):
            widget.setCurrentIndex(0)
        if isinstance(widget, QtWidgets.QCheckBox):
            widget.setChecked(False)
        if isinstance(widget, QtWidgets.QTableWidget):
            widget.setRowCount(0)
        if isinstance(widget, QtWidgets.QListWidget):
            widget.clear()

        # recursive call on children
        for child in widget.children():
            self.clear_children(child)

    # Copy all of the metadata object into the form.
    # Merging of metadata should be done via the overlay function
    def metadata_to_form(self) -> None:
        def assign_text(field: QtWidgets.QLineEdit | QtWidgets.QTextEdit, value: Any) -> None:
            if value is not None:
                field.setText(str(value))

        md = self.metadata

        original_hash = md.original_hash or FileHash("", "")
        self.cbHashName.setCurrentText(original_hash.name or self.config[0].internal__embedded_hash_type)
        assign_text(self.leOriginalHash, original_hash.hash)
        assign_text(self.leSeries, md.series)
        assign_text(self.leIssueNum, md.issue)
        assign_text(self.leIssueCount, md.issue_count)
        assign_text(self.leVolumeNum, md.volume)
        assign_text(self.leVolumeCount, md.volume_count)
        assign_text(self.leTitle, md.title)
        assign_text(self.lePublisher, md.publisher)
        assign_text(self.lePubMonth, md.month)
        assign_text(self.lePubYear, md.year)
        assign_text(self.lePubDay, md.day)
        assign_text(self.leGenre, ",".join(md.genres))
        assign_text(self.leImprint, md.imprint)
        assign_text(self.teComments, md.description)
        assign_text(self.teNotes, md.notes)
        assign_text(self.leStoryArc, ",".join(md.story_arcs))
        assign_text(self.leScanInfo, md.scan_info)
        assign_text(self.leSeriesGroup, ",".join(md.series_groups))
        assign_text(self.leAltSeries, md.alternate_series)
        assign_text(self.leAltIssueNum, md.alternate_number)
        assign_text(self.leAltIssueCount, md.alternate_count)
        self.leWebLink.clear()
        for u in md.web_links:
            self.add_weblink_item(u.url)
        assign_text(self.teCharacters, "\n".join(md.characters))
        assign_text(self.teTeams, "\n".join(md.teams))
        assign_text(self.teLocations, "\n".join(md.locations))

        assign_text(self.leGtin, md.gtin)

        self.dsbCriticalRating.setValue(md.critical_rating or 0.0)

        if md.format is not None and md.format != "":
            i = self.cbFormat.findText(md.format)
            if i == -1:
                self.cbFormat.setEditText(md.format)
            else:
                self.cbFormat.setCurrentIndex(i)

        if md.maturity_rating is not None and md.maturity_rating != "":
            i = self.cbMaturityRating.findText(md.maturity_rating)
            if i == -1:
                self.cbMaturityRating.setEditText(md.maturity_rating)
            else:
                self.cbMaturityRating.setCurrentIndex(i)
        else:
            self.cbMaturityRating.setCurrentIndex(0)

        if md.language is not None:
            i = self.cbLanguage.findData(md.language)
            self.cbLanguage.setCurrentIndex(i)
        else:
            self.cbLanguage.setCurrentIndex(0)

        if md.country is not None:
            i = self.cbCountry.findText(md.country)
            self.cbCountry.setCurrentIndex(i)
        else:
            self.cbCountry.setCurrentIndex(0)

        if md.manga is not None:
            i = self.cbManga.findData(md.manga)
            self.cbManga.setCurrentIndex(i)
        else:
            self.cbManga.setCurrentIndex(0)

        if md.black_and_white:
            self.cbBW.setChecked(True)
        else:
            self.cbBW.setChecked(False)

        self.teTags.setText(", ".join(md.tags))

        self.twCredits.setRowCount(0)

        if md.credits is not None and len(md.credits) != 0:
            self.twCredits.setSortingEnabled(False)

            for row, credit in enumerate(md.credits):
                # Always add to the list. We don't want to accidentally remove credits a user may want
                self.add_new_credit_entry(row, credit)
        if self.comic_archive:
            self.page_list_editor.set_data(self.comic_archive, self.metadata.pages)

        self.twCredits.setSortingEnabled(True)
        self.update_credit_colors()
        self.toggle_enable_embedding_hashes()

    def add_new_credit_entry(self, row: int, credit: Credit) -> None:
        self.twCredits.insertRow(row)

        item = QtWidgets.QTableWidgetItem(credit.role)
        item.setFlags(QtCore.Qt.ItemFlag.ItemIsSelectable | QtCore.Qt.ItemFlag.ItemIsEnabled)
        item.setData(QtCore.Qt.ItemDataRole.ToolTipRole, credit.role)
        self.twCredits.setItem(row, self.md_attributes["credits.role"], item)

        language = utils.get_language_from_iso(credit.language) or credit.language
        item = QtWidgets.QTableWidgetItem(language)
        item.setData(QtCore.Qt.ItemDataRole.ToolTipRole, credit.language)
        item.setData(QtCore.Qt.ItemDataRole.UserRole, credit.language)
        item.setFlags(QtCore.Qt.ItemFlag.ItemIsSelectable | QtCore.Qt.ItemFlag.ItemIsEnabled)
        self.twCredits.setItem(row, self.md_attributes["credits.language"], item)

        item = QtWidgets.QTableWidgetItem(credit.person)
        item.setData(QtCore.Qt.ItemDataRole.ToolTipRole, credit.person)
        item.setFlags(QtCore.Qt.ItemFlag.ItemIsSelectable | QtCore.Qt.ItemFlag.ItemIsEnabled)
        self.twCredits.setItem(row, self.md_attributes["credits.person"], item)

        item = QtWidgets.QTableWidgetItem("")
        item.setFlags(QtCore.Qt.ItemFlag.ItemIsSelectable | QtCore.Qt.ItemFlag.ItemIsEnabled)
        self.twCredits.setItem(row, self.md_attributes["credits.primary"], item)
        self.update_credit_primary_flag(row, credit.primary)

    def get_dupe_credit(self, row: int | None, role: str, name: str) -> int:
        for r in range(self.twCredits.rowCount()):
            if r == row:
                continue

            if (
                self.twCredits.item(r, self.md_attributes["credits.role"]).text() == role
                and self.twCredits.item(r, self.md_attributes["credits.person"]).text() == name
            ):
                return r

        return -1

    def form_to_metadata(self) -> None:
        md = self.metadata.copy()
        md.is_empty = False

        md.original_hash = None
        if utils.xlate(self.cbHashName.currentText()) and utils.xlate(self.leOriginalHash.text()):
            md.original_hash = FileHash(
                utils.xlate(self.cbHashName.currentText()) or "", utils.xlate(self.leOriginalHash.text()) or ""
            )
        md.alternate_number = utils.xlate(IssueString(self.leAltIssueNum.text()).as_string())
        md.issue = utils.xlate(IssueString(self.leIssueNum.text()).as_string())
        md.issue_count = utils.xlate_int(self.leIssueCount.text())
        md.volume = utils.xlate_int(self.leVolumeNum.text())
        md.volume_count = utils.xlate_int(self.leVolumeCount.text())
        md.month = utils.xlate_int(self.lePubMonth.text())
        md.year = utils.xlate_int(self.lePubYear.text())
        md.day = utils.xlate_int(self.lePubDay.text())
        md.alternate_count = utils.xlate_int(self.leAltIssueCount.text())

        md.series = utils.xlate(self.leSeries.text())
        md.title = utils.xlate(self.leTitle.text())
        md.publisher = utils.xlate(self.lePublisher.text())
        md.genres = set(utils.split(self.leGenre.text(), ","))
        md.imprint = utils.xlate(self.leImprint.text())
        md.description = utils.xlate(self.teComments.toPlainText())
        md.notes = utils.xlate(self.teNotes.toPlainText())
        md.maturity_rating = utils.xlate(self.cbMaturityRating.currentText())

        md.critical_rating = self.dsbCriticalRating.value() or None

        md.story_arcs = utils.split(self.leStoryArc.text(), ",")
        md.scan_info = utils.xlate(self.leScanInfo.text())
        md.series_groups = utils.split(self.leSeriesGroup.text(), ",")
        md.alternate_series = utils.xlate(self.leAltSeries.text())
        md.gtin = utils.xlate(self.leGtin.text())
        md.web_links = [utils.parse_url(self.leWebLink.item(i).text()) for i in range(self.leWebLink.count())]
        md.characters = set(utils.split(self.teCharacters.toPlainText(), "\n"))
        md.teams = set(utils.split(self.teTeams.toPlainText(), "\n"))
        md.locations = set(utils.split(self.teLocations.toPlainText(), "\n"))

        md.format = utils.xlate(self.cbFormat.currentText())
        md.country = utils.xlate(self.cbCountry.currentText())

        md.language = utils.xlate(self.cbLanguage.itemData(self.cbLanguage.currentIndex()))

        md.manga = utils.xlate(self.cbManga.itemData(self.cbManga.currentIndex()))

        # Make a list from the comma delimited tags string
        md.tags = set(utils.split(self.teTags.toPlainText(), ","))

        md.black_and_white = self.cbBW.isChecked()

        # get the credits from the table
        md.credits = []

        for row in range(self.twCredits.rowCount()):
            role = self.twCredits.item(row, self.md_attributes["credits.role"]).text()
            lang = (
                self.twCredits.item(row, self.md_attributes["credits.language"]).data(QtCore.Qt.ItemDataRole.UserRole)
                or self.twCredits.item(row, self.md_attributes["credits.language"]).text()
            )
            name = self.twCredits.item(row, self.md_attributes["credits.person"]).text()
            primary_flag = self.twCredits.item(row, self.md_attributes["credits.primary"]).text() != ""

            md.add_credit(name, role, bool(primary_flag), lang)

        md.pages = self.page_list_editor.get_page_list()

        self.metadata = md

    def use_filename(self) -> None:
        self._use_filename()

    def _use_filename(self, split_words: bool = False) -> None:
        if self.comic_archive is not None:
            # copy the form onto metadata object
            self.form_to_metadata()
            new_metadata = parse_archive_filename(self.comic_archive, self.config[0], split_words=split_words)
            self.metadata.overlay(new_metadata, mode=comicapi.merge.Mode.OVERLAY, merge_lists=False)
            self.metadata_to_form()

    def use_filename_split(self) -> None:
        self._use_filename(True)

    def select_folder(self) -> None:
        self.select_file(folder_mode=True)

    def select_folder_archive(self) -> None:
        self.select_file(folder_mode=True, recursive=False)

    def select_file(self, folder_mode: bool = False, recursive: bool = True) -> None:
        dialog = self.file_dialog(folder_mode=folder_mode)
        if recursive:
            dialog.filesSelected.connect(self._load_files)
        else:
            dialog.fileSelected.connect(self._load_single_file)
        dialog.open()

    def _load_single_file(self, file: str) -> None:
        if file:
            self.fileSelectionList.add_path_list([file], recursive=False)

    def _load_files(self, files: list[str]) -> None:
        if files:
            self.fileSelectionList.add_path_list(files)

    def file_dialog(self, folder_mode: bool = False) -> QtWidgets.QFileDialog:
        dialog = QtWidgets.QFileDialog(self)
        if folder_mode:
            dialog.setFileMode(QtWidgets.QFileDialog.FileMode.Directory)
        else:
            archive_filter = "Comic archive files (*.cbz *.zip *.cbr *.rar *.cb7 *.7z)"
            filters = [archive_filter, "Any files (*)"]
            dialog.setNameFilters(filters)
            dialog.setFileMode(QtWidgets.QFileDialog.FileMode.ExistingFiles)

        if os.environ.get("XDG_SESSION_DESKTOP", "") == "KDE":
            dialog.setOption(QtWidgets.QFileDialog.Option.DontUseNativeDialog)

        if self.config[0].internal__last_opened_folder is not None:
            dialog.setDirectory(self.config[0].internal__last_opened_folder)
        return dialog

    def auto_identify_search(self) -> None:
        if self.comic_archive is None:
            OptionalMessageDialog.warning(self, "Automatic Identify Search", "You need to load a comic first!")
            return

        self.query_online(autoselect=True)

    def literal_search(self) -> None:
        self.query_online(autoselect=False, literal=True)

    def query_online(self, autoselect: bool = False, literal: bool = False) -> None:
        issue_number = str(self.leIssueNum.text()).strip()

        # Only need this check is the source has issue level data.
        if autoselect and issue_number == "":
            OptionalMessageDialog.information(
                self,
                "Automatic Identify Search",
                "Can't auto-identify without an issue number. The auto-tag function has the 'If no issue number, assume \"1\"' option if desired.",
            )
            return

        year = utils.xlate_int(self.lePubYear.text())
        if not autoselect:
            # Plain and literal searches use the docked search panel; Auto-Identify keeps its window.
            self.show_search_panel(str(self.leSeries.text()).strip(), issue_number, year, literal)
            return

        if str(self.leSeries.text()).strip() != "":
            series_name = str(self.leSeries.text()).strip()
        else:
            OptionalMessageDialog.information(self, "Online Search", "Need to enter a series name to search.")
            return

        issue_count = utils.xlate_int(self.leIssueCount.text())

        selector = SeriesSelectionWindow(
            self,
            self.config[0],
            self.current_talker(),
            series_name,
            issue_number,
            self.comic_archive,
            year,
            issue_count,
            autoselect,
            literal,
            self._series_year_for(series_name),
        )
        self._forget_issue_lookup()
        self.selector = selector
        selector.ratelimit.connect(self.on_ratelimit)
        selector.setWindowTitle(f"Search: '{series_name}' - Select Series")
        selector.accepted.connect(functools.partial(self.finish_query, selector))
        selector.perform_query()

    def finish_query(self, selector: SeriesSelectionWindow) -> None:
        if self.selector is not selector:
            return
        self._start_issue_lookup(selector.talker, selector.issue_id, selector.series_id, selector.issue_number)

    def _start_issue_lookup(self, talker: ComicTalker, issue_id: str, series_id: str, issue_number: str) -> None:
        self._issue_lookup = IssueLookup(talker, issue_id, series_id, issue_number)
        self._issue_lookup.start()
        self._lookup_timer.start()

    def setup_search_panel(self) -> None:
        self.searchPanel = SearchPanel(None, self.config[0].Runtime_Options__config.user_cache_dir, cancel_text="Close")
        self.searchDock = QtWidgets.QDockWidget("Search Online", self)
        self.searchDock.setObjectName("searchDock")
        self.searchDock.setWidget(self.searchPanel)
        self.searchDock.setAllowedAreas(QtCore.Qt.DockWidgetArea.AllDockWidgetAreas)
        self.addDockWidget(QtCore.Qt.DockWidgetArea.BottomDockWidgetArea, self.searchDock)
        self.searchDock.hide()
        self._search_target: ComicArchive | None = None
        self.searchPanel.issueChosen.connect(self.search_panel_chose)
        self.searchPanel.canceled.connect(self.searchDock.hide)
        self.searchPanel.ratelimit.connect(self.on_ratelimit)

    def _series_year_for(self, series_name: str) -> int | None:
        """When the series started, unless the series name was changed since the tags or filename were read."""
        if utils.same_title(series_name, self.metadata.series or ""):
            return self.metadata.series_start_year
        return None

    def show_search_panel(self, series_name: str, issue_number: str, year: int | None, literal: bool = False) -> None:
        self._forget_issue_lookup()
        self.selector = None
        self._search_target = self.comic_archive
        self.searchDock.show()
        self.searchDock.raise_()
        self.resizeDocks([self.searchDock], [max(320, self.height() // 2)], QtCore.Qt.Orientation.Vertical)
        self.searchPanel.start(
            series_name,
            issue_number,
            year,
            self.config[0],
            self.current_talker(),
            literal,
            series_year=self._series_year_for(series_name),
        )
        if series_name:
            self.searchPanel.seriesTable.setFocus()

    def search_panel_chose(self, issue: GenericMetadata, series: ComicSeries) -> None:
        if self.comic_archive is not self._search_target:
            name = self._search_target.path.name if self._search_target is not None else "the blank draft"
            self.statusBar().showMessage(f"That search was for {name}. Search again for the archive open now.", 8000)
            return
        if not issue.issue_id:
            return
        self.searchDock.hide()
        self._start_issue_lookup(
            self.searchPanel.talker or self.current_talker(), issue.issue_id, series.id, issue.issue or ""
        )

    def _forget_issue_lookup(self) -> None:
        self._lookup_timer.stop()
        self._issue_lookup = None

    def _poll_issue_lookup(self) -> None:
        lookup = self._issue_lookup
        while lookup is not None and lookup is self._issue_lookup:
            try:
                message = lookup.messages.get_nowait()
            except queue.Empty:
                return

            if isinstance(message, tuple):
                self.on_ratelimit(*message)
                continue

            self._forget_issue_lookup()
            if isinstance(message, Exception):
                title = (
                    f"{message.source} {message.code_name} Error"
                    if isinstance(message, TalkerError)
                    else "Search failed"
                )
                OptionalMessageDialog.critical(self, title, str(message))
            else:
                self.apply_query_metadata(message)

    def apply_query_metadata(self, new_metadata: GenericMetadata) -> None:
        # copy the form onto metadata object
        self.form_to_metadata()

        if new_metadata is None or new_metadata.is_empty:
            OptionalMessageDialog.critical(self, "Search", f"Could not find an issue {new_metadata} for that series")
            return

        if self.comic_archive is not None:
            self.fileSelectionList.show_search_match(self.comic_archive)
        self.metadata = prepare_metadata(self.metadata, new_metadata, self.config[0])
        # Now push the new combined data into the edit controls
        self.metadata_to_form()
        self.set_dirty_flag()

    def on_ratelimit(self, full_time: float, sleep_time: float) -> None:
        """Show a wait for the metadata source's rate limit.

        Short waits are routine pacing between requests, so they only show in the status line (and the
        Auto-Tag run bar). A system notification is shown for long waits, at most once every few minutes,
        since this is called about once a second while a wait lasts.
        """
        wait = format_wait(full_time)
        source = self.current_talker().name
        self.statusBar().showMessage(
            f"Waiting {wait} for {source}'s rate limit…", int(min(sleep_time, full_time) * 1000) + 1500
        )
        self.autoTagReview.show_rate_limit(full_time, sleep_time)
        now = time.monotonic()
        if full_time >= LONG_RATE_LIMIT_WAIT and now - self._last_rate_limit_toast >= RATE_LIMIT_TOAST_GAP:
            self._last_rate_limit_toast = now
            self._toast(
                "Rate limit reached",
                f"{source} asked ComicTagger to slow down. Waiting {wait}, then carrying on by itself.",
                8000,
            )

    def _toast(self, title: str, text: str, duration: int) -> None:
        # QT doesn't initialize QSystemTrayIcon until you call show. on_ratelimit calls .show, .showMessage, and then .hide so that a tray item is not persistent.
        # Specifically macOS will make an invisible tray icon if you keep it visible, even without an icon
        # macOS wil also not popup the notification if the tray icon is hidden immediately after sending a message
        # testing indicates 200ms wait is needed to let the popup show

        if QtWidgets.QSystemTrayIcon.supportsMessages():
            self.tray.show()
            self.tray.showMessage(
                title,
                text,
                self.windowIcon(),
                abs(duration),
            )
            QtCore.QTimer.singleShot(200, self.tray.hide)
            return
        self.toast = Toast(self)
        # self.toast.__position_relative_to_widget = self
        if qtutils.is_dark_mode():
            self.toast.applyPreset(ToastPreset.WARNING_DARK)
        else:
            self.toast.applyPreset(ToastPreset.WARNING)

        # Convert to milliseconds, add 200ms because python is slow
        self.toast.setDuration(abs(duration))
        self.toast.setResetDurationOnHover(False)
        self.toast.setFadeOutDuration(50)
        self.toast.setTitle(title)
        self.toast.setText(text)
        self.toast.setAlwaysOnMainScreen(True)
        self.toast.show()

    def prompt_write_tags(self) -> None:
        if self.comic_archive is None:
            if self.dirty_flag:
                self.select_file()
            return
        if not self.can_save(self.comic_archive):
            self._toast(
                "Unable to write Tags", f"{self.comic_archive.read_only_reason()}\n{self.comic_archive.path}", 5000
            )
            return

        config = self.config[0]
        if not config.Runtime_Options__tags_write or not (
            config.General__prompt_on_save or config.Dialog_Flags__show_disclaimer
        ):
            self.write_tags()
            return

        archive = self.comic_archive
        formats = ", ".join(tags[tag_id].name() for tag_id in config.Runtime_Options__tags_write)
        dialog = QtWidgets.QMessageBox(self)
        if hasattr(QtWidgets.QMessageBox, "Option"):  # Qt 6.6+
            dialog.setOption(QtWidgets.QMessageBox.Option.DontUseNativeDialog)
        dialog.setWindowTitle("Save tags")
        dialog.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        dialog.setText(f"Save {formats} tags to {archive.path.name}?")
        dialog.setInformativeText(self.with_write_notice(self.conversion_notice([archive])))
        save = dialog.addButton("Save tags", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton(QtWidgets.QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        skip = QtWidgets.QCheckBox("Skip future save confirmations")
        dialog.setCheckBox(skip)

        def finish_save() -> None:
            if dialog.clickedButton() is save and self.comic_archive is archive and self.write_tags():
                if skip.isChecked():
                    config.General__prompt_on_save = False

        dialog.finished.connect(finish_save)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def can_save(self, archive: ComicArchive) -> bool:
        return can_save_tags(archive, self.config[0])

    def conversion_notice(self, archives: list[ComicArchive]) -> str:
        """Say what will happen to the CBR files among the archives when their tags are saved."""
        converted = [archive for archive in archives if will_convert(archive, self.config[0])]
        if not converted:
            return ""
        if len(archives) == 1:
            return "This CBR will be converted to CBZ, and the original moved to the Trash."
        if len(converted) == 1:
            return "1 CBR will be converted to CBZ if it's tagged, and the original moved to the Trash."
        return f"{len(converted)} CBR files will be converted to CBZ as they're tagged, and the originals moved to the Trash."

    def with_write_notice(self, message: str) -> str:
        if self.config[0].Dialog_Flags__show_disclaimer:
            notice = "Saving tag changes gives the archive a new file hash. Use a copy if another app relies on the original hash."
            return f"{message}\n\n{notice}" if message else notice
        return message

    def write_tags(self) -> bool:
        if self.comic_archive is None:
            return False
        write_tag_ids = self.config[0].Runtime_Options__tags_write
        if not write_tag_ids:
            OptionalMessageDialog.warning(self, "Save failed", "Select at least one tag format to write.")
            return False
        save_error = None
        original_path = self.comic_archive.path
        reloaded_metadata = self.metadata
        QtWidgets.QApplication.setOverrideCursor(QtGui.QCursor(QtCore.Qt.CursorShape.WaitCursor))
        try:
            self.form_to_metadata()
            _, failed_tag = write_selected_tags(self.comic_archive, self.metadata, write_tag_ids, self.config[0])
            if failed_tag is not None:
                save_error = f"The tag save operation seemed to fail for: {tags[failed_tag].name()}"
            else:
                self.comic_archive.load_cache(set(tags))
                reloaded_metadata, _, error = read_configured_tags(
                    self.comic_archive, self.config[0].Runtime_Options__tags_read, self.config[0]
                )
                if error is not None:
                    logger.error("Failed to reload tags from %s: %s", self.comic_archive.path, error, exc_info=error)
                    save_error = "The tags were written, but the selected read tags could not be reloaded."
        except Exception as write_error:
            logger.exception("Failed to save metadata")
            save_error = str(write_error)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

        note = conversion_note(original_path, self.comic_archive.path)
        if note:
            self.statusBar().showMessage(f"{original_path.name} was {note}", 10000)
        if save_error is not None:
            # Earlier formats may already be on disk. Keep the editor intact for retry.
            try:
                self.fileSelectionList.update_archive(self.comic_archive)
                self.update_info_box()
                self.update_menus()
                self.update_app_title()
            except Exception:
                logger.exception("Failed to refresh archive status after a save error")
            OptionalMessageDialog.warning(self, "Save failed", save_error)
            return False

        self.config[0].Dialog_Flags__show_disclaimer = False
        self.metadata = reloaded_metadata
        self.fileSelectionList.update_archive(self.comic_archive)
        self.update_ui_for_archive()
        self.autoTagReview.mark_fixed(self.comic_archive)
        if note:
            self.autoTagReview.names_changed()
        if self.auto_tag_running():
            self.autotagthread.skip_paths.add(self.comic_archive.path)
        return True

    def select_read_tags(self, tag_ids: list[str]) -> None:
        """Should only be called from the combobox signal"""
        if self.dirty_flag_verification(
            "Change Read Tags",
            "If you change read tag(s) now, data in the form will be lost.  Are you sure?",
        ):
            # Tags are reversed for display to the user
            self.config[0].Runtime_Options__tags_read = list(reversed(tag_ids))
            self.update_menus()
            if self.comic_archive is not None:
                self.load_archive(self.comic_archive)
        else:
            self.cbSelectedReadTags.dropdownClosed.disconnect()
            self.adjust_tags_combo()
            self.cbSelectedReadTags.dropdownClosed.connect(self.select_read_tags)

    def select_write_tags(self) -> None:
        self.config[0].Runtime_Options__tags_write = self.cbSelectedWriteTags.currentData()
        self.update_tag_tweaks()
        self.update_menus()

    def select_source(self, s: int) -> None:
        self.config[0].Sources__source = self.cbx_sources.itemData(s)

    def update_credit_colors(self) -> None:
        selected_tags = [tags[tag_id] for tag_id in self.config[0].Runtime_Options__tags_write]
        enabled = set()
        for tag in selected_tags:
            enabled.update(tag.supported_attributes)

        credit_attributes = [x for x in self.md_attributes.items() if "credits." in x[0]]

        for r in range(self.twCredits.rowCount()):
            w = self.twCredits.item(r, 1)
            supports_role = any(tag.supports_credit_role(str(w.text())) for tag in selected_tags)
            for credit in credit_attributes:
                widget_enabled = credit[0] in enabled
                widget = self.twCredits.item(r, credit[1])
                if credit[0] == "credits.role":
                    widget_enabled = widget_enabled and supports_role
                widget.setBackground(QtGui.QBrush() if widget_enabled else self.palette().window())

    def update_tag_tweaks(self) -> None:
        # depending on the current data tag, certain fields are disabled
        enabled_widgets = set()
        for tag_id in self.config[0].Runtime_Options__tags_write:
            if not tags[tag_id].enabled:
                continue
            enabled_widgets.update(tags[tag_id].supported_attributes)

        for md_field, widget in self.md_attributes.items():
            if widget is not None and not isinstance(widget, (int)):
                supported = md_field in enabled_widgets
                enable_widget(widget, supported)
                for control in widget if isinstance(widget, tuple) else (widget,):
                    control.setAccessibleDescription("" if supported else "Unavailable for the selected write tags.")
                    if control in self.field_labels:
                        label, text = self.field_labels[control]
                        label.setText(text if supported else f"{text} (unavailable)")
                        label.setWordWrap(not supported)

        self.update_credit_colors()
        self.page_list_editor.select_write_tags(self.config[0].Runtime_Options__tags_write)
        self.toggle_enable_embedding_hashes()
        if hasattr(self, "formCards"):
            self.formCards.apply_visibility()

    def add_credit(self) -> None:
        row = self.twCredits.rowCount()
        editor = CreditEditorWindow(self, self.config[0].Runtime_Options__tags_write, row, Credit())
        editor.creditChanged.connect(self._credit_added)
        editor.show()

    def edit_credit(self) -> None:
        if self.twCredits.currentRow() < 0:
            return
        row = self.twCredits.currentRow()
        lang = str(
            self.twCredits.item(row, self.md_attributes["credits.language"]).data(QtCore.Qt.ItemDataRole.UserRole)
            or utils.get_language_iso(self.twCredits.item(row, self.md_attributes["credits.language"]).text())
        )
        old = Credit(
            self.twCredits.item(row, self.md_attributes["credits.person"]).text(),
            self.twCredits.item(row, self.md_attributes["credits.role"]).text(),
            self.twCredits.item(row, self.md_attributes["credits.primary"]).text() != "",
            lang,
        )
        editor = CreditEditorWindow(self, self.config[0].Runtime_Options__tags_write, row, old, "Edit Credit")
        editor.creditChanged.connect(self._credit_changed)
        editor.show()

    def update_credit_primary_flag(self, row: int, primary: bool) -> None:
        # if we're clearing a flag do it and quit
        if not primary:
            self.twCredits.item(row, self.md_attributes["credits.primary"]).setText("")
            return

        # otherwise, we need to check for, and clear, other primaries with same role
        role = str(self.twCredits.item(row, self.md_attributes["credits.role"]).text())
        for r in range(self.twCredits.rowCount()):
            if (
                self.twCredits.item(r, self.md_attributes["credits.primary"]).text() != ""
                and str(self.twCredits.item(r, self.md_attributes["credits.role"]).text()).casefold() == role.casefold()
            ):
                self.twCredits.item(r, self.md_attributes["credits.primary"]).setText("")

        # Now set our new primary
        self.twCredits.item(row, self.md_attributes["credits.primary"]).setText("Yes")

    def _update_credit(self, credit: Credit, row: int) -> None:
        # Keep the row in place until all cells and the primary flags are updated.
        sorting = self.twCredits.isSortingEnabled()
        self.twCredits.setSortingEnabled(False)
        try:
            language = utils.get_language_from_iso(credit.language) or credit.language
            for attribute, text, tooltip in (
                ("credits.role", credit.role, credit.role),
                ("credits.person", credit.person, credit.person),
                ("credits.language", language, credit.language),
            ):
                item = self.twCredits.item(row, self.md_attributes[attribute])
                item.setText(text)
                item.setToolTip(tooltip)
            self.twCredits.item(row, self.md_attributes["credits.language"]).setData(
                QtCore.Qt.ItemDataRole.UserRole, credit.language
            )
            self.update_credit_primary_flag(row, credit.primary)
        finally:
            self.twCredits.setSortingEnabled(sorting)

        self.update_credit_colors()
        self.set_dirty_flag()

    def _add_credit(self, credit: Credit) -> None:
        sorting = self.twCredits.isSortingEnabled()
        self.twCredits.setSortingEnabled(False)
        try:
            self.add_new_credit_entry(self.twCredits.rowCount(), credit)
        finally:
            self.twCredits.setSortingEnabled(sorting)

        self.update_credit_colors()
        self.set_dirty_flag()

    def _credit_changed(self, credit: Credit, row: int | None) -> None:
        dupe_index = self.get_dupe_credit(row, credit.role, credit.person)
        if dupe_index < 0:
            if row is None:
                self._add_credit(credit)
            else:
                self._update_credit(credit, row)
            return

        dialog = QtWidgets.QMessageBox(parent=self)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setText("Duplicate credit")
        dialog.setInformativeText("Would you like to merge the entries or keep both credits?")
        merge = dialog.addButton("Merge", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        duplicate = dialog.addButton("Duplicate", QtWidgets.QMessageBox.ButtonRole.ActionRole)
        cancel = dialog.addButton(QtWidgets.QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)

        model = self.twCredits.model()
        existing = QtCore.QPersistentModelIndex(model.index(dupe_index, 0))
        edited = QtCore.QPersistentModelIndex(model.index(row, 0)) if row is not None else None

        def apply_choice(_result: int) -> None:
            if not existing.isValid() or (edited is not None and not edited.isValid()):
                return
            clicked = dialog.clickedButton()
            if clicked is merge:
                if edited is not None:
                    self.twCredits.removeRow(edited.row())
                self._update_credit(credit, existing.row())
            elif clicked is duplicate:
                if edited is None:
                    self._add_credit(credit)
                else:
                    self._update_credit(credit, edited.row())

        dialog.finished.connect(apply_choice)
        dialog.open()

    def _credit_added(self, credit: Credit) -> None:
        self._credit_changed(credit, None)

    def remove_credit(self) -> None:
        row = self.twCredits.currentRow()
        if row != -1:
            self.twCredits.removeRow(row)
        self.set_dirty_flag()

    def open_web_link(self) -> None:
        row = self.leWebLink.currentRow()
        if row < 0:
            if self.leWebLink.count() < 1:
                return
            row = 0
        web_link = self.leWebLink.item(row).text()
        try:
            utils.parse_url(web_link)
            webbrowser.open_new_tab(web_link)
        except utils.LocationParseError:
            OptionalMessageDialog.warning(self, "Web Link", "Web Link is invalid.")

    def show_settings(self) -> None:
        self.settingswin = SettingsWindow(self, self.config, self.talkers, rename_example=self.rename_example)
        self.settingswin.finished.connect(self.adjust_source_combo)
        self.settingswin.accepted.connect(self.settings_accept)
        self.settingswin.show()

    def settings_accept(self) -> None:
        self.config = self.settingswin.config
        self.fileSelectionList.config = self.config[0]
        self.fileSelectionList.update_rar_rows()
        self.update_menus()
        self.update_app_title()
        if self.settingswin.tag_names_changed:
            self.populate_tag_names()
            self.adjust_tags_combo()

    def rename_example(self) -> tuple[GenericMetadata, str] | None:
        if self.comic_archive is None:
            return None
        self.form_to_metadata()
        return self.metadata.copy(), self.comic_archive.path.name

    def set_app_position(self) -> None:
        if self.config[0].internal__window_width != 0:
            self.move(self.config[0].internal__window_x, self.config[0].internal__window_y)
            self.resize(self.config[0].internal__window_width, self.config[0].internal__window_height)
        else:
            screen = QtGui.QGuiApplication.primaryScreen().geometry()
            size = self.frameGeometry()
            self.move(int((screen.width() - size.width()) / 2), int((screen.height() - size.height()) / 2))

    def adjust_source_combo(self) -> None:
        self.cbx_sources.setCurrentIndex(self.cbx_sources.findData(self.config[0].Sources__source))

    def adjust_tags_combo(self) -> None:
        """Select the enabled tags. Since tags are merged in an overlay fashion the last item in the list takes priority. We reverse the order for display to the user"""
        unchecked = set(self.enabled_tags()) - set(self.config[0].Runtime_Options__tags_read)
        for i, tag_id in enumerate(reversed(self.config[0].Runtime_Options__tags_read)):
            if not tags[tag_id].enabled:
                continue
            item_idx = self.cbSelectedReadTags.findData(tag_id)
            self.cbSelectedReadTags.setItemChecked(item_idx, True)
            # Order matters, move items to list order
            if item_idx != i:
                self.cbSelectedReadTags.moveItem(item_idx, row=i)
        for tag_id in unchecked:
            self.cbSelectedReadTags.setItemChecked(self.cbSelectedReadTags.findData(tag_id), False)

        # select the current tag_id
        unchecked = set(self.enabled_tags()) - set(self.config[0].Runtime_Options__tags_write)
        for tag_id in self.config[0].Runtime_Options__tags_write:
            if not tags[tag_id].enabled:
                continue
            self.cbSelectedWriteTags.setItemChecked(self.cbSelectedWriteTags.findData(tag_id), True)
        for tag_id in unchecked:
            self.cbSelectedWriteTags.setItemChecked(self.cbSelectedWriteTags.findData(tag_id), False)
        self.update_tag_tweaks()

    def populate_tag_names(self) -> None:
        self.cbSelectedWriteTags.clear()
        self.cbSelectedReadTags.clear()
        for tag in tags.values():
            if not tag.enabled:
                continue
            if self.config[0].Metadata_Options__use_short_tag_names:
                self.cbSelectedWriteTags.addItem(tag.id.upper(), tag.id)
                self.cbSelectedReadTags.addItem(tag.id.upper(), tag.id)
            else:
                self.cbSelectedWriteTags.addItem(tag.name(), tag.id)
                self.cbSelectedReadTags.addItem(tag.name(), tag.id)

    def populate_combo_boxes(self) -> None:
        self.populate_tag_names()

        self.adjust_tags_combo()

        self.cbHashName: QtWidgets.QComboBox
        self.cbHashName.addItems(sorted(hashlib.algorithms_available))

        # Add talker entries
        for t_id, talker in self.talkers.items():
            self.cbx_sources.addItem(talker.name, t_id)
        self.adjust_source_combo()

        # Add the entries to the country combobox
        self.cbCountry.addItem("", "")
        for f in natsort.humansorted(utils.countries().items(), operator.itemgetter(1)):
            self.cbCountry.addItem(f[1], f[0])

        # Add the entries to the language combobox
        self.cbLanguage.addItem("", "")

        for f in natsort.humansorted(utils.languages().items(), operator.itemgetter(1)):
            self.cbLanguage.addItem(f[1], f[0])

        # Add the entries to the manga combobox
        self.cbManga.addItem("", "")
        self.cbManga.addItem("Yes", "Yes")
        self.cbManga.addItem("Yes (Right to Left)", "YesAndRightToLeft")
        self.cbManga.addItem("No", "No")

        # Add the entries to the maturity combobox
        self.cbMaturityRating.addItem("", "")
        self.cbMaturityRating.addItem("Everyone", "")
        self.cbMaturityRating.addItem("G", "")
        self.cbMaturityRating.addItem("Early Childhood", "")
        self.cbMaturityRating.addItem("Everyone 10+", "")
        self.cbMaturityRating.addItem("PG", "")
        self.cbMaturityRating.addItem("Kids to Adults", "")
        self.cbMaturityRating.addItem("Teen", "")
        self.cbMaturityRating.addItem("M", "")
        self.cbMaturityRating.addItem("MA15+", "")
        self.cbMaturityRating.addItem("Mature 17+", "")
        self.cbMaturityRating.addItem("R18+", "")
        self.cbMaturityRating.addItem("X18+", "")
        self.cbMaturityRating.addItem("Adults Only 18+", "")
        self.cbMaturityRating.addItem("Rating Pending", "")

        # Add entries to the format combobox
        self.cbFormat.addItem("")
        self.cbFormat.addItem(".1")
        self.cbFormat.addItem("-1")
        self.cbFormat.addItem("1 Shot")
        self.cbFormat.addItem("1/2")
        self.cbFormat.addItem("1-Shot")
        self.cbFormat.addItem("Annotation")
        self.cbFormat.addItem("Annotations")
        self.cbFormat.addItem("Annual")
        self.cbFormat.addItem("Anthology")
        self.cbFormat.addItem("B&W")
        self.cbFormat.addItem("B/W")
        self.cbFormat.addItem("B&&W")
        self.cbFormat.addItem("Black & White")
        self.cbFormat.addItem("Box Set")
        self.cbFormat.addItem("Box-Set")
        self.cbFormat.addItem("Crossover")
        self.cbFormat.addItem("Director's Cut")
        self.cbFormat.addItem("Epilogue")
        self.cbFormat.addItem("Event")
        self.cbFormat.addItem("FCBD")
        self.cbFormat.addItem("Flyer")
        self.cbFormat.addItem("Giant")
        self.cbFormat.addItem("Giant Size")
        self.cbFormat.addItem("Giant-Size")
        self.cbFormat.addItem("Graphic Novel")
        self.cbFormat.addItem("Hardcover")
        self.cbFormat.addItem("Hard-Cover")
        self.cbFormat.addItem("King")
        self.cbFormat.addItem("King Size")
        self.cbFormat.addItem("King-Size")
        self.cbFormat.addItem("Limited Series")
        self.cbFormat.addItem("Magazine")
        self.cbFormat.addItem("-1")
        self.cbFormat.addItem("NSFW")
        self.cbFormat.addItem("One Shot")
        self.cbFormat.addItem("One-Shot")
        self.cbFormat.addItem("Point 1")
        self.cbFormat.addItem("Preview")
        self.cbFormat.addItem("Prologue")
        self.cbFormat.addItem("Reference")
        self.cbFormat.addItem("Review")
        self.cbFormat.addItem("Reviewed")
        self.cbFormat.addItem("Scanlation")
        self.cbFormat.addItem("Script")
        self.cbFormat.addItem("Series")
        self.cbFormat.addItem("Sketch")
        self.cbFormat.addItem("Special")
        self.cbFormat.addItem("TPB")
        self.cbFormat.addItem("Trade Paper Back")
        self.cbFormat.addItem("WebComic")
        self.cbFormat.addItem("Web Comic")
        self.cbFormat.addItem("Year 1")
        self.cbFormat.addItem("Year One")

    def remove_auto(self) -> None:
        self.prompt_remove_tags(self.config[0].Runtime_Options__tags_write)

    def prompt_remove_tags(self, tag_ids: list[str]) -> None:
        # remove the indicated tag_ids from the archive
        ca_list = self.fileSelectionList.get_selected_archive_list()
        md_count = 0
        file_md_count = {}
        for tag_id in tag_ids:
            file_md_count[tag_id] = 0
        for ca in ca_list:
            for tag_id in tag_ids:
                if ca.has_tags(tag_id):
                    md_count += 1
                    file_md_count[tag_id] += 1

        if md_count == 0:
            OptionalMessageDialog.information(
                self,
                "Remove Tags",
                f"No archives with {', '.join([tags[tag_id].name() for tag_id in tag_ids])} tags selected!",
            )
            return

        if md_count != 0 and not self.dirty_flag_verification(
            "Remove Tags", "If you remove tags now, unsaved data in the form will be lost.  Are you sure?"
        ):
            return

        OptionalMessageDialog.question(
            self,
            "Remove Tags",
            self.with_write_notice(
                f"Are you sure you wish to remove {', '.join([f'{tags[tag_id].name()} tags from {count} files' for tag_id, count in file_md_count.items()])} removing a total of {md_count} tag(s)?"
            ),
            check_text=None,
        ).accepted.connect(functools.partial(self.remove_tags, tag_ids, md_count))

    def remove_tags(self, tag_ids: list[str], md_count: int) -> None:
        progdialog = QtWidgets.QProgressDialog("", "Cancel", 0, md_count, self)
        progdialog.setWindowTitle("Removing Tags")
        progdialog.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
        progdialog.setMinimumDuration(300)
        center_window_on_parent(progdialog)

        ca_list = self.fileSelectionList.get_selected_archive_list()

        failed_list = []
        success_count = 0
        for prog_idx, ca in enumerate(ca_list, 1):
            if prog_idx % 10 == 0:
                QtCore.QCoreApplication.processEvents()
            if progdialog.wasCanceled():
                break
            progdialog.setValue(prog_idx)
            progdialog.setLabelText(str(ca.path))
            for tag_id in tag_ids:
                if ca.has_tags(tag_id) and ca.is_writable():
                    if ca.remove_tags(tag_id):
                        success_count += 1
                    else:
                        failed_list.append(ca.path)
                        # Abandon any further tag removals to prevent any greater damage to archive
                        break
            ca.reset_cache()
            ca.load_cache(self.enabled_tags())

        progdialog.hide()
        QtCore.QCoreApplication.processEvents()
        self._reload_page()
        self.update_info_box()
        self.update_menus()

        if success_count:
            self.config[0].Dialog_Flags__show_disclaimer = False
        summary = f"Successfully removed {success_count} tags in archive(s)."
        if failed_list:
            summary += f"\n\nThe remove operation failed in the following {len(failed_list)} archive(s):\n"
            for f in failed_list:
                summary += f"\t{f}\n"

        dlg = LogWindow(self)
        dlg.set_text(summary)
        dlg.setWindowTitle("Tag Remove Summary")
        dlg.show()

    def prompt_copy_tags(self) -> None:
        # copy the indicated tags in the archive
        ca_list = self.fileSelectionList.get_selected_archive_list()
        src_count = 0

        src_tag_ids: list[str] = self.config[0].Runtime_Options__tags_read
        dest_tag_ids = [
            tag_id
            for tag_id in self.config[0].Runtime_Options__tags_write
            if len(src_tag_ids) != 1 or tag_id != src_tag_ids[0]
        ]

        if not dest_tag_ids:
            OptionalMessageDialog.information(
                self, "Copy Tags", "Can't copy a tag onto itself. Read and write tags must be different."
            )
            return

        for ca in ca_list:
            for tag_id in src_tag_ids:
                if ca.has_tags(tag_id):
                    src_count += 1
                    break

        if src_count == 0:
            OptionalMessageDialog.information(
                self,
                "Copy Tags",
                f"No archives with {', '.join([tags[tag_id].name() for tag_id in src_tag_ids])} tags selected!",
            )
            return

        if not self.dirty_flag_verification(
            "Copy Tags", "If you copy tags now, unsaved data in the form may be lost.  Are you sure?"
        ):
            return

        details = (
            f"Are you sure you wish to copy the combined (with overlay order) tags of "
            f"{', '.join([tags[tag_id].name() for tag_id in src_tag_ids])} "
            f"to {', '.join([tags[tag_id].name() for tag_id in dest_tag_ids])} tags in "
            f"{src_count} archive(s)?"
        )

        OptionalMessageDialog.question(
            self,
            "Copy Tags",
            self.with_write_notice(details),
            icon=OptionalMessageDialog.Icon.Question,
            check_text=None,
        ).accepted.connect(functools.partial(self.copy_tags, src_tag_ids, dest_tag_ids, ca_list))

    def copy_tags(self, src_tag_ids: list[str], dest_tag_ids: list[str], ca_list: list[ComicArchive]) -> None:
        prog_dialog = QtWidgets.QProgressDialog("", "Cancel", 0, len(ca_list), self)
        prog_dialog.setWindowTitle("Copying Tags")
        prog_dialog.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
        prog_dialog.setMinimumDuration(1000)
        center_window_on_parent(prog_dialog)
        QtCore.QCoreApplication.processEvents()

        failed_list = []
        success_count = 0
        for prog_idx, ca in enumerate(ca_list, 1):
            if prog_idx % 10 == 0:
                QtCore.QCoreApplication.processEvents()
            prog_dialog.setLabelText(str(ca.path))
            prog_dialog.setValue(prog_idx - 1)
            if prog_dialog.wasCanceled():
                break
            ca_saved = False
            ca_failed = False
            md, _, error = read_configured_tags(ca, src_tag_ids, self.config[0])
            if error is not None:
                failed_list.append(ca.path)
                continue
            if md.is_empty:
                continue

            for tag_id in dest_tag_ids:
                QtCore.QCoreApplication.processEvents()
                if prog_dialog.wasCanceled():
                    break
                if tag_id == "cbi" and self.config[0].Metadata_Options__apply_transform_on_bulk_operation:
                    tag_metadata = CBLTransformer(md, self.config[0]).apply()
                else:
                    tag_metadata = md

                if ca.write_tags(tag_metadata, tag_id):
                    if not ca_saved:
                        success_count += 1
                        ca_saved = True
                else:
                    ca_failed = True

            if ca_failed:
                failed_list.append(ca.path)

            ca.reset_cache()
            ca.load_cache({*self.config[0].Runtime_Options__tags_read, *self.config[0].Runtime_Options__tags_write})

        prog_dialog.hide()
        QtCore.QCoreApplication.processEvents()
        self._reload_page()
        self.update_info_box()
        self.update_menus()

        if success_count:
            self.config[0].Dialog_Flags__show_disclaimer = False
        summary = f"Successfully copied tags in {success_count} archive(s)."
        if failed_list:
            summary += f"\n\nThe copy operation failed in the following {len(failed_list)} archive(s):\n"
            for f in failed_list:
                summary += f"\t{f}\n"

        dlg = LogWindow(self)
        dlg.set_text(summary)
        dlg.setWindowTitle("Tag Copy Summary")
        dlg.show()

    def auto_tag_log(self, text: str) -> None:
        if self.atprogdialog is not None:
            self.atprogdialog.textEdit.append(text.rstrip())
            self.atprogdialog.textEdit.ensureCursorVisible()
            QtCore.QCoreApplication.processEvents()

    def auto_tag(self) -> None:
        if self.auto_tag_running():
            self.show_review()
            return
        if self.autoTagReview.writing:
            OptionalMessageDialog.information(
                self, "Auto-Tag", "Tags are still being saved to an archive. Try again when that finishes."
            )
            return
        ca_list = self.fileSelectionList.get_selected_archive_list()
        tag_names = ", ".join([tags[tag_id].name() for tag_id in self.config[0].Runtime_Options__tags_write])

        if not ca_list:
            OptionalMessageDialog.information(self, "Auto-Tag", "No archives selected!")
            return

        if not self.dirty_flag_verification(
            "Auto-Tag", "If you auto-tag now, unsaved data in the form will be lost.  Are you sure?"
        ):
            return

        atstartdlg = AutoTagStartWindow(
            self,
            self.config[0],
            self.with_write_notice(
                f"You have selected {len(ca_list)} archive(s) to automatically identify and write "
                + f"{tag_names} tags to.\n\n"
                + (f"{notice}\n\n" if (notice := self.conversion_notice(ca_list)) else "")
                + "Please choose config below, and select OK to Auto-Tag."
            ),
        )

        atstartdlg.startAutoTag.connect(self._start_auto_tag)

        atstartdlg.open()

    def _start_auto_tag(self, auto_tag: AutoTagSettings) -> None:
        auto_tag.save_preferences(self.config[0])

        ca_list = self.fileSelectionList.get_selected_archive_list()
        self.fileSelectionList.clear_auto_tag_results(ca_list)
        if self.atprogdialog is not None:
            self.atprogdialog.close()
        # The progress window is now an optional details view; the run itself is shown in the review panel.
        self.atprogdialog = AutoTagProgressWindow(self, self.current_talker())
        self.atprogdialog.setModal(False)
        self.atprogdialog.progressBar.setMaximum(len(ca_list))
        self.atprogdialog.setWindowTitle("Auto-Tagging")
        hide_button = self.atprogdialog.buttonBox.button(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        if hide_button is not None:
            hide_button.setText("Hide")
        # Closing the details window only hides it; Stop in the review panel cancels the run.
        self.atprogdialog.cancel.connect(self.atprogdialog.hide)

        temp_config = auto_tag.new_settings(self.config[0])
        self.autotagthread = AutoTagThread(auto_tag.search_string, ca_list, temp_config, self.current_talker())

        self.autotagthread.autoTagComplete.connect(
            functools.partial(self.auto_tag_finished, config=temp_config, archives=ca_list)
        )
        self.autotagthread.autoTagResult.connect(self.auto_tag_result)
        self.autotagthread.autoTagLogMsg.connect(self.auto_tag_log)
        self.autotagthread.autoTagProgress.connect(self.atprogdialog.on_progress)
        self.autotagthread.autoTagProgress.connect(self._auto_tag_progress)
        self.autotagthread.ratelimit.connect(self.ratelimit)

        self.autoTagReview.begin_run(ca_list, temp_config, self.current_talker())
        self.show_review()
        self.actionAutoTag.setEnabled(False)

        self.auto_tag_log("==========================================================================\n")
        self.auto_tag_log(f"Auto-Tagging Started for {len(ca_list)} items\n")
        self.autotagthread.start()

    def _auto_tag_progress(self, cur: int | None, total: int | None, path: object, *_images: bytes) -> None:
        if cur is not None and total is not None:
            self.autoTagReview.set_progress(cur, total, path)

    def auto_tag_running(self) -> bool:
        thread = getattr(self, "autotagthread", None)
        return thread is not None and thread.isRunning()

    def auto_tag_result(self, result: Result) -> None:
        """Show one archive's outcome while the rest of the run continues."""
        moved = next((ca for ca in self.autotagthread.ca_list if ca.path == result.current_path), None)
        if moved is not None and result.renamed_path is not None:
            self.fileSelectionList.update_archive(moved)
            if moved is self.comic_archive:
                self.update_app_title()
        self.autoTagReview.add_result(result)
        single = OnlineMatchResults()
        single.record(result)
        self.fileSelectionList.show_auto_tag_results(single)
        row, archive = self.fileSelectionList.get_current_list_row(str(result.current_path))
        if row >= 0:
            self.fileSelectionList.update_row(row)
            if archive is self.comic_archive and not self.dirty_flag:
                self.load_archive(archive)

    def show_auto_tag_log(self) -> None:
        if self.atprogdialog is not None:
            self.atprogdialog.show()
            self.atprogdialog.raise_()

    def stop_auto_tag(self) -> None:
        if self.auto_tag_running():
            self.autotagthread.cancel()

    def auto_tag_finished(
        self,
        match_results: OnlineMatchResults,
        archives_to_remove: list[ComicArchive],
        *,
        config: ct_ns,
        archives: list[ComicArchive],
    ) -> None:
        tag_names = ", ".join([tags[tag_id].name() for tag_id in self.config[0].Runtime_Options__tags_write])
        self.actionAutoTag.setEnabled(True)

        self.fileSelectionList.remove_archive_list(archives_to_remove)
        if match_results.good_matches:
            self.config[0].Dialog_Flags__show_disclaimer = False
        self.fileSelectionList.show_auto_tag_results(match_results)
        self._reload_page_if_clean()

        summary = f"<p>{self.current_talker().attribution}</p>"
        summary += f"Successfully added {tag_names} tags to {len(match_results.good_matches)} archive(s)<br/>"

        if match_results.multiple_matches:
            summary += f"Archives with multiple matches: {len(match_results.multiple_matches)}<br/>"
        if match_results.low_confidence_matches:
            summary += (
                f"Archives with one or more low-confidence matches: {len(match_results.low_confidence_matches)}<br/>"
            )
        if match_results.no_matches:
            summary += f"Archives with no matches: {len(match_results.no_matches)}<br/>"
        if match_results.fetch_data_failures:
            summary += f"Archives that failed due to data fetch errors: {len(match_results.fetch_data_failures)}<br/>"
        if match_results.write_failures:
            summary += f"Archives that failed due to file writing errors: {len(match_results.write_failures)}<br/>"
        if match_results.read_failures:
            summary += f"Archives that failed due to tag reading errors: {len(match_results.read_failures)}<br/>"

        self.auto_tag_log(summary)
        logger.info(summary)
        if self.autoTagReview.running:
            self.autoTagReview.finish_run()
            status = self.autoTagReview.summary()
            kept = sum(
                result.renamed_path is not None and result.original_path.exists()
                for result in match_results.good_matches
            )
            if kept:
                status += f". {kept} converted CBR {'file' if kept == 1 else 'files'} couldn't be moved to the Trash"
            self.statusBar().showMessage(status)
        else:
            self.show_auto_tag_review(match_results, config=config, archives=archives)

    def setup_auto_tag_review(self) -> None:
        self.autoTagReview = AutoTagReviewPanel(None, self.config[0].Runtime_Options__config.user_cache_dir)
        # The review takes over the window, like an inbox; the toolbar switches between it and the editor.
        self.gridLayout.addWidget(self.autoTagReview, 0, 0)
        self.autoTagReview.hide()

        spacer = QtWidgets.QWidget()
        spacer.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Preferred)
        self.toolBar.addWidget(spacer)
        self.viewGroup = QtGui.QActionGroup(self)
        self.viewGroup.setExclusive(True)
        self.actionEditorView = QtGui.QAction("Editor", self)
        self.actionReviewView = QtGui.QAction("Review", self)
        for action, slot in ((self.actionEditorView, self.show_editor_view), (self.actionReviewView, self.show_review)):
            action.setCheckable(True)
            action.triggered.connect(slot)
            self.viewGroup.addAction(action)
            self.toolBar.addAction(action)
            button = self.toolBar.widgetForAction(action)
            if button is not None:
                button.setObjectName("viewSwitch")
        self.actionEditorView.setChecked(True)
        self.actionReviewView.setToolTip("Review the results of the last Auto-Tag run")
        self.actionReviewView.setVisible(False)
        self.actionEditorView.setVisible(False)

        review_action = QtGui.QAction("Auto-Tag Review", self)
        review_action.triggered.connect(self.show_review)
        self.menuWindow.addAction(review_action)
        self.autoTagReview.openRequested.connect(self.review_open_archive)
        self.autoTagReview.matchesWritten.connect(self.review_matches_written)
        self.autoTagReview.renameRequested.connect(self.rename_archives)
        self.autoTagReview.stopRequested.connect(self.stop_auto_tag)
        self.autoTagReview.logRequested.connect(self.show_auto_tag_log)
        self.autoTagReview.ratelimit.connect(self.on_ratelimit)
        self.autoTagReview.countsChanged.connect(self._update_review_switch)

    def has_review(self) -> bool:
        return bool(self.autoTagReview.items) or self.autoTagReview.running

    def _update_review_switch(self) -> None:
        has_review = self.has_review()
        self.actionReviewView.setVisible(has_review)
        self.actionEditorView.setVisible(has_review)
        pending = self.autoTagReview.pending_count()
        self.actionReviewView.setText(f"Review · {pending}" if pending else "Review")
        if not has_review and self.in_review():
            # With nothing left in the review the switch is hidden, so go back to the editor rather than
            # leaving an empty review with no way out (e.g. a run stopped before any archive was done).
            self.show_editor_view()

    def in_review(self) -> bool:
        return not self.autoTagReview.isHidden()

    def show_review(self) -> None:
        if not self.has_review():
            self.statusBar().showMessage("No Auto-Tag results to review", 5000)
            if self.in_review():
                self.show_editor_view()
            return
        self.welcome.hide()
        self.splitter.hide()
        self.toolBar.show()
        self.autoTagReview.show()
        self.actionReviewView.setChecked(True)
        self._update_review_switch()
        self.autoTagReview.fileList.setFocus()

    def show_editor_view(self) -> None:
        self.autoTagReview.hide()
        self.actionEditorView.setChecked(True)
        if self.fileSelectionList.twList.rowCount() or self.comic_archive is not None:
            self.show_editor()
        else:
            self.welcome.show()

    def show_auto_tag_review(
        self, match_results: OnlineMatchResults, *, config: ct_ns, archives: list[ComicArchive]
    ) -> None:
        self.autoTagReview.load_results(match_results, archives, config, self.current_talker())
        self.show_review()
        self.statusBar().showMessage(self.autoTagReview.summary())

    def _select_archive_in_list(self, archive: ComicArchive) -> bool:
        row, _ = self.fileSelectionList.get_current_list_row(str(archive.path))
        if row < 0:
            self.statusBar().showMessage(f"{archive.path.name} is no longer in the file list", 5000)
            return False
        if self.fileSelectionList.get_current_archive() is not archive:
            self.fileSelectionList.twList.selectRow(row)
        return self.comic_archive is archive

    def review_open_archive(self, archive: ComicArchive) -> None:
        if self._select_archive_in_list(archive):
            self.show_editor_view()
            self.leSeries.setFocus()

    def review_matches_written(self, archives: list[ComicArchive]) -> None:
        config = self.autoTagReview.config
        for archive in archives:
            self.fileSelectionList.update_archive(archive)  # saving may have turned a CBR into a CBZ
        if config is not None and config.internal__remove_archive_after_successful_match:
            self.fileSelectionList.remove_archive_list(archives)
            self.autoTagReview.remove_archives(archives)
        else:
            self.fileSelectionList.show_manual_matches(archives)
        self._reload_page_if_clean()

    def _reload_page_if_clean(self) -> None:
        """Refresh the list and editor without throwing away edits the user hasn't saved."""
        if self.dirty_flag:
            self.fileSelectionList.update_selected_rows()
        else:
            self._reload_page()

    def _reload_page(self, changed: Iterable[ComicArchive] = ()) -> None:
        self.fileSelectionList.update_selected_rows(changed)
        new_ca = self.fileSelectionList.get_current_archive()
        if new_ca is not None:
            self.load_archive(new_ca)

    def dirty_flag_verification(self, title: str, desc: str) -> bool:
        if not self.dirty_flag:
            return True
        with self.fileSelectionList.defer_path_loads():
            buttons = QtWidgets.QMessageBox.StandardButton.Cancel | QtWidgets.QMessageBox.StandardButton.Discard
            if self.comic_archive is not None and self.can_save(self.comic_archive):
                buttons |= QtWidgets.QMessageBox.StandardButton.Save
                if notice := self.conversion_notice([self.comic_archive]):
                    desc = f"{desc}\n\nIf you save: {notice[0].lower()}{notice[1:]}"
                desc = self.with_write_notice(desc)
            reply = QtWidgets.QMessageBox.question(
                self,
                title,
                desc,
                buttons,
                QtWidgets.QMessageBox.StandardButton.Cancel,
            )

            if reply == QtWidgets.QMessageBox.StandardButton.Discard:
                return True
            if reply == QtWidgets.QMessageBox.StandardButton.Save:
                return self.write_tags()
            return False

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._lookup_timer.stop()
        if self.dirty_flag_verification(
            f"Exit {self.appName}", "If you quit now, data in the form will be lost.  Are you sure?"
        ):
            self._forget_issue_lookup()
            self.selector = None
            if self.auto_tag_running():
                self.autotagthread.cancel()
                self.autotagthread.wait(10000)
            self.autoTagReview.wait_for_idle()
            self.searchPanel.wait_for_idle()
            appsize = self.size()
            self.config[0].internal__window_width = appsize.width()
            self.config[0].internal__window_height = appsize.height()
            self.config[0].internal__window_x = self.x()
            self.config[0].internal__window_y = self.y()
            if self.splitter.isVisible():
                self.config[0].internal__file_list_width = self.splitter.sizes()[0]
            (
                self.config[0].internal__sort_column,
                self.config[0].internal__sort_direction,
            ) = self.fileSelectionList.get_sorting()
            self.config[0].internal__write_tags = self.config[0].Runtime_Options__tags_write
            self.config[0].internal__read_tags = self.config[0].Runtime_Options__tags_read
            ctsettings.save_file(self.config, self.config[0].Runtime_Options__config.settings_file)

            event.accept()
        else:
            if self._issue_lookup is not None:
                self._lookup_timer.start()
            event.ignore()

    def show_page_browser(self) -> None:
        if self.page_browser is None:
            self.page_browser = PageBrowserWindow(self, self.metadata)
            if self.comic_archive is not None:
                self.page_browser.set_comic_archive(self.comic_archive)
            self.page_browser.finished.connect(self.page_browser_closed)

    def page_browser_closed(self) -> None:
        self.page_browser = None

    def view_raw_tags(self, tag_id: str) -> None:
        tag = tags[tag_id]
        if self.comic_archive is not None and self.comic_archive.has_tags(tag.id):
            dlg = LogWindow(self)
            dlg.set_text(self.comic_archive.read_raw_tags(tag.id))
            dlg.setWindowTitle(f"Raw {tag.name()} Tag View")
            dlg.open()

    def show_wiki(self) -> None:
        webbrowser.open("https://github.com/comictagger/comictagger/wiki")

    def report_bug(self) -> None:
        webbrowser.open("https://github.com/llithium/comictagger/issues")

    def front_cover_changed(self) -> None:
        self.metadata.pages = self.page_list_editor.get_page_list()
        self.update_cover_image()

    def page_list_order_changed(self) -> None:
        self.metadata.pages = self.page_list_editor.get_page_list()
        self.metadata.page_count = len(self.metadata.pages)

    def apply_cbl_transform(self) -> None:
        self.form_to_metadata()
        self.metadata = CBLTransformer(self.metadata, self.config[0]).apply()
        self.metadata_to_form()

    def recalc_archive_info(self) -> None:
        QtWidgets.QApplication.setOverrideCursor(QtGui.QCursor(QtCore.Qt.CursorShape.WaitCursor))
        for p in self.metadata.pages:
            p.byte_size = None
            p.height = None
            p.width = None
        if self.comic_archive and self.config[0].Runtime_Options__preferred_hash:
            self.metadata.original_hash = None
            self.comic_archive.apply_archive_info_to_metadata(
                self.metadata, True, hash_archive=self.cbHashName.currentText()
            )
            original_hash = self.metadata.original_hash or FileHash("", "")
            self.leOriginalHash.setText(original_hash.hash)
            self.cbHashName.setCurrentText(original_hash.name or self.config[0].internal__embedded_hash_type)
            self.page_list_editor.set_data(self.comic_archive, self.metadata.pages)

        self.set_dirty_flag()
        QtWidgets.QApplication.restoreOverrideCursor()

    def rename_archive(self) -> None:
        ca_list = self.fileSelectionList.get_selected_archive_list()

        if not ca_list:
            OptionalMessageDialog.information(self, "Rename", "No archives selected!")
            return
        self.rename_archives(ca_list)

    def rename_archives(self, ca_list: list[ComicArchive]) -> None:
        """Preview new names for the archives and rename them once the user confirms."""
        if self.dirty_flag_verification(
            "File Rename", "If you rename files now, unsaved data in the form will be lost.  Are you sure?"
        ):
            self.rename_window = RenameWindow(
                self,
                ca_list,
                self.config[0].Runtime_Options__tags_read,
                self.config,
                self.talkers,
                rename_example=self.rename_example,
            )
            self.rename_window.finished.connect(self._rename_finished)
            self.rename_window.open()

    def _rename_finished(self) -> None:
        renamed = self.rename_window.renamed
        # Files renamed from the review usually aren't the ones selected in the editor's list.
        self._reload_page(renamed)
        self.autoTagReview.names_changed()
        self.config = self.rename_window.config
        self.fileSelectionList.config = self.config[0]
        summary = self.rename_window.move_summary()
        if not summary and renamed and self.in_review():
            summary = f"Renamed {len(renamed)} {'file' if len(renamed) == 1 else 'files'}"
        if summary:
            self.statusBar().showMessage(summary, 10000)
        if self.rename_window.tag_names_changed:
            self.populate_tag_names()
            self.adjust_tags_combo()

    def review_blank_draft(self, archive: ComicArchive) -> bool:
        self._reviewed_draft = None
        config = self.config[0]
        read_tags = config.Runtime_Options__tags_read
        # Include existing destination tags so a draft preserves fields that are
        # only present in a write format. The selected read formats take precedence.
        destinations = [tag for tag in config.Runtime_Options__tags_write if tag not in read_tags]
        if config.Metadata_Options__tag_merge == comicapi.merge.Mode.OVERLAY:
            formats = destinations + read_tags
        else:
            formats = read_tags + destinations
        original, _, error = read_configured_tags(archive, formats, config)
        if error is not None:
            OptionalMessageDialog.warning(
                self, "Cannot review draft", f"Could not read tags from {archive.path.name}: {error}"
            )
            return False
        try:
            if original.is_empty:
                original = parse_archive_filename(archive, self.config[0])
            self.form_to_metadata()
        except (ValueError, OSError) as error:
            OptionalMessageDialog.warning(self, "Cannot review draft", str(error))
            return False
        draft = self.metadata.copy()
        # The blank checkbox and page editor have no archive values to contribute.
        draft.black_and_white = draft.black_and_white or None
        draft.pages = []
        draft.page_count = None
        merged = original.copy()
        merged.overlay(draft, merge_lists=True)
        review = DraftReview(self, archive.path.name, original, merged, self.can_save(archive))
        result = review.exec()
        review.deleteLater()
        if result == QtWidgets.QDialog.DialogCode.Accepted:
            self._reviewed_draft = (archive, merged)
            return True
        return result == QtWidgets.QMessageBox.StandardButton.Discard.value

    def load_archive(self, comic_archive: ComicArchive) -> None:
        self.comic_archive = None
        self.clear_form()
        self.metadata = GenericMetadata()

        if not os.path.exists(comic_archive.path):
            self.fileSelectionList.dirty_flag = False
            self.fileSelectionList.remove_deleted()
            return

        self.config[0].internal__last_opened_folder = os.path.abspath(os.path.split(comic_archive.path)[0])
        self.comic_archive = comic_archive

        reviewed, self._reviewed_draft = self._reviewed_draft, None
        if reviewed is not None and reviewed[0] is comic_archive:
            self.metadata = reviewed[1]
            self.update_ui_for_archive()
            self.set_dirty_flag()
            return

        self.metadata, _, error = read_configured_tags(
            self.comic_archive, self.config[0].Runtime_Options__tags_read, self.config[0]
        )
        if error is not None:
            logger.error("Failed to load tags from %s: %s", self.comic_archive.path, error, exc_info=error)
            trace = "\n".join(traceback.format_exception(type(error), error, error.__traceback__))
            OptionalMessageDialog.critical(
                parent=self,
                title="Failed to load tags",
                text=f"Failed to load tags from {error}, see log for details",
                details=trace,
            )

        self.update_ui_for_archive()

    def file_list_cleared(self) -> None:
        self.reset_app()

    def gtin_changed(self) -> None:
        # GTIN changed, so we check if it's valid
        gtin = self.leGtin.text().strip()
        is_valid = is_valid_gtin(gtin) if gtin else True
        if is_valid:
            self.leGtin.setStyleSheet("")
        else:
            self.leGtin.setStyleSheet("background-color: salmon;")

    def check_latest_version_online(self) -> None:
        """Ask GitHub for the latest release without holding up startup (the request can take seconds)."""

        def check() -> None:
            latest = VersionChecker().get_latest_version()
            try:
                self.versionChecked.emit(latest)
            except RuntimeError:
                pass  # the window closed first

        threading.Thread(target=check, name="version-check", daemon=True).start()

    def version_check_complete(self, new_version: tuple[str, str]) -> None:
        if not new_version[0]:
            return
        if new_version[0] not in (self.version, self.config[0].Dialog_Flags__dont_notify_about_this_version):
            from packaging.version import parse

            if parse(new_version[0]) <= parse(self.version):
                return
            website = "https://github.com/llithium/comictagger"

            def set_checked(checked: bool) -> None:
                if checked:
                    self.config[0].Dialog_Flags__dont_notify_about_this_version = new_version[0]

            OptionalMessageDialog.msg(
                self,
                "New version available!",
                f"New version ({new_version[1]}) available!<br>(You are currently running {self.version})<br><br>"
                f"Visit <a href='{website}/releases/latest'>{website}/releases/latest</a> for more info.<br><br>",
                checked=False,
                check_text="Don't tell me about this version again",
            ).check_status.connect(set_checked)

    def on_incoming_socket_connection(self) -> None:
        # Accept connection from other instance.
        # Read in the file list if they're giving it, and add to our own list
        while local_socket := self.socket_server.nextPendingConnection():
            try:
                if not local_socket.waitForReadyRead(3000):
                    continue
                byte_array = local_socket.readAll().data()
                if not byte_array:
                    continue
                obj = json.loads(byte_array)
                if not isinstance(obj, list):
                    continue
                self.fileSelectionList.add_path_list(obj)
            finally:
                local_socket.disconnectFromServer()

        self.bring_to_top()

    def bring_to_top(self) -> None:
        if platform.system() == "Windows":
            self.showNormal()
            self.raise_()
            self.activateWindow()
            try:
                import win32con
                import win32gui

                hwnd = self.effectiveWinId()
                rect = win32gui.GetWindowRect(hwnd)
                x = rect[0]
                y = rect[1]
                w = rect[2] - x
                h = rect[3] - y
                # mark it "always on top", just for a moment, to force it to
                # the top
                win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, x, y, w, h, 0)
                win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, x, y, w, h, 0)
            except Exception:
                logger.exception("Fail to bring window to top")
        elif platform.system() == "Darwin":
            self.raise_()
            self.showNormal()
            self.activateWindow()
        else:
            flags = QtCore.Qt.WindowType(self.windowFlags())
            self.setWindowFlags(
                flags | QtCore.Qt.WindowType.WindowStaysOnTopHint | QtCore.Qt.WindowType.X11BypassWindowManagerHint
            )
            self.setWindowFlags(flags)
            self.show()

    def auto_imprint(self) -> None:
        self.form_to_metadata()
        self.metadata.fix_publisher()
        self.metadata_to_form()
