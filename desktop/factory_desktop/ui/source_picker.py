"""Independent source filtering and source removal controls."""
import ntpath

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QHBoxLayout, QMenu, QSizePolicy, QToolButton,
                               QWidget, QWidgetAction)

from .motion import MotionButton, MotionToolButton


class _SourceChip(MotionButton):
    """Keep long source names within the available space and expose the path."""

    def __init__(self, path, caption, compact_elide, parent):
        super().__init__('', parent)
        self._caption = caption
        self._compact_elide = compact_elide
        self.setObjectName('projectFilterChip')
        self.setToolTip(path)
        self.setAccessibleName('Фильтр по источнику: ' + path)
        self.setCheckable(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(32)
        self.setMaximumWidth(145)
        self._elide()

    def _elide(self):
        """Show the useful edge of the name when both edges cannot fit."""
        metrics = self.fontMetrics()
        width = max(0, self.width() - 12)
        caption = metrics.elidedText(self._caption, Qt.TextElideMode.ElideMiddle, width)
        if caption == '…':
            caption = metrics.elidedText(self._caption, self._compact_elide, width)
        self.setText(caption)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()


class SourcePicker(QWidget):
    """Choose one table filter and separately select a source to unlink."""

    add_requested = Signal()
    remove_requested = Signal(str)
    current_changed = Signal(str)
    source_filter_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._paths = []
        self._current = ''
        self.filter_path = ''
        self.setObjectName('kitSourcePicker')
        self.setAccessibleName('Источники проектов')
        self.setAccessibleDescription('Чипы фильтруют таблицу. Меню «Список» выбирает источник для удаления.')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        self.all_sources_chip = MotionButton('Все', self)
        self.all_sources_chip.setObjectName('projectFilterChip')
        self.all_sources_chip.setAccessibleName('Все источники')
        self.all_sources_chip.setToolTip('Показать проекты из всех источников')
        self.all_sources_chip.setCheckable(True)
        self.all_sources_chip.clicked.connect(lambda: self._set_filter(''))
        layout.addWidget(self.all_sources_chip)
        self.source_chips = {}
        self._chips_layout = QHBoxLayout()
        self._chips_layout.setSpacing(3)
        self._chips_layout.addStretch()
        layout.addLayout(self._chips_layout, 1)
        self.choice = MotionToolButton(self)
        self.choice.setObjectName('sourceChoiceButton')
        self.choice.setAccessibleName('Выбрать источник для удаления')
        self.choice.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.choice.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.choice.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.menu = QMenu(self.choice)
        self.choice.setMenu(self.menu)
        layout.addWidget(self.choice)
        self.remove_button = MotionToolButton(self)
        self.remove_button.setObjectName('removeSourceButton')
        self.remove_button.setText('×')
        self.remove_button.setAccessibleName('Удалить выбранный источник из списка')
        self.remove_button.setToolTip('Удалить источник из списка. Исходные файлы сохранятся.')
        self.remove_button.clicked.connect(self._request_remove)
        layout.addWidget(self.remove_button)
        self.set_sources([])

    def current_path(self):
        return self._current

    def set_sources(self, paths, current=None):
        """Update paths and the removal target, preserving a valid active filter."""
        paths = list(dict.fromkeys(str(path) for path in paths))
        if paths != self._paths:
            self._replace_chips(paths)
        self._paths = paths
        previous = self._current
        candidate = self._current if current is None else str(current)
        self._current = candidate if candidate in self._paths else next(iter(self._paths), '')
        self.menu.clear()
        for path in self._paths:
            row = QWidget(self.menu)
            row.setObjectName('transparentContainer')
            layout = QHBoxLayout(row)
            layout.setContentsMargins(3, 2, 3, 2)
            layout.setSpacing(4)
            select = MotionButton(self.fontMetrics().elidedText(
                path, Qt.TextElideMode.ElideMiddle, 410), row)
            select.setObjectName('sourceMenuItem')
            select.setToolTip(path)
            select.setAccessibleName('Выбрать источник: ' + path)
            select.setCheckable(True)
            select.setChecked(path == self._current)
            select.clicked.connect(lambda checked=False, p=path: self._select(p))
            layout.addWidget(select, 1)
            remove = MotionToolButton(row)
            remove.setObjectName('sourceMenuRemove')
            remove.setText('×')
            remove.setAccessibleName('Удалить источник из списка: ' + path)
            remove.setToolTip('Удалить источник из списка')
            remove.clicked.connect(lambda checked=False, p=path: self._request_remove(p))
            layout.addWidget(remove)
            action = QWidgetAction(self.menu)
            action.setDefaultWidget(row)
            self.menu.addAction(action)
        if not self._paths:
            action = self.menu.addAction('Источники не добавлены')
            action.setEnabled(False)
        self.remove_button.setEnabled(bool(self._current))
        self._update_text()
        self.all_sources_chip.setVisible(bool(paths))
        self._set_filter(self.filter_path if self.filter_path in paths else '')
        if previous != self._current:
            self.current_changed.emit(self._current)

    def _replace_chips(self, paths):
        """Rebuild the source filter controls only when the configured list changes."""
        for chip in self.source_chips.values():
            self._chips_layout.removeWidget(chip)
            chip.hide()
            chip.deleteLater()
        self.source_chips = {}
        names = [ntpath.basename(path) or path for path in map(ntpath.normpath, paths)]
        # A narrow chip may only fit one edge. Use the edge that distinguishes more sources.
        prefixes = {name[:1].casefold() for name in names}
        suffixes = {name[-1:].casefold() for name in names}
        compact_elide = Qt.TextElideMode.ElideLeft if len(suffixes) > len(prefixes) else Qt.TextElideMode.ElideRight
        for path, name in zip(paths, names):
            chip = _SourceChip(path, name, compact_elide, self)
            chip.clicked.connect(lambda checked, p=path: self._set_filter(p if checked else ''))
            self._chips_layout.insertWidget(self._chips_layout.count() - 1, chip, 1)
            self.source_chips[path] = chip

    def _set_filter(self, path):
        """Synchronize check states and notify the table independently of removal."""
        previous = self.filter_path
        self.filter_path = path
        self.all_sources_chip.setChecked(not path)
        for source, chip in self.source_chips.items():
            chip.setChecked(source == path)
        if previous != path:
            self.source_filter_changed.emit(path)

    def _select(self, path):
        self.menu.close()
        self.set_sources(self._paths, current=path)

    def _request_remove(self, path=None):
        # Qt clicked supplies a bool when connected directly.
        selected = path if isinstance(path, str) else self._current
        if selected:
            self.menu.close()
            self.remove_requested.emit(selected)

    def _update_text(self):
        """Show the menu label and retain full paths in the removal controls."""
        text = self._current or 'Источники не добавлены'
        self.choice.setText('Список' if self._current else text)
        if len(self._paths) > 1:
            tip = text + f'\n\nВсе источники ({len(self._paths)}):\n' + '\n'.join(self._paths)
        else:
            tip = text
        self.choice.setToolTip(tip)
        self.remove_button.setToolTip(
            f'Удалить источник из списка: {self._current}\nИсходные файлы сохранятся.'
            if self._current else 'Источники не добавлены')
