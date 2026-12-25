"""Some utilities for the GUI"""

from __future__ import annotations

import io
import logging
import webbrowser
from collections.abc import Sequence

logger = logging.getLogger(__name__)

try:
    from PyQt6 import QtGui, QtWidgets
    from PyQt6.QtCore import QPoint, Qt, QUrl
    from PyQt6.QtGui import QGuiApplication
    from PyQt6.QtWidgets import QWidget

    qt_available = True

    try:
        from PIL import Image

        pil_available = True
    except ImportError:
        pil_available = False

    try:
        from PyQt6.QtWebEngineCore import QWebEnginePage
        from PyQt6.QtWebEngineWidgets import QWebEngineView

        class WebPage(QWebEnginePage):
            def acceptNavigationRequest(
                self, url: QUrl, n_type: QWebEnginePage.NavigationType, isMainFrame: bool
            ) -> bool:
                if n_type in (
                    QWebEnginePage.NavigationType.NavigationTypeOther,
                    QWebEnginePage.NavigationType.NavigationTypeTyped,
                ):
                    return True
                if n_type in (QWebEnginePage.NavigationType.NavigationTypeLinkClicked,) and url.scheme() in (
                    "http",
                    "https",
                ):
                    webbrowser.open(url.toString())
                return False

        def new_web_view(parent: QWidget) -> QWebEngineView:
            webengine = QWebEngineView(parent)
            webengine.setPage(WebPage(parent))
            webengine.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            settings = webengine.settings()
            assert settings is not None
            settings.setAttribute(settings.WebAttribute.AutoLoadImages, True)
            settings.setAttribute(settings.WebAttribute.JavascriptEnabled, False)
            settings.setAttribute(settings.WebAttribute.JavascriptCanOpenWindows, False)
            settings.setAttribute(settings.WebAttribute.JavascriptCanAccessClipboard, False)
            settings.setAttribute(settings.WebAttribute.LinksIncludedInFocusChain, False)
            settings.setAttribute(settings.WebAttribute.LocalStorageEnabled, False)
            settings.setAttribute(settings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
            settings.setAttribute(settings.WebAttribute.XSSAuditingEnabled, False)
            settings.setAttribute(settings.WebAttribute.SpatialNavigationEnabled, True)
            settings.setAttribute(settings.WebAttribute.LocalContentCanAccessFileUrls, False)
            settings.setAttribute(settings.WebAttribute.HyperlinkAuditingEnabled, False)
            settings.setAttribute(settings.WebAttribute.ScrollAnimatorEnabled, False)
            settings.setAttribute(settings.WebAttribute.ErrorPageEnabled, False)
            settings.setAttribute(settings.WebAttribute.PluginsEnabled, False)
            settings.setAttribute(settings.WebAttribute.FullScreenSupportEnabled, False)
            settings.setAttribute(settings.WebAttribute.ScreenCaptureEnabled, False)
            settings.setAttribute(settings.WebAttribute.WebGLEnabled, False)
            settings.setAttribute(settings.WebAttribute.Accelerated2dCanvasEnabled, False)
            settings.setAttribute(settings.WebAttribute.AutoLoadIconsForPage, False)
            settings.setAttribute(settings.WebAttribute.TouchIconsEnabled, False)
            settings.setAttribute(settings.WebAttribute.FocusOnNavigationEnabled, False)
            settings.setAttribute(settings.WebAttribute.PrintElementBackgrounds, False)
            settings.setAttribute(settings.WebAttribute.AllowRunningInsecureContent, False)
            settings.setAttribute(settings.WebAttribute.AllowGeolocationOnInsecureOrigins, False)
            settings.setAttribute(settings.WebAttribute.AllowWindowActivationFromJavaScript, False)
            settings.setAttribute(settings.WebAttribute.ShowScrollBars, True)
            settings.setAttribute(settings.WebAttribute.PlaybackRequiresUserGesture, True)
            settings.setAttribute(settings.WebAttribute.JavascriptCanPaste, False)
            settings.setAttribute(settings.WebAttribute.WebRTCPublicInterfacesOnly, False)
            settings.setAttribute(settings.WebAttribute.DnsPrefetchEnabled, False)
            settings.setAttribute(settings.WebAttribute.PdfViewerEnabled, False)
            return webengine

    except ImportError:

        def new_web_view(parent: QWidget) -> QWebEngineView: ...

    def add_dialog_shortcuts(dialog: QtWidgets.QDialog) -> None:
        parent = dialog.parentWidget()
        while parent is not None:
            quit_action = parent.findChild(QtGui.QAction, "actionExit", Qt.FindChildOption.FindDirectChildrenOnly)
            if quit_action is not None:
                dialog.addAction(quit_action)
                break
            parent = parent.parentWidget()

        cancel = QtGui.QAction(dialog)
        cancel.triggered.connect(dialog.reject)
        cancel.setShortcut(QtGui.QKeySequence.StandardKey.Cancel)
        dialog.addAction(cancel)

    def _moved_icon() -> QtGui.QIcon:
        """A right arrow, in a blue that shows on both light and dark tables (the style's own arrow is black)."""
        size = 32
        pixmap = QtGui.QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pixmap)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pen = QtGui.QPen(QtGui.QColor("#4f7cf0"), 4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawLine(5, 16, 27, 16)
        painter.drawPolyline(QtGui.QPolygon([QPoint(18, 7), QPoint(27, 16), QPoint(18, 25)]))
        painter.end()
        return QtGui.QIcon(pixmap)

    def mark_moved(item: QtWidgets.QTableWidgetItem, tooltip: str) -> None:
        """Point out a folder cell whose file is moving, or has moved, with an arrow and bold text."""
        item.setIcon(_moved_icon())
        font = item.font()
        font.setBold(True)
        item.setFont(font)
        item.setToolTip(tooltip)

    def clear_moved(item: QtWidgets.QTableWidgetItem, tooltip: str) -> None:
        """Undo mark_moved."""
        item.setIcon(QtGui.QIcon())
        item.setData(Qt.ItemDataRole.FontRole, None)
        item.setToolTip(tooltip)

    def center_window_on_parent(window: QtWidgets.QWidget) -> None:
        top_level = window
        while top_level.parent() is not None:
            parent = top_level.parent()
            if isinstance(parent, QtWidgets.QWidget):
                top_level = parent

        # Get the current screens' dimensions...
        main_window_size = top_level.geometry()
        # ... and get this windows' dimensions
        # The horizontal position is calculated as (screen width - window width) / 2
        hpos = int((main_window_size.width() - window.width()) / 2)
        # And vertical position the same, but with the height dimensions
        vpos = int((main_window_size.height() - window.height()) / 2)
        # And the move call repositions the window
        window.move(hpos + main_window_size.left(), vpos + main_window_size.top())

    def is_dark_mode() -> bool:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark

    def get_qimage_from_data(image_data: bytes) -> QtGui.QImage:
        img = QtGui.QImage()

        if not image_data:
            logger.warning("Empty image data.")
            img.load(":/graphics/nocover.png")
            return img

        success = img.loadFromData(image_data)
        if not success:
            try:
                if pil_available:
                    # Qt doesn't understand the format, but maybe PIL does
                    buffer = io.BytesIO()
                    # Use PNG because it supports transparency. PPM is faster but has limits
                    Image.open(io.BytesIO(image_data)).save(buffer, format="png")
                    success = img.loadFromData(buffer.getvalue())
            except Exception:
                logger.exception("Failed to load the image.")
        # if still nothing, go with default image
        if not success:
            img.load(":/graphics/nocover.png")
        return img

    def enable_widget(widget: QtWidgets.QWidget | Sequence[QtWidgets.QWidget], enable: bool) -> None:
        if isinstance(widget, Sequence):
            for child in widget:
                enable_widget(child, enable)
            return

        widget.setEnabled(enable)
        if isinstance(widget, (QtWidgets.QTextEdit, QtWidgets.QLineEdit, QtWidgets.QAbstractSpinBox)):
            widget.setReadOnly(not enable)
        elif isinstance(widget, QtWidgets.QListWidget):
            movement = QtWidgets.QListWidget.Movement
            widget.setMovement(movement.Free if enable else movement.Static)

    def replaceWidget(
        layout: QtWidgets.QLayout | QtWidgets.QSplitter, old_widget: QtWidgets.QWidget, new_widget: QtWidgets.QWidget
    ) -> QtWidgets.QWidget:

        if isinstance(layout, QtWidgets.QLayout):
            layout.replaceWidget(old_widget, new_widget)
        elif isinstance(layout, QtWidgets.QSplitter):
            layout.refresh()
            layout.replaceWidget(layout.indexOf(old_widget), new_widget)

        new_widget.setBaseSize(old_widget.baseSize())
        new_widget.setSizeIncrement(old_widget.sizeIncrement())
        new_widget.setMinimumSize(old_widget.minimumSize())
        new_widget.setMaximumSize(old_widget.maximumSize())
        new_widget.setGeometry(old_widget.geometry())
        new_widget.setSizePolicy(old_widget.sizePolicy())

        old_widget.hide()
        old_widget.deleteLater()
        # QSplitter has issues with replacing a widget before it's been first shown. Assume it should be visible
        new_widget.show()
        return new_widget

except ImportError:
    qt_available = False
