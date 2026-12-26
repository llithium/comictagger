from __future__ import annotations

import pathlib

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from comicapi.archivers.rar import rar_support
from comicapi.genericmetadata import GenericMetadata
from comictaggerlib.resulttypes import Action, MatchStatus, Result, Status

pytestmark = pytest.mark.skipif(not rar_support, reason="rar support")


def names(folder: pathlib.Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def tags_to_write() -> GenericMetadata:
    return GenericMetadata(series="Saga", issue="1", is_empty=False)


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
