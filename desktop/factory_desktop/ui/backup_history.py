"""Stage B1–B2 GUI dialogs: PLC project backup history, pinning/baselines, policy, and previewed retention."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from coordinator import backup_vault
from coordinator.settings import load_settings, set_plc_backup_policy, set_plc_backup_vault
from factory_desktop.i18n import tr
from factory_desktop.ui.motion import MotionButton
from factory_desktop.ui.theme import palette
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


def _raw_status_label(value: str) -> str:
    return {
        'NONE': tr('Нет RAW'),
        'QUEUED': tr('В очереди RAW'),
        'READY': tr('RAW готов'),
        'FAILED': tr('Ошибка RAW'),
    }.get(value, tr('Нет RAW'))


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


class ProjectBackupHistoryDialog(QDialog):
    """Show local PLC project backup history, verification results, markers, retention, and safe extraction."""

    def __init__(self, workspace: str | Path, *, parent=None, initial_project: dict | None = None, tasks: Tasks | None = None):
        super().__init__(parent)
        self.workspace = Path(workspace).resolve()
        self.initial_project = dict(initial_project) if initial_project else None
        self._own_tasks = tasks is None
        self.tasks = tasks if tasks is not None else Tasks(self)
        self._busy = False
        self._rows: list[dict] = []

        self.setObjectName('backupHistoryDialog')
        self.setWindowTitle(tr('История резервных копий проектов'))
        self.setMinimumSize(920, 540)
        self.resize(1040, 600)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Vault bar
        vault_bar = QFrame()
        vault_bar.setObjectName('kitStorageBar')
        vlayout = QHBoxLayout(vault_bar)
        vlayout.setContentsMargins(10, 8, 10, 8)
        vlayout.setSpacing(8)
        vault_caption = QLabel(tr('Хранилище копий:'))
        vault_caption.setObjectName('muted')
        vlayout.addWidget(vault_caption)
        self.vault_path_label = QLabel()
        self.vault_path_label.setObjectName('kitStoragePath')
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
        root.addWidget(vault_bar)

        # Status / feedback strip
        self.status_label = QLabel()
        self.status_label.setObjectName('notice')
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        root.addWidget(self.status_label)

        # History table (columns 0..4 match B1 contract; column 5 adds B2 protection/baseline badges)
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
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._sync_selection)
        root.addWidget(self.table, 1)

        # Selected snapshot details
        self.detail_frame = QFrame()
        self.detail_frame.setObjectName('card')
        dlayout = QVBoxLayout(self.detail_frame)
        dlayout.setContentsMargins(12, 8, 12, 8)
        dlayout.setSpacing(4)
        self.detail_label = QLabel(tr('Выберите копию в списке, чтобы увидеть подробности и извлечь её в новую папку.'))
        self.detail_label.setObjectName('muted')
        self.detail_label.setWordWrap(True)
        dlayout.addWidget(self.detail_label)
        root.addWidget(self.detail_frame)

        # Action bar
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.create_button = MotionButton(tr('Создать копию'))
        self.create_button.clicked.connect(self.create_backup_clicked)
        actions.addWidget(self.create_button)

        self.verify_button = MotionButton(tr('Проверить копию'))
        self.verify_button.clicked.connect(self.verify_selected)
        actions.addWidget(self.verify_button)

        self.pin_button = MotionButton(tr('Закрепить'))
        self.pin_button.clicked.connect(self.toggle_pin_selected)
        actions.addWidget(self.pin_button)

        self.markers_button = MotionButton(tr('Эталон и заметка…'))
        self.markers_button.clicked.connect(self.edit_markers_selected)
        actions.addWidget(self.markers_button)

        self.extract_button = MotionButton(tr('Извлечь в новую папку…'))
        self.extract_button.setObjectName('primaryButton')
        self.extract_button.clicked.connect(self.extract_selected)
        actions.addWidget(self.extract_button)

        self.open_folder_button = MotionButton(tr('Открыть папку архива'))
        self.open_folder_button.clicked.connect(self.open_selected_folder)
        actions.addWidget(self.open_folder_button)

        actions.addStretch()
        self.close_button = MotionButton(tr('Закрыть'))
        self.close_button.clicked.connect(self.accept)
        actions.addWidget(self.close_button)
        root.addLayout(actions)

        self._refresh_vault_label()
        self.reload_from_catalog()

    def closeEvent(self, event):
        if self._own_tasks:
            self.tasks.shutdown()
        super().closeEvent(event)

    def _theme_palette(self) -> dict:
        theme = getattr(self.parentWidget().window(), 'theme', 'dark') if self.parentWidget() else 'dark'
        return palette(theme)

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

    def _set_busy(self, busy: bool, message: str = '') -> None:
        self._busy = bool(busy)
        for btn in (
            self.choose_vault_button,
            self.reconcile_button,
            self.policy_button,
            self.retention_button,
            self.create_button,
            self.verify_button,
            self.pin_button,
            self.markers_button,
            self.extract_button,
            self.open_folder_button,
        ):
            btn.setEnabled(not self._busy)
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
            raw_item = QTableWidgetItem(_raw_status_label(raw_state))
            if raw_state == 'READY':
                raw_item.setForeground(ok_color)
            elif raw_state in ('FAILED', 'QUEUED'):
                raw_item.setForeground(warn_color)
            else:
                raw_item.setForeground(muted_color)
            if row.get('raw_error'):
                raw_item.setToolTip(str(row['raw_error']))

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

        if selected_row >= 0:
            self.table.selectRow(selected_row)
        self._sync_selection()

    def selected_record(self) -> dict | None:
        row_idx = self.table.currentRow()
        if 0 <= row_idx < len(self._rows):
            return self._rows[row_idx]
        return None

    def _sync_selection(self) -> None:
        if self._busy:
            return
        rec = self.selected_record()
        has_row = rec is not None
        has_vault = self._configured_vault() is not None
        is_verified = bool(rec and rec.get('integrity') == 'VERIFIED')
        self.verify_button.setEnabled(has_row)
        self.pin_button.setEnabled(has_row)
        self.markers_button.setEnabled(has_row)
        self.pin_button.setText(tr('Открепить') if (rec and rec.get('pinned')) else tr('Закрепить'))
        # Archive extraction depends ONLY on archive integrity, never on RAW status!
        self.extract_button.setEnabled(is_verified)
        self.open_folder_button.setEnabled(has_row)
        self.reconcile_button.setEnabled(has_vault)
        self.retention_button.setEnabled(has_vault)

        if not rec:
            if not self._rows:
                self.detail_label.setText(tr('Сохранённых резервных копий пока нет. Нажмите «Создать копию», чтобы сохранить закрытый проект.'))
            else:
                self.detail_label.setText(tr('Выберите копию в списке, чтобы увидеть подробности и извлечь её в новую папку.'))
            return

        parts = [
            f"ID: {rec['backup_id']}",
            f"{tr('Файлов')}: {rec.get('file_count', 0)}",
            f"ZIP64: {_human_size(rec.get('payload_bytes', 0))}",
            f"SHA-256: {str(rec.get('payload_sha256') or '')[:16]}…",
        ]
        summary = ' · '.join(parts)
        if rec.get('note'):
            summary += f"\n{tr('Заметка')}: {rec['note']}"
        if rec.get('raw_status') == 'FAILED' and is_verified:
            err = rec.get('raw_error') or ''
            note = tr('Ошибка RAW не влияет на целостность архива — копия проверена и доступна для извлечения.')
            summary += f'\n{note}' + (f' ({err})' if err else '')
        elif not is_verified:
            summary += '\n' + tr('Архив повреждён и оставлен на диске для разбора. Извлечение заблокировано.')
        self.detail_label.setText(summary)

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

        self.tasks.start(lambda: backup_vault.reconcile_vault(self.workspace, vault), _done, _fail)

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

        self._set_busy(True, tr('Создание и проверка архива ZIP64…'))

        def _done(res: dict):
            self._set_busy(False)
            self.reload_from_catalog(select_backup_id=res.get('backup_id'))
            if res.get('status') == 'NO_CHANGES':
                self._set_status(tr('Изменений не обнаружено — актуальная копия уже сохранена.'))
            else:
                self._set_status(tr('Резервная копия создана и проверена (ZIP64, SHA-256).'))

        def _fail(err: str):
            self._set_busy(False)
            msg = format_backup_error(err)
            self._set_status(msg)
            QMessageBox.warning(self, tr('Создание резервной копии'), msg)

        self.tasks.start(
            lambda: backup_vault.create_backup(
                self.workspace, vault, src_path, display_name=display_name, source_origin='manual_1click'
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
            lambda: backup_vault.extract_backup(snap_dir, target, workspace=self.workspace),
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
