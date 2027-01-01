"""Stage B1–B3 GUI dialogs: PLC project backup history, pinning/baselines, policy,
previewed retention, isolated RAW export from backups, and file/engineering diff viewer."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import difflib
import math
from pathlib import Path
from PySide6.QtCore import QEvent, QRect, QSignalBlocker, QSize, Qt, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontMetricsF,
    QIcon,
    QPainter,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coordinator import backup_vault
from coordinator.settings import load_settings, set_plc_backup_policy, set_plc_backup_vault
from factory_desktop.i18n import tr
from factory_desktop.services import backup_compare
from factory_desktop.ui.compare_widgets import (
    CompactFilterChip as _CompactFilterChip,
    CompactStatePillDelegate as _CompactStatePillDelegate,
    DualDiffPane as _DualDiffPane,
    FILTER_ADDED,
    FILTER_ALL,
    FILTER_CHANGED,
    FILTER_DIFF,
    FILTER_LABELS,
    FILTER_MISSING,
    FILTER_SAME,
    LABELS as RAW_COMPARE_LABELS,
    RawComparisonPanel,
    STATE_TONES as RAW_COMPARE_TONES,
    enable_dialog_window_controls as _enable_dialog_window_controls,
    resolve_widget_theme,
)
from factory_desktop.ui.motion import MotionButton
from factory_desktop.ui.theme import (
    palette,
    status_pill_tokens,
)
from factory_desktop.ui.ui_kit import paint_status_pill
from factory_desktop.workers.tasks import Tasks


def _human_size(num_bytes: int) -> str:
    size = float(max(0, int(num_bytes)))
    for unit in ('Б', 'КиБ', 'МиБ', 'ГиБ'):
        if size < 1024.0 or unit == 'ГиБ':
            return f'{size:.1f} {unit}' if unit != 'Б' else f'{int(size)} {unit}'
        size /= 1024.0
    return f'{int(num_bytes)} Б'


def _format_utc(iso_str: str) -> str:
    raw = str(iso_str or '').strip()
    if not raw:
        return '—'
    try:
        dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        return dt.astimezone().strftime('%Y-%m-%d %H:%M')
    except ValueError:
        return raw[:16].replace('T', ' ')


def format_backup_error(error_text: str) -> str:
    """Translate coordinator backup error codes into concise operator messages."""
    text = str(error_text or '').strip()
    last_line = text.splitlines()[-1] if text else ''
    for prefix in ('coordinator.backup_vault.BackupVaultError:', 'BackupVaultError:', 'ValueError:'):
        if prefix in last_line:
            last_line = last_line.split(prefix, 1)[1].strip()
    code = last_line.split(':', 1)[0].strip()
    detail = last_line.split(':', 1)[1].strip() if ':' in last_line else ''
    if code == 'BACKUP_PATH_OVERLAP' and detail:
        return (
            tr('Пути исходного проекта, рабочей области, хранилища и папки извлечения не должны пересекаться.')
            + f' ({detail})'
        )
    mapping = {
        'BACKUP_SOURCE_CHANGED_DURING_COPY': tr('Исходный проект изменялся во время копирования. Копия не опубликована — закройте проект и повторите.'),
        'BACKUP_INSUFFICIENT_SPACE': tr('Недостаточно свободного места на диске хранилища резервных копий.'),
        'BACKUP_PATH_OVERLAP': tr('Пути исходного проекта, рабочей области, хранилища и папки извлечения не должны пересекаться.'),
        'VAULT_FOREIGN_OWNER': tr('Выбранное хранилище принадлежит другой рабочей области Factory Exporter. Изменения запрещены.'),
        'VAULT_FOREIGN_DIRECTORY': tr('Выбранная папка не пуста и не является хранилищем резервных копий. Выберите пустую папку.'),
        'VAULT_OFFLINE': tr('Хранилище резервных копий недоступно. Проверьте подключённый диск или сетевую папку.'),
        'RETENTION_JOURNAL_UNKNOWN': tr('Журнал меток хранилища отсутствует или повреждён. Политика удержания неизвестна — очистка заблокирована.'),
        'RETENTION_PARTIAL_SCAN': tr('Не удалось полностью прочитать хранилище. Очистка отменена из соображений безопасности.'),
        'BACKUP_ACCESS_DENIED': tr('Нет доступа к файлу исходного проекта. Закройте программы, блокирующие файл, и повторите.'),
        'BACKUP_UNSUPPORTED_SOURCE': tr('Выбранный файл не поддерживается для создания резервной копии проекта.'),
        'BACKUP_UNSUPPORTED_SOURCE_DIRECTORY': tr('В выбранной папке не найден поддерживаемый проект (.s7p, .ap*, .hmi).'),
        'BACKUP_REPARSE_PATH': tr('Обнаружена символическая ссылка или точка соединения NTFS. Операция остановлена из соображений безопасности.'),
        'BACKUP_CANCELLED': tr('Операция отменена пользователем.'),
        'EXTRACT_TARGET_NOT_EMPTY': tr('Целевая папка не пуста. Для безопасного извлечения выберите новую пустую папку.'),
        'EXTRACT_TARGET_NOT_DIR': tr('Указанный путь для извлечения не является папкой.'),
        'EXTRACT_LIMIT_EXCEEDED': tr('Превышен безопасный лимит объёма или числа файлов при извлечении архива.'),
        'BACKUP_RAW_DESTINATION_REQUIRED': tr('Не выбрана папка выгрузки RAW. Укажите папку библиотеки в разделе «Проекты».'),
        'BACKUP_RAW_UNSUPPORTED_ZAP': tr('Готовый архив TIA (.zap*) нельзя выгрузить в RAW напрямую без распаковки в TIA Portal. Архив копии сохранён и проверен.'),
        'BACKUP_RAW_UNSUPPORTED_ENVIRONMENT': tr('Для этой инженерной среды выгрузка RAW из архива копии не поддерживается.'),
        'BACKUP_NOT_VERIFIED': tr('Копия не прошла проверку целостности. Выгрузка RAW и извлечение заблокированы.'),
        'BACKUP_RAW_QUEUE_REJECTED': tr('Задание выгрузки RAW для этой копии уже находится в очереди.'),
        'BACKUP_STAGE_DESCRIPTOR_MISSING': tr('В извлечённом архиве не найден файл проекта для выгрузки RAW.'),
    }
    return mapping.get(code, last_line or tr('Неизвестная ошибка операции резервного копирования.'))


def _integrity_label(value: str) -> str:
    return {
        'VERIFIED': tr('Проверено'),
        'CORRUPTED': tr('Повреждено'),
        'UNKNOWN': tr('Не проверено'),
    }.get(value, tr('Не проверено'))


def _restore_label(value: str) -> str:
    return {
        'NOT_TESTED': tr('Не проверялось'),
        'EXTRACT_VERIFIED': tr('Извлечение проверено'),
        'OPEN_VERIFIED': tr('Открытие проверено'),
        'ENGINEERING_VERIFIED': tr('Инженерная проверка'),
        'RESTORE_TESTED': tr('Восстановление проверено'),
    }.get(value, tr('Не проверялось'))


def _raw_status_label(value: str, completeness: str = 'UNKNOWN') -> str:
    if value == 'READY':
        comp = str(completeness or 'UNKNOWN').upper()
        if comp == 'PARTIAL':
            return tr('RAW готов (частичная)')
        if comp == 'COMPLETE':
            return tr('RAW готов (полная)')
        return tr('RAW готов')
    return {
        'NONE': tr('Нет RAW'),
        'QUEUED': tr('В очереди RAW'),
        'FAILED': tr('Ошибка RAW'),
    }.get(value, tr('Нет RAW'))


def _backup_short_label(rec: dict) -> str:
    stamp = _format_utc(rec.get('created_utc', ''))
    name = str(rec.get('display_name') or rec.get('project_id') or '')
    raw_txt = _raw_status_label(rec.get('raw_status', 'NONE'), rec.get('raw_completeness', 'UNKNOWN'))
    return f'{stamp} · {name} [{raw_txt}]'


def _protection_summary(row: dict) -> str:
    tags: list[str] = []
    if row.get('pinned'):
        tags.append(tr('Закреплена'))
    if row.get('is_program_baseline'):
        tags.append(tr('Эталон программы'))
    if row.get('is_params_baseline'):
        tags.append(tr('Эталон параметров'))
    if row.get('is_mode_baseline'):
        tags.append(tr('Эталон режима'))
    if row.get('incident_locked'):
        tags.append(tr('Инцидент'))
    return ', '.join(tags) if tags else '—'


def _retention_reason_label(code: str) -> str:
    return {
        'PINNED': tr('Закреплена'),
        'PROGRAM_BASELINE': tr('Эталон программы'),
        'PARAMS_BASELINE': tr('Эталон параметров'),
        'MODE_BASELINE': tr('Эталон режима'),
        'INCIDENT_LOCKED': tr('Инцидент'),
        'ACTIVE_READER': tr('Используется читателем'),
        'RAW_EXPORT_QUEUED': tr('Идёт выгрузка RAW'),
        'LATEST_VERIFIED': tr('Последняя проверенная'),
        'LATEST_RESTORE_VERIFIED': tr('Последняя восстановленная'),
        'MIN_KEEP': tr('Минимум копий'),
        'NON_VERIFIED_DIAGNOSTIC': tr('Сохранена для разбора'),
        'AGE_EXCEEDED': tr('Старше срока хранения'),
        'QUOTA_EXCEEDED': tr('Превышение квоты хранилища'),
    }.get(code, code)


class BackupMarkersDialog(QDialog):
    """Edit independent pin, baseline markers, and operator note for one backup."""

    def __init__(self, record: dict, parent=None):
        super().__init__(parent)
        self.setObjectName('backupMarkersDialog')
        self.setWindowTitle(tr('Метки и заметка резервной копии'))
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        hint = QLabel(tr('Закрепление от очистки, эталон программы, эталон параметров и эталон рабочего режима задаются независимо.'))
        hint.setObjectName('muted')
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.pinned_check = QCheckBox(tr('Закрепить от автоматической очистки'))
        self.pinned_check.setChecked(bool(record.get('pinned')))
        layout.addWidget(self.pinned_check)

        self.program_baseline_check = QCheckBox(tr('Эталон программы'))
        self.program_baseline_check.setChecked(bool(record.get('is_program_baseline')))
        layout.addWidget(self.program_baseline_check)

        self.params_baseline_check = QCheckBox(tr('Эталон параметров и уставок'))
        self.params_baseline_check.setChecked(bool(record.get('is_params_baseline')))
        layout.addWidget(self.params_baseline_check)

        self.mode_baseline_check = QCheckBox(tr('Эталон рабочего режима'))
        self.mode_baseline_check.setChecked(bool(record.get('is_mode_baseline')))
        layout.addWidget(self.mode_baseline_check)

        note_lbl = QLabel(tr('Заметка инженера:'))
        layout.addWidget(note_lbl)
        self.note_edit = QLineEdit(str(record.get('note') or ''))
        self.note_edit.setMaxLength(1024)
        self.note_edit.setPlaceholderText(tr('Например: после ПНР, перед заменой датчика…'))
        layout.addWidget(self.note_edit)

        btns = QHBoxLayout()
        btns.addStretch()
        save_btn = MotionButton(tr('Сохранить'))
        save_btn.setObjectName('primaryButton')
        save_btn.clicked.connect(self.accept)
        cancel_btn = MotionButton(tr('Отмена'))
        cancel_btn.clicked.connect(self.reject)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def values(self) -> dict:
        return {
            'pinned': self.pinned_check.isChecked(),
            'is_program_baseline': self.program_baseline_check.isChecked(),
            'is_params_baseline': self.params_baseline_check.isChecked(),
            'is_mode_baseline': self.mode_baseline_check.isChecked(),
            'note': self.note_edit.text().strip(),
        }


class BackupPolicyDialog(QDialog):
    """Configure optional auto-backup cadence and retention preview defaults (auto OFF by default)."""

    def __init__(self, workspace: str | Path, parent=None):
        super().__init__(parent)
        self.workspace = Path(workspace).resolve()
        self.setObjectName('backupPolicyDialog')
        self.setWindowTitle(tr('Политика автобэкапа и хранения копий'))
        self.setMinimumWidth(520)

        policy = load_settings(self.workspace).plc_backup_policy

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        auto_card = QFrame()
        auto_card.setObjectName('card')
        al = QVBoxLayout(auto_card)
        al.setContentsMargins(12, 10, 12, 10)
        al.setSpacing(8)

        self.auto_enabled_check = QCheckBox(tr('Включить автоматическое резервное копирование закрытых проектов'))
        self.auto_enabled_check.setChecked(bool(policy.get('auto_enabled', False)))
        al.addWidget(self.auto_enabled_check)

        self.defer_siemens_check = QCheckBox(tr('Откладывать автобэкап при запущенных процессах Siemens'))
        self.defer_siemens_check.setChecked(bool(policy.get('defer_when_siemens_open', True)))
        al.addWidget(self.defer_siemens_check)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        grid.addWidget(QLabel(tr('Период проверки (мин.):')), 0, 0)
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(5, 1440)
        self.interval_spin.setValue(int(policy.get('interval_minutes', 15)))
        grid.addWidget(self.interval_spin, 0, 1)

        grid.addWidget(QLabel(tr('Период тишины после правок (сек.):')), 1, 0)
        self.quiet_spin = QSpinBox()
        self.quiet_spin.setRange(30, 3600)
        self.quiet_spin.setValue(int(policy.get('quiet_seconds', 60)))
        grid.addWidget(self.quiet_spin, 1, 1)

        grid.addWidget(QLabel(tr('Режим создания копий:')), 2, 0)
        self.backup_mode_combo = QComboBox()
        self.backup_mode_combo.addItem(tr('Только копия (copy_only)'), 'copy_only')
        self.backup_mode_combo.addItem(tr('Копия + выгрузка RAW из архива (copy_raw)'), 'copy_raw')
        self.backup_mode_combo.setToolTip(
            tr('В режиме copy_raw после публикации архива выгрузка RAW ставится в очередь из изолированной извлечённой копии без повторного чтения рабочего проекта.')
        )
        cur_mode = str(policy.get('backup_mode', 'copy_only'))
        idx_mode = self.backup_mode_combo.findData(cur_mode)
        self.backup_mode_combo.setCurrentIndex(idx_mode if idx_mode >= 0 else 0)
        grid.addWidget(self.backup_mode_combo, 2, 1)
        al.addLayout(grid)
        layout.addWidget(auto_card)

        ret_card = QFrame()
        ret_card.setObjectName('card')
        rl = QVBoxLayout(ret_card)
        rl.setContentsMargins(12, 10, 12, 10)
        rl.setSpacing(8)

        ret_title = QLabel(tr('Правила ротации (применяются только после предпросмотра и подтверждения)'))
        ret_title.setWordWrap(True)
        rl.addWidget(ret_title)

        rgrid = QGridLayout()
        rgrid.setHorizontalSpacing(12)
        rgrid.setVerticalSpacing(8)

        rgrid.addWidget(QLabel(tr('Срок хранения незащищённых копий (дн., 0 = без срока):')), 0, 0)
        self.keep_days_spin = QSpinBox()
        self.keep_days_spin.setRange(0, 3650)
        self.keep_days_spin.setValue(int(policy.get('keep_days', 90)))
        rgrid.addWidget(self.keep_days_spin, 0, 1)

        rgrid.addWidget(QLabel(tr('Минимум проверенных копий на проект:')), 1, 0)
        self.min_keep_spin = QSpinBox()
        self.min_keep_spin.setRange(1, 1000)
        self.min_keep_spin.setValue(int(policy.get('min_keep_per_project', 3)))
        rgrid.addWidget(self.min_keep_spin, 1, 1)

        rgrid.addWidget(QLabel(tr('Квота хранилища (МиБ, 0 = без квоты):')), 2, 0)
        self.max_vault_mb_spin = QSpinBox()
        self.max_vault_mb_spin.setRange(0, 1_048_576)
        self.max_vault_mb_spin.setValue(int(policy.get('max_vault_bytes', 0)) // (1024 * 1024))
        rgrid.addWidget(self.max_vault_mb_spin, 2, 1)
        rl.addLayout(rgrid)

        guard_note = QLabel(tr('Закреплённые копии, эталоны, последняя проверенная и последняя восстановленная копии никогда не удаляются автоматически.'))
        guard_note.setObjectName('muted')
        guard_note.setWordWrap(True)
        rl.addWidget(guard_note)
        layout.addWidget(ret_card)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = MotionButton(tr('Отмена'))
        cancel_btn.clicked.connect(self.reject)
        save_btn = MotionButton(tr('Сохранить правила'))
        save_btn.setObjectName('primaryButton')
        save_btn.clicked.connect(self._save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def _save(self) -> None:
        try:
            set_plc_backup_policy(self.workspace, {
                'backup_mode': str(self.backup_mode_combo.currentData() or 'copy_only'),
                'auto_enabled': self.auto_enabled_check.isChecked(),
                'defer_when_siemens_open': self.defer_siemens_check.isChecked(),
                'interval_minutes': int(self.interval_spin.value()),
                'quiet_seconds': int(self.quiet_spin.value()),
                'keep_days': int(self.keep_days_spin.value()),
                'min_keep_per_project': int(self.min_keep_spin.value()),
                'max_vault_bytes': int(self.max_vault_mb_spin.value()) * 1024 * 1024,
            })
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('Политика автобэкапа и хранения копий'), format_backup_error(str(exc)))
            return
        self.accept()


class RetentionPreviewDialog(QDialog):
    """Dry-run preview and confirmed execution of safe backup retention."""

    def __init__(self, workspace: str | Path, vault_root: str | Path, *, parent=None, tasks: Tasks | None = None):
        super().__init__(parent)
        self.workspace = Path(workspace).resolve()
        self.vault_root = Path(vault_root).resolve()
        self._own_tasks = tasks is None
        self.tasks = tasks if tasks is not None else Tasks(self)
        self._busy = False
        self._plan: dict | None = None
        self.deleted_any = False

        self.setObjectName('retentionPreviewDialog')
        self.setWindowTitle(tr('Предпросмотр очистки хранилища'))
        self.setMinimumSize(780, 500)
        self.resize(860, 560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        self.summary_label = QLabel(tr('Подготовка предпросмотра очистки…'))
        self.summary_label.setObjectName('notice')
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        del_lbl = QLabel(tr('Кандидаты на удаление (незащищённые копии):'))
        self.deletable_table = QTableWidget(0, 4, self)
        self.deletable_table.setHorizontalHeaderLabels([
            tr('Дата'), tr('Проект и источник'), tr('Размер'), tr('Причина'),
        ])
        prot_lbl = QLabel(tr('Защищённые копии (будут сохранены):'))
        self.protected_table = QTableWidget(0, 4, self)
        self.protected_table.setHorizontalHeaderLabels([
            tr('Дата'), tr('Проект и источник'), tr('Размер'), tr('Защита'),
        ])
        for tbl in (self.deletable_table, self.protected_table):
            tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            tbl.setShowGrid(False)
            tbl.setWordWrap(False)
            tbl.verticalHeader().hide()
            tbl.verticalHeader().setDefaultSectionSize(34)
            hdr = tbl.horizontalHeader()
            hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
            tbl.setColumnWidth(1, 210)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        layout.addWidget(del_lbl)
        layout.addWidget(self.deletable_table, 1)
        layout.addWidget(prot_lbl)
        layout.addWidget(self.protected_table, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.refresh_button = MotionButton(tr('Обновить предпросмотр'))
        self.refresh_button.clicked.connect(self.load_preview)
        actions.addWidget(self.refresh_button)

        self.execute_button = MotionButton(tr('Удалить устаревшие копии'))
        self.execute_button.setObjectName('primaryButton')
        self.execute_button.setEnabled(False)
        self.execute_button.clicked.connect(self.execute_now)
        actions.addWidget(self.execute_button)

        actions.addStretch()
        close_btn = MotionButton(tr('Закрыть'))
        close_btn.clicked.connect(self.accept)
        actions.addWidget(close_btn)
        layout.addLayout(actions)

        self.load_preview()

    def closeEvent(self, event):
        if self._own_tasks:
            self.tasks.shutdown()
        super().closeEvent(event)

    def load_preview(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._plan = None
        self.execute_button.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.summary_label.setText(tr('Проверка журнала и расчёт защищённых копий…'))

        def _done(plan: dict):
            self._busy = False
            self.refresh_button.setEnabled(True)
            self._plan = plan
            self._render_plan(plan)

        def _fail(err: str):
            self._busy = False
            self.refresh_button.setEnabled(True)
            self.execute_button.setEnabled(False)
            self.deletable_table.setRowCount(0)
            self.protected_table.setRowCount(0)
            self.summary_label.setText(format_backup_error(err))

        self.tasks.start(
            lambda: backup_vault.preview_retention(self.workspace, self.vault_root),
            _done,
            _fail,
        )

    def _render_plan(self, plan: dict) -> None:
        deletable = plan.get('deletable') or []
        protected = plan.get('protected') or []

        self.deletable_table.setRowCount(len(deletable))
        for idx, row in enumerate(deletable):
            self.deletable_table.setItem(idx, 0, QTableWidgetItem(_format_utc(row.get('created_utc', ''))))
            self.deletable_table.setItem(idx, 1, QTableWidgetItem(str(row.get('display_name') or row['project_id'])))
            self.deletable_table.setItem(idx, 2, QTableWidgetItem(_human_size(row.get('payload_bytes', 0))))
            self.deletable_table.setItem(idx, 3, QTableWidgetItem(_retention_reason_label(row.get('delete_reason', ''))))

        self.protected_table.setRowCount(len(protected))
        for idx, row in enumerate(protected):
            self.protected_table.setItem(idx, 0, QTableWidgetItem(_format_utc(row.get('created_utc', ''))))
            self.protected_table.setItem(idx, 1, QTableWidgetItem(str(row.get('display_name') or row['project_id'])))
            self.protected_table.setItem(idx, 2, QTableWidgetItem(_human_size(row.get('payload_bytes', 0))))
            reasons = ', '.join(_retention_reason_label(r) for r in (row.get('protection_reasons') or ()))
            self.protected_table.setItem(idx, 3, QTableWidgetItem(reasons))

        parts = [
            tr('К удалению: {count}').format(count=len(deletable)),
            tr('Защищено: {count}').format(count=len(protected)),
            f"{tr('Освободится')}: {_human_size(plan.get('reclaim_bytes', 0))}",
        ]
        summary = ' · '.join(parts)
        if plan.get('quota_exceeded_by_protected'):
            summary += '\n' + tr('Внимание: объём защищённых копий превышает заданную квоту. Защищённые копии удалены не будут.')
        if not deletable:
            summary += '\n' + tr('Нет устаревших незащищённых копий для удаления.')
        self.summary_label.setText(summary)
        self.execute_button.setEnabled(bool(plan.get('can_execute') and deletable))

    def execute_now(self) -> None:
        if self._busy or not self._plan:
            return
        candidates = [r['backup_id'] for r in (self._plan.get('deletable') or ())]
        if not candidates:
            return
        ans = QMessageBox.question(
            self,
            tr('Подтверждение очистки хранилища'),
            tr('Удалить {count} устаревших незащищённых копий? Перед удалением каждая защита будет проверена повторно.').format(
                count=len(candidates)
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self._busy = True
        self.execute_button.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.summary_label.setText(tr('Повторная проверка защит и удаление устаревших копий…'))

        def _done(res: dict):
            self._busy = False
            self.refresh_button.setEnabled(True)
            if res.get('deleted'):
                self.deleted_any = True
            self.summary_label.setText(
                tr('Очистка завершена · удалено: {deleted} · пропущено под защитой: {skipped} · освобождено: {size}').format(
                    deleted=len(res.get('deleted') or ()),
                    skipped=len(res.get('skipped_now_protected') or ()),
                    size=_human_size(res.get('reclaimed_bytes', 0)),
                )
            )
            self.load_preview()

        def _fail(err: str):
            self._busy = False
            self.refresh_button.setEnabled(True)
            msg = format_backup_error(err)
            self.summary_label.setText(msg)
            QMessageBox.warning(self, tr('Очистка хранилища'), msg)

        self.tasks.start(
            lambda: backup_vault.execute_retention(self.workspace, self.vault_root, candidate_ids=candidates),
            _done,
            _fail,
        )


FILE_COMPARE_LABELS = {
    'SAME': 'Совпадает SHA-256',
    'CHANGED': 'Изменён',
    'ADDED': 'Добавлен в новой копии',
    'REMOVED': 'Удалён в новой копии',
    'MISSING_UNKNOWN': 'Нет в частичной версии: удаление не доказано',
}

FILE_COMPARE_TONES = {
    'SAME': 'neutral',
    'CHANGED': 'partial',
    'ADDED': 'ready',
    'REMOVED': 'error',
    'MISSING_UNKNOWN': 'partial',
}

_FILE_FILTER_STATES = {
    FILTER_ALL: None,
    FILTER_DIFF: frozenset({'CHANGED', 'ADDED', 'REMOVED', 'MISSING_UNKNOWN'}),
    FILTER_CHANGED: frozenset({'CHANGED'}),
    FILTER_ADDED: frozenset({'ADDED'}),
    FILTER_MISSING: frozenset({'REMOVED', 'MISSING_UNKNOWN'}),
    FILTER_SAME: frozenset({'SAME'}),
}


def _backup_combo_label(rec: dict) -> str:
    stamp = _format_utc(rec.get('created_utc', ''))
    short_stamp = stamp[5:] if len(stamp) >= 16 and stamp[4] == '-' else stamp
    name = str(rec.get('display_name') or rec.get('project_id') or '')
    if len(name) > 28:
        name = name[:27] + '…'
    raw_st = rec.get('raw_status', 'NONE')
    tag = {
        'READY': 'RAW',
        'QUEUED': 'RAW…',
        'FAILED': 'RAW!',
        'NONE': 'ZIP',
    }.get(raw_st, 'ZIP')
    return f'{short_stamp} · {name} [{tag}]'


class BackupComparisonDialog(QDialog):
    """Stage B3 dialog: spacious file (``files.json``) and RAW (``pack_compare``) backup comparison
    with compact filter chips, unified + synchronized Side-by-Side («Было / Стало») viewer,
    hunk navigation, and collapsible provenance."""

    def __init__(
        self,
        workspace: str | Path,
        before_backup_id: str,
        after_backup_id: str,
        *,
        backups: list[dict] | None = None,
        library_root: str | Path | None = None,
        destination: str | Path | None = None,
        on_queue_raw=None,
        parent=None,
        tasks: Tasks | None = None,
    ):
        super().__init__(parent)
        self.workspace = Path(workspace).resolve()
        self.library_root = Path(library_root).resolve() if library_root else None
        self.destination = Path(destination).resolve() if destination else None
        self._on_queue_raw = on_queue_raw
        self._own_tasks = tasks is None
        self.tasks = tasks if tasks is not None else Tasks(self)
        self._backups = list(backups) if backups is not None else backup_vault.list_backups(self.workspace)
        self._result: dict | None = None
        self._load_gen = 0
        self._file_req = 0
        self._file_state_filter = FILTER_DIFF
        self._selected_file_item = None
        self._preserve_order = False
        self._provenance_has_alert = False

        self.setObjectName('backupComparisonDialog')
        self.setWindowTitle(tr('Сравнение резервных копий проектов'))
        self.setMinimumSize(920, 560)
        _enable_dialog_window_controls(self, 1360, 840)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        # Compact single-row pair selector bar
        pair_bar = QFrame()
        pair_bar.setObjectName('kitStorageBar')
        playout = QHBoxLayout(pair_bar)
        playout.setContentsMargins(10, 6, 10, 6)
        playout.setSpacing(6)

        lbl_old = QLabel(tr('База:'))
        lbl_old.setObjectName('muted')
        playout.addWidget(lbl_old)
        self.before_combo = QComboBox()
        self.before_combo.setMinimumWidth(190)
        self.before_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        playout.addWidget(self.before_combo, 1)

        self.swap_pair_button = QPushButton('↔')
        self.swap_pair_button.setObjectName('backupSegBtn')
        self.swap_pair_button.setFixedWidth(30)
        self.swap_pair_button.setToolTip(tr('Поменять местами базу и сравниваемую копию'))
        self.swap_pair_button.clicked.connect(self._swap_selected_pair)
        playout.addWidget(self.swap_pair_button)

        lbl_new = QLabel(tr('Новая:'))
        lbl_new.setObjectName('muted')
        playout.addWidget(lbl_new)
        self.after_combo = QComboBox()
        self.after_combo.setMinimumWidth(190)
        self.after_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        playout.addWidget(self.after_combo, 1)

        self.compare_now_button = MotionButton(tr('Сравнить'))
        self.compare_now_button.setObjectName('primaryButton')
        self.compare_now_button.clicked.connect(self._compare_now_clicked)
        playout.addWidget(self.compare_now_button)

        self.provenance_toggle_btn = QPushButton(tr('Сведения'))
        self.provenance_toggle_btn.setObjectName('backupSegBtn')
        self.provenance_toggle_btn.setCheckable(True)
        self.provenance_toggle_btn.setToolTip(tr('Показать или скрыть подробности происхождения и базы сравнения'))
        self.provenance_toggle_btn.toggled.connect(self._sync_provenance_visibility)
        playout.addWidget(self.provenance_toggle_btn)
        root.addWidget(pair_bar)

        self._populate_pair_combos(before_backup_id, after_backup_id)

        # Collapsible provenance strip (auto-shown for warnings/shifted base; always holds exact provenance text)
        self.provenance_label = QLabel(tr('Проверка манифестов и подготовка сравнения…'))
        self.provenance_label.setObjectName('notice')
        self.provenance_label.setWordWrap(True)
        self.provenance_label.setContentsMargins(10, 5, 10, 5)
        root.addWidget(self.provenance_label)

        # Tabs: Files (files.json) and Engineering objects (RAW)
        self.tabs = QTabWidget()
        self.tabs.setObjectName('backupCompareTabs')
        self.tabs.addTab(self._build_files_tab(), tr('Файлы архива (files.json)'))
        self.tabs.addTab(self._build_engineering_tab(), tr('Инженерные объекты (RAW)'))
        root.addWidget(self.tabs, 1)

        self._refresh_theme_visuals()
        self.load_comparison()

    def closeEvent(self, event):
        if self._own_tasks:
            self.tasks.shutdown()
        super().closeEvent(event)

    def _theme_name(self) -> str:
        return resolve_widget_theme(self)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
            QEvent.Type.ApplicationPaletteChange,
        ) and hasattr(self, 'file_viewer'):
            self._refresh_theme_visuals()

    def _refresh_theme_visuals(self) -> None:
        self.file_viewer.refresh_theme()
        self.file_tree.viewport().update()
        if hasattr(self, 'eng_panel'):
            self.eng_panel.refresh_theme_visuals()

    def _sync_provenance_visibility(self) -> None:
        self.provenance_label.setVisible(self._provenance_has_alert or self.provenance_toggle_btn.isChecked())

    def _compare_now_clicked(self) -> None:
        self._preserve_order = True
        self.load_comparison()

    def _swap_selected_pair(self) -> None:
        bi = self.before_combo.currentIndex()
        ai = self.after_combo.currentIndex()
        if bi < 0 or ai < 0 or bi == ai:
            return
        with QSignalBlocker(self.before_combo):
            self.before_combo.setCurrentIndex(ai)
        with QSignalBlocker(self.after_combo):
            self.after_combo.setCurrentIndex(bi)
        self._preserve_order = True
        self.load_comparison()

    def _populate_pair_combos(self, before_id: str, after_id: str) -> None:
        ordered = sorted(self._backups, key=lambda r: (str(r.get('created_utc') or ''), str(r.get('backup_id') or '')))
        for combo in (self.before_combo, self.after_combo):
            combo.blockSignals(True)
            combo.clear()
            for rec in ordered:
                combo.addItem(_backup_combo_label(rec), rec['backup_id'])
                combo.setItemData(combo.count() - 1, _backup_short_label(rec), Qt.ItemDataRole.ToolTipRole)
            combo.blockSignals(False)
        b_idx = self.before_combo.findData(before_id)
        a_idx = self.after_combo.findData(after_id)
        if b_idx >= 0:
            self.before_combo.setCurrentIndex(b_idx)
        if a_idx >= 0:
            self.after_combo.setCurrentIndex(a_idx)

    def _build_files_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(6)
        self.file_filter_cards: dict[str, _CompactFilterChip] = {}
        for key, title, tone, tip in (
            (FILTER_DIFF, 'Только отличия', 'running', 'Показать все изменённые, добавленные и отсутствующие файлы архива.'),
            (FILTER_CHANGED, 'Изменены', 'partial', 'Показать файлы с различающимся SHA-256.'),
            (FILTER_ADDED, 'Новые', 'ready', 'Показать файлы, появившиеся в новой копии.'),
            (FILTER_MISSING, 'Нет в новой', 'error', 'Показать файлы, отсутствующие в новой копии.'),
            (FILTER_SAME, 'Совпадают', 'neutral', 'Показать файлы с совпадающим SHA-256.'),
        ):
            card = _CompactFilterChip(key, tr(title), '0', tone, tr(tip), page)
            card.clicked.connect(self._on_file_filter_clicked)
            self.file_filter_cards[key] = card
            kpi_row.addWidget(card, 1)
        layout.addLayout(kpi_row)

        fbar = QHBoxLayout()
        fbar.setSpacing(6)
        self.file_search = QLineEdit()
        self.file_search.setPlaceholderText(tr('Поиск файла по пути или состоянию…'))
        self.file_search.setClearButtonEnabled(True)
        self.file_search.textChanged.connect(lambda _t: self._apply_file_filters())
        fbar.addWidget(self.file_search, 1)

        self.file_show_all_btn = QPushButton(f"{tr('Все')} (0)")
        self.file_show_all_btn.setObjectName('kitCompareAllBtn')
        self.file_show_all_btn.setCheckable(True)
        self.file_show_all_btn.clicked.connect(lambda _c=False: self.set_file_state_filter(FILTER_ALL))
        fbar.addWidget(self.file_show_all_btn)

        self.file_filter_summary = QLabel()
        self.file_filter_summary.setObjectName('kitCompareCounter')
        fbar.addWidget(self.file_filter_summary)
        layout.addLayout(fbar)

        self.file_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.file_tree = QTreeWidget()
        self.file_tree.setObjectName('backupFileCompareTree')
        self.file_tree.setHeaderLabels([tr('Файл'), tr('Различие'), tr('Размер')])
        self.file_tree.setRootIsDecorated(False)
        self.file_tree.setMinimumWidth(290)
        self.file_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.file_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.file_tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._file_delegate = _CompactStatePillDelegate(self._theme_name, FILE_COMPARE_TONES, self.file_tree)
        self.file_tree.setItemDelegateForColumn(1, self._file_delegate)
        self.file_tree.itemClicked.connect(self._on_file_item_clicked)
        self.file_tree.currentItemChanged.connect(self._on_file_current_changed)
        self.file_splitter.addWidget(self.file_tree)

        self.file_viewer = _DualDiffPane(
            'backupFileCompare',
            self._theme_name,
            initial_hint=tr('Выберите файл слева для просмотра различий по архиву ZIP64.'),
            parent=page,
        )
        self.file_viewer.layout().setContentsMargins(6, 0, 0, 0)
        self.file_viewer.expand_toggled.connect(lambda exp: self.file_tree.setVisible(not exp))
        self.file_state_label = self.file_viewer.state_label
        self.file_diff = self.file_viewer.unified_edit
        self.file_highlighter = self.file_viewer.highlighter

        self.file_splitter.addWidget(self.file_viewer)
        self.file_splitter.setStretchFactor(0, 1)
        self.file_splitter.setStretchFactor(1, 3)
        self.file_splitter.setSizes([360, 960])
        layout.addWidget(self.file_splitter, 1)
        return page

    def _build_engineering_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        self.eng_banner = QFrame()
        self.eng_banner.setObjectName('notice')
        bl = QHBoxLayout(self.eng_banner)
        bl.setContentsMargins(10, 4, 10, 4)
        bl.setSpacing(8)
        self.eng_banner_label = QLabel()
        self.eng_banner_label.setWordWrap(True)
        self.eng_banner_label.setObjectName('muted')
        bl.addWidget(self.eng_banner_label, 1)
        self.eng_queue_raw_btn = MotionButton(tr('Выгрузить RAW из копии'))
        self.eng_queue_raw_btn.setObjectName('smallGhost')
        self.eng_queue_raw_btn.hide()
        self.eng_queue_raw_btn.clicked.connect(self._queue_missing_raw_clicked)
        bl.addWidget(self.eng_queue_raw_btn)
        self.eng_banner.hide()
        layout.addWidget(self.eng_banner)

        # Single unified RAW comparison workspace shared with Library VersionComparison
        self.eng_panel = RawComparisonPanel(
            self.workspace,
            self.tasks,
            theme_resolver=self._theme_name,
            obj_prefix='backupEngCompare',
            parent=page,
        )
        self.eng_tree = self.eng_panel.tree
        self.eng_filter_cards = self.eng_panel.filter_cards
        self.eng_search = self.eng_panel.search
        self.eng_show_all_btn = self.eng_panel.show_all_button
        self.eng_filter_summary = self.eng_panel.filter_summary
        self.eng_splitter = self.eng_panel.splitter
        self.eng_viewer = self.eng_panel.viewer
        self.eng_state_label = self.eng_panel.selection_state
        self.eng_diff = self.eng_panel.diff
        self.eng_highlighter = self.eng_panel.highlighter
        self.eng_raw_diff_toggle = self.eng_panel.raw_diff_toggle
        layout.addWidget(self.eng_panel, 1)
        return page

    def load_comparison(self) -> None:
        bid_a = self.before_combo.currentData()
        bid_b = self.after_combo.currentData()
        if not bid_a or not bid_b:
            self._provenance_has_alert = True
            self.provenance_label.setText(tr('Выберите две резервные копии для сравнения.'))
            self._sync_provenance_visibility()
            return
        if bid_a == bid_b:
            self._provenance_has_alert = True
            self.provenance_label.setText(tr('Выбрана одна и та же копия. Выберите две разные копии для сравнения.'))
            self._sync_provenance_visibility()
            return

        self._load_gen += 1
        gen = self._load_gen
        preserve_order = self._preserve_order
        self.compare_now_button.setEnabled(False)
        self._provenance_has_alert = True
        self.provenance_label.setText(tr('Проверка манифестов files.json и загрузка RAW-объектов…'))
        self._sync_provenance_visibility()

        def _work():
            return backup_compare.compare_backup_snapshots(
                self.workspace,
                bid_a,
                bid_b,
                library_root=self.library_root or self.destination,
                include_engineering=True,
                preserve_order=preserve_order,
            )

        def _done(res: dict):
            if gen != self._load_gen:
                return
            self.compare_now_button.setEnabled(True)
            self._result = res
            self._render_comparison(res)

        def _fail(err: str):
            if gen != self._load_gen:
                return
            self.compare_now_button.setEnabled(True)
            self._provenance_has_alert = True
            self.provenance_label.setText(format_backup_error(err))
            self._sync_provenance_visibility()

        self.tasks.start(_work, _done, _fail)

    def _render_comparison(self, res: dict) -> None:
        pair = res['pair']
        fdiff = res['file_diff']
        eng = res['engineering']

        fb = pair['file_before']
        fa = pair['file_after']

        # Keep dropdowns strictly synchronized with the chronologically normalized pair.
        if pair.get('swapped_order'):
            b_idx = self.before_combo.findData(fb['backup_id'])
            a_idx = self.after_combo.findData(fa['backup_id'])
            with QSignalBlocker(self.before_combo):
                if b_idx >= 0:
                    self.before_combo.setCurrentIndex(b_idx)
            with QSignalBlocker(self.after_combo):
                if a_idx >= 0:
                    self.after_combo.setCurrentIndex(a_idx)

        old_hdr = f"{tr('Было (база)')}: {_format_utc(fb.get('created_utc', ''))} · {fb.get('display_name') or fb['project_id']}"
        new_hdr = f"{tr('Стало (новая)')}: {_format_utc(fa.get('created_utc', ''))} · {fa.get('display_name') or fa['project_id']}"
        self.file_viewer.set_side_headers(old_hdr, new_hdr)

        lines = []
        has_alert = False
        if not pair.get('same_project_origin'):
            has_alert = True
            lines.append(tr('Внимание: выбраны копии разных проектов или источников — сопоставление выполняется для ручного анализа.'))
        lines.append(
            tr('Файлы (files.json): {before} → {after}').format(
                before=f"{_format_utc(fb.get('created_utc', ''))} ({fb['backup_id'][:15]})",
                after=f"{_format_utc(fa.get('created_utc', ''))} ({fa['backup_id'][:15]})",
            )
        )

        if eng.get('available'):
            eb = eng['before_backup']
            ea = eng['after_backup']
            b_comp = _raw_status_label('READY', eb.get('raw_completeness', 'UNKNOWN'))
            a_comp = _raw_status_label('READY', ea.get('raw_completeness', 'UNKNOWN'))
            self.eng_viewer.set_side_headers(
                f"{tr('Было (база)')}: {_format_utc(eb.get('created_utc', ''))} · {eb.get('display_name') or eb['project_id']} ({b_comp})",
                f"{tr('Стало (новая)')}: {_format_utc(ea.get('created_utc', ''))} · {ea.get('display_name') or ea['project_id']} ({a_comp})",
            )
            eng_line = tr('Инженерные объекты (RAW): {before} → {after}').format(
                before=f"{_format_utc(eb.get('created_utc', ''))} · {b_comp}",
                after=f"{_format_utc(ea.get('created_utc', ''))} · {a_comp}",
            )
            if eng.get('before_profile') or eng.get('after_profile'):
                p_old = 'Compact' if str(eng.get('before_profile') or '').upper() == 'COMPACT' else 'Full'
                p_new = 'Compact' if str(eng.get('after_profile') or '').upper() == 'COMPACT' else 'Full'
                eng_line += f' · TIA {p_old} → {p_new}'
            lines.append(eng_line)
        else:
            lines.append(tr('Инженерные объекты (RAW): недоступно для выбранной пары (файловое сравнение доступно полностью).'))

        skipped = eng.get('skipped_without_raw') or []
        if eng.get('base_shifted') and eng.get('before_backup'):
            has_alert = True
            eb = eng['before_backup']
            lines.append(
                tr('Внимание: у выбранной базовой копии нет RAW — показана ближайшая предыдущая копия с RAW ({date}). Пропущено копий без RAW: {count}.').format(
                    date=_format_utc(eb.get('created_utc', '')),
                    count=len(skipped),
                )
            )
        elif skipped:
            has_alert = True
            lines.append(
                tr('Пропущено промежуточных копий без RAW (copy_only / ошибка RAW): {count}.').format(
                    count=len(skipped)
                )
            )
        self._provenance_has_alert = has_alert
        self.provenance_label.setText('\n'.join(lines))
        self.provenance_toggle_btn.setToolTip('\n'.join(lines))
        self._sync_provenance_visibility()

        # Populate Tab 1: Files (files.json)
        frows = fdiff.get('rows') or []
        fcounts = Counter(r['state'] for r in frows)
        f_missing = fcounts['REMOVED'] + fcounts['MISSING_UNKNOWN']
        f_diff = fcounts['CHANGED'] + fcounts['ADDED'] + f_missing
        self.file_filter_cards[FILTER_DIFF].value.setText(str(f_diff))
        self.file_filter_cards[FILTER_CHANGED].value.setText(str(fcounts['CHANGED']))
        self.file_filter_cards[FILTER_ADDED].value.setText(str(fcounts['ADDED']))
        self.file_filter_cards[FILTER_MISSING].value.setText(str(f_missing))
        self.file_filter_cards[FILTER_SAME].value.setText(str(fcounts['SAME']))
        self.file_show_all_btn.setText(f"{tr('Все')} ({len(frows)})")

        self._selected_file_item = None
        with QSignalBlocker(self.file_tree):
            self.file_tree.clear()
            for row in frows:
                state_lbl = tr(FILE_COMPARE_LABELS.get(row['state'], row['state']))
                size_txt = '—'
                if row['kind'] == 'file':
                    if row['state'] == 'CHANGED':
                        delta = int(row.get('delta_bytes') or 0)
                        sign = '+' if delta > 0 else ''
                        size_txt = f"{_human_size(row.get('after_bytes') or 0)} ({sign}{delta} Б)"
                    elif row.get('after_bytes') is not None:
                        size_txt = _human_size(row['after_bytes'])
                    elif row.get('before_bytes') is not None:
                        size_txt = _human_size(row['before_bytes'])
                item = QTreeWidgetItem([row['relative_path'], state_lbl, size_txt])
                item.setData(0, Qt.ItemDataRole.UserRole, row)
                item.setToolTip(0, row['relative_path'])
                item.setToolTip(1, state_lbl)
                self.file_tree.addTopLevelItem(item)

        self._file_state_filter = FILTER_DIFF if f_diff > 0 else FILTER_ALL
        self._sync_file_filter_controls()
        self._apply_file_filters()
        if fdiff.get('identical_tree'):
            self.file_viewer.set_content(tr('Содержимое обеих копий идентично по tree-sha256-v1.'))
        else:
            first_file = self._first_visible_item(self.file_tree)
            if first_file is not None:
                with QSignalBlocker(self.file_tree):
                    self.file_tree.setCurrentItem(first_file)
                self._select_file_item(first_file)
            else:
                self.file_viewer.set_content(tr('Выберите файл слева для просмотра различий по архиву ZIP64.'))

        # Populate Tab 2: Engineering RAW objects via the unified RawComparisonPanel
        self._render_engineering_banner(pair, eng)
        if eng.get('available'):
            stats = self.eng_panel.load_rows(
                eng.get('before_raws') or [],
                eng.get('after_raws') or [],
                bool(eng.get('after_complete')),
                before_profile=eng.get('before_profile'),
                after_profile=eng.get('after_profile'),
                precomputed_rows=eng.get('rows') or [],
                auto_select=True,
            )
            if self.tabs.currentIndex() == 0 and stats['diff'] > 0:
                self.tabs.setCurrentIndex(1)
        else:
            self.eng_panel.clear_with_message(self.eng_banner_label.text())

        self._refresh_theme_visuals()

    @staticmethod
    def _first_visible_item(tree: QTreeWidget) -> QTreeWidgetItem | None:
        for i in range(tree.topLevelItemCount()):
            it = tree.topLevelItem(i)
            if not it.isHidden():
                return it
        return None

    def _render_engineering_banner(self, pair: dict, eng: dict) -> None:
        msgs: list[str] = []
        missing_raw_backup_id: str | None = None

        if eng.get('available'):
            if eng.get('base_shifted') and eng.get('before_backup'):
                eb = eng['before_backup']
                msgs.append(
                    tr('У выбранной базовой копии нет RAW; инженерные отличия показаны от ближайшей предыдущей копии с RAW ({date}).').format(
                        date=_format_utc(eb.get('created_utc', ''))
                    )
                )
                if pair['requested_before'].get('integrity') == 'VERIFIED':
                    missing_raw_backup_id = pair['requested_before']['backup_id']
            if not eng.get('after_complete'):
                msgs.append(
                    tr('Новая версия RAW неполная (PARTIAL): отсутствующие объекты отмечены как «удаление не доказано».')
                )
            excl = (eng.get('counts') or {}).get('EXCLUDED_BY_PROFILE', 0)
            if excl:
                msgs.append(
                    tr('Исключено профилем Compact: {count} (дубли тегов, графика, циклы — не считаются удалением).').format(
                        count=excl
                    )
                )
        else:
            reason = str(eng.get('unavailable_reason') or '')
            req_after = pair['requested_after']
            req_before = pair['requested_before']
            if reason == 'AFTER_RAW_FAILED':
                err = req_after.get('raw_error') or ''
                msgs.append(
                    tr('У новой копии выгрузка RAW завершилась ошибкой. Архив проверен и доступен для файлового сравнения и извлечения.')
                    + (f' ({err})' if err else '')
                )
                if req_after.get('integrity') == 'VERIFIED':
                    missing_raw_backup_id = req_after['backup_id']
            elif reason == 'AFTER_RAW_QUEUED':
                msgs.append(tr('Выгрузка RAW для новой копии ещё в очереди. После завершения обновите сравнение.'))
            elif reason == 'AFTER_RAW_NONE':
                msgs.append(tr('У новой копии нет выгрузки RAW (режим copy_only). Выгрузите RAW из копии для инженерного сравнения.'))
                if req_after.get('integrity') == 'VERIFIED':
                    missing_raw_backup_id = req_after['backup_id']
            elif reason.startswith('BEFORE_RAW_'):
                msgs.append(tr('У базовой копии и более ранних копий этого проекта нет готового RAW. Выгрузите RAW из копии для инженерного сравнения.'))
                if req_before.get('integrity') == 'VERIFIED':
                    missing_raw_backup_id = req_before['backup_id']
            elif reason == 'RAW_LOAD_ERROR':
                msgs.append(tr('Не удалось загрузить сохранённый RAW для инженерного сравнения: {error}').format(error=eng.get('error', '')))
            else:
                msgs.append(tr('Инженерное сравнение RAW недоступно для выбранной пары копий.'))

        self._missing_raw_target_id = missing_raw_backup_id
        self.eng_queue_raw_btn.setVisible(bool(missing_raw_backup_id and self.destination))
        if msgs:
            self.eng_banner_label.setText(' '.join(msgs))
            self.eng_banner.show()
        else:
            self.eng_banner.hide()

    def _queue_missing_raw_clicked(self) -> None:
        bid = getattr(self, '_missing_raw_target_id', None)
        if not bid or not self.destination:
            return
        self.eng_queue_raw_btn.setEnabled(False)

        def _done(res: dict):
            self.eng_queue_raw_btn.setEnabled(True)
            self._provenance_has_alert = True
            self.provenance_label.setText(
                tr('Выгрузка RAW из копии поставлена в очередь (задание {job_id}). Запустите очередь выгрузки и затем обновите сравнение.').format(
                    job_id=str(res.get('job_id', ''))[:8]
                )
            )
            self._sync_provenance_visibility()
            if self._on_queue_raw:
                self._on_queue_raw(res)

        def _fail(err: str):
            self.eng_queue_raw_btn.setEnabled(True)
            QMessageBox.warning(self, tr('Выгрузка RAW из копии'), format_backup_error(err))

        self.tasks.start(
            lambda: backup_vault.queue_backup_raw_export(self.workspace, bid, self.destination),
            _done,
            _fail,
        )

    def _on_file_filter_clicked(self, key: str) -> None:
        self.set_file_state_filter(FILTER_ALL if self._file_state_filter == key else key)

    def set_file_state_filter(self, key: str) -> None:
        self._file_state_filter = key
        self._sync_file_filter_controls()
        self._apply_file_filters()

    def _sync_file_filter_controls(self) -> None:
        for key, card in self.file_filter_cards.items():
            card.set_active(self._file_state_filter == key)
        self.file_show_all_btn.blockSignals(True)
        self.file_show_all_btn.setChecked(self._file_state_filter == FILTER_ALL)
        self.file_show_all_btn.blockSignals(False)

    def _apply_file_filters(self) -> None:
        query = self.file_search.text().strip().casefold()
        allowed = _FILE_FILTER_STATES.get(self._file_state_filter)
        total = self.file_tree.topLevelItemCount()
        visible = 0
        for idx in range(total):
            item = self.file_tree.topLevelItem(idx)
            row = item.data(0, Qt.ItemDataRole.UserRole)
            state = row.get('state') if isinstance(row, dict) else None
            ok = (allowed is None or state in allowed) and (
                not query or query in item.text(0).casefold() or query in item.text(1).casefold()
            )
            item.setHidden(not ok)
            if ok:
                visible += 1
        cap = tr(FILTER_LABELS.get(self._file_state_filter, 'Все'))
        self.file_filter_summary.setText(tr(f'Показано {visible} из {total} · {cap}'))

    def _on_file_item_clicked(self, item, _col=0) -> None:
        if item is not None and item is not self._selected_file_item:
            self._select_file_item(item, _col)

    def _on_file_current_changed(self, current, _previous) -> None:
        if current is not None and current is not self._selected_file_item and not current.isHidden():
            self._select_file_item(current, 0)

    def _select_file_item(self, item, _col=0) -> None:
        if not self._result or item is None:
            return
        self._selected_file_item = item
        row = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(row, dict):
            return
        self._file_req += 1
        req_id = self._file_req
        fb = self._result['pair']['file_before']
        fa = self._result['pair']['file_after']
        rel = row['relative_path']
        state = row['state']
        full_title = f"{rel} · {tr(FILE_COMPARE_LABELS.get(state, state))}"
        self.file_state_label.setText(full_title)
        self.file_state_label.setToolTip(full_title)
        self.file_viewer.set_content(tr('Чтение и проверка SHA-256 файла из архива…'))

        def _work():
            return backup_compare.backup_file_member_diff(
                fb['snapshot_dir'],
                fa['snapshot_dir'],
                rel,
                state=state,
                old_label=f"{_format_utc(fb.get('created_utc', ''))} ({fb['backup_id'][:15]})",
                new_label=f"{_format_utc(fa.get('created_utc', ''))} ({fa['backup_id'][:15]})",
            )

        def _done(val: dict):
            if req_id != self._file_req:
                return
            self.file_viewer.set_content(
                val.get('text') or '',
                before_text=val.get('before_text') if not val.get('binary') else None,
                after_text=val.get('after_text') if not val.get('binary') else None,
            )

        def _fail(err: str):
            if req_id != self._file_req:
                return
            self.file_viewer.set_content(format_backup_error(err))

        self.tasks.start(_work, _done, _fail)

    def set_eng_state_filter(self, key: str) -> None:
        self.eng_panel.set_state_filter(key)

    def _select_eng_item(self, item, _col=0) -> None:
        self.eng_panel.select(item, _col)


class ProjectBackupHistoryDialog(QDialog):
    """Master-Detail PLC project backup history dialog with right Snapshot Inspector panel,
    search/filter chips, live progress, context menu, RAW export, comparison, and safe extraction."""

    _progress_signal = Signal(object)

    def __init__(
        self,
        workspace: str | Path,
        *,
        parent=None,
        initial_project: dict | None = None,
        tasks: Tasks | None = None,
        destination: str | Path | None = None,
        tia_mode: str | None = None,
        on_raw_queued=None,
    ):
        super().__init__(parent)
        self.workspace = Path(workspace).resolve()
        self.initial_project = dict(initial_project) if initial_project else None
        self.destination = Path(destination).resolve() if destination else None
        self.tia_mode = tia_mode
        self._on_raw_queued = on_raw_queued
        self._own_tasks = tasks is None
        self.tasks = tasks if tasks is not None else Tasks(self)
        self._busy = False
        self._last_progress_emit = 0.0
        self._rows: list[dict] = []
        self._filter_mode = 'all'

        self.setObjectName('backupHistoryDialog')
        self.setWindowTitle(tr('История резервных копий проектов'))
        self.setMinimumSize(920, 560)
        _enable_dialog_window_controls(self, 1240, 740)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # Single-line Vault & Global Actions Header
        vault_bar = QFrame()
        vault_bar.setObjectName('kitStorageBar')
        vlayout = QHBoxLayout(vault_bar)
        vlayout.setContentsMargins(10, 6, 10, 6)
        vlayout.setSpacing(6)

        vault_caption = QLabel(tr('Хранилище:'))
        vault_caption.setObjectName('muted')
        vlayout.addWidget(vault_caption)
        self.vault_path_label = QLabel()
        self.vault_path_label.setObjectName('kitStoragePath')
        self.vault_path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.vault_path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        vlayout.addWidget(self.vault_path_label, 1)

        self.choose_vault_button = MotionButton(tr('Выбрать хранилище…'))
        self.choose_vault_button.setObjectName('smallGhost')
        self.choose_vault_button.clicked.connect(self.choose_vault_folder)
        vlayout.addWidget(self.choose_vault_button)

        self.reconcile_button = MotionButton(tr('Сверить хранилище'))
        self.reconcile_button.setObjectName('smallGhost')
        self.reconcile_button.clicked.connect(self.reconcile_now)
        vlayout.addWidget(self.reconcile_button)

        self.policy_button = MotionButton(tr('Политика…'))
        self.policy_button.setObjectName('smallGhost')
        self.policy_button.setToolTip(tr('Настроить автобэкап (выключен по умолчанию) и правила хранения копий'))
        self.policy_button.clicked.connect(self.open_policy_dialog)
        vlayout.addWidget(self.policy_button)

        self.retention_button = MotionButton(tr('Очистка…'))
        self.retention_button.setObjectName('smallGhost')
        self.retention_button.setToolTip(tr('Открыть безопасный предпросмотр удаления устаревших незащищённых копий'))
        self.retention_button.clicked.connect(self.open_retention_preview)
        vlayout.addWidget(self.retention_button)

        self.create_button = MotionButton(tr('Создать копию'))
        self.create_button.setObjectName('kitSecondaryButton')
        self.create_button.setProperty('active', True)
        self.create_button.clicked.connect(self.create_backup_clicked)
        vlayout.addWidget(self.create_button)
        root.addWidget(vault_bar)

        # Status / feedback strip + live progress bar
        self.status_label = QLabel()
        self.status_label.setObjectName('notice')
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        root.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName('kitIndexTrack')
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.hide()
        root.addWidget(self.progress_bar)
        self._progress_signal.connect(self._on_progress_update, Qt.ConnectionType.QueuedConnection)

        # Master-Detail Horizontal Splitter (Table Left | Snapshot Inspector Right)
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setObjectName('projectsSplitter')

        left_pane = QWidget()
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 4, 0)
        left_layout.setSpacing(6)

        # Quick search + filter chips
        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(6)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(tr('Поиск по проекту, дате или заметке…'))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(lambda _t: self._apply_table_filter())
        filter_row.addWidget(self.search_edit, 1)

        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        self._filter_buttons: dict[str, QPushButton] = {}
        for mode_key, label in (
            ('all', 'Все'),
            ('with_raw', 'С RAW'),
            ('pinned', 'Закреплённые'),
        ):
            chip = QPushButton(tr(label))
            chip.setObjectName('projectFilterChip')
            chip.setCheckable(True)
            chip.setChecked(mode_key == 'all')
            chip.clicked.connect(lambda _c=False, k=mode_key: self._set_filter_mode(k))
            self._filter_group.addButton(chip)
            self._filter_buttons[mode_key] = chip
            filter_row.addWidget(chip)
        left_layout.addLayout(filter_row)

        # History table (columns 0..5 match B1–B3 contract)
        self.table = QTableWidget(0, 6, self)
        self.table.setObjectName('backupHistoryTable')
        self.table.setHorizontalHeaderLabels([
            tr('Дата'),
            tr('Проект и источник'),
            tr('Проверка'),
            tr('Восстановление'),
            tr('Статус RAW'),
            tr('Защита и метки'),
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._open_table_context_menu)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self.compare_selected())
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._sync_selection)
        left_layout.addWidget(self.table, 1)
        self.main_splitter.addWidget(left_pane)

        # Right Snapshot Inspector Panel (HTML mockup Right Reference Panel style)
        self.inspector_panel = QFrame()
        self.inspector_panel.setObjectName('backupInspectorPanel')
        self.inspector_panel.setMinimumWidth(295)
        self.inspector_panel.setMaximumWidth(420)
        insp_outer = QVBoxLayout(self.inspector_panel)
        insp_outer.setContentsMargins(0, 0, 0, 0)

        insp_scroll = QScrollArea()
        insp_scroll.setObjectName('projectInspectorScroll')
        insp_scroll.setWidgetResizable(True)
        insp_scroll.setFrameShape(QFrame.Shape.NoFrame)
        insp_body = QWidget()
        il = QVBoxLayout(insp_body)
        il.setContentsMargins(14, 12, 14, 12)
        il.setSpacing(10)

        self.inspector_title = QLabel(tr('Сведения о копии'))
        self.inspector_title.setObjectName('backupInspectorTitle')
        self.inspector_title.setWordWrap(True)
        il.addWidget(self.inspector_title)

        self.inspector_sub = QLabel('')
        self.inspector_sub.setObjectName('backupInspectorSub')
        self.inspector_sub.setWordWrap(True)
        il.addWidget(self.inspector_sub)

        pills_row = QHBoxLayout()
        pills_row.setContentsMargins(0, 0, 0, 0)
        pills_row.setSpacing(6)
        self.pill_integrity = QLabel('—')
        self.pill_integrity.setObjectName('statusPill')
        self.pill_integrity.setProperty('tone', 'neutral')
        self.pill_raw = QLabel('—')
        self.pill_raw.setObjectName('statusPill')
        self.pill_raw.setProperty('tone', 'neutral')
        pills_row.addWidget(self.pill_integrity)
        pills_row.addWidget(self.pill_raw)
        pills_row.addStretch()
        il.addLayout(pills_row)

        # Selected snapshot details card (preserves detail_frame & detail_label contract)
        self.detail_frame = QFrame()
        self.detail_frame.setObjectName('projectInspectorCard')
        dlayout = QVBoxLayout(self.detail_frame)
        dlayout.setContentsMargins(10, 8, 10, 8)
        dlayout.setSpacing(4)
        self.detail_label = QLabel(tr('Выберите копию в списке, чтобы увидеть подробности и извлечь её в новую папку.'))
        self.detail_label.setObjectName('muted')
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dlayout.addWidget(self.detail_label)
        il.addWidget(self.detail_frame)

        # Grouped Primary Actions inside Inspector (eliminates bottom button pile!)
        primary_lbl = QLabel(tr('ДЕЙСТВИЯ С КОПИЕЙ'))
        primary_lbl.setObjectName('backupSectionCaption')
        il.addWidget(primary_lbl)

        self.extract_button = MotionButton(tr('Извлечь в новую папку…'))
        self.extract_button.setObjectName('primaryButton')
        self.extract_button.clicked.connect(self.extract_selected)
        il.addWidget(self.extract_button)

        self.compare_button = MotionButton(tr('Сравнить копии…'))
        self.compare_button.setObjectName('kitSecondaryButton')
        self.compare_button.setToolTip(
            tr('Сравнить две выбранные копии по файлам (files.json) и инженерным объектам (RAW)')
        )
        self.compare_button.clicked.connect(self.compare_selected)
        il.addWidget(self.compare_button)

        self.export_raw_button = MotionButton(tr('Выгрузить RAW из копии'))
        self.export_raw_button.setObjectName('kitSecondaryButton')
        self.export_raw_button.setToolTip(
            tr('Извлечь опубликованный архив во временную папку и поставить выгрузку RAW в очередь без чтения рабочего проекта')
        )
        self.export_raw_button.clicked.connect(self.export_raw_selected)
        il.addWidget(self.export_raw_button)

        manage_lbl = QLabel(tr('УПРАВЛЕНИЕ И ПРОВЕРКА'))
        manage_lbl.setObjectName('backupSectionCaption')
        il.addWidget(manage_lbl)

        mgrid = QGridLayout()
        mgrid.setContentsMargins(0, 0, 0, 0)
        mgrid.setHorizontalSpacing(6)
        mgrid.setVerticalSpacing(6)

        self.pin_button = MotionButton(tr('Закрепить'))
        self.pin_button.setObjectName('smallGhost')
        self.pin_button.clicked.connect(self.toggle_pin_selected)
        mgrid.addWidget(self.pin_button, 0, 0)

        self.markers_button = MotionButton(tr('Эталон и заметка…'))
        self.markers_button.setObjectName('smallGhost')
        self.markers_button.clicked.connect(self.edit_markers_selected)
        mgrid.addWidget(self.markers_button, 0, 1)

        self.verify_button = MotionButton(tr('Проверить копию'))
        self.verify_button.setObjectName('smallGhost')
        self.verify_button.clicked.connect(self.verify_selected)
        mgrid.addWidget(self.verify_button, 1, 0)

        self.open_folder_button = MotionButton(tr('Открыть папку архива'))
        self.open_folder_button.setObjectName('smallGhost')
        self.open_folder_button.clicked.connect(self.open_selected_folder)
        mgrid.addWidget(self.open_folder_button, 1, 1)
        il.addLayout(mgrid)

        il.addStretch()
        insp_scroll.setWidget(insp_body)
        insp_outer.addWidget(insp_scroll)
        self.main_splitter.addWidget(self.inspector_panel)
        self.main_splitter.setStretchFactor(0, 3)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes([860, 340])
        root.addWidget(self.main_splitter, 1)

        # Clean slim 1-row footer
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)
        self.footer_summary_label = QLabel('')
        self.footer_summary_label.setObjectName('muted')
        footer.addWidget(self.footer_summary_label, 1)
        self.close_button = MotionButton(tr('Закрыть'))
        self.close_button.clicked.connect(self.accept)
        footer.addWidget(self.close_button)
        root.addLayout(footer)

        self._refresh_vault_label()
        self.reload_from_catalog()
        self._sync_raw_jobs_async()

    def closeEvent(self, event):
        if self._own_tasks:
            self.tasks.shutdown()
        super().closeEvent(event)

    def _theme_palette(self) -> dict:
        theme = getattr(self.parentWidget().window(), 'theme', 'dark') if self.parentWidget() else 'dark'
        return palette(theme)

    @staticmethod
    def _set_pill(lbl: QLabel, text: str, tone: str) -> None:
        lbl.setText(text)
        if lbl.property('tone') != tone:
            lbl.setProperty('tone', tone)
            style = lbl.style()
            if style is not None:
                style.unpolish(lbl)
                style.polish(lbl)
            lbl.update()

    def _set_filter_mode(self, mode: str) -> None:
        self._filter_mode = mode
        self._apply_table_filter()

    def _apply_table_filter(self) -> None:
        query = self.search_edit.text().strip().casefold()
        visible = 0
        for idx, row in enumerate(self._rows):
            mode_ok = True
            if self._filter_mode == 'with_raw':
                mode_ok = row.get('raw_status') == 'READY'
            elif self._filter_mode == 'pinned':
                mode_ok = bool(
                    row.get('pinned')
                    or row.get('is_program_baseline')
                    or row.get('is_params_baseline')
                    or row.get('is_mode_baseline')
                    or row.get('incident_locked')
                )
            hay = ' '.join((
                _format_utc(row.get('created_utc', '')),
                str(row.get('display_name') or ''),
                str(row.get('source_path') or ''),
                str(row.get('note') or ''),
                _protection_summary(row),
            )).casefold()
            ok = mode_ok and (not query or query in hay)
            self.table.setRowHidden(idx, not ok)
            if ok:
                visible += 1
        self._update_footer_summary(visible)

    def _update_footer_summary(self, visible: int | None = None) -> None:
        total = len(self._rows)
        if visible is None:
            visible = sum(not self.table.isRowHidden(i) for i in range(total))
        sel_n = len(self.selected_records())
        parts = [tr('Копий: {visible} из {total}').format(visible=visible, total=total)]
        if sel_n:
            parts.append(tr('Выбрано: {count}').format(count=sel_n))
        parts.append(tr('Удерживайте Ctrl для выбора 2 копий и сравнения'))
        self.footer_summary_label.setText(' · '.join(parts))

    def _open_table_context_menu(self, pos) -> None:
        item = self.table.itemAt(pos)
        if item is not None and not self.table.item(item.row(), 0).isSelected():
            self.table.selectRow(item.row())
        rec = self.selected_record()
        if not rec:
            return
        menu = QMenu(self)
        act_cmp = menu.addAction(tr('Сравнить копии…'), self.compare_selected)
        act_cmp.setEnabled(self.compare_button.isEnabled())
        act_raw = menu.addAction(tr('Выгрузить RAW из копии'), self.export_raw_selected)
        act_raw.setEnabled(self.export_raw_button.isEnabled())
        act_ext = menu.addAction(tr('Извлечь в новую папку…'), self.extract_selected)
        act_ext.setEnabled(self.extract_button.isEnabled())
        menu.addSeparator()
        menu.addAction(self.pin_button.text(), self.toggle_pin_selected)
        menu.addAction(tr('Эталон и заметка…'), self.edit_markers_selected)
        menu.addAction(tr('Проверить копию'), self.verify_selected)
        menu.addAction(tr('Открыть папку архива'), self.open_selected_folder)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _configured_vault(self) -> Path | None:
        try:
            return load_settings(self.workspace).plc_backup_vault
        except (OSError, ValueError):
            return None

    def _refresh_vault_label(self) -> None:
        vault = self._configured_vault()
        if vault is not None:
            self.vault_path_label.setText(str(vault))
            self.vault_path_label.setToolTip(str(vault))
        else:
            self.vault_path_label.setText(tr('Не выбрано'))
            self.vault_path_label.setToolTip('')

    def _set_status(self, message: str = '') -> None:
        text = str(message or '').strip()
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))

    def _make_progress_cb(self):
        import time as _time
        def _cb(**ev):
            now_t = _time.monotonic()
            stage = ev.get('stage')
            is_boundary = stage not in ('archive', 'verify_zip', 'extract') or ev.get('current') in (0, ev.get('total'))
            if not is_boundary and (now_t - self._last_progress_emit) < 0.08:
                return
            self._last_progress_emit = now_t
            self._progress_signal.emit(ev)
        return _cb

    def _on_progress_update(self, payload: dict) -> None:
        if not self._busy:
            return
        stage = str(payload.get('stage') or '')
        cur = payload.get('current')
        tot = payload.get('total')
        stage_labels = {
            'scan_before': tr('Подсчёт SHA-256 исходника…'),
            'archive': tr('Упаковка ZIP64'),
            'verify_zip': tr('Проверка архива ZIP64'),
            'scan_after': tr('Контрольная проверка исходника…'),
            'publish': tr('Публикация копии в хранилище…'),
            'queue_raw': tr('Подготовка RAW из копии…'),
            'verify': tr('Проверка целостности архива…'),
            'extract': tr('Извлечение архива для RAW'),
            'verify_extracted': tr('Контрольная сверка извлечённых файлов…'),
        }
        msg = stage_labels.get(stage, str(payload.get('message') or tr('Выполняется…')))
        if isinstance(cur, int) and isinstance(tot, int) and tot > 0 and stage in ('archive', 'verify_zip', 'extract'):
            msg = f'{msg} ({cur} / {tot})…'
            self.progress_bar.setRange(0, tot)
            self.progress_bar.setValue(min(cur, tot))
        else:
            self.progress_bar.setRange(0, 0)
        self._set_status(msg)

    def _set_busy(self, busy: bool, message: str = '') -> None:
        self._busy = bool(busy)
        for btn in (
            self.choose_vault_button,
            self.reconcile_button,
            self.policy_button,
            self.retention_button,
            self.create_button,
            self.verify_button,
            self.export_raw_button,
            self.compare_button,
            self.pin_button,
            self.markers_button,
            self.extract_button,
            self.open_folder_button,
        ):
            btn.setEnabled(not self._busy)
        if self._busy:
            self.progress_bar.setRange(0, 0)
            self.progress_bar.show()
        else:
            self.progress_bar.hide()
        if message:
            self._set_status(message)
        if not self._busy:
            self._sync_selection()

    def reload_from_catalog(self, *, select_backup_id: str | None = None) -> None:
        vault = self._configured_vault()
        try:
            self._rows = backup_vault.list_backups(self.workspace, vault)
        except (OSError, ValueError) as exc:
            self._rows = []
            self._set_status(format_backup_error(str(exc)))

        pal = self._theme_palette()
        ok_color = QColor(pal.get('success', '#22c55e'))
        warn_color = QColor(pal.get('warning', '#f59e0b'))
        err_color = QColor(pal.get('danger', '#ef4444'))
        muted_color = QColor(pal.get('muted', '#94a3b8'))
        accent_color = QColor(pal.get('accent_alt', '#38bdf8'))

        self.table.setRowCount(len(self._rows))
        selected_row = 0 if self._rows else -1
        for idx, row in enumerate(self._rows):
            if select_backup_id and row['backup_id'] == select_backup_id:
                selected_row = idx

            date_item = QTableWidgetItem(_format_utc(row.get('created_utc', '')))
            date_item.setToolTip(f"{row.get('created_utc', '')}\nID: {row.get('backup_id', '')}")
            date_item.setData(Qt.ItemDataRole.UserRole, row['backup_id'])

            src_name = row.get('display_name') or row.get('project_id') or ''
            src_path = row.get('source_path') or ''
            src_file = Path(src_path).name if src_path else ''
            src_label = f'{src_name} — {src_file}' if (src_file and src_file.casefold() != src_name.casefold()) else src_name
            src_item = QTableWidgetItem(src_label)
            src_item.setToolTip(
                f"{src_name}\n{src_path}\n"
                f"{row.get('environment', '')} · {row.get('file_count', 0)} · {_human_size(row.get('payload_bytes', 0))}"
            )

            integrity = row.get('integrity', 'UNKNOWN')
            ver_item = QTableWidgetItem(_integrity_label(integrity))
            if integrity == 'VERIFIED':
                ver_item.setForeground(ok_color)
            elif integrity == 'CORRUPTED':
                ver_item.setForeground(err_color)
            else:
                ver_item.setForeground(muted_color)

            restore = row.get('restore_status', 'NOT_TESTED')
            rest_item = QTableWidgetItem(_restore_label(restore))
            if restore != 'NOT_TESTED':
                rest_item.setForeground(ok_color)
            else:
                rest_item.setForeground(muted_color)
            if row.get('restore_verified_utc'):
                rest_item.setToolTip(f"{_restore_label(restore)} · {_format_utc(row['restore_verified_utc'])}")

            raw_state = row.get('raw_status', 'NONE')
            raw_comp = row.get('raw_completeness', 'UNKNOWN')
            raw_item = QTableWidgetItem(_raw_status_label(raw_state, raw_comp))
            if raw_state == 'READY':
                raw_item.setForeground(warn_color if raw_comp == 'PARTIAL' else ok_color)
            elif raw_state in ('FAILED', 'QUEUED'):
                raw_item.setForeground(warn_color)
            else:
                raw_item.setForeground(muted_color)
            tip_parts = []
            if row.get('raw_profile'):
                tip_parts.append(f"TIA: {row['raw_profile']}")
            if row.get('raw_receipt_sha256'):
                tip_parts.append(f"Receipt: {str(row['raw_receipt_sha256'])[:16]}…")
            if row.get('raw_error'):
                tip_parts.append(str(row['raw_error']))
            if tip_parts:
                raw_item.setToolTip('\n'.join(tip_parts))

            prot_text = _protection_summary(row)
            prot_item = QTableWidgetItem(prot_text)
            if prot_text != '—':
                prot_item.setForeground(accent_color)
            else:
                prot_item.setForeground(muted_color)
            if row.get('note'):
                prot_item.setToolTip(str(row['note']))

            self.table.setItem(idx, 0, date_item)
            self.table.setItem(idx, 1, src_item)
            self.table.setItem(idx, 2, ver_item)
            self.table.setItem(idx, 3, rest_item)
            self.table.setItem(idx, 4, raw_item)
            self.table.setItem(idx, 5, prot_item)

        self._apply_table_filter()
        if selected_row >= 0:
            self.table.selectRow(selected_row)
        self._sync_selection()

    def selected_records(self) -> list[dict]:
        sel_model = self.table.selectionModel()
        if sel_model is None:
            rec = self.selected_record()
            return [rec] if rec else []
        idxs = sorted({idx.row() for idx in sel_model.selectedRows() if 0 <= idx.row() < len(self._rows)})
        return [self._rows[i] for i in idxs]

    def selected_record(self) -> dict | None:
        row_idx = self.table.currentRow()
        if 0 <= row_idx < len(self._rows):
            return self._rows[row_idx]
        recs = self.selected_records()
        return recs[0] if recs else None

    def _sync_selection(self) -> None:
        if self._busy:
            return
        recs = self.selected_records()
        rec = self.selected_record()
        has_row = rec is not None
        has_vault = self._configured_vault() is not None
        is_verified = bool(rec and rec.get('integrity') == 'VERIFIED')
        self.verify_button.setEnabled(has_row)
        self.export_raw_button.setEnabled(is_verified and rec.get('raw_status') != 'QUEUED')
        can_compare = len(recs) == 2 or (has_row and len(self._rows) >= 2)
        self.compare_button.setEnabled(can_compare)
        cmp_active = (len(recs) == 2)
        if bool(self.compare_button.property('active')) != cmp_active:
            self.compare_button.setProperty('active', cmp_active)
            st = self.compare_button.style()
            if st is not None:
                st.unpolish(self.compare_button)
                st.polish(self.compare_button)
        self.compare_button.setText(tr('Сравнить выбранные (2)…') if cmp_active else tr('Сравнить копии…'))
        self.pin_button.setEnabled(has_row)
        self.markers_button.setEnabled(has_row)
        self.pin_button.setText(tr('Открепить') if (rec and rec.get('pinned')) else tr('Закрепить'))
        # Archive extraction depends ONLY on archive integrity, never on RAW status!
        self.extract_button.setEnabled(is_verified)
        self.open_folder_button.setEnabled(has_row)
        self.reconcile_button.setEnabled(has_vault)
        self.retention_button.setEnabled(has_vault)
        self._update_footer_summary()

        if not rec:
            self.inspector_title.setText(tr('Сведения о копии'))
            self.inspector_sub.setText('')
            self._set_pill(self.pill_integrity, '—', 'neutral')
            self._set_pill(self.pill_raw, '—', 'neutral')
            if not self._rows:
                self.detail_label.setText(tr('Сохранённых резервных копий пока нет. Нажмите «Создать копию», чтобы сохранить закрытый проект.'))
            else:
                self.detail_label.setText(tr('Выберите копию в списке, чтобы увидеть подробности и извлечь её в новую папку.'))
            return

        name = str(rec.get('display_name') or rec.get('project_id') or '')
        self.inspector_title.setText(name)
        self.inspector_sub.setText(
            f"{_format_utc(rec.get('created_utc', ''))} · {rec.get('environment') or 'Siemens'}"
        )

        integrity = rec.get('integrity', 'UNKNOWN')
        self._set_pill(
            self.pill_integrity,
            _integrity_label(integrity),
            'ready' if integrity == 'VERIFIED' else ('error' if integrity == 'CORRUPTED' else 'neutral'),
        )
        raw_st = rec.get('raw_status', 'NONE')
        raw_comp = rec.get('raw_completeness', 'UNKNOWN')
        raw_tone = (
            'partial' if (raw_st == 'READY' and raw_comp == 'PARTIAL')
            else ('ready' if raw_st == 'READY'
                  else ('error' if raw_st == 'FAILED'
                        else ('running' if raw_st == 'QUEUED' else 'neutral')))
        )
        self._set_pill(self.pill_raw, _raw_status_label(raw_st, raw_comp), raw_tone)

        lines = [
            f"ID: {rec['backup_id']}",
            f"{tr('Файлов')}: {rec.get('file_count', 0)} · ZIP64: {_human_size(rec.get('payload_bytes', 0))}",
            f"SHA-256: {str(rec.get('payload_sha256') or '')[:20]}…",
        ]
        if rec.get('raw_status') == 'READY' and rec.get('raw_profile'):
            lines.append(f"TIA: {rec['raw_profile']}")
        elif rec.get('raw_status') == 'QUEUED' and rec.get('raw_job_id'):
            lines.append(f"{tr('В очереди RAW')}: {str(rec['raw_job_id'])[:8]}")
        prot = _protection_summary(rec)
        if prot != '—':
            lines.append(f"{tr('Защита и метки')}: {prot}")
        if rec.get('note'):
            lines.append(f"{tr('Заметка')}: {rec['note']}")
        if len(recs) == 2:
            lines.append(tr('Выбрано копий для сравнения: 2. Нажмите «Сравнить копии…» для просмотра отличий по файлам и RAW.'))
        if rec.get('raw_status') == 'FAILED' and is_verified:
            err = rec.get('raw_error') or ''
            note = tr('Ошибка RAW не влияет на целостность архива — копия проверена и доступна для извлечения.')
            lines.append(note + (f' ({err})' if err else ''))
        elif not is_verified:
            lines.append(tr('Архив повреждён и оставлен на диске для разбора. Извлечение заблокировано.'))
        self.detail_label.setText('\n'.join(lines))

    def _sync_raw_jobs_async(self) -> None:
        if not any(r.get('raw_status') == 'QUEUED' for r in self._rows):
            return
        cur_id = (self.selected_record() or {}).get('backup_id')

        def _done(updated: list):
            if updated:
                self.reload_from_catalog(select_backup_id=cur_id)

        self.tasks.start(
            lambda: backup_vault.sync_backup_raw_jobs(self.workspace),
            _done,
            lambda _err: None,
        )

    def _resolve_raw_destination(self) -> Path | None:
        if self.destination is not None:
            return self.destination
        chosen = QFileDialog.getExistingDirectory(
            self, tr('Выберите папку выгрузки RAW (библиотеки проектов)')
        )
        if not chosen:
            return None
        self.destination = Path(chosen).resolve()
        return self.destination

    def export_raw_selected(self) -> None:
        rec = self.selected_record()
        if not rec or self._busy or rec.get('integrity') != 'VERIFIED':
            return
        dest = self._resolve_raw_destination()
        if dest is None:
            return
        bid = rec['backup_id']
        self._set_busy(True, tr('Извлечение копии во временную папку и постановка RAW в очередь…'))

        def _done(res: dict):
            self._set_busy(False)
            self.reload_from_catalog(select_backup_id=bid)
            self._set_status(
                tr('Выгрузка RAW из копии поставлена в очередь (задание {job_id}). Исходный проект не читался.').format(
                    job_id=str(res.get('job_id', ''))[:8]
                )
            )
            if self._on_raw_queued:
                self._on_raw_queued(res)

        def _fail(err: str):
            self._set_busy(False)
            self.reload_from_catalog(select_backup_id=bid)
            msg = format_backup_error(err)
            self._set_status(msg)
            QMessageBox.warning(self, tr('Выгрузка RAW из копии'), msg)

        self.tasks.start(
            lambda: backup_vault.queue_backup_raw_export(
                self.workspace,
                bid,
                dest,
                tia_mode=self.tia_mode,
                record_failure=True,
                on_progress=self._make_progress_cb(),
            ),
            _done,
            _fail,
        )

    def compare_selected(self) -> None:
        if self._busy or len(self._rows) < 2:
            return
        recs = self.selected_records()
        if len(recs) == 2:
            ordered = sorted(recs, key=lambda r: (str(r.get('created_utc') or ''), str(r.get('backup_id') or '')))
            before_id, after_id = ordered[0]['backup_id'], ordered[1]['backup_id']
        else:
            cur = self.selected_record() or self._rows[0]
            after_rec = cur
            same_proj = [r for r in self._rows if r['project_id'] == cur['project_id'] and r['backup_id'] != cur['backup_id']]
            parent_id = cur.get('parent_backup_id')
            parent_match = next((r for r in same_proj if r['backup_id'] == parent_id), None)
            if parent_match is not None:
                before_rec = parent_match
            elif same_proj:
                earlier = [
                    r for r in same_proj
                    if (str(r.get('created_utc') or ''), r['backup_id']) < (str(cur.get('created_utc') or ''), cur['backup_id'])
                ]
                before_rec = earlier[0] if earlier else same_proj[0]
            else:
                other = next((r for r in self._rows if r['backup_id'] != cur['backup_id']), None)
                if other is None:
                    return
                before_rec = other
            # Always normalize chronologically so before_combo <= after_combo!
            ordered = sorted([before_rec, after_rec], key=lambda r: (str(r.get('created_utc') or ''), str(r.get('backup_id') or '')))
            before_id, after_id = ordered[0]['backup_id'], ordered[1]['backup_id']

        dlg = BackupComparisonDialog(
            self.workspace,
            before_id,
            after_id,
            backups=self._rows,
            library_root=self.destination,
            destination=self.destination,
            on_queue_raw=self._on_raw_queued,
            parent=self,
            tasks=self.tasks,
        )
        dlg.exec()
        self.reload_from_catalog(select_backup_id=after_id)

    def _ensure_vault(self) -> Path | None:
        vault = self._configured_vault()
        if vault is not None:
            return vault
        return self.choose_vault_folder()

    def choose_vault_folder(self) -> Path | None:
        current = str(self._configured_vault() or '')
        chosen = QFileDialog.getExistingDirectory(
            self, tr('Выберите папку хранилища резервных копий проектов'), current
        )
        if not chosen:
            return None
        try:
            set_plc_backup_vault(self.workspace, chosen)
        except (OSError, ValueError) as exc:
            msg = format_backup_error(str(exc))
            self._set_status(msg)
            QMessageBox.warning(self, tr('Хранилище резервных копий'), msg)
            return None
        self._refresh_vault_label()
        self.reconcile_now()
        return self._configured_vault()

    def open_policy_dialog(self) -> None:
        dlg = BackupPolicyDialog(self.workspace, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._set_status(tr('Правила автобэкапа и хранения сохранены.'))
            parent = self.parentWidget()
            if parent is not None and hasattr(parent, '_sync_auto_backup_timer'):
                parent._sync_auto_backup_timer()

    def open_retention_preview(self) -> None:
        vault = self._configured_vault()
        if vault is None or self._busy:
            return
        dlg = RetentionPreviewDialog(self.workspace, vault, parent=self, tasks=self.tasks)
        dlg.exec()
        if dlg.deleted_any:
            self.reload_from_catalog()

    def toggle_pin_selected(self) -> None:
        rec = self.selected_record()
        if not rec or self._busy:
            return
        bid = rec['backup_id']
        new_pin = not bool(rec.get('pinned'))
        self._set_busy(True, tr('Обновление закрепления копии…'))

        def _done(_res: dict):
            self._set_busy(False)
            self.reload_from_catalog(select_backup_id=bid)
            self._set_status(
                tr('Копия закреплена и защищена от автоматической очистки.')
                if new_pin else tr('Закрепление копии снято.')
            )

        def _fail(err: str):
            self._set_busy(False)
            self._set_status(format_backup_error(err))

        self.tasks.start(
            lambda: backup_vault.set_backup_flags(self.workspace, bid, pinned=new_pin),
            _done,
            _fail,
        )

    def edit_markers_selected(self) -> None:
        rec = self.selected_record()
        if not rec or self._busy:
            return
        bid = rec['backup_id']
        dlg = BackupMarkersDialog(rec, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        self._set_busy(True, tr('Сохранение меток и заметки…'))

        def _done(_res: dict):
            self._set_busy(False)
            self.reload_from_catalog(select_backup_id=bid)
            self._set_status(tr('Метки и заметка резервной копии сохранены.'))

        def _fail(err: str):
            self._set_busy(False)
            self._set_status(format_backup_error(err))

        self.tasks.start(
            lambda: backup_vault.set_backup_flags(self.workspace, bid, **vals),
            _done,
            _fail,
        )

    def reconcile_now(self) -> None:
        vault = self._configured_vault()
        if vault is None or self._busy:
            return
        self._set_busy(True, tr('Сверка хранилища резервных копий…'))

        def _done(res: dict):
            self._set_busy(False)
            self.reload_from_catalog()
            parts = []
            if res.get('imported'):
                parts.append(tr('Импортировано копий: {count}').format(count=res['imported']))
            if res.get('corrupted'):
                parts.append(tr('Повреждённых копий: {count}').format(count=res['corrupted']))
            if res.get('incomplete_staging'):
                parts.append(tr('Обнаружены незавершённые черновики публикации: {count}').format(
                    count=len(res['incomplete_staging'])
                ))
            if res.get('journal_status') == 'JOURNAL_LOST':
                parts.append(tr('Журнал меток утрачен — очистка заблокирована.'))
            if not parts:
                parts.append(tr('Хранилище сверено с локальным каталогом.'))
            self._set_status(' · '.join(parts))

        def _fail(err: str):
            self._set_busy(False)
            self._set_status(format_backup_error(err))

        self.tasks.start(
            lambda: (backup_vault.sync_backup_raw_jobs(self.workspace), backup_vault.reconcile_vault(self.workspace, vault))[1],
            _done,
            _fail,
        )

    def create_backup_clicked(self) -> None:
        if self._busy:
            return
        vault = self._ensure_vault()
        if vault is None:
            return

        src_path = ''
        display_name = None
        if self.initial_project and self.initial_project.get('path'):
            src_path = str(self.initial_project['path'])
            display_name = self.initial_project.get('display_name') or self.initial_project.get('name')
        else:
            chosen, _ = QFileDialog.getOpenFileName(
                self,
                tr('Выберите файл проекта для резервного копирования'),
                '',
                'Siemens Projects (*.s7p *.ap13 *.ap14 *.ap15 *.ap16 *.ap17 *.ap18 *.ap19 *.ap20 *.zap13 *.zap14 *.zap15 *.zap16 *.zap17 *.zap18 *.zap19 *.zap20 *.hmi)',
            )
            if not chosen:
                return
            src_path = chosen

        mode = 'copy_only'
        try:
            mode = str(load_settings(self.workspace).plc_backup_policy.get('backup_mode', 'copy_only'))
        except (OSError, ValueError):
            mode = 'copy_only'
        self._set_busy(True, tr('Создание и проверка архива ZIP64…'))

        def _done(res: dict):
            self._set_busy(False)
            self.reload_from_catalog(select_backup_id=res.get('backup_id'))
            if res.get('status') == 'NO_CHANGES':
                self._set_status(tr('Изменений не обнаружено — актуальная копия уже сохранена.'))
            elif res.get('raw_job_id') and res.get('raw_status') == 'QUEUED':
                self._set_status(
                    tr('Резервная копия создана и проверена; выгрузка RAW из архива поставлена в очередь ({job_id}).').format(
                        job_id=str(res['raw_job_id'])[:8]
                    )
                )
                if self._on_raw_queued:
                    self._on_raw_queued(res)
            elif res.get('raw_queue_error'):
                self._set_status(
                    tr('Резервная копия создана и проверена, но постановка RAW в очередь не удалась: {error}').format(
                        error=format_backup_error(res['raw_queue_error'])
                    )
                )
            else:
                self._set_status(tr('Резервная копия создана и проверена (ZIP64, SHA-256).'))

        def _fail(err: str):
            self._set_busy(False)
            msg = format_backup_error(err)
            self._set_status(msg)
            QMessageBox.warning(self, tr('Создание резервной копии'), msg)

        self.tasks.start(
            lambda: backup_vault.create_backup_with_mode(
                self.workspace,
                vault,
                src_path,
                display_name=display_name,
                source_origin='manual_1click',
                mode=mode,
                destination=self.destination,
                tia_mode=self.tia_mode,
                on_progress=self._make_progress_cb(),
            ),
            _done,
            _fail,
        )

    def verify_selected(self) -> None:
        rec = self.selected_record()
        if not rec or self._busy:
            return
        bid = rec['backup_id']
        self._set_busy(True, tr('Проверка контрольных сумм архива…'))

        def _done(res: dict):
            self._set_busy(False)
            self.reload_from_catalog(select_backup_id=bid)
            if res.get('ok'):
                self._set_status(tr('Проверка завершена: архив и все файлы соответствуют манифесту.'))
            else:
                msg = tr('Обнаружено повреждение архива: {error}').format(error=res.get('error', ''))
                self._set_status(msg)
                QMessageBox.warning(self, tr('Проверка резервной копии'), msg)

        def _fail(err: str):
            self._set_busy(False)
            self._set_status(format_backup_error(err))

        self.tasks.start(lambda: backup_vault.verify_and_update_backup(self.workspace, bid), _done, _fail)

    def extract_selected(self) -> None:
        rec = self.selected_record()
        if not rec or self._busy or rec.get('integrity') != 'VERIFIED':
            return
        chosen = QFileDialog.getExistingDirectory(self, tr('Выберите новую пустую папку для извлечения копии'))
        if not chosen:
            return

        target = Path(chosen)
        if target.exists() and any(target.iterdir()):
            suggested = target / f"{rec.get('display_name') or rec['project_id']}_{rec['backup_id']}"
            answer = QMessageBox.question(
                self,
                tr('Извлечение резервной копии'),
                tr('Выбранная папка не пуста. Извлечь копию в новую подпапку?\n{path}').format(path=str(suggested)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            target = suggested

        snap_dir = Path(rec['snapshot_dir'])
        bid = rec['backup_id']
        self._set_busy(True, tr('Проверка и извлечение архива в новую папку…'))

        def _done(res: dict):
            self._set_busy(False)
            self.reload_from_catalog(select_backup_id=bid)
            self._set_status(
                tr('Копия извлечена и проверена по SHA-256 ({count} файлов): {path}').format(
                    count=res.get('extracted_files', 0),
                    path=res.get('target_dir', ''),
                )
            )

        def _fail(err: str):
            self._set_busy(False)
            msg = format_backup_error(err)
            self._set_status(msg)
            QMessageBox.warning(self, tr('Извлечение резервной копии'), msg)

        self.tasks.start(
            lambda: backup_vault.extract_backup(
                snap_dir, target, workspace=self.workspace, on_progress=self._make_progress_cb()
            ),
            _done,
            _fail,
        )

    def open_selected_folder(self) -> None:
        rec = self.selected_record()
        if not rec:
            return
        folder = Path(rec['snapshot_dir'])
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        else:
            self._set_status(tr('Папка архива не найдена на диске.'))
