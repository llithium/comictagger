"""Rate-limit waits are shown in place, and only long ones raise a system notification."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

QtCore = pytest.importorskip("PyQt6.QtCore")
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")

from comictaggerlib import taggerwindow
from comictaggerlib.autotagprogresswindow import AutoTagThread
from comictaggerlib.autotagreview import AutoTagReviewPanel
from comictaggerlib.issueidentifier import IssueIdentifierCancelled


def test_review_run_bar_counts_down_a_wait(config, qtbot):
    panel = AutoTagReviewPanel(None, None)
    qtbot.addWidget(panel)
    panel.show()
    talker = Mock(attribution="", name="talker")
    talker.name = "Comic Vine"

    panel.show_rate_limit(42, 1)
    assert panel.waitLabel.isHidden(), "nothing to show when no run is going"

    panel.begin_run([], config[0], talker)
    panel.show_rate_limit(125, 1)
    assert panel.waitLabel.isVisible()
    assert panel.waitLabel.text() == "Waiting 2m 05s for Comic Vine's rate limit"
    qtbot.waitUntil(panel.waitLabel.isHidden, timeout=4000)

    panel.show_rate_limit(30, 1)
    panel.finish_run()
    assert panel.waitLabel.isHidden()


def test_only_long_waits_notify_and_not_every_second(workspace, monkeypatch):
    toast = Mock()
    monkeypatch.setattr(workspace, "_toast", toast)
    clock = [10_000.0]
    monkeypatch.setattr(taggerwindow.time, "monotonic", lambda: clock[0])

    workspace.on_ratelimit(4, 1)  # routine pacing between requests
    assert toast.call_count == 0
    assert "rate limit" in workspace.statusBar().currentMessage()

    for remaining in range(600, 590, -1):  # a long wait reports itself every second
        workspace.on_ratelimit(remaining, 1)
        clock[0] += 1
    assert toast.call_count == 1

    clock[0] += taggerwindow.RATE_LIMIT_TOAST_GAP
    workspace.on_ratelimit(300, 1)
    assert toast.call_count == 2


def test_auto_tag_stop_works_during_a_wait_and_logs_it_once():
    thread = AutoTagThread("", [], Mock(), Mock())
    thread.talker.name = "Comic Vine"
    logged: list[str] = []
    thread.autoTagLogMsg.connect(logged.append, QtCore.Qt.ConnectionType.DirectConnection)

    for remaining in (60, 59, 58):
        thread.on_rate_limit(remaining, 1)
    assert logged == ["Waiting 1m 00s for Comic Vine's rate limit\n"]

    thread.isInterruptionRequested = lambda: True  # Stop pressed (the thread isn't really running here)
    with pytest.raises(IssueIdentifierCancelled):
        thread.on_rate_limit(57, 1)
