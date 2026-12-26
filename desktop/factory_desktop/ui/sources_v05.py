"""Source management controls, independent from catalogue and COM caches."""
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QGridLayout, QHBoxLayout, QLabel, QMenu,
                               QMessageBox, QRadioButton, QVBoxLayout)

from factory_desktop.services.project_sources import (add_source, remove_source,
                                                      save_source_preferences,
                                                      source_id)

SIEMENS_PROJECT_FILE_FILTER = 'Проекты Siemens (*.s7p *.S7P *.mcp *.MCP *.hmi *.HMI *.ap* *.AP* *.zap* *.ZAP*);;Все файлы (*)'


class SourceManagementMixin:
    """Host supplies workspace/config, refresh(), and update_path_controls()."""

    def update_sources_picker(self):
        if hasattr(self, 'source_picker'):
            self.source_picker.set_sources(self.browser_config.get('sources', []))
        if hasattr(self, 'add_source_button'):
            self.add_source_button.setEnabled(len(self.browser_config.get('sources', [])) < 5)

    def add_project_source(self, path=None):
        """Add a supplied path, or show the native folder/file add menu."""
        if not isinstance(path, (str, Path)):
            menu = QMenu(self)
            menu.addAction('Добавить папку…', self.choose_project_source_folder)
            menu.addAction('Добавить файл проекта…', self.choose_project_source_file)
            menu.exec(QCursor.pos())
            return
        try:
            previous = self.browser_config.get('sources', [])
            config = add_source(self.workspace, path)
            if config['sources'] == previous:
                return
            self.browser_config = config
            self._browser_revision += 1
            self.update_path_controls()
            selected = next(p for p in config['sources'] if source_id(p) == source_id(path))
            if hasattr(self, 'source_picker'):
                self.source_picker.set_sources(config['sources'], current=selected)
            self.refresh(only_sources=[selected])
        except (OSError, ValueError, RuntimeError) as error:
            self._source_error(error)

    def _source_dialog_directory(self):
        current = self.source_picker.current_path() if hasattr(self, 'source_picker') else ''
        if not current:
            return ''
        return str(Path(current).parent if Path(current).is_file() else current)

    def choose_project_source_folder(self):
        path = QFileDialog.getExistingDirectory(self, 'Добавить папку проектов', self._source_dialog_directory())
        if path:
            self.add_project_source(path)

    def choose_project_source_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, 'Добавить файл проекта', self._source_dialog_directory(), SIEMENS_PROJECT_FILE_FILTER)
        if path:
            self.add_project_source(path)

    def remove_project_source(self, path=None):
        if not isinstance(path, (str, Path)):
            path = self.source_picker.current_path() if hasattr(self, 'source_picker') else ''
        path = str(path)
        if not path or not any(source_id(path) == source_id(p)
                               for p in self.browser_config.get('sources', [])):
            return
        try:
            count = self._source_waiting_count(path)
            decision = self.browser_config.get('removal_policy', 'ask')
            remember = False
            if count and decision == 'ask':
                answer = self._ask_source_removal(path, count)
                if answer is None:
                    return
                decision, remember = answer
            if count and decision == 'remove':
                self._remove_source_waiting(path)
            self.browser_config = remove_source(self.workspace, path)
            if remember:
                self.browser_config = save_source_preferences(
                    self.workspace, decision, self.browser_config.get('auto_scan_minutes', 30))
                self._sync_source_preferences()
            self._browser_revision += 1
            self.update_path_controls()
            self.refresh(only_sources=[])
            if hasattr(self, 'refresh_progress'):
                self.refresh_progress()
        except (OSError, ValueError, RuntimeError) as error:
            self._source_error(error)

    def _source_waiting_count(self, path):
        from coordinator.managed_queue import source_waiting_count
        return source_waiting_count(self.workspace, path)

    def _remove_source_waiting(self, path):
        from coordinator.managed_queue import remove_source_waiting
        return remove_source_waiting(self.workspace, path)

    def _ask_source_removal(self, path, count):
        dialog = QDialog(self)
        dialog.setWindowTitle('Удалить источник')
        dialog.setMinimumWidth(460)
        layout = QVBoxLayout(dialog)
        title = QLabel('Удалить источник из списка?')
        layout.addWidget(title)
        source = QLabel(path)
        source.setWordWrap(True)
        layout.addWidget(source)
        note = QLabel(f'Ожидающих заданий из этого источника: {count}. Что с ними сделать?')
        note.setWordWrap(True)
        layout.addWidget(note)
        keep = QRadioButton('Оставить задания в очереди')
        keep.setChecked(True)
        keep.setToolTip('Пути к проектам сохранятся; перед выгрузкой проверим доступность.')
        remove = QRadioButton('Убрать ожидающие задания из очереди')
        remove.setToolTip('Выполняемые и завершённые задания сохранятся.')
        layout.addWidget(keep)
        layout.addWidget(remove)
        remember = QCheckBox('Больше не показывать')
        layout.addWidget(remember)
        footnote = QLabel('Исходные файлы останутся на диске.')
        footnote.setObjectName('muted')
        layout.addWidget(footnote)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Удалить источник')
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return ('remove' if remove.isChecked() else 'keep'), remember.isChecked()

    def build_source_preferences(self, form):
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnMinimumWidth(0, 210)
        grid.setColumnStretch(2, 1)
        grid.addWidget(QLabel('При удалении источника'), 0, 0)
        self.source_removal_policy_combo = QComboBox()
        self.source_removal_policy_combo.setAccessibleName('Действие с очередью при удалении источника')
        self.source_removal_policy_combo.setFixedWidth(240)
        for label, value in [('Спрашивать каждый раз', 'ask'), ('Оставлять задания', 'keep'),
                             ('Убирать ожидающие задания', 'remove')]:
            self.source_removal_policy_combo.addItem(label, value)
        grid.addWidget(self.source_removal_policy_combo, 0, 1)
        grid.addWidget(QLabel('Проверять изменения в папках'), 1, 0)
        self.source_auto_scan_combo = QComboBox()
        self.source_auto_scan_combo.setAccessibleName('Интервал проверки источников')
        self.source_auto_scan_combo.setFixedWidth(240)
        for label, value in [('Выключено', 0), ('Каждые 15 минут', 15),
                             ('Каждые 30 минут', 30), ('Каждые 60 минут', 60)]:
            self.source_auto_scan_combo.addItem(label, value)
        grid.addWidget(self.source_auto_scan_combo, 1, 1)
        form.addLayout(grid)
        self._sync_source_preferences()
        self.source_removal_policy_combo.currentIndexChanged.connect(self._save_source_preferences)
        self.source_auto_scan_combo.currentIndexChanged.connect(self._save_source_preferences)
        self.source_scan_timer = QTimer(self)
        self.source_scan_timer.timeout.connect(self._background_source_scan)
        self._configure_source_timer()

    def _sync_source_preferences(self):
        for field, key, default in [('source_removal_policy_combo', 'removal_policy', 'ask'),
                                    ('source_auto_scan_combo', 'auto_scan_minutes', 30)]:
            combo = getattr(self, field, None)
            if combo is not None:
                combo.blockSignals(True)
                combo.setCurrentIndex(combo.findData(self.browser_config.get(key, default)))
                combo.blockSignals(False)

    def _save_source_preferences(self, *_args):
        try:
            self.browser_config = save_source_preferences(
                self.workspace, self.source_removal_policy_combo.currentData(),
                self.source_auto_scan_combo.currentData())
            self._configure_source_timer()
        except (OSError, ValueError, RuntimeError) as error:
            self._sync_source_preferences()
            self._source_error(error)

    def _configure_source_timer(self):
        if not hasattr(self, 'source_scan_timer'):
            return
        minutes = self.browser_config.get('auto_scan_minutes', 30)
        self.source_scan_timer.stop()
        if minutes and getattr(self, 'automatic_reads', True):
            self.source_scan_timer.start(minutes * 60 * 1000)

    def _background_source_scan(self):
        if (getattr(self, 'automatic_reads', True) and self.browser_config.get('sources')
                and not getattr(self, 'loading', False)
                and not getattr(getattr(self, 'tasks', None), 'closing', False)):
            self.refresh(background=True)

    def _source_error(self, error):
        message = {'PROJECT_SOURCE_LIMIT': 'Можно добавить не более пяти источников.',
                   'PROJECT_SOURCE_NOT_FOUND': 'Источник не найден или недоступен.'}.get(str(error), str(error))
        QMessageBox.warning(self, 'Источники проектов', message)
