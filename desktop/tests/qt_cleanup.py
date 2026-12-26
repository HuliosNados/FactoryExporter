"""Destroy Qt test objects while Python and the GUI thread are still alive."""
import atexit,time
import os
from pathlib import Path

from PySide6.QtCore import QCoreApplication,QEvent,Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid,delete


def register_windows_offscreen_fonts(test_class):
    """Provide native Cyrillic font metrics for a layout test class and restore them after it."""
    app = QApplication.instance()
    system_root = os.environ.get('SystemRoot')
    if os.name != 'nt' or app.platformName() != 'offscreen' or not system_root:
        return
    directory = Path(system_root) / 'Fonts'
    for name in ('segoeui.ttf', 'seguisb.ttf', 'segoeuib.ttf', 'consola.ttf'):
        font_id = QFontDatabase.addApplicationFont(str(directory / name))
        if font_id >= 0:
            test_class.addClassCleanup(QFontDatabase.removeApplicationFont, font_id)


def release_test_windows():
    """Dispose closed module fixtures on the Qt thread, keeping QApplication alive."""
    app = QApplication.instance()
    if app is None:
        return
    for widget in list(app.topLevelWidgets()):
        if not isValid(widget) or widget.parent() is not None or widget.isVisible():
            continue
        if getattr(getattr(widget, 'tasks', None), 'active', ()):
            continue
        # Qt also lists its own menus, tooltips and combo popups as windows.
        if widget.windowType() == Qt.WindowType.Window:
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def cleanup_qt():
    app=QApplication.instance()
    if app is None:return
    app.setQuitOnLastWindowClosed(False)
    for widget in list(app.topLevelWidgets()):
        if isValid(widget):widget.close()
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        QCoreApplication.processEvents()
        if not any(getattr(getattr(w,'tasks',None),'active',[]) for w in app.topLevelWidgets() if isValid(w)):break
        time.sleep(.005)
    for widget in list(app.topLevelWidgets()):
        if isValid(widget):delete(widget)
    QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
    if isValid(app):delete(app)

atexit.register(cleanup_qt)
