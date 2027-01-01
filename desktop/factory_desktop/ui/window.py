"""Factory Exporter Desktop: independent read-only engineering data manager."""
import json, os, sys, time
from enum import IntEnum
from pathlib import Path
from datetime import datetime,timezone
from PySide6.QtCore import Qt,QTimer,Signal,Slot,QUrl,QItemSelectionModel,QPropertyAnimation,QEasingCurve,QFileSystemWatcher,QSignalBlocker,QSize
from PySide6.QtWidgets import (QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,QPushButton,QStackedWidget,QFrame,
    QTableView,QLineEdit,QComboBox,QSplitter,QPlainTextEdit,QHeaderView,QAbstractItemView,QProgressBar,QCheckBox,QTreeView,QMessageBox,QFileDialog,QInputDialog,QTabBar,QGraphicsOpacityEffect,QToolButton,QMenu,QDialog,QButtonGroup,QListWidget,QScrollArea,QSizePolicy)
from PySide6.QtGui import QStandardItemModel,QStandardItem,QGuiApplication,QDesktopServices,QActionGroup
from factory_desktop.ui.tables import RecordModel,FilterProxy,natural_key
from factory_desktop.ui.details import show_text,ProjectDialog,json_text
from factory_desktop.ui.motion import MotionButton, MotionToolButton
from factory_desktop.ui.jobs_progress import CompactLabel
from factory_desktop.ui.sources_v05 import SIEMENS_PROJECT_FILE_FILTER, SourceManagementMixin
from factory_desktop.ui.jobs_v01 import JobsMixin
from factory_desktop.ui.source_picker import SourcePicker
from factory_desktop.ui.projects import (ProjectModel, ProjectProxy, ProjectView, ProjectDelegate,
                                        ProjectHeader, is_integrated_starter, project_rows, ENVIRONMENTS,
                                        READINESS_FILTERS)
from factory_desktop.ui.project_dialogs import NotReadyProjectsDialog, ProjectInspector
from factory_desktop.ui import theme_reveal
from factory_desktop.ui.theme import hud_theme, palette, stylesheet
from factory_desktop.ui.theme_icons import theme_icon
from factory_desktop.workers.tasks import Tasks
from factory_desktop.version import VERSION
from factory_desktop.i18n import (
    LANGUAGE_NAMES,
    LANGUAGE_SHORT,
    SUPPORTED_LANGUAGES,
    current_language,
    install_qt_i18n,
    normalize_language,
    qt_escape_mnemonic,
    retranslate_widget_tree,
    set_language as set_ui_language,
    tr,
)
from coordinator.contracts import ACTIVE

from factory_desktop.paths import APPLICATION_ROOT as APP_ROOT, default_workspace
DEFAULT_WORKSPACE=default_workspace()
PROJECT_COLUMNS=[('Название','name'),('Готовность','readiness'),('Формат','format'),('Версия','version'),('Проектный путь','path'),('Машина','machine'),('Исходник','source_state'),('Что требуется','issues'),('RAW refs','raw_count'),('Последняя проверка','last_check')]
JOB_COLUMNS=[('Машина / проект','name'),('Состояние','status'),('Этап','queue_stage'),
             ('Всего','queue_total'),('Успешно','queue_success'),('Ошибки','queue_errors'),
             ('Пропущено','queue_skipped'),('Осталось','queue_remaining')]
JOB_COLUMN_TIPS = {
    'name': 'Номер машины, номер НС при наличии и название исходного проекта.',
    'status': 'Состояние задания целиком. Подробности ошибки доступны в диагностике.',
    'queue_stage': 'Текущий шаг выгрузки.',
    'queue_total': 'Для STEP 7 Classic: сколько блоков найдено в проекте.',
    'queue_success': 'Для STEP 7 Classic: сколько блоков получено в виде исходников AWL.',
    'queue_errors': 'Блоки, по которым итоговый отчёт STEP 7 зафиксировал сбой. Могут входить в «Осталось». Тире означает, что итоговый счётчик неизвестен.',
    'queue_skipped': 'Для STEP 7 Classic: блоки без AWL, для которых известна причина, включая защиту.',
    'queue_remaining': 'Для STEP 7 Classic: блоки, по которым ещё нет итогового результата. Ноль означает, что необработанных блоков по данным инвентаризации нет.',
}

class ShellSection(IntEnum):
    """Stable navigation IDs for callers of nav.setCurrentRow()."""

    PROJECTS = 0
    JOBS = 1
    CATALOGUE = 2
    SETTINGS = 3
    INDEX = 4
    TRANSFER = 5
    DIAGNOSTICS = 6


class SettingsSection(IntEnum):
    """Positions in the settings list and its matching content stack."""

    GENERAL = 0
    SOURCES = 1
    ENVIRONMENT = 2
    BACKUP = 3
    LOG = 4
    CHECKS = 5


SETTINGS_SECTIONS = (
    ('Общие и вид', 'Выберите оформление и параметры выгрузки или откройте рабочую папку.'),
    ('Каталоги и источники', 'Укажите, где искать исходные проекты и сохранять результаты выгрузки.'),
    ('Среда Siemens и ОЗУ', 'Проверьте доступность сред Siemens и объём свободной памяти.'),
    ('Резервные копии', 'Сохраните очередь и результаты или подключите уже сохранённые пакеты.'),
    ('Журнал и диагностика', 'Просмотрите ошибки и события приложения.'),
    ('Проверка результатов', 'Сверьте выбранный проект и RAW по привязке, принадлежности, SHA-256 и свидетельствам.'),
)

THEME_LABELS = {'dark': 'Тёмная', 'light': 'Светлая', 'hybrid': 'Контрастная'}
LOW_MEMORY_POLICY_LABELS = {
    'ask': 'Спрашивать каждый раз',
    'continue': 'Всегда продолжать без предупреждения',
    'pause': 'Всегда приостанавливать / отменять',
}


class SidebarNavigation(QWidget):
    """Show grouped buttons while keeping their logical IDs independent of layout."""

    currentRowChanged = Signal(int)
    labels = {
        ShellSection.PROJECTS: 'Проекты',
        ShellSection.JOBS: 'Очередь выгрузки',
        ShellSection.CATALOGUE: 'Библиотека проектов',
        ShellSection.SETTINGS: 'Настройки и среда',
        ShellSection.INDEX: 'Поисковый индекс',
        ShellSection.TRANSFER: 'Перенос (ZIP)',
        ShellSection.DIAGNOSTICS: 'Диагностика ПЛК',
    }

    def __init__(self):
        super().__init__()
        self.setObjectName('shellNavigation')
        self.group = QButtonGroup(self)
        self.group.idClicked.connect(self.currentRowChanged.emit)
        self.buttons = {}
        self.badges = {}
        self._badge_counts = {}
        self._headings = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self._add_group(layout, 'Выгрузка', (ShellSection.PROJECTS, ShellSection.JOBS))
        self._add_group(layout, 'Инженерная библиотека',
                        (ShellSection.CATALOGUE, ShellSection.INDEX, ShellSection.TRANSFER, ShellSection.DIAGNOSTICS))
        layout.addStretch()
        self._add_group(layout, 'Система', (ShellSection.SETTINGS,))

    def _add_group(self, layout, title, sections):
        """Create one visible group with focusable buttons and optional count pills."""
        heading = QLabel(tr(title).upper())
        heading.setObjectName('shellGroup')
        self._headings.append((heading, title))
        layout.addWidget(heading)
        for section in sections:
            control = MotionButton(qt_escape_mnemonic(tr(self.labels[section])))
            control.setObjectName('shellNavButton')
            control.setCheckable(True)
            control.setFixedHeight(34)
            self.group.addButton(control, section)
            self.buttons[section] = control
            layout.addWidget(control)
            if section in (ShellSection.PROJECTS, ShellSection.JOBS, ShellSection.CATALOGUE):
                badge_row = QHBoxLayout(control)
                badge_row.setContentsMargins(0, 0, 8, 0)
                badge_row.addStretch()
                badge = QLabel()
                badge.setObjectName('shellNavBadge')
                badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                badge_row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
                self.badges[section] = badge
                self.set_badge(section, 0)

    def retranslate(self):
        """Refresh visible group headings, button captions and badge tooltips for the active language."""
        for heading, title in self._headings:
            heading.setText(tr(title).upper())
        for section, control in self.buttons.items():
            control.setText(qt_escape_mnemonic(tr(self.labels[section])))
            if section in self._badge_counts:
                self.set_badge(section, self._badge_counts[section])

    def set_badge(self, section, count):
        """Set the full count in the tooltip and keep the visual badge compact."""
        self._badge_counts[section] = count
        badge = self.badges[section]
        badge.setText(str(count) if count < 1000 else '999+')
        label = tr(self.labels[section])
        self.buttons[section].setAccessibleName(f'{label} · {count}')
        self.buttons[section].setToolTip(f'{label} · {count}')
        badge.setVisible(bool(count) or section != ShellSection.JOBS)

    def setCurrentRow(self, row):
        """Select a logical navigation ID and dispatch the same route as a click."""
        control = self.buttons.get(row)
        if control is not None and not control.isChecked():
            control.setChecked(True)
            self.currentRowChanged.emit(row)

    def currentRow(self):
        """Return the checked navigation ID, or -1 before initial selection."""
        return self.group.checkedId()


def button(text,callback):
    b=MotionButton(text); b.clicked.connect(callback); return b

def combo(values=None):
    c=QComboBox(); c.setMinimumWidth(115)
    if values:c.addItems(values)
    return c

def table(columns):
    view=QTableView(); model=RecordModel(columns); proxy=FilterProxy(); proxy.setSourceModel(model); view.setModel(proxy)
    view.setSortingEnabled(True); view.sortByColumn(0,Qt.SortOrder.AscendingOrder)
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows); view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    view.setAlternatingRowColors(True); view.setWordWrap(False); view.setShowGrid(False)
    view.verticalHeader().hide(); view.verticalHeader().setDefaultSectionSize(31)
    view.horizontalHeader().setStretchLastSection(True); view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    for i in range(len(columns)): view.setColumnWidth(i,170 if i==0 else 125)
    return view,model,proxy

_SCOPE_BY_PARTS = {
    (True, False, False): 'plc_only',
    (False, True, False): 'starter_only',
    (False, False, True): 'winccflex_only',
    (True, True, False): 'plc_and_starter',
    (True, False, True): 'plc_and_winccflex',
    (False, True, True): 'starter_and_winccflex',
    (True, True, True): 'plc_and_starter_and_winccflex',
}
_PARTS_BY_SCOPE = {scope: parts for parts, scope in _SCOPE_BY_PARTS.items()}


class ScopeSelector(QFrame):
    """Segmented ПЛК / Приводы / HMI toggle bar with combo-compatible scope API."""

    currentIndexChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('scopeSelector')
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self._options = []
        self._index = -1
        self._available = (False, False, False)
        self.buttons = {}
        self._chip_labels = {
            'plc': ('ПЛК', 'ПЛК (STEP 7 Classic)'),
            'starter': ('Приводы', 'Приводы (Siemens STARTER)'),
            'winccflex': ('HMI', 'Панели HMI (WinCC flexible 2008)'),
        }
        for key, (label, tip) in self._chip_labels.items():
            chip = QPushButton(tr(label))
            chip.setObjectName('scopeChip')
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(tr(tip))
            chip.clicked.connect(lambda _checked=False, k=key: self._on_chip_clicked(k))
            self.buttons[key] = chip
            row.addWidget(chip)

    def retranslate(self):
        for key, (label, _tip) in self._chip_labels.items():
            self.buttons[key].setText(tr(label))
        self._sync_chips()

    def clear(self):
        self._options = []
        self._index = -1

    def addItem(self, label, value):
        self._options.append((str(label), value))
        if self._index < 0:
            self._index = 0
            self._sync_chips()

    def count(self):
        return len(self._options)

    def itemData(self, index):
        if 0 <= index < len(self._options):
            return self._options[index][1]
        return None

    def findData(self, value):
        for idx, (_label, data) in enumerate(self._options):
            if data == value:
                return idx
        return -1

    def currentIndex(self):
        return self._index

    def currentData(self):
        return self.itemData(self._index)

    def currentText(self):
        if 0 <= self._index < len(self._options):
            return self._options[self._index][0]
        return ''

    def setCurrentIndex(self, index):
        if not (0 <= index < len(self._options)):
            return
        changed = index != self._index
        self._index = index
        self._sync_chips()
        if changed and not self.signalsBlocked():
            self.currentIndexChanged.emit(index)

    def set_available(self, plc, starter, winccflex):
        self._available = (bool(plc), bool(starter), bool(winccflex))
        self._sync_chips()

    def _sync_chips(self):
        keys = ('plc', 'starter', 'winccflex')
        names = {
            'plc': 'ПЛК (STEP 7 Classic)',
            'starter': 'приводов STARTER',
            'winccflex': 'панелей WinCC flexible',
        }
        scope = self.currentData()
        parts = _PARTS_BY_SCOPE.get(scope, (False, False, False))
        # When disabled (single or no selectable component), show only what exists.
        display_parts = self._available if not self.isEnabled() else tuple(
            bool(want and avail) for want, avail in zip(parts, self._available)
        )
        if self.isEnabled() and not any(display_parts) and any(self._available):
            display_parts = self._available
        for idx, key in enumerate(keys):
            btn = self.buttons[key]
            avail = self._available[idx]
            btn.setEnabled(self.isEnabled() and avail)
            blocked = btn.blockSignals(True)
            btn.setChecked(bool(display_parts[idx]))
            btn.blockSignals(blocked)
            if not avail:
                btn.setToolTip(tr(f'В выбранных проектах нет {names[key]}'))
            elif display_parts[idx]:
                btn.setToolTip(tr(f'Включено в выгрузку: {names[key]}. Нажмите, чтобы исключить.'))
            else:
                btn.setToolTip(tr(f'Исключено из выгрузки: {names[key]}. Нажмите, чтобы включить.'))

    def setEnabled(self, enabled):
        super().setEnabled(enabled)
        self._sync_chips()

    def _on_chip_clicked(self, key):
        keys = ('plc', 'starter', 'winccflex')
        state = tuple(
            bool(self.buttons[k].isChecked() and self._available[i])
            for i, k in enumerate(keys)
        )
        if not any(state):
            # Keep at least one available component selected.
            btn = self.buttons[key]
            blocked = btn.blockSignals(True)
            btn.setChecked(True)
            btn.blockSignals(blocked)
            return
        target = _SCOPE_BY_PARTS.get(state)
        idx = self.findData(target)
        if idx >= 0:
            self.setCurrentIndex(idx)
        else:
            self._sync_chips()


class _PageVeil(QWidget):
    """Lightweight page fade overlay avoiding expensive QGraphicsOpacityEffect subtree grabs."""
    def __init__(self, parent):
        super().__init__(parent)
        self._alpha = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        from factory_desktop.ui.frame_motion import FrameAnimation
        self.animation = FrameAnimation(self)
        self.animation.setDuration(130)
        self.animation.setStartValue(0.26)
        self.animation.setEndValue(0.0)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self._step)
        self.animation.finished.connect(self.hide)
        self.hide()

    def _step(self, value):
        self._alpha = float(value)
        self.update()

    def play(self):
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.animation.start()

    def stop(self):
        self.animation.stop()
        self.hide()

    def paintEvent(self, event):
        if self._alpha <= 0.005:
            return
        from PySide6.QtGui import QColor, QPainter
        color = QColor(palette(getattr(self.window(), 'theme', 'dark'))['bg'])
        color.setAlphaF(self._alpha)
        painter = QPainter(self)
        painter.fillRect(event.rect(), color)


class ExportProgressBar(QProgressBar):
    def __init__(self):
        super().__init__()
        self.fill_animation = QPropertyAnimation(self, b'value', self)
        self.fill_animation.setDuration(240)
        self.fill_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    def show_progress(self, value):
        from factory_desktop.ui.motion import motion_enabled
        if (self.fill_animation.state() == QPropertyAnimation.State.Running
                and self.fill_animation.endValue() == value and self.isVisible()):
            return
        self.fill_animation.stop()
        if motion_enabled() and self.isVisible() and 0 <= self.value() < value < self.maximum():
            self.fill_animation.setStartValue(self.value())
            self.fill_animation.setEndValue(value)
            self.fill_animation.start()
        else:
            self.setValue(value)

    def show_busy(self):
        self.fill_animation.stop()
        self.setRange(0, 0)


class MainWindow(SourceManagementMixin,JobsMixin,QMainWindow):
    snapshot_applied=Signal(object)
    project_scan_event=Signal(object)
    backup_progress_event=Signal(object)
    language_changed=Signal(str)
    def __init__(self,workspace=None,auto_load=True):
        super().__init__(); self.workspace=Path(workspace or default_workspace()).resolve(); self.automatic_reads=auto_load; self.snapshot={}; self.snapshot_generation=0; self.loading=False; self.progress_loading=False
        self._progress_snapshot=None;self._progress_observed=0;self._legacy_progress=[];self._legacy_read=0
        self._history_job_id=None
        self._queue_badge_rows = None
        self._classic_history_refs=None
        self._classic_history_dirty=False
        self._live_stop_pending=False
        self._backup_running=False
        self._backup_cancel_event=None
        self._backup_last_emit=0.0
        self.tasks=Tasks(self); self._close_pending=False; self.tasks.idle.connect(self._finish_close); self.verifications=[]; self.dialogs=[]; self.local_log=[]; self.local_jobs=[]; self.live_jobs=[]
        from factory_desktop.services.project_browser import load_browser_config
        self.browser_config_error=None
        try:self.browser_config=load_browser_config(self.workspace)
        except (OSError,ValueError) as e:self.browser_config={'sources':[],'destination':'','mode':'local'};self.browser_config_error=str(e)
        self.local_catalog=False
        self._filesystem_snapshot={};self._classic_raw_rows=None;self._classic_refreshing=False;self._classic_error=None
        if self.browser_config.get('mode') == 'local':
            from factory_desktop.services.classic_catalog import saved_catalog
            try:
                self._classic_raw_rows = saved_catalog(self.workspace)
            except (OSError, ValueError) as error:
                self._classic_error = str(error)
        self._browser_revision=0;self._refresh_pending=False;self._pending_refresh_sources=None
        self._project_scan_generation=0;self._project_scan_active=None;self._project_scan_task=None
        self._environment_capabilities=None
        self.setWindowTitle('Factory Exporter — v'+VERSION); self.resize(1480,920); self.setMinimumSize(980,680)
        self.settings_path=self.workspace/'config'/'desktop_settings.json'
        try:self.settings=json.loads(self.settings_path.read_text(encoding='utf-8-sig'))
        except (OSError,ValueError):self.settings={}
        if not self.settings:
            try:self.settings=json.loads((APP_ROOT/'storage'/'settings.json').read_text(encoding='utf-8-sig'))
            except (OSError,ValueError):pass
        saved_lang = normalize_language(self.settings.get('language'))
        if saved_lang is not None:
            set_ui_language(saved_lang)
        self.language = current_language()
        install_qt_i18n()
        self._index_connected = False
        self._translating_status = False
        central=QWidget(); self.setCentralWidget(central); shell=QVBoxLayout(central); shell.setContentsMargins(0,0,0,0); shell.setSpacing(0)
        body=QWidget(); outer=QHBoxLayout(body); outer.setContentsMargins(0,0,0,0); outer.setSpacing(0); shell.addWidget(body,1)
        from factory_desktop.ui.branding import SidebarBrand
        sidebar=QFrame(); sidebar.setObjectName('sidebar'); sidebar.setFixedWidth(228)
        side=QVBoxLayout(sidebar); side.setContentsMargins(12,0,12,10); side.setSpacing(8)
        self.sidebar_brand=SidebarBrand();side.addWidget(self.sidebar_brand)
        self.nav=SidebarNavigation(); side.addWidget(self.nav,1)
        footer=QHBoxLayout(); footer.setSpacing(6)
        self.sidebar_footer=QLabel('v'+VERSION); self.sidebar_footer.setObjectName('muted')
        footer.addWidget(self.sidebar_footer, 1)
        self.sidebar_language_button = self._build_language_button(sidebar)
        footer.addWidget(self.sidebar_language_button)
        self.sidebar_theme_button = self._build_theme_button(sidebar)
        footer.addWidget(self.sidebar_theme_button); side.addLayout(footer)
        outer.addWidget(sidebar)
        content=QWidget(); content_layout=QVBoxLayout(content)
        content_layout.setContentsMargins(16,10,16,8); content_layout.setSpacing(6)
        self.shell_header=QWidget(); self.shell_header.setObjectName('shellHeader'); self.shell_header.setFixedHeight(44)
        self.header_layout=QHBoxLayout(self.shell_header); self.header_layout.setContentsMargins(0,0,0,0)
        self.shell_back=button(tr('← Назад'),lambda:self.engineering_browser.go_back())
        self.shell_back.setAccessibleName(tr('Назад в библиотеке')); self.shell_back.hide()
        self.header_layout.addWidget(self.shell_back)
        self.title=CompactLabel(tr('Проекты')); self.title.setObjectName('pageTitle'); self.title.setFixedHeight(28)
        self.header_layout.addWidget(self.title,1)
        self.refresh_button=button(tr('Обновить данные'),self.refresh_current_page); self.refresh_button.setObjectName('primaryButton')
        content_layout.addWidget(self.shell_header)
        self.pages=QStackedWidget(); content_layout.addWidget(self.pages,1)
        self.build_overview(); self.build_projects(); self.build_raws(); self.build_jobs(); self.build_checks(); self.build_statistics(); self.build_log(); self.build_settings()
        self.engineering_browser.attach_shell(self.header_layout)
        self.create_backup_button = button('Создать копию', self.create_project_backup)
        self.create_backup_button.setObjectName('kitSecondaryButton')
        self.create_backup_button.setToolTip('Создать проверяемый архив ZIP64 для выбранного закрытого проекта')
        self.backup_history_button = button('История копий', self.open_backup_history)
        self.backup_history_button.setObjectName('smallGhost')
        self.backup_history_button.setToolTip('Открыть историю резервных копий проектов и безопасное извлечение')
        self.header_layout.addWidget(self.create_backup_button)
        self.header_layout.addWidget(self.backup_history_button)
        self.header_layout.addWidget(self.refresh_button)
        self.engineering_browser.route_changed.connect(self._library_heading)
        self.engineering_browser.package_count_changed.connect(lambda count:self.nav.set_badge(ShellSection.CATALOGUE,count))
        self.project_model.modelReset.connect(lambda:self.nav.set_badge(ShellSection.PROJECTS,len(self.project_model.rows)))
        outer.addWidget(content,1)
        self._page_veil = _PageVeil(self.pages)
        self.page_transition = self._page_veil.animation
        self.nav.currentRowChanged.connect(self.change_page); self.nav.setCurrentRow(ShellSection.PROJECTS)
        self.worker_status_label = QLabel()
        self.worker_status_label.setObjectName('workerStatus')
        self.worker_status_label.setTextFormat(Qt.TextFormat.RichText)
        self.worker_status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.worker_status_label.setOpenExternalLinks(False)
        self.worker_status_label.linkActivated.connect(lambda _:self.jump_to_current_job())
        self.worker_status_label.setMinimumWidth(0)
        self.worker_status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.worker_status_label.setWordWrap(False)
        self.worker_status_label.hide()
        self.statusBar().addPermanentWidget(self.worker_status_label, 1)
        self.statusBar().setFixedHeight(39)
        self.statusBar().setSizeGripEnabled(False)
        self._export_status=''
        self._export_running=False
        self._export_stage=''
        self._export_object=''
        self._export_volume=''
        self._classic_check_status=''
        self._classic_check_running=False
        self.classic_check_feedback_timer=QTimer(self)
        self.classic_check_feedback_timer.setSingleShot(True)
        self.classic_check_feedback_timer.timeout.connect(lambda:self._set_classic_check_status(''))
        self.stop_live_button = button('Остановить выгрузку', self.stop_live_export)
        self.stop_live_button.setToolTip('Останавливает выполняемый пакет со всеми оставшимися проектами.')
        self.stop_live_button.hide()
        self.statusBar().addPermanentWidget(self.stop_live_button)
        self.live_job_link=button('Текущее задание →',self.jump_to_current_job)
        self.live_job_link.setObjectName('globalStatusLink')
        self.live_job_link.hide();self.statusBar().addPermanentWidget(self.live_job_link)
        self.ram_status_label=QLabel(); self.ram_status_label.setObjectName('shellTelemetry')
        self.index_status_label=QLabel(); self.index_status_label.setObjectName('shellTelemetry')
        self.statusBar().addPermanentWidget(self.ram_status_label)
        self.statusBar().addPermanentWidget(self.index_status_label)
        self.engineering_browser.index_connection_changed.connect(self._set_index_status)
        self._set_index_status(False)
        self.shell_ram_timer=QTimer(self); self.shell_ram_timer.setInterval(15000)
        self.shell_ram_timer.timeout.connect(self._refresh_shell_ram)
        self._refresh_shell_ram()
        self.shell_ram_timer.start()
        self.worker_watcher = QFileSystemWatcher(self)
        self.worker_refresh = QTimer(self)
        self.worker_refresh.setSingleShot(True)
        self.worker_refresh.setInterval(45)
        self.worker_refresh.timeout.connect(self.refresh_worker_block)
        self.worker_watcher.directoryChanged.connect(self.schedule_worker_block_refresh)
        self._worker_reading = False
        self.statusBar().messageChanged.connect(self._translate_status_message)
        self.statusBar().showMessage(tr('Подготовка…')); self.set_theme(self.settings.get('theme','dark'))
        self.set_animations(self.settings.get('animations',True))
        self._sync_language_controls()
        if self.language != 'ru':
            retranslate_widget_tree(self)
        self.timer=QTimer(self); self.timer.setInterval(1000); self.timer.timeout.connect(self.tick_progress)
        self._auto_backup_timer = QTimer(self)
        self._auto_backup_timer.timeout.connect(self._run_scheduled_auto_backup)
        if self.automatic_reads:
            self.timer.start()
            self._sync_auto_backup_timer()
        if auto_load:QTimer.singleShot(0,self.refresh)

    def _translate_status_message(self, message):
        if self._translating_status or not message or self.language == 'ru':
            return
        translated = tr(message)
        if translated != message:
            self._translating_status = True
            try:
                self.statusBar().showMessage(translated)
            finally:
                self._translating_status = False

    def _build_language_button(self, parent):
        control = MotionToolButton(parent)
        control.setObjectName('sidebarLanguageButton')
        control.setFixedSize(38, 34)
        control.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(control)
        menu.setObjectName('sidebarLanguageMenu')
        group = QActionGroup(menu)
        self._language_actions = {}
        for code, name in SUPPORTED_LANGUAGES:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setData(code)
            group.addAction(action)
            self._language_actions[code] = action
        def choose_language(action):
            target = action.data()
            if target and target != self.language:
                self.set_language(target)
        group.triggered.connect(choose_language)
        control.setMenu(menu)
        return control

    def _sync_language_controls(self):
        code = self.language
        short = LANGUAGE_SHORT.get(code, code.upper())
        name = LANGUAGE_NAMES.get(code, code)
        if hasattr(self, 'sidebar_language_button'):
            self.sidebar_language_button.setText(short)
            tip = f"{tr('Язык интерфейса')}: {name}"
            self.sidebar_language_button.setToolTip(tip)
            self.sidebar_language_button.setAccessibleName(tip)
        if hasattr(self, '_language_actions') and code in self._language_actions:
            self._language_actions[code].setChecked(True)
        if hasattr(self, 'language_combo'):
            with QSignalBlocker(self.language_combo):
                idx = self.language_combo.findData(code)
                if idx >= 0:
                    self.language_combo.setCurrentIndex(idx)

    def set_language(self, code, *, emit=True):
        """Switch UI language, persist setting, and retranslate shell controls live."""
        resolved = set_ui_language(code)
        self.language = resolved
        self.settings['language'] = resolved
        install_qt_i18n()
        self._sync_language_controls()
        self.nav.retranslate()
        if hasattr(self, '_theme_actions'):
            for target, action in self._theme_actions.items():
                action.setText(tr(THEME_LABELS[target]))
        if hasattr(self, 'theme_combo'):
            with QSignalBlocker(self.theme_combo):
                for idx in range(self.theme_combo.count()):
                    key = self.theme_combo.itemData(idx)
                    if key in THEME_LABELS:
                        self.theme_combo.setItemText(idx, tr(THEME_LABELS[key]))
        if hasattr(self, 'low_memory_policy_combo'):
            with QSignalBlocker(self.low_memory_policy_combo):
                for idx in range(self.low_memory_policy_combo.count()):
                    key = self.low_memory_policy_combo.itemData(idx)
                    if key in LOW_MEMORY_POLICY_LABELS:
                        self.low_memory_policy_combo.setItemText(idx, tr(LOW_MEMORY_POLICY_LABELS[key]))
        if hasattr(self, '_retranslate_reliability_controls'):
            self._retranslate_reliability_controls()
        if hasattr(self, 'sidebar_theme_button') and hasattr(self, '_theme_actions'):
            selection = self._theme_actions.get(getattr(self, 'theme', 'dark'))
            if selection is not None:
                tooltip = f"{tr('Тема оформления')}: {selection.text()}"
                self.sidebar_theme_button.setToolTip(tooltip)
                self.sidebar_theme_button.setAccessibleName(tooltip)
        if hasattr(self, 'settings_sections'):
            for idx, (title, _desc) in enumerate(SETTINGS_SECTIONS):
                item = self.settings_sections.item(idx)
                if item is not None:
                    item.setText(tr(title))
        if hasattr(self, 'environment_filter'):
            with QSignalBlocker(self.environment_filter):
                for idx in range(self.environment_filter.count()):
                    key = self.environment_filter.itemData(idx)
                    if key:
                        self.environment_filter.setItemText(idx, tr(key))
        if hasattr(self, 'starter_scope'):
            self.starter_scope.retranslate()
        self.shell_back.setText(tr('← Назад'))
        self.shell_back.setAccessibleName(tr('Назад в библиотеке'))
        if hasattr(self, 'create_backup_button'):
            self._sync_backup_button_state()
        if hasattr(self, 'backup_history_button'):
            self.backup_history_button.setText(tr('История копий'))
            self.backup_history_button.setToolTip(tr('Открыть историю резервных копий проектов и безопасное извлечение'))
        if hasattr(self, 'backup_cancel_button'):
            self.backup_cancel_button.setText(tr('Отмена'))
            self.backup_open_queue_button.setText(tr('Перейти в очередь'))
            self.backup_open_history_button.setText(tr('История копий'))
        retranslate_widget_tree(self)
        self.update_refresh_button()
        self._refresh_shell_ram()
        self._set_index_status(self._index_connected)
        self.update_project_diagnostics()
        self._refresh_current_page_title()
        self._library_heading()
        self._render_bottom_status()
        for model in (getattr(self, 'project_model', None), getattr(self, 'job_model', None)):
            if model is not None and model.columnCount() > 0:
                model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, model.columnCount() - 1)
        if hasattr(self, 'project_table'):
            self.project_table.viewport().update()
        if hasattr(self, 'job_table'):
            self.job_table.viewport().update()
        browser = getattr(self, 'engineering_browser', None)
        if browser is not None and hasattr(browser, 'catalogue'):
            cat = browser.catalogue
            if cat.model.columnCount() > 0:
                cat.model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, cat.model.columnCount() - 1)
            cat.project_table.viewport().update()
            cat.slice_list.viewport().update()
        self.save_ui_settings()
        if emit:
            self.language_changed.emit(resolved)

    def _refresh_current_page_title(self):
        page = self.pages.currentIndex()
        if page == 2:
            self._library_heading()
            return
        if page in (4, 6, 7):
            title = tr({4: 'Проверка результатов', 6: 'Журнал приложения'}.get(page, 'Настройки и диагностика'))
        else:
            route = {1: ShellSection.PROJECTS, 3: ShellSection.JOBS}.get(page, ShellSection.SETTINGS)
            title = tr({0: 'Обзор', 5: 'Статистика'}.get(page, self.nav.labels[route]))
        self.title.setText(title)
        self.title.setToolTip(title)

    def _build_theme_button(self, parent):
        control = MotionToolButton(parent)
        control.setObjectName('sidebarThemeButton')
        control.setFixedSize(34, 34)
        control.setIconSize(QSize(20, 20))
        control.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(control)
        menu.setObjectName('sidebarThemeMenu')
        group = QActionGroup(menu)
        self._theme_actions = {}
        for theme in ('light', 'dark', 'hybrid'):
            action = menu.addAction(tr(THEME_LABELS[theme]))
            action.setCheckable(True)
            action.setData(theme)
            group.addAction(action)
            self._theme_actions[theme] = action
        def choose_theme(action):
            target = action.data()
            if target != self.theme:
                # Let the popup finish closing before either frame is captured.
                QTimer.singleShot(0, self, lambda: theme_reveal.switch_theme(self, target, origin_widget=control))

        group.triggered.connect(choose_theme)
        control.setMenu(menu)
        return control

    def page(self, *, top_margin=18):
        """Append a shell page and return the layout that owns its content."""
        page=QWidget(); layout=QVBoxLayout(page); layout.setContentsMargins(0,top_margin,0,0); layout.setSpacing(14); self.pages.addWidget(page); return layout
    def build_overview(self):
        layout=self.page(); cards=QHBoxLayout(); self.cards={}
        for key,label in [('projects','ПРОЕКТНЫЕ ЗАПИСИ'),('machines','REVIEWED МАШИНЫ'),('with_raw','ПРОЕКТЫ С RAW'),('unique_raw','УНИКАЛЬНЫЕ RAW')]:
            card=QFrame(); card.setObjectName('card'); box=QVBoxLayout(card); caption=QLabel(label); caption.setObjectName('eyebrow'); value=QLabel('—'); value.setObjectName('metric'); box.addWidget(caption); box.addWidget(value); cards.addWidget(card); self.cards[key]=value
        layout.addLayout(cards)
        self.overview_notice=QLabel('Загрузка проверенного каталога…'); self.overview_notice.setObjectName('notice'); self.overview_notice.setWordWrap(True); layout.addWidget(self.overview_notice)
        splitter=QSplitter(Qt.Orientation.Vertical)
        self.overview_summary,self.overview_model,self.overview_proxy=table([('Показатель','label'),('Значение','value'),('Область данных','note')]); self.overview_summary.setColumnWidth(0,390); self.overview_summary.setColumnWidth(1,125); splitter.addWidget(self.overview_summary)
        self.source_view,self.source_model,self.source_proxy=table([('Источник данных','name'),('Состояние','status'),('Расположение','path')]); self.source_view.setColumnWidth(0,240); self.source_view.setColumnWidth(1,200); splitter.addWidget(self.source_view)
        self.source_view.doubleClicked.connect(lambda:show_text(self,'Источник · подтверждение и evidence',self.source_proxy.record(self.source_view.currentIndex())))
        splitter.setStretchFactor(0,3); splitter.setStretchFactor(1,1); layout.addWidget(splitter,1)
        row=QHBoxLayout(); row.addWidget(button('Открыть проекты',lambda:self.show_page(1))); row.addWidget(button('Посмотреть RAW',lambda:self.show_page(2))); row.addStretch(); layout.addLayout(row)
    def build_projects(self):
        layout = self.page()
        layout.setSpacing(8)
        from .ui_kit import LoadingIndicator, KitIcon, BusyIcon
        self.source_label = QLabel('Исходные проекты')
        self.source_label.hide()
        self.source_paths_edit = QLineEdit()
        self.source_paths_edit.setReadOnly(True)
        self.source_paths_edit.setPlaceholderText('Выберите папку проектов Siemens')
        self.source_paths_edit.setAccessibleName('Каталог исходных проектов')
        self.source_paths_edit.setFixedHeight(42)
        self.source_paths_edit.hide()
        self.source_controls = QFrame()
        self.source_controls.setObjectName('kitStorageBar')
        source_bar = QHBoxLayout(self.source_controls)
        source_bar.setContentsMargins(8, 4, 8, 4)
        source_bar.setSpacing(6)
        self.source_icon = KitIcon('folder')
        source_bar.addWidget(self.source_icon)
        self.project_count = QLabel('0/5')
        self.project_count.setObjectName('kitStorageCaption')
        source_bar.addWidget(self.project_count)
        self.source_picker = SourcePicker(self)
        self.source_picker.add_requested.connect(self.add_project_source)
        self.source_picker.remove_requested.connect(self.remove_project_source)
        source_bar.addWidget(self.source_picker, 1)
        self.add_source_button = button('+ Добавить…', self.add_project_source)
        self.add_source_button.setObjectName('smallGhost')
        self.add_source_button.setToolTip('Добавить папку или файл проекта Siemens (до 5 источников)')
        source_bar.addWidget(self.add_source_button)
        self.projects_refresh_button = button('Обновить', self.refresh)
        self.projects_refresh_button.setObjectName('smallGhost')
        source_bar.addWidget(self.projects_refresh_button)
        self.projects_classic_catalog_button = button('Обновить COM', self.refresh_classic_catalog)
        self.projects_classic_catalog_button.setObjectName('kitSecondaryButton')
        self.projects_classic_catalog_button.setToolTip(
            'Прочитать список проектов, зарегистрированных в Simatic Manager (STEP 7 COM), '
            'и обновить готовность проектов Classic.'
        )
        source_bar.addWidget(self.projects_classic_catalog_button)
        layout.addWidget(self.source_controls)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        self.project_search = QLineEdit()
        self.project_search.setPlaceholderText('Поиск по названию проекта или пути…')
        self.project_search.setAccessibleName('Поиск по названию проекта или пути')
        self.project_search.setToolTip(self.project_search.placeholderText())
        self.project_search.setClearButtonEnabled(True)
        self.project_search.setFixedHeight(34)
        filters.addWidget(self.project_search, 1)
        self.project_readiness_group = QButtonGroup(self)
        for label in READINESS_FILTERS:
            chip = MotionButton(f'{tr(label)} (0)')
            chip.setObjectName('projectFilterChip')
            chip.setProperty('filterKey', label)
            chip.setAccessibleName(tr('Готовность проектов') + ' · ' + chip.text())
            chip.setCheckable(True)
            chip.setFixedHeight(32)
            self.project_readiness_group.addButton(chip)
            chip.setChecked(label == 'Все')
            filters.addWidget(chip)
        self.environment_filter = combo()
        for env_key in ENVIRONMENTS:
            self.environment_filter.addItem(tr(env_key), env_key)
        self.environment_filter.setFixedSize(140, 34)
        self.environment_filter.setAccessibleName(tr('Среда проекта'))
        self.environment_filter.setToolTip(tr('При смене среды снимаются отметки проектов других сред.'))
        filters.addWidget(self.environment_filter)
        self.project_inspector_toggle = MotionButton(f"{tr('Причины')} (0)")
        self.project_inspector_toggle.setObjectName('projectFilterChip')
        self.project_inspector_toggle.setCheckable(True)
        self.project_inspector_toggle.setFixedHeight(32)
        self.project_inspector_toggle.setToolTip(tr('Открыть инспектор проектов'))
        self.project_inspector_toggle.toggled.connect(self._toggle_project_inspector)
        filters.addWidget(self.project_inspector_toggle)
        layout.addLayout(filters)
        self.project_notice = QLabel()
        self.project_notice.setWordWrap(True)
        self.project_notice.setObjectName('muted')
        self.project_notice.hide()
        layout.addWidget(self.project_notice)
        self.project_scan_banner = QFrame()
        self.project_scan_banner.setObjectName('kitScanBanner')
        scan_bar = QHBoxLayout(self.project_scan_banner)
        scan_bar.setContentsMargins(12, 8, 12, 8)
        scan_bar.setSpacing(10)
        scan_bar.addWidget(BusyIcon(size=24))
        self.project_scan_text = QLabel('Сканирование источников проектов…')
        self.project_scan_text.setObjectName('kitScanText')
        scan_bar.addWidget(self.project_scan_text)
        self.project_scan_count = QLabel('0')
        self.project_scan_count.setObjectName('kitScanText')
        scan_bar.addWidget(self.project_scan_count)
        self.project_scan_progress = QProgressBar()
        self.project_scan_progress.setObjectName('kitIndexTrack')
        self.project_scan_progress.setTextVisible(False)
        self.project_scan_progress.setRange(0, 0)
        scan_bar.addWidget(self.project_scan_progress, 1)
        scan_available = QLabel('Список уже доступен')
        scan_available.setObjectName('kitScanText')
        scan_bar.addWidget(scan_available)
        self.project_scan_banner.hide()
        layout.addWidget(self.project_scan_banner)
        self.project_scan_event.connect(self._on_project_scan_event, Qt.ConnectionType.QueuedConnection)

        # Live backup progress & completion strip (visible while creating backups or showing outcome).
        self.backup_progress_banner = QFrame()
        self.backup_progress_banner.setObjectName('kitScanBanner')
        bbar = QHBoxLayout(self.backup_progress_banner)
        bbar.setContentsMargins(12, 8, 12, 8)
        bbar.setSpacing(10)
        self.backup_progress_icon = BusyIcon(size=20)
        bbar.addWidget(self.backup_progress_icon)
        self.backup_progress_text = QLabel()
        self.backup_progress_text.setObjectName('kitScanText')
        self.backup_progress_text.setWordWrap(True)
        bbar.addWidget(self.backup_progress_text, 2)
        self.backup_progress_bar = QProgressBar()
        self.backup_progress_bar.setObjectName('kitIndexTrack')
        self.backup_progress_bar.setTextVisible(False)
        self.backup_progress_bar.setFixedWidth(180)
        self.backup_progress_bar.setRange(0, 0)
        bbar.addWidget(self.backup_progress_bar)
        self.backup_cancel_button = button('Отмена', self._cancel_active_backup)
        self.backup_cancel_button.setObjectName('smallGhost')
        bbar.addWidget(self.backup_cancel_button)
        self.backup_open_queue_button = button('Перейти в очередь', lambda: self.show_page(3))
        self.backup_open_queue_button.setObjectName('kitSecondaryButton')
        self.backup_open_queue_button.hide()
        bbar.addWidget(self.backup_open_queue_button)
        self.backup_open_history_button = button('История копий', lambda: self.open_backup_history())
        self.backup_open_history_button.setObjectName('smallGhost')
        self.backup_open_history_button.hide()
        bbar.addWidget(self.backup_open_history_button)
        self.backup_banner_close_button = button('×', self.backup_progress_banner.hide)
        self.backup_banner_close_button.setObjectName('smallGhost')
        self.backup_banner_close_button.setFixedWidth(28)
        self.backup_banner_close_button.hide()
        bbar.addWidget(self.backup_banner_close_button)
        self.backup_progress_banner.hide()
        layout.addWidget(self.backup_progress_banner)
        self.backup_progress_event.connect(self._on_backup_progress_event, Qt.ConnectionType.QueuedConnection)
        self.project_scan_activity=LoadingIndicator();layout.addWidget(self.project_scan_activity)
        self.classic_catalog_activity=LoadingIndicator();layout.addWidget(self.classic_catalog_activity)
        self.classic_catalog_status=QLabel();self.classic_catalog_status.setObjectName('muted');self.classic_catalog_status.setWordWrap(True)
        self.classic_catalog_status.setTextFormat(Qt.TextFormat.PlainText);self.classic_catalog_status.hide();layout.addWidget(self.classic_catalog_status)

        self.project_model = ProjectModel(self)
        self.project_proxy = ProjectProxy(self)
        self.project_proxy.setSourceModel(self.project_model)
        self.project_table = ProjectView()
        self.project_table.setObjectName('projectTable')
        self.project_table.setModel(self.project_proxy)
        self.project_table.setHorizontalHeader(ProjectHeader(self.project_table))
        self.project_table.setItemDelegate(ProjectDelegate(self.project_table))
        self.project_table.setSortingEnabled(True)
        self.project_table.sortByColumn(1, Qt.SortOrder.AscendingOrder)
        self.project_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.project_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.project_table.setAlternatingRowColors(False)
        self.project_table.setWordWrap(False)
        self.project_table.setShowGrid(False)
        self.project_table.verticalHeader().hide()
        self.project_table.verticalHeader().setDefaultSectionSize(48)
        header = self.project_table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setStretchLastSection(True)
        header.setSectionsClickable(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((38, 178, 225, 155, 115)):
            self.project_table.setColumnWidth(column, width)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.sectionClicked.connect(self.toggle_all_projects)
        self.project_stack = QStackedWidget()
        self.project_stack.addWidget(self.project_table)
        self.projects_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.projects_splitter.setObjectName('projectsSplitter')
        self.projects_splitter.setHandleWidth(6)
        self.projects_splitter.setChildrenCollapsible(False)
        self.projects_splitter.addWidget(self.project_stack)
        self.project_inspector = ProjectInspector()
        self.projects_splitter.addWidget(self.project_inspector)
        self.projects_splitter.setStretchFactor(0, 1)
        self.projects_splitter.setStretchFactor(1, 0)
        self._project_inspector_width = 250
        self.project_inspector.hide()
        self.project_inspector.close_button.clicked.connect(self.project_inspector_toggle.click)
        self.project_inspector.output_button.clicked.connect(lambda: self.choose_output_directory())
        self.project_inspector.com_button.clicked.connect(lambda: self.refresh_classic_catalog())
        self.project_inspector.classic_button.clicked.connect(lambda: self.classic_readiness())
        self.project_inspector.tia_button.clicked.connect(lambda: self.check_tia())
        self.project_inspector.winccflex_button.clicked.connect(self.check_winccflex)
        self.project_inspector.starter_button.clicked.connect(lambda: self.check_starter())
        self.project_inspector.settings_button.clicked.connect(lambda: self.show_page(7))
        layout.addWidget(self.projects_splitter, 1)

        actions_frame = QFrame()
        actions_frame.setObjectName('actionStrip')
        actions = QHBoxLayout(actions_frame)
        actions.setContentsMargins(16, 12, 16, 12)
        self.project_selection_count = QLabel('Выбрано · 0')
        actions.addWidget(self.project_selection_count)
        actions.addStretch()
        self.clear_project_selection_button = button('Снять выбор', self.project_model.clear_checked)
        actions.addWidget(self.clear_project_selection_button)
        self.classic_mode = combo()
        self.classic_mode.setAccessibleName('Режим выгрузки Classic')
        self.classic_mode.addItem('Довыгрузка', 'incremental')
        self.classic_mode.addItem('Полная выгрузка', 'full')
        actions.addWidget(self.classic_mode)
        self.tia_mode = combo()
        self.tia_mode.setAccessibleName('Режим выгрузки TIA Portal')
        self.tia_mode.addItem('TIA: Инженерная', 'compact')
        self.tia_mode.addItem('TIA: Полная', 'full')
        actions.addWidget(self.tia_mode)
        # Keep the integrated scope selector permanently visible (only enabled/disabled)
        # as 3 compact toggle chips so selected components are always readable without clipping.
        self.starter_scope = ScopeSelector(actions_frame)
        self.starter_scope.setAccessibleName('Состав выгрузки: ПЛК, приводы, HMI')
        self.starter_scope.addItem('ПЛК + приводы', 'plc_and_starter')
        self.starter_scope.addItem('Только ПЛК', 'plc_only')
        self.starter_scope.addItem('Только приводы', 'starter_only')
        self.starter_scope.currentIndexChanged.connect(self.update_project_diagnostics)
        actions.addWidget(self.starter_scope)
        self.export_selected_button = button('Добавить в очередь', self.prepare_request)
        self.export_selected_button.setObjectName('primaryButton')
        actions.addWidget(self.export_selected_button)
        layout.addWidget(actions_frame)

        # Technical actions retain the existing callable entry points in Settings.
        self.project_family_tabs = QTabBar()
        self.project_family_tabs.addTab('STEP 7 Classic')
        self.project_family_tabs.addTab('TIA Portal')
        self.project_family_tabs.hide()
        self.project_filters = {}
        self.project_filter_fields = {}
        self.group_toggle = QCheckBox()
        self.group_toggle.hide()
        self.project_tree = QTreeView()
        self.project_tree.hide()
        self.group_model = QStandardItemModel()
        self.project_tree.setModel(self.group_model)
        self.project_diagnostics = QPlainTextEdit()
        self.project_diagnostics.hide()
        self.environment_status = QLabel()
        self.environment_status.hide()
        self.output_directory_edit = QLineEdit()
        self.output_directory_edit.setReadOnly(True)
        self.classic_catalog_button = button('Обновить список COM', self.refresh_classic_catalog)
        self.classic_check_button = button('Проверить среду Classic', self.classic_readiness)
        self.tia_check_button = button('Проверить среду TIA', self.check_tia)
        self.winccflex_check_button = button('Проверить среду WinCC flexible', self.check_winccflex)
        self.starter_check_button = button('Проверить среду STARTER', self.check_starter)
        self.classic_preview_button = button('Что не выгружено', self.preview_missing_blocks)
        self.export_filtered_button = button('Добавить показанные готовые', self.queue_filtered_projects)
        self.project_table.selectionModel().currentChanged.connect(self.update_project_diagnostics)
        self.project_model.selection_changed.connect(self.update_project_diagnostics)
        self.project_search.textChanged.connect(self.filter_projects)
        self.project_readiness_group.buttonClicked.connect(self.filter_projects)
        self.source_picker.source_filter_changed.connect(self.filter_projects)
        self.environment_filter.currentIndexChanged.connect(lambda _idx: self.change_environment(self._selected_environment()))
        self.project_table.doubleClicked.connect(self.open_project)
        self.project_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.project_table.customContextMenuRequested.connect(self._show_project_context_menu)
        self.update_path_controls()

    def _show_project_context_menu(self, pos):
        index = self.project_table.indexAt(pos)
        row = self.project_proxy.record(index) if index.isValid() else self.selected_project()
        menu = QMenu(self.project_table)
        act_backup = menu.addAction(tr('Создать копию'))
        act_backup.setEnabled(bool(row) and not self._backup_running)
        act_backup.triggered.connect(lambda: self.create_project_backup(project=row))
        act_history = menu.addAction(tr('История копий'))
        act_history.triggered.connect(lambda: self.open_backup_history(project=row))
        menu.exec(self.project_table.viewport().mapToGlobal(pos))

    def _sync_auto_backup_timer(self):
        """Enable or stop background auto-backup timer based on workspace plc_backup_policy (OFF by default)."""
        if not hasattr(self, '_auto_backup_timer'):
            return
        from coordinator.settings import load_settings
        try:
            ws = load_settings(self.workspace)
            pol = ws.plc_backup_policy
            if self.automatic_reads and ws.plc_backup_vault and pol.get('auto_enabled', False):
                interval_ms = max(5, int(pol.get('interval_minutes', 15))) * 60 * 1000
                self._auto_backup_timer.setInterval(interval_ms)
                if not self._auto_backup_timer.isActive():
                    self._auto_backup_timer.start()
                return
        except (OSError, ValueError):
            pass
        self._auto_backup_timer.stop()

    def _run_scheduled_auto_backup(self):
        if self._backup_running or not self.automatic_reads:
            return
        from coordinator import backup_vault
        from coordinator.settings import load_settings
        try:
            ws = load_settings(self.workspace)
        except (OSError, ValueError):
            return
        if not ws.plc_backup_vault or not ws.plc_backup_policy.get('auto_enabled', False):
            self._auto_backup_timer.stop()
            return
        items = [
            {'source': row['path'], 'display_name': row.get('display_name') or row.get('name')}
            for row in self.project_model.rows
            if row.get('path')
        ]
        if not items:
            return
        vault = ws.plc_backup_vault
        self._backup_running = True

        def _done(res):
            self._backup_running = False
            created = len(res.get('created') or ())
            if created:
                msg = tr('Автобэкап завершён · создано копий: {count}').format(count=created)
                self.log(msg)
                self.statusBar().showMessage(msg, 8000)

        def _fail(error):
            self._backup_running = False
            self.log(f'Auto-backup failed: {error}')

        self.tasks.start(
            lambda: backup_vault.run_auto_backup_pass(
                self.workspace,
                vault,
                items,
                destination=self.browser_config.get('destination') or None,
                tia_mode=(self.tia_mode.currentData() if hasattr(self, 'tia_mode') else None),
            ),
            _done,
            _fail,
        )

    def _on_backup_raw_queued(self, res):
        job_id = str((res or {}).get('job_id') or (res or {}).get('raw_job_id') or '')[:8]
        msg = tr('Выгрузка RAW из копии поставлена в очередь (задание {job_id}).').format(job_id=job_id or '—')
        self.log(msg)
        self.statusBar().showMessage(msg, 8000)
        if self.automatic_reads and hasattr(self, 'refresh_progress'):
            try:
                self.refresh_progress()
            except Exception:
                pass

    def _sync_backup_button_state(self):
        """Keep the Create Backup header button clearly styled and reflective of selection/activity."""
        if not hasattr(self, 'create_backup_button'):
            return
        btn = self.create_backup_button
        checked = self.selected_projects() if hasattr(self, 'project_model') else []
        current = self.selected_project() if hasattr(self, 'project_table') else None
        has_target = bool(checked or current)
        if self._backup_running:
            btn.setEnabled(False)
            btn.setText(tr('Копирование…'))
            active_flag = False
        else:
            btn.setEnabled(True)
            if len(checked) > 1:
                btn.setText(tr('Создать копии ({count})').format(count=len(checked)))
            else:
                btn.setText(tr('Создать копию'))
            active_flag = has_target
        btn.setToolTip(tr('Создать проверяемый архив ZIP64 для выбранного закрытого проекта'))
        if bool(btn.property('active')) != active_flag:
            btn.setProperty('active', active_flag)
            style = btn.style()
            if style is not None:
                style.unpolish(btn)
                style.polish(btn)
            btn.update()

    def _cancel_active_backup(self):
        ev = getattr(self, '_backup_cancel_event', None)
        if ev is not None:
            ev.set()
        if hasattr(self, 'backup_progress_text'):
            self.backup_progress_text.setText(tr('Отмена резервного копирования…'))
        if hasattr(self, 'backup_cancel_button'):
            self.backup_cancel_button.setEnabled(False)

    def _show_backup_progress_running(self, initial_text: str):
        if not hasattr(self, 'backup_progress_banner'):
            return
        self.backup_progress_icon.show()
        self.backup_progress_bar.show()
        self.backup_progress_bar.setRange(0, 0)
        self.backup_progress_text.setText(initial_text)
        self.backup_cancel_button.setEnabled(True)
        self.backup_cancel_button.show()
        self.backup_open_queue_button.hide()
        self.backup_open_history_button.hide()
        self.backup_banner_close_button.hide()
        self.backup_progress_banner.show()

    def _show_backup_progress_finished(self, summary_text: str, *, show_queue: bool = False, show_history: bool = True):
        if not hasattr(self, 'backup_progress_banner'):
            return
        self.backup_progress_icon.hide()
        self.backup_progress_bar.hide()
        self.backup_cancel_button.hide()
        self.backup_progress_text.setText(summary_text)
        self.backup_open_queue_button.setVisible(bool(show_queue))
        self.backup_open_history_button.setVisible(bool(show_history))
        self.backup_banner_close_button.show()
        self.backup_progress_banner.show()

    def _on_backup_progress_event(self, payload: dict):
        if not self._backup_running or not hasattr(self, 'backup_progress_banner'):
            return
        stage = str(payload.get('stage') or '')
        name = str(payload.get('display_name') or '').strip()
        b_cur = payload.get('batch_current')
        b_tot = payload.get('batch_total')
        cur = payload.get('current')
        tot = payload.get('total')

        prefix = tr('Резервное копирование')
        if b_cur and b_tot and int(b_tot) > 1:
            prefix = f'{prefix} [{int(b_cur)} / {int(b_tot)}]'
        if name:
            prefix = f'{prefix}: {name}'

        stage_labels = {
            'batch_item': tr('Подготовка проекта…'),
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
        detail = stage_labels.get(stage, str(payload.get('message') or tr('Выполняется…')))
        if isinstance(cur, int) and isinstance(tot, int) and tot > 0 and stage in ('archive', 'verify_zip', 'extract'):
            detail = f'{detail} ({cur} / {tot})…'
            self.backup_progress_bar.setRange(0, tot)
            self.backup_progress_bar.setValue(min(cur, tot))
        elif b_cur and b_tot and int(b_tot) > 1:
            self.backup_progress_bar.setRange(0, int(b_tot))
            self.backup_progress_bar.setValue(min(int(b_cur) - 1, int(b_tot)))
        else:
            self.backup_progress_bar.setRange(0, 0)

        self.backup_progress_text.setText(f'{prefix} · {detail}')
        self.backup_progress_banner.show()

    def create_project_backup(self, *, project=None):
        """Create verified ZIP64 backup(s) for the selected or checked closed project(s)."""
        if self._backup_running:
            return
        import threading
        import time as _time
        from coordinator import backup_vault
        from coordinator.settings import load_settings, set_plc_backup_vault
        from factory_desktop.ui.backup_history import format_backup_error

        checked = self.selected_projects() if project is None else []
        batch_targets = [row for row in checked if row.get('path')] if len(checked) > 1 else []

        target = None
        if not batch_targets:
            target = project or (checked[0] if checked else None) or self.selected_project()
            if not target or not target.get('path'):
                msg = tr('Выберите проект в таблице, чтобы создать резервную копию.')
                self.statusBar().showMessage(msg, 6000)
                self._show_backup_progress_finished(msg, show_queue=False, show_history=False)
                return

        try:
            ws_settings = load_settings(self.workspace)
            vault = ws_settings.plc_backup_vault
            backup_mode = str(ws_settings.plc_backup_policy.get('backup_mode', 'copy_only'))
        except (OSError, ValueError):
            vault = None
            backup_mode = 'copy_only'
        raw_dest = self.browser_config.get('destination') or None
        tia_mode = self.tia_mode.currentData() if hasattr(self, 'tia_mode') else None
        if vault is None:
            chosen = QFileDialog.getExistingDirectory(
                self, tr('Выберите папку хранилища резервных копий проектов')
            )
            if not chosen:
                return
            try:
                vault = set_plc_backup_vault(self.workspace, chosen).plc_backup_vault
            except (OSError, ValueError) as exc:
                msg = format_backup_error(str(exc))
                self.statusBar().showMessage(msg, 8000)
                QMessageBox.warning(self, tr('Создание резервной копии'), msg)
                return

        self._backup_running = True
        cancel_ev = threading.Event()
        self._backup_cancel_event = cancel_ev
        self._backup_last_emit = 0.0
        self._sync_backup_button_state()

        def _make_progress_cb(default_name: str = ''):
            def _emit(**ev):
                now_t = _time.monotonic()
                stage = ev.get('stage')
                is_boundary = stage not in ('archive', 'verify_zip', 'extract') or ev.get('current') in (0, ev.get('total'))
                if not is_boundary and (now_t - self._backup_last_emit) < 0.08:
                    return
                self._backup_last_emit = now_t
                if default_name and not ev.get('display_name'):
                    ev['display_name'] = default_name
                self.backup_progress_event.emit(ev)
            return _emit

        if batch_targets:
            items = [
                {
                    'source': str(row['path']),
                    'display_name': str(row.get('display_name') or row.get('name') or Path(row['path']).stem),
                }
                for row in batch_targets
            ]
            start_msg = tr('Пакетное создание резервных копий ({count})…').format(count=len(items))
            self.statusBar().showMessage(start_msg)
            self._show_backup_progress_running(start_msg)

            def _batch_done(res):
                self._backup_running = False
                self._backup_cancel_event = None
                self._sync_backup_button_state()
                msg = tr('Пакетное копирование завершено · создано: {created} · без изменений: {unchanged} · ошибок: {failed}').format(
                    created=len(res.get('created') or ()),
                    unchanged=len(res.get('no_changes') or ()),
                    failed=len(res.get('failed') or ()),
                )
                raw_q = len(res.get('raw_queued') or ())
                raw_f = len(res.get('raw_failed') or ())
                if raw_q:
                    msg += ' · ' + tr('RAW в очереди: {count}').format(count=raw_q)
                    if self.automatic_reads and hasattr(self, 'refresh_progress'):
                        try:
                            self.refresh_progress()
                        except Exception:
                            pass
                if raw_f:
                    msg += ' · ' + tr('ошибок RAW: {count}').format(count=raw_f)
                if res.get('cancelled'):
                    msg = tr('Операция отменена пользователем.') + ' ' + msg
                self.log(msg)
                self.statusBar().showMessage(msg, 10000)
                self._show_backup_progress_finished(msg, show_queue=bool(raw_q), show_history=True)
                if res.get('failed'):
                    details = '\n'.join(
                        f"• {f.get('display_name')}: {format_backup_error(f.get('error', ''))}"
                        for f in res['failed'][:6]
                    )
                    QMessageBox.warning(self, tr('Создание резервной копии'), msg + '\n\n' + details)

            def _batch_fail(error):
                self._backup_running = False
                self._backup_cancel_event = None
                self._sync_backup_button_state()
                msg = format_backup_error(error)
                self.log(f'Batch backup failed: {error}')
                self.statusBar().showMessage(msg, 8000)
                self._show_backup_progress_finished(msg, show_queue=False, show_history=True)
                QMessageBox.warning(self, tr('Создание резервной копии'), msg)

            self.tasks.start(
                lambda: backup_vault.create_backups_batch(
                    self.workspace,
                    vault,
                    items,
                    source_origin='manual_batch',
                    mode=backup_mode,
                    destination=raw_dest,
                    tia_mode=tia_mode,
                    cancel=cancel_ev.is_set,
                    on_progress=_make_progress_cb(),
                ),
                _batch_done,
                _batch_fail,
            )
            return

        src_path = str(target['path'])
        display_name = str(target.get('display_name') or target.get('name') or Path(src_path).stem)
        start_msg = f"{tr('Резервное копирование')}: {display_name} · {tr('Подсчёт SHA-256 исходника…')}"
        self.statusBar().showMessage(start_msg)
        self._show_backup_progress_running(start_msg)

        def _done(res):
            self._backup_running = False
            self._backup_cancel_event = None
            self._sync_backup_button_state()
            queued_raw = False
            if res.get('status') == 'NO_CHANGES':
                msg = tr('Изменений не обнаружено — актуальная копия уже сохранена.')
            elif res.get('raw_job_id') and res.get('raw_status') == 'QUEUED':
                queued_raw = True
                msg = tr('Резервная копия создана и проверена; выгрузка RAW из архива поставлена в очередь ({job_id}).').format(
                    job_id=str(res['raw_job_id'])[:8]
                )
                self._on_backup_raw_queued(res)
            elif res.get('raw_queue_error'):
                msg = tr('Резервная копия создана и проверена, но постановка RAW в очередь не удалась: {error}').format(
                    error=format_backup_error(res['raw_queue_error'])
                )
            else:
                msg = tr('Резервная копия создана и проверена: {name}').format(name=display_name)
            self.log(msg)
            self.statusBar().showMessage(msg, 8000)
            self._show_backup_progress_finished(msg, show_queue=queued_raw, show_history=True)

        def _fail(error):
            self._backup_running = False
            self._backup_cancel_event = None
            self._sync_backup_button_state()
            msg = format_backup_error(error)
            self.log(f'Backup failed: {error}')
            self.statusBar().showMessage(msg, 8000)
            self._show_backup_progress_finished(msg, show_queue=False, show_history=True)
            if 'BACKUP_CANCELLED' not in str(error):
                QMessageBox.warning(self, tr('Создание резервной копии'), msg)

        self.tasks.start(
            lambda: backup_vault.create_backup_with_mode(
                self.workspace,
                vault,
                src_path,
                display_name=display_name,
                source_origin='manual_1click',
                mode=backup_mode,
                destination=raw_dest,
                tia_mode=tia_mode,
                cancel=cancel_ev.is_set,
                on_progress=_make_progress_cb(display_name),
            ),
            _done,
            _fail,
        )

    def open_backup_history(self, *, project=None):
        """Open the PLC project backup history, RAW export, comparison, and safe extraction dialog."""
        from factory_desktop.ui.backup_history import ProjectBackupHistoryDialog

        dlg = ProjectBackupHistoryDialog(
            self.workspace,
            parent=self,
            initial_project=project or self.selected_project(),
            tasks=self.tasks,
            destination=self.browser_config.get('destination') or None,
            tia_mode=(self.tia_mode.currentData() if hasattr(self, 'tia_mode') else None),
            on_raw_queued=self._on_backup_raw_queued,
        )
        dlg.exec()

    def _toggle_project_inspector(self, expanded):
        """Return the width to the table and restore the last inspector size."""
        self.project_inspector_toggle.setToolTip(
            'Свернуть инспектор проектов' if expanded else 'Открыть инспектор проектов')
        if expanded:
            self.project_inspector.show()
            width = self.projects_splitter.width() - self.projects_splitter.handleWidth()
            inspector_width = min(self._project_inspector_width, max(0, width - 280))
            self.projects_splitter.setSizes([width - inspector_width, inspector_width])
            self.update_project_diagnostics()
        else:
            self._project_inspector_width = self.projects_splitter.sizes()[1] or self._project_inspector_width
            self.project_inspector.hide()

    def _selected_environment(self):
        return self.environment_filter.currentData() or self.environment_filter.currentText() or 'Все'

    def change_environment(self, selected):
        key = self.environment_filter.currentData() or selected
        self.project_proxy.environment = key
        self.project_model.restrict_environment(key)
        self.project_family_tabs.setCurrentIndex(1 if key == 'TIA' else 0)
        self.filter_projects()

    def toggle_all_projects(self, column):
        if column != 0:
            return
        rows = self.project_proxy.visible_projects()
        checked = not rows or not all(row['_key'] in self.project_model.checked for row in rows)
        for row in rows:
            if checked:
                self.project_model.checked.add(row['_key'])
            else:
                self.project_model.checked.discard(row['_key'])
        if self.project_model.visible_rows:
            self.project_model.dataChanged.emit(self.project_model.index(0, 0),
                self.project_model.index(self.project_model.rowCount()-1, 0), [Qt.ItemDataRole.CheckStateRole])
        self.update_project_diagnostics()

    def update_path_controls(self):
        """Sync configured paths and reapply any active source filter."""
        sources=self.browser_config.get('sources',[]);self.source_paths_edit.setText('; '.join(sources));self.source_paths_edit.setToolTip('\n'.join(sources))
        self.output_directory_edit.setText(self.browser_config.get('destination',''))
        self.update_sources_picker()
        self.filter_projects()
    def _save_browser_config(self,sources=None,destination=None,mode=None):
        from factory_desktop.services.project_browser import save_browser_config
        old=self.browser_config
        self.browser_config=save_browser_config(self.workspace,old.get('sources',[]) if sources is None else sources,
            old.get('destination','') if destination is None else destination,mode=mode or old.get('mode','local'))
        same_local_sources = (
            old.get('mode') == 'local'
            and self.browser_config.get('mode') == 'local'
            and list(old.get('sources', [])) == list(self.browser_config.get('sources', []))
        )
        self._browser_revision+=1
        if not same_local_sources:
            self._cancel_project_scan();self.snapshot={};self.project_model.replace([]);self.raw_model.replace([])
            self.export_selected_button.setEnabled(False);self.export_filtered_button.setEnabled(False)
        if old.get('mode')!='local' or self.browser_config.get('mode')!='local' or old.get('destination')!=self.browser_config.get('destination'):
            self.raw_browser.set_catalog([],[])
        self.update_path_controls()
        if same_local_sources:
            self.refresh(only_sources=[])
        else:
            self.refresh()
    def set_source_paths(self,paths):
        self._save_browser_config(sources=paths,mode='local')
    def set_output_directory(self,path):
        self._save_browser_config(destination=path)
    def choose_source_files(self):
        files,_=QFileDialog.getOpenFileNames(self,tr('Выберите проекты'),self.browser_config.get('sources',[''])[0] if self.browser_config.get('sources') else '',
            SIEMENS_PROJECT_FILE_FILTER)
        if files:self.set_source_paths(files)
    def choose_source_folder(self):
        folder=QFileDialog.getExistingDirectory(self,tr('Каталог исходных проектов'))
        if folder:self.set_source_paths([folder])
    def choose_output_directory(self):
        folder=QFileDialog.getExistingDirectory(self,tr('Каталог результатов выгрузки'),self.browser_config.get('destination',''))
        if folder:self.set_output_directory(folder)
    def open_output_directory(self):
        path=self.browser_config.get('destination')
        if path and Path(path).is_dir():QDesktopServices.openUrl(QUrl.fromLocalFile(path))
    def update_project_diagnostics(self, *args):
        """Refresh the focused details, visible counts and checked-project actions."""
        if not hasattr(self, 'project_diagnostics'):
            return
        row = self.selected_project()
        selected = self.selected_projects()
        if row:
            self.project_diagnostics.setPlainText(row.get('display_name', row.get('name', '')) + '\n'
                + row.get('path', '') + '\n' + row.get('name','') + '\n' + row.get('environment_label','')
                + '\n' + row.get('issues', ''))
            if row.get('metadata',{}).get('com_log_path'):
                self.project_diagnostics.appendPlainText('COM LogPath: '+row['metadata']['com_log_path'])
        else:
            self.project_diagnostics.clear()
        visible = self.project_proxy.visible_projects()
        readiness_counts = self.project_proxy.readiness_counts()
        for chip in self.project_readiness_group.buttons():
            label = chip.property('filterKey')
            caption = f'{tr(label)} ({readiness_counts[label]})'
            if chip.text() != caption:
                chip.setText(caption)
                chip.setAccessibleName(tr('Готовность проектов') + ' · ' + caption)
        source_count = len(self.browser_config.get('sources', []))
        self.project_count.setText(f'{source_count}/5')
        self.project_count.setAccessibleName(tr(f'Источники {source_count} из 5'))
        self.project_count.setToolTip(f"{self.project_count.accessibleName()} · {tr(f'показано проектов: {len(visible)}')}")
        visible_keys = {project['_key'] for project in visible}
        count = len(selected)
        hidden = sum(project['_key'] not in visible_keys for project in selected)
        search_only = (self.project_proxy.query and self.project_proxy.readiness_filter == 'Все'
                       and not self.project_proxy.source_filter)
        hidden_by = 'поиском' if search_only else 'фильтрами'
        sel_text = tr(f'Выбрано · {count}') + (f" · {tr(f'скрыто {hidden_by} {hidden}')}" if hidden else '')
        self.project_selection_count.setText(sel_text)
        self.project_table.horizontalHeader().viewport().update()
        self.clear_project_selection_button.setEnabled(bool(count))
        classic_selected = any(
            member.get('metadata', {}).get('classic_route') == 'LEGACY_ORIGINAL'
            for project in selected for member in (project.get('_members') or (project,))
        )
        self.classic_mode.setEnabled(classic_selected)
        self.classic_mode.setToolTip(tr('Режим выгрузки отмеченных проектов Simatic Manager.')
                                    if classic_selected else tr('Отметьте проект Simatic Manager, чтобы выбрать режим выгрузки.'))
        tia_selected = any(
            (project.get('metadata', {}).get('engineering_format') or project.get('format')) == 'TIA_PORTAL'
            or str(project.get('environment') or '').startswith('TIA')
            for project in selected
        )
        self.tia_mode.setEnabled(tia_selected)
        self.tia_mode.setToolTip(
            tr('Профиль выгрузки TIA Portal: «Инженерная» пропускает дубли тегов (есть в TagTable), графику и циклы; «Полная» выгружает все объекты архивно.')
            if tia_selected else tr('Отметьте проект TIA Portal, чтобы выбрать профиль выгрузки.')
        )
        candidates = selected or ([row] if row else [])
        flex = any((p.get('metadata') or {}).get('has_wincc_flex') and p.get('format') != 'WINCC_FLEXIBLE'
                   for p in candidates)
        starter = any(is_integrated_starter(p) or (p.get('format')=='STARTER' and
                      (p.get('metadata') or {}).get('has_wincc_flex')) for p in candidates)
        plc = any(p.get('format')=='STEP7_CLASSIC' for p in candidates)
        standalone_flex = any(p.get('format')=='WINCC_FLEXIBLE' for p in candidates)
        standalone_starter = any(p.get('format')=='STARTER' for p in candidates)
        options = [('ПЛК + приводы','plc_and_starter'),('Только ПЛК','plc_only'),('Только приводы','starter_only')]
        if standalone_flex and not (flex or starter or plc):
            options = [('Только HMI','winccflex_only')]
        elif flex:
            if not starter:
                options = [options[1]]
            if not plc:
                options = [options[2]]
            options.append(('Только HMI','winccflex_only'))
            if plc:
                options.insert(0,('ПЛК + HMI','plc_and_winccflex'))
            if starter:
                options.insert(0,('Приводы + HMI','starter_and_winccflex'))
            if starter and plc:
                options.insert(0,('ПЛК + приводы + HMI','plc_and_starter_and_winccflex'))
        selector = self.starter_scope
        native_plc = any((p.get('metadata') or {}).get('classic_route') == 'NATIVE_READER' for p in candidates)
        previous_scope = selector.currentData()
        entered_native = native_plc and not getattr(self, '_native_plc_scope', False)
        self._native_plc_scope = native_plc
        blocked = selector.blockSignals(True)
        if [selector.itemData(i) for i in range(selector.count())] != [value for _,value in options]:
            selector.clear()
            for title, value in options:
                selector.addItem(title,value)
            if native_plc and not entered_native:
                selector.setCurrentIndex(selector.findData(previous_scope))
        if native_plc and (entered_native or selector.findData(previous_scope) < 0):
            selector.setCurrentIndex(selector.findData('plc_only'))
        selector.blockSignals(blocked)
        selector.setEnabled(flex or starter)
        selector.set_available(plc, starter or standalone_starter, flex or standalone_flex)
        selector.setAccessibleName('Состав выгрузки: ПЛК, приводы, HMI')
        selector.setToolTip('Выберите компоненты для выгрузки (ПЛК, приводы STARTER, панели HMI WinCC flexible). Для каждой среды создаётся отдельное задание.')
        unavailable = [project for project in visible if project.get('ready') is not True]
        self.project_inspector_toggle.setText(f"{tr('Причины')} ({len(unavailable)})")
        self.project_inspector_toggle.setAccessibleName(tr(f'Причины неготовности ({len(unavailable)})'))
        if not self.project_inspector.isHidden():
            self.project_inspector.set_projects(row, unavailable)
        can_queue = bool(selected)
        self.export_selected_button.setEnabled(can_queue)
        self.export_selected_button.setToolTip(tr('Добавить выбранные исходные проекты со всеми доступными компонентами в общую очередь.')
            if can_queue or not selected else tr('У выбранных проектов есть препятствия. Наведите на готовность для пояснения.'))
        configured = self.browser_config.get('sources') and self.browser_config.get('destination')
        can_read_com = self.using_classic_catalog() and self._classic_raw_rows is None and configured
        scope = self.starter_scope.currentData()
        self.export_filtered_button.setEnabled(
            bool(can_read_com) or any(not self._scoped_project_issue(project, scope) for project in visible))
        self._sync_backup_button_state()

    def build_raws(self):
        from factory_desktop.ui.engineering_browser import EngineeringBrowser

        layout = self.page(top_margin=0)
        self.raw_model = RecordModel([('Объект', 'name')], parent=self)
        self.engineering_browser = EngineeringBrowser(self.workspace,self.tasks,self)
        self.raw_browser = self.engineering_browser.raw_browser
        self._raw_tree_dirty = False
        self._raw_artifacts_loading = False
        self._tia_raw_loading = False
        layout.addWidget(self.engineering_browser, 1)
        self.raw_hash_button = self.raw_browser.preview.raw_hash_button
        self.raw_check_button = self.raw_browser.preview.raw_check_button
        self.raw_hash_button.clicked.connect(self.verify_raw_hash)
        self.raw_check_button.clicked.connect(self.raw_for_verification)
        self.raw_browser.selection_changed.connect(self._update_raw_actions)
        self.engineering_browser.stack.currentChanged.connect(self._update_raw_actions)
        self._update_raw_actions()

    def _update_raw_actions(self, *args):
        viewing_raw = self.engineering_browser.stack.currentWidget() is self.raw_browser
        self.raw_browser.preview.set_raw_actions_active(viewing_raw)

    def build_jobs(self):
        self.build_operator_jobs()
    def build_legacy_jobs(self):
        layout=self.page()
        self.queue_submission_status=QLabel();self.queue_submission_status.setObjectName('queueSubmissionStatus');self.queue_submission_status.setWordWrap(True);self.queue_submission_status.hide();layout.addWidget(self.queue_submission_status)
        self.overall_progress_title=QLabel('Общая выгрузка · пакет не выбран');layout.addWidget(self.overall_progress_title)
        self.overall_progress_bar=ExportProgressBar();self.overall_progress_bar.setObjectName('overallExportProgress');self.overall_progress_bar.setRange(0,100);self.overall_progress_bar.show_progress(0);self.overall_progress_bar.setFormat('Нет выбранного пакета');layout.addWidget(self.overall_progress_bar)
        self.overall_progress_details=QLabel('Проекты: —');self.overall_progress_details.setWordWrap(True);layout.addWidget(self.overall_progress_details)
        self.progress_title=QLabel('Текущий проект · ожидание'); layout.addWidget(self.progress_title)
        self.progress_bar=ExportProgressBar(); self.progress_bar.setObjectName('projectExportProgress');self.progress_bar.setRange(0,100); self.progress_bar.show_progress(0); self.progress_bar.setFormat('Ожидание данных'); layout.addWidget(self.progress_bar)
        self.progress_details=QLabel('Прошло: —'); self.progress_details.setWordWrap(True); layout.addWidget(self.progress_details)
        self.job_table,self.job_model,self.job_proxy=table(JOB_COLUMNS); layout.addWidget(self.job_table,1); self.job_model.header_tips=JOB_COLUMN_TIPS; self.job_table.setColumnWidth(0,310); self.job_table.setColumnWidth(1,155); self.job_table.setColumnWidth(2,210); self.job_table.doubleClicked.connect(lambda:show_text(self,'Сведения о задании',self.job_proxy.record(self.job_table.currentIndex())))
        self.job_table.selectionModel().selectionChanged.connect(self.update_classic_cleanup_control)
        self.job_table.clicked.connect(self.open_history_job)
        self.job_table.activated.connect(self.open_history_job)
        controls=QHBoxLayout()
        self.resume_button = button('Продолжить / повторить', self.queue_resume)
        controls.addWidget(self.resume_button)
        for label,callback in [('Остановить проект',self.queue_stop),('Диагностика',self.queue_diagnostics)]:controls.addWidget(button(label,callback))
        self.classic_cleanup_button=button('Проверить завершение STEP 7',self.queue_classic_cleanup)
        self.classic_cleanup_button.hide()
        controls.addWidget(self.classic_cleanup_button)
        controls.addStretch()
        self.queue_history=QCheckBox('Показать историю')
        self.queue_history.setToolTip('Выберите задание в таблице, чтобы увидеть его прогресс. Снимите флажок для возврата к текущему пакету.')
        self.queue_history.toggled.connect(self.toggle_queue_history)
        controls.addWidget(self.queue_history)
        more=MotionToolButton();more.setText('Ещё');more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu=QMenu(more)
        self.stop_batch_action=menu.addAction('Остановить весь пакет', self.queue_stop_batch)
        for label, callback in [('Демо · 3 проекта', self.queue_demo), ('Пересобрать общий индекс', self.queue_rebuild),
                                ('Использовать индекс выбранного задания', self.adopt_index)]:
            menu.addAction(label, callback)
        more.setMenu(menu);controls.addWidget(more)
        layout.addLayout(controls)
    def build_checks(self):
        # Reserve public page 4. The settings workspace hosts these controls on demand.
        self.page(top_margin=0)
        self.checks_panel = QWidget()
        layout = QVBoxLayout(self.checks_panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self._settings_heading(layout, SettingsSection.CHECKS)
        card, inputs = self._settings_card('Данные для проверки')
        self.check_project = combo()
        self.check_project.setObjectName('verificationProject')
        self.check_raw = combo()
        self.check_raw.setObjectName('verificationRaw')
        fields_grid = QGridLayout()
        fields_grid.setContentsMargins(0, 0, 0, 0)
        fields_grid.setHorizontalSpacing(12)
        fields_grid.setVerticalSpacing(10)
        fields_grid.setColumnMinimumWidth(0, 185)
        fields_grid.setColumnStretch(1, 1)
        for row_idx, (label, field) in enumerate((('Исходный проект', self.check_project), ('Существующая RAW-выгрузка', self.check_raw))):
            field.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            lbl = QLabel(label)
            lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            fields_grid.addWidget(lbl, row_idx, 0)
            fields_grid.addWidget(field, row_idx, 1)
        inputs.addLayout(fields_grid)
        self._checks_generation = -1
        self.check_project.currentIndexChanged.connect(self.populate_raw_choices)
        checks = QHBoxLayout()
        checks.setSpacing(8)
        self.verify_button = button('Проверить соответствие', self.run_verification)
        self.verify_button.setMinimumWidth(195)
        checks.addWidget(self.verify_button)
        deep = QPushButton('Глубокая проверка · не подключена')
        deep.setEnabled(False)
        deep.setToolTip('Требуется отдельный integration gate и native exclusive admission.')
        checks.addWidget(deep)
        checks.addStretch()
        inputs.addLayout(checks)
        layout.addWidget(card)

        self.check_result = QPlainTextEdit()
        self.check_result.setReadOnly(True)
        self.check_result.setPlainText('Проверка ещё не выполнялась.')
        layout.addWidget(self.check_result, 1)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(button('Экспорт результата проверки', self.export_verifications))
        actions.addWidget(button('Проверить подключённый индекс Consumer', self.verify_consumer_index))
        actions.addStretch()
        layout.addLayout(actions)
    def build_statistics(self):
        layout=self.page(); note=QLabel('Показатели вычисляются из источников. Native objects, RAW hashes и parent-content members учитываются раздельно.'); note.setWordWrap(True); layout.addWidget(note)
        self.stats_view,self.stats_model,self.stats_proxy=table([('Показатель','label'),('Значение','value'),('Примечание','note')]); self.stats_view.setColumnWidth(0,460); self.stats_view.setColumnWidth(1,180); layout.addWidget(self.stats_view,1)
        layout.addWidget(button('Экспорт статистики',lambda:self.save_report('statistics',self.snapshot.get('statistics',{}))))
    def build_log(self):
        # Reserve public page 6 for the same settings workspace as page 7.
        self.page(top_margin=0)
        self.log_panel=QWidget(); layout=QVBoxLayout(self.log_panel)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(10)
        self._settings_heading(layout, SettingsSection.LOG)
        row=QHBoxLayout(); row.addWidget(QLabel('Ошибки операций'),1); row.addWidget(button('Экспорт диагностического отчёта',self.export_diagnostics)); layout.addLayout(row)
        columns=[('Ошибка / FACT','message'),('Этап','stage'),('Severity','severity'),('Время','timestamp'),('Occurrence','project_id'),('Worker','worker_version'),('Retry','retry_eligibility'),('Evidence','evidence')]
        self.error_table,self.error_model,self.error_proxy=table(columns); layout.addWidget(self.error_table,1)
        self.log_view=QPlainTextEdit(); self.log_view.setReadOnly(True); self.log_view.setMaximumHeight(230); layout.addWidget(self.log_view,1)
        self.error_table.doubleClicked.connect(lambda:show_text(self,'Диагностика операции',self.error_proxy.record(self.error_table.currentIndex())))
    def build_settings(self):
        """Create a two-column workspace shared by public pages 4, 6 and 7."""
        layout = self.page(top_margin=0)
        self.settings_panel = QWidget()
        columns = QHBoxLayout(self.settings_panel)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(14)
        self.settings_sections = QListWidget()
        self.settings_sections.setObjectName('settingsSections')
        self.settings_sections.setAccessibleName('Разделы настроек')
        self.settings_sections.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.settings_sections.setFixedWidth(188)
        self.settings_sections.addItems([tr(title) for title, _ in SETTINGS_SECTIONS])
        columns.addWidget(self.settings_sections)
        self.settings_stack = QStackedWidget()
        columns.addWidget(self.settings_stack, 1)
        layout.addWidget(self.settings_panel)

        self._build_general_settings(self._settings_form(SettingsSection.GENERAL))
        self._build_source_settings(self._settings_form(SettingsSection.SOURCES))
        self._build_environment_settings(self._settings_form(SettingsSection.ENVIRONMENT))
        self._build_backup_settings(self._settings_form(SettingsSection.BACKUP))
        self.settings_stack.addWidget(self.log_panel)
        self.settings_stack.addWidget(self.checks_panel)
        self._last_settings_section = SettingsSection.GENERAL
        self.settings_sections.setCurrentRow(SettingsSection.GENERAL)
        self.settings_sections.currentRowChanged.connect(self._show_settings_section)

    def _settings_form(self, section):
        """Allow long content within each section to scroll independently."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setMaximumWidth(960)
        form = QVBoxLayout(body)
        form.setContentsMargins(0, 0, 8, 8)
        form.setSpacing(12)
        self._settings_heading(form, section)
        scroll.setWidget(body)
        self.settings_stack.addWidget(scroll)
        return form

    @staticmethod
    def _settings_heading(form, section):
        """Insert the section title and its description above the section's controls."""
        name, description = SETTINGS_SECTIONS[section]
        heading = QVBoxLayout()
        heading.setSpacing(4)
        title = QLabel(name)
        title.setObjectName('settingsSectionTitle')
        heading.addWidget(title)
        note = QLabel(description)
        note.setObjectName('settingsDescription')
        note.setWordWrap(True)
        heading.addWidget(note)
        form.addLayout(heading)

    @staticmethod
    def _settings_card(name, kind='settingsCard'):
        """Create a named card and return its layout for the section's live controls."""
        card = QFrame()
        card.setObjectName(kind)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        contents = QVBoxLayout(card)
        contents.setContentsMargins(16, 12, 16, 12)
        contents.setSpacing(10)
        title = QLabel(name)
        title.setObjectName('settingsCardTitle')
        title.setWordWrap(True)
        contents.addWidget(title)
        return card, contents

    def _build_general_settings(self, form):
        """Add appearance, application options and the selectable workspace path."""
        appearance_card, appearance_controls = self._settings_card('Оформление и интерфейс')
        appearance = QGridLayout()
        appearance.setContentsMargins(0, 0, 0, 0)
        appearance.setHorizontalSpacing(12)
        appearance.setVerticalSpacing(10)
        appearance.setColumnMinimumWidth(0, 210)
        appearance.setColumnStretch(2, 1)
        appearance.addWidget(QLabel(tr('Тема интерфейса')), 0, 0)
        self.theme_combo = combo()
        for theme, label in THEME_LABELS.items():
            self.theme_combo.addItem(tr(label), theme)
        self.theme_combo.setAccessibleName(tr('Тема интерфейса'))
        self.theme_combo.setFixedWidth(240)
        def choose_theme(_):
            target = self.theme_combo.currentData()
            if target is None or target == self.theme:
                return
            if self.isVisible():
                theme_reveal.switch_theme(self, target, origin_widget=self.theme_combo)
            else:
                self.set_theme(target)

        self.theme_combo.currentIndexChanged.connect(choose_theme)
        appearance.addWidget(self.theme_combo, 0, 1)
        appearance.addWidget(QLabel(tr('Язык интерфейса')), 1, 0)
        self.language_combo = combo()
        for code, label in SUPPORTED_LANGUAGES:
            self.language_combo.addItem(label, code)
        self.language_combo.setAccessibleName(tr('Язык интерфейса'))
        self.language_combo.setFixedWidth(240)
        def choose_language(_):
            target = self.language_combo.currentData()
            if target and target != self.language:
                self.set_language(target)
        self.language_combo.currentIndexChanged.connect(choose_language)
        appearance.addWidget(self.language_combo, 1, 1)
        appearance.addWidget(QLabel(tr('Эффекты')), 2, 0)
        self.animations_toggle = QCheckBox(tr('Плавные анимации'))
        self.animations_toggle.setChecked(self.settings.get('animations', True))
        self.animations_toggle.toggled.connect(self.set_animations)
        appearance.addWidget(self.animations_toggle, 2, 1)
        appearance_controls.addLayout(appearance)
        self.animations_system_hint = QLabel('Анимации ограничены настройкой Windows «Эффекты анимации».')
        self.animations_system_hint.setObjectName('muted')
        self.animations_system_hint.setWordWrap(True)
        appearance_controls.addWidget(self.animations_system_hint)
        self._refresh_animations_hint()
        form.addWidget(appearance_card)

        export_card, export_controls = self._settings_card('Выгрузка и совместимость')
        self.auto_progress = QCheckBox('Обновлять ход выгрузки каждую секунду')
        self.auto_progress.setChecked(True)
        export_controls.addWidget(self.auto_progress)
        self.archive_mode = QCheckBox('Использовать прежний принятый архив CF1')
        self.archive_mode.setChecked(self.browser_config.get('mode') == 'archive')
        self.archive_mode.toggled.connect(lambda enabled: self._save_browser_config(mode='archive' if enabled else 'local'))
        export_controls.addWidget(self.archive_mode)
        ram_row = QGridLayout()
        ram_row.setContentsMargins(0, 4, 0, 0)
        ram_row.setHorizontalSpacing(12)
        ram_row.setColumnMinimumWidth(0, 185)
        ram_row.setColumnStretch(1, 1)
        ram_row.addWidget(QLabel(tr('При нехватке ОЗУ (< 1 ГБ)')), 0, 0)
        self.low_memory_policy_combo = combo()
        for policy_key, policy_label in LOW_MEMORY_POLICY_LABELS.items():
            self.low_memory_policy_combo.addItem(tr(policy_label), policy_key)
        self.low_memory_policy_combo.setAccessibleName(tr('При нехватке ОЗУ (< 1 ГБ)'))
        self.low_memory_policy_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.low_memory_policy_combo.setMinimumContentsLength(16)
        self.low_memory_policy_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.low_memory_policy_combo.setMaximumWidth(300)
        from coordinator.settings import load_settings as _load_ws_settings
        try:
            initial_policy = _load_ws_settings(self.workspace).low_memory_policy
        except (OSError, ValueError):
            initial_policy = 'ask'
        self._sync_low_memory_policy_ui(initial_policy)
        def choose_low_memory_policy(_):
            target = self.low_memory_policy_combo.currentData()
            if target:
                self._apply_low_memory_policy(target)
        self.low_memory_policy_combo.currentIndexChanged.connect(choose_low_memory_policy)
        ram_row.addWidget(self.low_memory_policy_combo, 0, 1)
        export_controls.addLayout(ram_row)
        ram_hint = QLabel(
            'Определяет действие перед запуском и во время выгрузки при свободной ОЗУ ниже 1 ГБ. '
            'Флажок «Запомнить и больше не спрашивать» в окне предупреждения меняет это правило.'
        )
        ram_hint.setObjectName('muted')
        ram_hint.setWordWrap(True)
        export_controls.addWidget(ram_hint)
        self._build_reliability_settings_controls(export_controls)
        form.addWidget(export_card)

        workspace_card, workspace_controls = self._settings_card('Рабочая папка')
        workspace_label = QLabel(str(self.workspace))
        workspace_label.setObjectName('settingsPathBox')
        workspace_label.setTextFormat(Qt.TextFormat.PlainText)
        workspace_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        workspace_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        workspace_label.setWordWrap(True)
        workspace_label.setProperty('mono', True)
        workspace = QHBoxLayout()
        workspace.setSpacing(8)
        workspace.addWidget(workspace_label, 1)
        open_ws = button('Открыть папку', lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.workspace))))
        open_ws.setMinimumWidth(132)
        workspace.addWidget(open_ws)
        workspace_controls.addLayout(workspace)
        form.addWidget(workspace_card)
        form.addStretch()

    def _sync_low_memory_policy_ui(self, policy: str) -> None:
        """Reflect the persisted low-RAM policy in the Settings combobox without re-saving."""
        combo_box = getattr(self, 'low_memory_policy_combo', None)
        if combo_box is None:
            return
        idx = combo_box.findData(policy)
        if idx >= 0:
            with QSignalBlocker(combo_box):
                combo_box.setCurrentIndex(idx)

    def _build_reliability_settings_controls(self, controls):
        """Expose timeouts, temporary folder, verification policies, and per-project overrides."""
        from PySide6.QtWidgets import QSpinBox
        from coordinator.settings import (
            DEFAULT_TIMEOUT_LIMITS,
            clear_project_override,
            load_settings,
            set_resource_limits,
            set_scratch_directory,
            set_verification_policy,
        )

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFrameShadow(QFrame.Shadow.Sunken)
        controls.addWidget(divider)

        subhead = QLabel(tr('Надёжность выгрузки и политики проверок'))
        subhead.setObjectName('settingsCardTitle')
        subhead.setWordWrap(True)
        controls.addWidget(subhead)

        self._reliability_policy_labels = {
            'completeness_check': {
                'strict': 'Сразу после выгрузки',
                'deferred': 'Отложить (сохранить доступное)',
            },
            'delivery_sha_recheck': {
                'immediate': 'Сразу после копирования',
                'deferred': 'Отложить (проверить позже)',
            },
            'source_freshness_check': {
                'strict': 'Проверять перед запуском',
                'skip': 'Не проверять заранее',
            },
        }

        policy_grid = QGridLayout()
        policy_grid.setContentsMargins(0, 0, 0, 0)
        policy_grid.setHorizontalSpacing(12)
        policy_grid.setVerticalSpacing(8)
        policy_grid.setColumnMinimumWidth(0, 185)
        policy_grid.setColumnStretch(1, 1)

        self.verification_policy_combos = {}
        policy_rows = (
            ('completeness_check', 'Проверка полноты'),
            ('delivery_sha_recheck', 'Повторная сверка SHA-256'),
            ('source_freshness_check', 'Актуальность исходника'),
        )
        for row_idx, (field_key, title_text) in enumerate(policy_rows):
            policy_grid.addWidget(QLabel(tr(title_text)), row_idx, 0)
            box = combo()
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(16)
            box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            box.setMaximumWidth(300)
            box.setAccessibleName(tr(title_text))
            for opt_key, opt_label in self._reliability_policy_labels[field_key].items():
                box.addItem(tr(opt_label), opt_key)
            def _on_policy_change(_idx, key=field_key, widget=box):
                target = widget.currentData()
                if not target:
                    return
                try:
                    set_verification_policy(self.workspace, {key: target})
                except (OSError, ValueError) as exc:
                    self.log(f'Не удалось сохранить политику проверки {key}: {exc}')
            box.currentIndexChanged.connect(_on_policy_change)
            policy_grid.addWidget(box, row_idx, 1)
            self.verification_policy_combos[field_key] = box
        controls.addLayout(policy_grid)

        shield = QLabel(tr('Защита оригинального проекта (read-only) сохраняется во всех режимах.'))
        shield.setObjectName('muted')
        shield.setWordWrap(True)
        controls.addWidget(shield)

        scratch_label = QLabel(tr('Временная папка'))
        controls.addWidget(scratch_label)
        scratch_row = QHBoxLayout()
        scratch_row.setContentsMargins(0, 0, 0, 0)
        scratch_row.setSpacing(8)
        self.scratch_directory_edit = QLineEdit()
        self.scratch_directory_edit.setReadOnly(True)
        self.scratch_directory_edit.setMinimumWidth(80)
        self.scratch_directory_edit.setPlaceholderText(tr('По умолчанию (внутри рабочей области)'))
        scratch_row.addWidget(self.scratch_directory_edit, 1)

        def _choose_scratch():
            chosen = QFileDialog.getExistingDirectory(
                self, tr('Выберите временную папку'),
                self.scratch_directory_edit.text() or str(self.workspace),
            )
            if not chosen:
                return
            try:
                set_scratch_directory(self.workspace, chosen)
                self._refresh_reliability_settings_ui()
            except (OSError, ValueError) as exc:
                self.log(f'Не удалось задать временную папку: {exc}')

        def _clear_scratch():
            try:
                set_scratch_directory(self.workspace, None)
                self._refresh_reliability_settings_ui()
            except (OSError, ValueError) as exc:
                self.log(f'Не удалось сбросить временную папку: {exc}')

        scratch_browse = button('Выбрать…', _choose_scratch)
        scratch_browse.setMinimumWidth(96)
        scratch_row.addWidget(scratch_browse)
        scratch_reset = button('Сбросить', _clear_scratch)
        scratch_reset.setMinimumWidth(88)
        scratch_row.addWidget(scratch_reset)
        controls.addLayout(scratch_row)

        timeout_grid = QGridLayout()
        timeout_grid.setContentsMargins(0, 4, 0, 0)
        timeout_grid.setHorizontalSpacing(12)
        timeout_grid.setVerticalSpacing(6)
        timeout_grid.setColumnMinimumWidth(0, 185)
        timeout_grid.setColumnStretch(2, 1)
        self.timeout_spins = {}
        timeout_specs = (
            ('tia_total_timeout_seconds', 'Таймаут TIA (сек.)'),
            ('tia_open_timeout_seconds', 'Открытие TIA (сек.)'),
            ('classic_timeout_seconds', 'Таймаут Classic (сек.)'),
            ('starter_timeout_seconds', 'Таймаут STARTER (сек.)'),
            ('winccflex_timeout_seconds', 'Таймаут WinCC flex (сек.)'),
        )
        for idx, (limit_key, label_text) in enumerate(timeout_specs):
            timeout_grid.addWidget(QLabel(tr(label_text)), idx, 0)
            spin = QSpinBox()
            spin.setRange(30, 86400)
            spin.setSingleStep(60)
            spin.setValue(DEFAULT_TIMEOUT_LIMITS[limit_key])
            spin.setFixedWidth(130)
            timeout_grid.addWidget(spin, idx, 1)
            self.timeout_spins[limit_key] = spin
        controls.addLayout(timeout_grid)

        timeout_actions = QHBoxLayout()
        timeout_actions.setSpacing(8)
        def _save_limits():
            try:
                current = dict(load_settings(self.workspace).resource_limits)
                for key, spin in self.timeout_spins.items():
                    val = int(spin.value())
                    if val != DEFAULT_TIMEOUT_LIMITS[key]:
                        current[key] = val
                    else:
                        current.pop(key, None)
                set_resource_limits(self.workspace, current)
                self._refresh_reliability_settings_ui()
                self.statusBar().showMessage(tr('Лимиты времени выгрузки сохранены.'), 6000)
            except (OSError, ValueError) as exc:
                self.log(f'Не удалось сохранить лимиты выгрузки: {exc}')

        def _reset_limits():
            try:
                current = dict(load_settings(self.workspace).resource_limits)
                for key in self.timeout_spins:
                    current.pop(key, None)
                set_resource_limits(self.workspace, current)
                self._refresh_reliability_settings_ui()
                self.statusBar().showMessage(tr('Таймауты сброшены к значениям по умолчанию.'), 6000)
            except (OSError, ValueError) as exc:
                self.log(f'Не удалось сбросить лимиты выгрузки: {exc}')

        self.save_limits_button = button('Сохранить лимиты', _save_limits)
        self.reset_limits_button = button('По умолчанию', _reset_limits)
        timeout_actions.addWidget(self.save_limits_button)
        timeout_actions.addWidget(self.reset_limits_button)
        timeout_actions.addStretch()
        controls.addLayout(timeout_actions)

        overrides_row = QHBoxLayout()
        overrides_row.setSpacing(8)
        self.project_overrides_summary = QLabel()
        self.project_overrides_summary.setObjectName('muted')
        self.project_overrides_summary.setWordWrap(True)
        overrides_row.addWidget(self.project_overrides_summary, 1)

        def _clear_all_overrides():
            try:
                saved = dict(load_settings(self.workspace).project_overrides)
                for key, entry in saved.items():
                    clear_project_override(self.workspace, entry.get('source_path') or key)
                self._refresh_reliability_settings_ui()
            except (OSError, ValueError) as exc:
                self.log(f'Не удалось сбросить настройки проектов: {exc}')

        self.clear_project_overrides_button = button('Сбросить сохранённые', _clear_all_overrides)
        overrides_row.addWidget(self.clear_project_overrides_button)
        controls.addLayout(overrides_row)

        self._refresh_reliability_settings_ui()

    def _retranslate_reliability_controls(self):
        labels = getattr(self, '_reliability_policy_labels', {})
        for field_key, box in getattr(self, 'verification_policy_combos', {}).items():
            mapping = labels.get(field_key, {})
            with QSignalBlocker(box):
                for idx in range(box.count()):
                    opt_key = box.itemData(idx)
                    if opt_key in mapping:
                        box.setItemText(idx, tr(mapping[opt_key]))
        self._refresh_reliability_settings_ui()

    def _refresh_reliability_settings_ui(self):
        if not hasattr(self, 'verification_policy_combos'):
            return
        from coordinator.settings import DEFAULT_TIMEOUT_LIMITS, load_settings
        try:
            ws = load_settings(self.workspace)
        except (OSError, ValueError):
            return
        for field_key, box in self.verification_policy_combos.items():
            idx = box.findData(ws.verification_policy.get(field_key))
            if idx >= 0:
                with QSignalBlocker(box):
                    box.setCurrentIndex(idx)
        self.scratch_directory_edit.setText(str(ws.scratch_root) if ws.scratch_root else '')
        for key, spin in self.timeout_spins.items():
            with QSignalBlocker(spin):
                spin.setValue(int(ws.resource_limits.get(key, DEFAULT_TIMEOUT_LIMITS[key])))
        count = len(ws.project_overrides)
        if count:
            self.project_overrides_summary.setText(
                tr('Сохранённых индивидуальных настроек проектов: {count}.').format(count=count)
            )
            self.clear_project_overrides_button.setVisible(True)
        else:
            self.project_overrides_summary.setText(
                tr('Индивидуальные настройки проектов задаются из карточки задания («Настройки проекта…»).')
            )
            self.clear_project_overrides_button.setVisible(False)

    def _build_source_settings(self, form):
        """Reuse project source policies and the shared output-directory field."""
        output_card, output_controls = self._settings_card('Папка выгрузки')
        output = QHBoxLayout()
        output.setSpacing(8)
        output.addWidget(self.output_directory_edit, 1)
        choose = button('Выбрать…', self.choose_output_directory)
        choose.setAccessibleName('Выбрать папку выгрузки')
        choose.setMinimumWidth(112)
        output.addWidget(choose)
        open_out = button('Открыть папку', self.open_output_directory)
        open_out.setMinimumWidth(132)
        output.addWidget(open_out)
        output_controls.addLayout(output)
        form.addWidget(output_card)

        source_card, source_controls = self._settings_card('Источники проектов')
        self.build_source_preferences(source_controls)
        source = QHBoxLayout()
        source.setSpacing(8)
        add_folder = button('Добавить папку проектов…', self.choose_project_source_folder)
        add_folder.setMinimumWidth(212)
        source.addWidget(add_folder)
        add_file = button('Добавить файл проекта…', self.choose_project_source_file)
        add_file.setMinimumWidth(212)
        source.addWidget(add_file)
        source.addStretch()
        source_controls.addLayout(source)
        notice = QLabel('Некоторые Siemens API могут изменять открываемый проект. Для выгрузки рекомендуется заранее подготовить рабочие копии. Исходный каталог выбирается пользователем.')
        notice.setWordWrap(True)
        notice.setObjectName('muted')
        source_controls.addWidget(notice)
        form.addWidget(source_card)
        form.addStretch()

    def _environment_card(self, name, state, actions=()):
        """Build a diagnostics card with a live pill and compact, explicit checks."""
        card, contents = self._settings_card(name, 'environmentCard')
        contents.setSpacing(8)
        pill = QLabel(state)
        pill.setObjectName('statusPill')
        pill.setProperty('tone', 'neutral')
        contents.addWidget(pill, 0, Qt.AlignmentFlag.AlignLeft)
        for action in actions:
            action.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            action.setMaximumWidth(250)
            contents.addWidget(action)
        return card, pill

    def _build_environment_settings(self, form):
        """Display cached results and keep native diagnostics behind explicit actions."""
        from .ui_kit import LoadingIndicator

        grid = QGridLayout()
        grid.setObjectName('settingsDiagnosticsGrid')
        grid.setSpacing(10)
        grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.classic_settings_check_button = self.classic_check_button
        classic, self.classic_environment_pill = self._environment_card(
            'STEP 7 Classic', 'Среда не проверена',
            (self.classic_catalog_button, self.classic_check_button),
        )
        self.classic_engine_combo = combo()
        self.classic_engine_combo.setAccessibleName(tr('Движок выгрузки Classic'))
        self.classic_engine_combo.addItem('NativeReader', 'native_reader')
        self.classic_engine_combo.addItem('SIMATIC Manager (COM)', 'com_legacy')
        self.classic_engine_combo.setCurrentIndex(
            self.classic_engine_combo.findData(self._classic_export_engine())
        )
        self.classic_engine_combo.currentIndexChanged.connect(self._change_classic_export_engine)
        classic.layout().addWidget(self.classic_engine_combo)
        self.classic_settings_activity = LoadingIndicator()
        classic.layout().addWidget(self.classic_settings_activity)
        classic.layout().addStretch()
        tia, self.tia_environment_pill = self._environment_card(
            'TIA Portal (V15.1–V18)', 'Среда не проверена', (self.tia_check_button,),
        )
        tia.layout().addStretch()
        ram, self.ram_environment_pill = self._environment_card('Оперативная память (ОЗУ)', '—')
        ram.layout().addStretch()
        summary, summary_controls = self._settings_card('Сводка диагностики')
        summary_controls.setSpacing(8)
        self.environment_status.setTextFormat(Qt.TextFormat.PlainText)
        self.environment_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.environment_status.setWordWrap(True)
        self.environment_status.setObjectName('settingsDescription')
        self.environment_status.show()
        summary_controls.addWidget(self.environment_status)
        identity = button('Подключить привязки Classic', self.classic_identity)
        identity.setAccessibleName('Подключить привязки машин Classic')
        identity.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        identity.setMaximumWidth(250)
        summary_controls.addWidget(identity)
        summary_controls.addStretch()
        grid.addWidget(classic, 0, 0)
        grid.addWidget(tia, 0, 1)
        grid.addWidget(ram, 1, 0)
        grid.addWidget(summary, 1, 1)
        form.addLayout(grid)
        # Keep settingsDiagnosticsGrid strictly 2x2; align STARTER and WinCC flexible
        # in a matching 2-column row directly below it.
        extra_grid = QGridLayout()
        extra_grid.setSpacing(10)
        extra_grid.setColumnStretch(0, 1)
        extra_grid.setColumnStretch(1, 1)
        starter_card, self.starter_environment_pill = self._environment_card(
            'Siemens STARTER (COM x86)', 'Среда не проверена', (self.starter_check_button,),
        )
        starter_card.layout().addStretch()
        flex_card, self.winccflex_environment_pill = self._environment_card(
            'WinCC flexible 2008 · SQL Server', 'Среда не проверена', (self.winccflex_check_button,),
        )
        flex_card.layout().addStretch()
        extra_grid.addWidget(starter_card, 0, 0)
        extra_grid.addWidget(flex_card, 0, 1)
        form.addLayout(extra_grid)
        form.addStretch()

    def _build_backup_settings(self, form):
        """Group backup creation and use of saved data around their existing actions."""
        self.backup_folder_button = button('Папка резервных копий…', self.configure_backup)
        for name, actions in (
            ('Хранение и сохранение', (
                (self.backup_folder_button, 'Выберите папку для резервных копий.'),
                (button('Сохранить очередь и результаты', self.snapshot_now), 'Создайте резервную копию сейчас.'),
            )),
            ('Подключение и восстановление', (
                (button('Подключить сохранённые пакеты', self.configure_consumer), 'Откройте сохранённые пакеты в библиотеке.'),
                (button('Восстановить в новый каталог…', self.restore_workspace), 'Выберите новую папку для восстановления.'),
            )),
        ):
            card, contents = self._settings_card(name)
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(10)
            grid.setColumnMinimumWidth(0, 238)
            grid.setColumnStretch(1, 1)
            for row_idx, (action, description) in enumerate(actions):
                action.setFixedWidth(238)
                grid.addWidget(action, row_idx, 0)
                note = QLabel(description)
                note.setObjectName('settingsDescription')
                note.setWordWrap(True)
                grid.addWidget(note, row_idx, 1)
            contents.addLayout(grid)
            form.addWidget(card)
        form.addStretch()

    def show_page(self, page):
        """Open a public stack page, retaining the current library workspace on page 2."""
        if page in (4, 6, 7):
            section = {4: SettingsSection.CHECKS, 6: SettingsSection.LOG,
                       7: self._last_settings_section}[page]
            if page == 7 and self._classic_refreshing:
                section = SettingsSection.ENVIRONMENT
            self._show_settings_section(section)
            return
        if page not in (0, 1, 2, 3, 5):
            return
        route = {1: ShellSection.PROJECTS, 3: ShellSection.JOBS, 2: ShellSection.CATALOGUE}.get(page, ShellSection.SETTINGS)
        self._select_sidebar(route)
        title = tr({0: 'Обзор', 5: 'Статистика'}.get(page, self.nav.labels[route]))
        self._activate_page(page, title)

    def change_page(self, index):
        """Dispatch a sidebar selection, including direct routes into the library."""
        browser = self.engineering_browser
        jump = {
            ShellSection.CATALOGUE: browser.show_catalogue,
            ShellSection.INDEX: browser.show_library_index,
            ShellSection.TRANSFER: browser.show_transfer,
            ShellSection.DIAGNOSTICS: browser.show_live_diagnostics,
        }.get(index)
        if jump is not None:
            jump()
            self.show_page(2)
            return
        page = {ShellSection.PROJECTS: 1, ShellSection.JOBS: 3, ShellSection.SETTINGS: 7}.get(index)
        if page is not None:
            self.show_page(page)

    def _select_sidebar(self, section):
        """Synchronize the highlight without reissuing a route into the library."""
        with QSignalBlocker(self.nav):
            self.nav.setCurrentRow(section)

    def _show_settings_section(self, section):
        """Move the shared settings workspace to the matching public stack page.

        A single widget owns the settings list and both diagnostic views. Moving
        it preserves verification selection, log state and the public page IDs.
        """
        if section < 0:
            return
        page = {SettingsSection.CHECKS: 4, SettingsSection.LOG: 6}.get(section, 7)
        host = self.pages.widget(page)
        had_focus = self.settings_sections.hasFocus()
        if self.settings_panel.parentWidget() is not host:
            host.layout().addWidget(self.settings_panel)
        with QSignalBlocker(self.settings_sections):
            self.settings_sections.setCurrentRow(section)
        self.settings_stack.setCurrentIndex(section)
        if page == 7:
            self._last_settings_section = section
        self._select_sidebar(ShellSection.SETTINGS)
        self._activate_page(page, tr({4: 'Проверка результатов', 6: 'Журнал приложения'}.get(page, 'Настройки и диагностика')))
        self.settings_panel.show()
        if had_focus:
            self.settings_sections.setFocus()

    def _activate_page(self, index, title):
        """Switch the main stack and update shell controls for the active workspace."""
        changed = self.pages.currentIndex() != index
        self.clear_page_transition()
        self.pages.setCurrentIndex(index)
        self.title.setText(title)
        self.title.setToolTip(title)
        self._library_heading()
        projects_visible = (index == 1)
        if hasattr(self, 'create_backup_button'):
            self.create_backup_button.setVisible(projects_visible)
        if hasattr(self, 'backup_history_button'):
            self.backup_history_button.setVisible(projects_visible)
        self.update_refresh_button()
        if hasattr(self,'worker_status_label'):self._render_bottom_status()
        if index == 4:
            self.populate_checks()
        if index == 2:
            self.load_raw_tree()
        from factory_desktop.ui.motion import motion_enabled
        if changed and self.isVisible() and motion_enabled():
            self._page_veil.play()

    def clear_page_transition(self):
        if hasattr(self, '_page_veil'):
            self._page_veil.stop()
        else:
            self.page_transition.stop()
        self.pages.setGraphicsEffect(None)
    def _library_heading(self,*args):
        """Update the single shell row for the library route, including nested views."""
        browser = self.engineering_browser
        visible = self.pages.currentIndex() == 2
        page = browser.stack.currentWidget()
        top_level = page in (browser.catalogue, browser.index_browser, browser.transfer, browser.live_diagnostics)
        self.shell_back.setVisible(visible and not top_level)
        browser.storage_menu_button.setVisible(visible)
        browser.tools.setVisible(visible and page is browser.raw_browser and browser._current_system is None)
        if not visible:
            return
        section = ShellSection.CATALOGUE
        if page is browser.raw_browser:
            title = tr('Просмотр RAW')
            if browser._current_system:
                title += ' · ' + browser.pack_link.text()
        elif page is browser.documents:
            title = tr('Документация PDF')
            document = browser.documents.document_title.text()
            if browser.documents._view_name == 'viewer' and document:
                title += ' · ' + document
        elif page is browser.versions_page:
            title = tr('Версии RAW')
        elif page is browser.system_page:
            title = 'System Pack'
        elif page is browser.index_browser:
            section = ShellSection.INDEX
            title = tr(self.nav.labels[section])
        elif page is browser.transfer:
            section = ShellSection.TRANSFER
            title = tr('Перенос пакетов')
        elif page is browser.live_diagnostics:
            section = ShellSection.DIAGNOSTICS
            title = tr(self.nav.labels[section])
        else:
            title = tr(self.nav.labels[section])
        self._select_sidebar(section)
        self.title.setText(title)
        crumb = browser.crumb.text()
        self.title.setToolTip(crumb + '\n' + title if crumb and not top_level else title)

    def selected_project(self):
        return self.project_proxy.record(self.project_table.currentIndex())

    def selected_raw(self):
        return self.raw_browser.selected_raw()

    def selected_projects(self):
        return self.project_model.checked_projects()

    def tick_progress(self):
        if self.auto_progress.isChecked():
            was_loading = self.progress_loading
            self.refresh_progress()
            # When an async refresh was just started, let apply_operator_progress
            # render once instead of re-rendering the stale snapshot every second.
            if not was_loading and self.progress_loading:
                if self._progress_snapshot and self._export_running and hasattr(self, 'current_elapsed'):
                    current = self._progress_snapshot.get('current') or {}
                    elapsed = current.get('elapsed_seconds')
                    if elapsed is not None and not current.get('finished'):
                        from coordinator.progress import clock
                        self.current_elapsed.setText('Прошло: ' + clock(elapsed + int(time.monotonic() - self._progress_observed)))
                return
        if self._progress_snapshot:self.render_progress(self._progress_snapshot)
        if self._progress_snapshot and self._progress_snapshot.get('managed'):self.render_operator_controls(self._progress_snapshot)
    def current_project_rows(self):
        selected = self._selected_environment()
        return [row for row in self.project_model.rows if selected == 'Все' or row['environment'] == selected]

    def refresh_project_filters(self, *_):
        self.filter_projects()

    def filter_projects(self, *args):
        """Apply the combined table filters while leaving checkmarks in the model."""
        self.project_proxy.environment = self._selected_environment()
        sources = self.browser_config.get('sources', [])
        self.project_proxy.set_project_filters(self.project_search.text(),
                                               self.project_readiness_group.checkedButton().property('filterKey'),
                                               self.source_picker.filter_path, sources)
        self.update_project_diagnostics()

    def using_classic_catalog(self):
        return (self.local_catalog and self._selected_environment() == 'Simatic Manager'
                and self._classic_export_engine() == 'com_legacy')

    def _classic_export_engine(self):
        from coordinator.settings import load_settings

        return load_settings(self.workspace).classic_engine

    def _change_classic_export_engine(self, _index):
        """Apply the route to discovery and to newly queued Classic jobs."""
        from coordinator.settings import set_classic_engine

        set_classic_engine(self.workspace, self.classic_engine_combo.currentData())
        self._environment_capabilities = None
        self._browser_revision += 1
        self.refresh()

    def _classic_catalog_buttons(self):
        return [btn for btn in (getattr(self, 'classic_catalog_button', None),
                                getattr(self, 'projects_classic_catalog_button', None),
                                self.project_inspector.com_button)
                if btn is not None]

    def _set_classic_catalog_activity(self,busy,result=''):
        """Keep COM activity independent of folder scans and queue/status-bar updates.

        Both pages share one operation lifecycle. UI Kit clocks show elapsed
        time only; STEP7 does not provide honest per-project progress here.
        """
        for panel in (self.classic_catalog_activity,self.classic_settings_activity):
            if busy:panel.start('Чтение списка COM…','Подключение к STEP 7 COM и чтение зарегистрированных проектов.')
            else:panel.finish()
        for btn in self._classic_catalog_buttons():
            btn.setEnabled(not busy)
            idle_text = 'Обновить COM' if btn is self.projects_classic_catalog_button else 'Обновить список COM'
            btn.setText('Обновление COM…' if busy else idle_text)
        self.classic_catalog_status.setText(result);self.classic_catalog_status.setVisible(bool(result))

    def _classic_catalog_summary(self,snapshot):
        """Preserve pending/error state when an unrelated filesystem snapshot arrives."""
        if self._classic_refreshing:return 'Чтение списка COM в фоне…'
        if (self._classic_export_engine() == 'native_reader'
                and self._classic_raw_rows is None and not self._classic_error):
            return 'STEP 7 Classic · NativeReader'
        scope=snapshot.get('classic_scope',{})
        count=sum(p.get('family')=='CLASSIC' and p.get('metadata',{}).get('classic_route')=='LEGACY_ORIGINAL' for p in snapshot.get('projects',[]))
        summary=('Список COM ещё не получен. Нажмите «Обновить COM» на вкладке «Проекты».' if self._classic_raw_rows is None else
                 f'Сохранённый список COM · всего записей: {len(self._classic_raw_rows)} · в выбранных папках: {count}'
                 f'\nВне выбранных папок: {scope.get("excluded_outside",0)}')
        if self._classic_error:summary='Список COM не обновлён.\n'+summary+'\n'+self._classic_error
        return summary

    def refresh_classic_catalog(self, *, export_after=False):
        if self._classic_refreshing:return
        from factory_desktop.services.classic_catalog import load_catalog
        self._classic_refreshing=True;self._classic_error=None;self._set_classic_catalog_activity(True)
        self.environment_status.setText(self._classic_catalog_summary(self.snapshot))
        self.update_project_diagnostics()
        destination=self.browser_config.get('destination','')
        sources=tuple(self.browser_config.get('sources',[]))
        revision=self._browser_revision
        self.statusBar().showMessage('Чтение списка проектов из STEP7 COM в фоне…')
        self.tasks.start(lambda:load_catalog(self.workspace,destination,sources=sources),
                         lambda result:self.classic_catalog_ready(result,export_after,revision),
                         lambda error:self.classic_catalog_failed(error,export_after))
    def classic_catalog_ready(self,result,export_after=False,revision=None):
        import copy
        self._classic_refreshing=False
        for btn in self._classic_catalog_buttons():
            btn.setEnabled(True)
        self._classic_error=None
        self._classic_raw_rows=copy.deepcopy(result[0])
        if self.browser_config.get('mode')!='local':
            from factory_desktop.services.project_browser import save_browser_config
            self.browser_config=save_browser_config(self.workspace,self.browser_config.get('sources',[]),self.browser_config.get('destination',''),mode='local')
        snapshot=dict(self._filesystem_snapshot or {'mode':'local','projects':[],'raws':[]})
        if result[1].get('classic_catalog') and (revision is None or revision==self._browser_revision):
            snapshot.update(_classic_projection=result[1],_classic_source_rows=self._classic_raw_rows)
        self.apply_snapshot(snapshot)
        message=f'Список COM обновлён · записей: {len(self._classic_raw_rows)}.'
        if not self._classic_raw_rows:message+=' В Simatic Manager нет зарегистрированных проектов.'
        self._set_classic_catalog_activity(False,message);self.statusBar().showMessage(message,8000)
        if export_after:
            if revision!=self._browser_revision or not self.using_classic_catalog():
                self.request_failed('Параметры проекта изменились. Запустите выгрузку из списка ещё раз.')
            else:
                self.queue_filtered_projects()
    def classic_catalog_failed(self,error,export_after=False):
        self._classic_refreshing=False
        for btn in self._classic_catalog_buttons():
            btn.setEnabled(True)
        self._classic_error=str(error).strip().splitlines()[-1]
        message='Список COM не обновлён. '+('Показан предыдущий список.' if self._classic_raw_rows is not None else 'Список ещё не получен.')
        self._set_classic_catalog_activity(False,message+'\n'+self._classic_error)
        self.filter_projects();self.environment_status.setText(self._classic_catalog_summary(self.snapshot))
        self.log(error);self.statusBar().showMessage(message)
        if export_after:self.request_failed(error)
    def load_raw_tree(self, *, force=False):
        """Load the selected library once, or refresh it after a queue change."""
        if self.local_catalog or (force and self.browser_config.get('mode')=='local'):
            browser = self.engineering_browser
            destination = self.browser_config.get('destination')
            force = force or self._classic_history_dirty
            if force or not browser.catalogue_requested(destination):
                self._classic_history_dirty = False
                browser.refresh(destination,self.snapshot.get('projects',[]),force=force)
            self._raw_tree_dirty = False
            return
        if not self._raw_tree_dirty or self._raw_artifacts_loading:
            return
        self._raw_tree_dirty = False
        generation = self.snapshot_generation
        projects = self.snapshot.get('projects', [])
        records = self.snapshot.get('raws', [])
        if self.snapshot.get('tia_raw_deferred'):
            self.load_tia_raw_tree(generation, projects)
        destination = self.browser_config.get('destination')
        classic = [project for project in projects if project.get('format') == 'STEP7_CLASSIC']
        self.raw_browser.set_catalog(projects, records)
        if not (classic and destination and self.local_catalog):
            return
        from factory_desktop.services.raw_artifacts import catalog_artifacts

        self._raw_artifacts_loading = True
        self.raw_browser.count.setText(self.raw_browser.count.text() + ' · чтение структуры STEP 7…')

        def ready(artifacts):
            self._raw_artifacts_loading = False
            if generation == self.snapshot_generation:
                self.raw_browser.set_catalog(projects, records, artifacts)
            if self.pages.currentIndex() == 2:
                self.load_raw_tree()

        def failed(error):
            self.log(error)
            ready({})

        self.tasks.start(lambda: catalog_artifacts(self.workspace, classic, destination, records), ready, failed)

    def load_tia_raw_tree(self, generation, projects):
        if self._tia_raw_loading:
            return
        from factory_desktop.services.tia_raw import catalog_tia_raw
        self._tia_raw_loading = True
        self.statusBar().showMessage('Чтение сохранённых файлов TIA. Список проектов и очередь доступны.')

        def ready(records):
            self._tia_raw_loading = False
            if generation != self.snapshot_generation:
                if self.pages.currentIndex()==2:
                    self._raw_tree_dirty=True
                    self.load_raw_tree()
                return
            self.snapshot['raws'] += records
            self.snapshot['tia_raw_deferred'] = False
            self._checks_generation = -1
            self.raw_model.replace(self.snapshot['raws'])
            self.raw_by_id.update((record['id'],record) for record in records)
            self.project_model.replace(project_rows(self.snapshot['projects'],self.snapshot['raws']))
            self._raw_tree_dirty=True
            self.load_raw_tree()
            self.statusBar().showMessage('Сохранённые файлы TIA доступны для просмотра.',8000)

        def failed(error):
            self._tia_raw_loading = False
            self.log(error)
            self.statusBar().showMessage('Не удалось прочитать файлы TIA. Подробности в журнале.',8000)

        self.tasks.start(lambda:catalog_tia_raw(self.workspace,projects),ready,failed)

    def toggle_group(self,checked):
        self.project_stack.setCurrentIndex(1 if checked else 0)
        if checked:self.rebuild_groups()
    def rebuild_groups(self):
        self.group_model.clear(); self.group_model.setHorizontalHeaderLabels(['Машина → проект','Формат','Версия','Occurrence ID']); groups={}
        for n in range(self.project_proxy.rowCount()):
            p=self.project_proxy.record(self.project_proxy.index(n,0)); machine=p.get('machine') or 'UNKNOWN'; key=(machine,p.get('asset_uuid') or '')
            if key not in groups:groups[key]=QStandardItem(machine+(' · '+str(key[1])[:8] if key[1] else '')); self.group_model.appendRow(groups[key])
            item=QStandardItem(p['name']); item.setData(p,Qt.ItemDataRole.UserRole); item.setEditable(False)
            groups[key].appendRow([item,QStandardItem(str(p.get('format',''))),QStandardItem(str(p.get('version',''))),QStandardItem(p['id'])])
        self.project_tree.expandToDepth(0); self.project_tree.resizeColumnToContents(0)
    def update_refresh_button(self):
        page = self.pages.currentIndex()
        label, tip = {
            1: ('Обновить список проектов', 'Перечитать папки проектов и сохранённый список. Для чтения COM есть отдельная кнопка.'),
            2: ('Обновить данные', 'Перечитать сохранённые результаты выгрузки и обновить каталог RAW.'),
            3: ('Обновить ход выгрузки', 'Разово прочитать состояние очереди, даже если автообновление отключено.'),
        }.get(page, ('Обновить каталог', 'Перечитать список проектов и сохранённые результаты выгрузки.'))
        self.refresh_button.setText(tr(label))
        self.refresh_button.setToolTip(tr(tip))
        self.refresh_button.setEnabled(page == 3 or not self.loading)
        self.refresh_button.setVisible(page != 1)
        if hasattr(self, 'projects_refresh_button'):
            self.projects_refresh_button.setEnabled(not self.loading)

    def refresh_current_page(self):
        page = self.pages.currentIndex()
        if page == 3:
            self.refresh_progress()
        elif page == 2 and (self.local_catalog or self.browser_config.get('mode')=='local'):
            self.load_raw_tree(force=True)
        else:
            self.refresh()

    def _cancel_project_scan(self):
        """Invalidate queued scan batches and cooperatively stop an active worker."""
        self._project_scan_generation += 1
        self._project_scan_active = None
        if hasattr(self, 'project_scan_banner'):
            self.project_scan_banner.hide()
        if hasattr(self, 'project_scan_activity'):
            self.project_scan_activity.finish()
        if self._project_scan_task is not None and hasattr(self._project_scan_task, 'cancel_event'):
            self._project_scan_task.cancel_event.set()
        self._project_scan_task = None

    def _finish_project_scan(self):
        self._project_scan_active = None
        self._project_scan_task = None
        if hasattr(self, 'project_scan_banner'):
            self.project_scan_banner.hide()
        if hasattr(self, 'project_scan_activity'):
            self.project_scan_activity.finish()

    def _merge_local_snapshot(self, snapshot, *, store_filesystem=True):
        """Combine local discovery rows with the saved Classic COM projection."""
        snapshot = dict(snapshot)
        classic = snapshot.pop('_classic_projection', None)
        classic_rows = snapshot.pop('_classic_source_rows', None)
        if store_filesystem:
            self._filesystem_snapshot = snapshot
        if self._classic_export_engine() == 'native_reader':
            return snapshot
        if classic is None or classic_rows is not self._classic_raw_rows:
            from factory_desktop.services.classic_catalog import build_catalog
            classic = build_catalog(
                self.workspace,
                self._classic_raw_rows or [],
                self.browser_config.get('destination', ''),
                sources=self.browser_config.get('sources', []),
                include_history='summary',
                capabilities=snapshot.get('capabilities'),
            )
        from factory_desktop.services.classic_catalog import path_key
        from factory_desktop.services.project_browser import STARTER_ONLY_HINT

        def block_classic(row, reason):
            """Record a Classic blocker without hiding the independent STARTER route."""
            issues = (row.get('issues') or '').splitlines()
            issues.append(reason)
            if row.get('metadata', {}).get('starter_ready'):
                issues.append(STARTER_ONLY_HINT)
            issues = list(dict.fromkeys(issues))
            return dict(row, ready=False, readiness_code='BLOCKED', readiness='Требуется действие',
                        status='BLOCKED', issues='\n'.join(issues), error_count=len(issues))

        discovered = snapshot.get('projects', [])
        # COM rows include composition read when the projection was built.
        com_projects = classic['projects']
        registered = {path_key(row['path']) for row in com_projects}
        capability = snapshot.get('capabilities', {}).get('classic', {})
        if capability.get('available') is False:
            reason = 'Не установлен STEP 7 / Simatic Manager или не зарегистрирован COM. Проверьте среду в настройках.'
            com_projects = [
                block_classic(row, reason)
                if row.get('family') == 'CLASSIC' else row
                for row in com_projects
            ]
        files_only = []
        for source in discovered:
            if source.get('family') in ('CLASSIC', 'STARTER') and path_key(source['path']) in registered:
                continue
            if source.get('family') == 'CLASSIC':
                source = block_classic(
                    source,
                    'Нет точного соответствия в сохранённом списке COM. Добавьте проект через File → Manage → Display в Simatic Manager и нажмите «Обновить COM».',
                )
            files_only.append(source)
        return {
            **snapshot,
            'projects': com_projects + files_only,
            'raws': classic['raws'] + snapshot.get('raws', []),
            'sources': classic['sources'] + snapshot.get('sources', []),
            'classic_scope': classic['scope'],
        }

    def refresh(self,*,only_sources=None,background=False):
        if self.loading:
            self._refresh_pending=True
            if only_sources is None:
                self._pending_refresh_sources='ALL'
            elif self._pending_refresh_sources!='ALL':
                merged=list(self._pending_refresh_sources or [])
                for item in only_sources:
                    if item not in merged:
                        merged.append(item)
                self._pending_refresh_sources=merged
            return
        self._refresh_pending=False;self._pending_refresh_sources=None;revision=self._browser_revision
        self._cancel_project_scan()
        generation = self._project_scan_generation
        self._project_scan_active = (revision, generation)
        self.loading=True; self.update_refresh_button()
        sources=list(only_sources) if only_sources is not None else self.browser_config.get('sources',[])
        cached_only = self.browser_config.get('mode','local')=='local' and only_sources is not None and not sources
        if not cached_only:
            self.statusBar().showMessage('Чтение каталога проектов и выгрузок…')
            self.project_scan_text.setText('Сканирование источников проектов…' if sources else 'Чтение каталога…')
            self.project_scan_count.setText('…')
            self.project_scan_progress.setRange(0, 0)
            self.project_scan_banner.show()
        if self.browser_config.get('mode','local')=='local':
            from factory_desktop.services.project_sources import scan_configured_sources
            from factory_desktop.services.classic_catalog import build_catalog
            config=dict(self.browser_config)
            classic_rows=self._classic_raw_rows
            classic_engine=self._classic_export_engine()
            def emit_progress(event):
                self.project_scan_event.emit({
                    **event,
                    'revision': revision,
                    'generation': generation,
                    'mode': config.get('mode', 'local'),
                    'destination': str(config.get('destination', '')),
                })
            def read_catalog():
                configured_sources=config.get('sources',[])
                destination=config.get('destination','')
                capabilities=self._environment_capabilities
                if capabilities is None:
                    from factory_desktop.services.environment import probe_environment
                    capabilities=probe_environment(self.workspace)
                    self._environment_capabilities=capabilities
                classic = None
                if classic_engine == 'com_legacy':
                    classic = build_catalog(self.workspace, classic_rows or [], destination,
                                            sources=configured_sources, include_history='summary',
                                            capabilities=capabilities)
                def on_progress(event):
                    emit_progress({**event, '_classic_projection': classic, '_classic_source_rows': classic_rows})
                snapshot=scan_configured_sources(self.workspace,config,only_sources=only_sources,
                    background=background,capabilities=capabilities,on_progress=None if cached_only else on_progress)
                return dict(snapshot,_classic_projection=classic,_classic_source_rows=classic_rows)
            task=self.tasks.start(read_catalog,lambda snapshot:self.catalog_ready(snapshot,revision),lambda error:self.catalog_failed(error,revision))
        else:
            from factory_desktop.adapters.factory import load_snapshot
            task=self.tasks.start(lambda:load_snapshot(self.workspace),lambda snapshot:self.catalog_ready(snapshot,revision),lambda error:self.catalog_failed(error,revision))
        if self._project_scan_active == (revision, generation):
            self._project_scan_task = task

    @Slot(object)
    def _on_project_scan_event(self, event):
        """Apply streaming discovery batches on the GUI thread, discarding stale runs."""
        key = (event.get('revision'), event.get('generation'))
        if key != (self._browser_revision, self._project_scan_generation) or key != self._project_scan_active:
            return
        phase = event.get('phase')
        found = event.get('found') or 0
        done = event.get('done') or 0
        total = event.get('total')
        if phase == 'cached':
            self.project_scan_text.setText('Показан кэш · обновление источников…')
            self.project_scan_count.setText(f'кэш: {found}')
            self.project_scan_progress.setRange(0, 0)
        elif phase == 'discovering':
            self.project_scan_text.setText('Поиск файлов проектов…')
            self.project_scan_count.setText(f'найдено: {found}')
            self.project_scan_progress.setRange(0, 0)
        else:
            self.project_scan_text.setText('Проверка готовности проектов…')
            if total is not None and total > 0:
                self.project_scan_count.setText(f'{done} / {total}')
                self.project_scan_progress.setRange(0, total)
                self.project_scan_progress.setValue(min(done, total))
            else:
                self.project_scan_count.setText(str(done))
                self.project_scan_progress.setRange(0, 0)
        incoming = event.get('projects')
        if incoming is None:
            return
        partial = {
            'mode': event.get('mode', 'local'),
            'projects': incoming,
            'raws': [],
            'sources': [],
            'capabilities': event.get('capabilities') or {},
            '_classic_projection': event.get('_classic_projection'),
            '_classic_source_rows': event.get('_classic_source_rows'),
        }
        merged = self._merge_local_snapshot(partial, store_filesystem=False) if partial['mode'] == 'local' else partial
        vbar = self.project_table.verticalScrollBar()
        scroll_pos = vbar.value()
        # Preserve checked/expanded state across partial streaming batches.
        self.project_model.replace(project_rows(merged['projects'], merged.get('raws', [])), prune_state=False)
        self.local_catalog = merged.get('mode') == 'local'
        self.filter_projects()
        vbar.setValue(scroll_pos)

    def catalog_ready(self,snapshot,revision):
        if revision!=self._browser_revision:
            self.loading=False;self._finish_project_scan()
            pending=self._pending_refresh_sources
            self._refresh_pending=False;self._pending_refresh_sources=None
            if pending is None or pending=='ALL':self.refresh()
            else:self.refresh(only_sources=pending)
            return
        self.apply_snapshot(snapshot)
        if self._refresh_pending:
            pending=self._pending_refresh_sources
            self._refresh_pending=False;self._pending_refresh_sources=None
            if pending is None or pending=='ALL':self.refresh()
            else:self.refresh(only_sources=pending)
    def catalog_failed(self,error,revision):
        if revision!=self._browser_revision:
            self.loading=False;self._finish_project_scan();self.refresh();return
        self.load_failed(error)
    def apply_snapshot(self,snapshot):
        previous={row.get('path'):row for row in self.snapshot.get('projects',[])}
        if snapshot.get('mode')=='local':
            snapshot=self._merge_local_snapshot(snapshot,store_filesystem=True)
        self.loading=False; self._finish_project_scan(); self.update_refresh_button(); self.snapshot=snapshot; self.snapshot_generation+=1
        self.local_catalog=snapshot.get('mode')=='local'
        projects=snapshot.get('projects',[]); raws=snapshot.get('raws',[])
        for row in projects:
            prior=previous.get(row.get('path'))
            if prior and prior.get('_new_until'):row['_new_until']=prior['_new_until']
            elif previous and not prior:row['_new_until']=time.monotonic()+3
        if any(row.get('_new_until',0)>time.monotonic() for row in projects):
            QTimer.singleShot(3100,self.project_table,lambda:self.project_table.viewport().update())
        names={p['id']:p['name'] for p in projects}
        for r in raws:r.setdefault('project_name',names.get(r.get('project_id'),'UNKNOWN'))
        self.project_model.replace(project_rows(projects, raws)); self.raw_model.replace(raws); self.error_model.replace(snapshot.get('errors',[]))
        summary=self._classic_catalog_summary(snapshot)
        self._sync_starter_environment_pill(snapshot.get('capabilities'))
        cap = (snapshot.get('capabilities') or {}).get('winccflex') or {}
        if cap:
            ready = cap.get('static_ready')
            instance = str(cap.get('instance') or '').strip()
            version = str(cap.get('version') or '').strip()
            pill_label = ' · '.join(v for v in (instance, version) if v) or 'Готова'
            self._set_status_pill(self.winccflex_environment_pill, pill_label if ready else 'Требуется проверка',
                                  'ready' if ready else 'partial')
            self.winccflex_environment_pill.setToolTip(
                f'WinCC flexible · SQL Server {pill_label}' if ready else (instance or '\n'.join(cap.get('reasons', ())))
            )
        warnings=snapshot.get('warnings',[])
        self.environment_status.setText(summary+('\n'+'\n'.join(warnings[:3]) if warnings else ''))
        self.project_notice.setText('\n'.join(warnings[:2]) if warnings else
            'Добавьте папку или файл проекта кнопкой «+ Добавить…».' if not self.browser_config.get('sources') and self.local_catalog else '')
        self.project_notice.setVisible(bool(self.project_notice.text()))
        self.raw_by_id={r['id']:r for r in raws}
        self._checks_generation=-1
        if self.pages.currentIndex()==4:self.populate_checks()
        self.refresh_project_filters()
        if self.local_catalog:
            self.engineering_browser.set_source_projects(projects)
            self._raw_tree_dirty = self._classic_history_dirty or not self.engineering_browser.catalogue_requested(
                self.browser_config.get('destination'))
        else:
            self._raw_tree_dirty = True
        if self.pages.currentIndex() == 2 and self._raw_tree_dirty:
            self.load_raw_tree()
        from factory_desktop.services.statistics import compute_statistics
        stats=compute_statistics(snapshot); self.snapshot['statistics']=stats
        self.cards['projects'].setText(f'{len(projects):,}'); self.cards['machines'].setText(f'{len({p.get("asset_uuid") for p in projects if p.get("asset_uuid")}):,}')
        self.cards['with_raw'].setText(str(sum(bool(p.get('raw_count')) for p in projects))); self.cards['unique_raw'].setText('—' if stats.get('unique_raw_files') is None else f'{stats["unique_raw_files"]:,}')
        warnings=snapshot.get('warnings',[]); self.overview_notice.setText(('Выбранные проекты доступны без Siemens и архивов CF1. Готовность к выгрузке проверяется отдельно для каждого формата.' if self.local_catalog else 'Подключены подтверждённые источники: '+', '.join(str(source.get('name','')) for source in snapshot.get('sources',[]))+'. Полный охват Siemens API не подтверждён.')+'\n'+ '\n'.join(str(w) for w in warnings[:3]))
        from factory_desktop.ui.metrics import rows as metric_rows
        self.overview_model.replace(metric_rows(stats,overview=True)); self.stats_model.replace(metric_rows(stats)); self.source_model.replace(snapshot.get('sources',[]))
        self.log('FACT: snapshot обновлён атомарно. '+str(len(projects))+' проектов.')
        if self.automatic_reads:self.refresh_progress()
        self.snapshot_applied.emit(stats)
        self.filter_projects()
        self.statusBar().showMessage('Каталог обновлён. Найдено проектов · '+str(len(self.project_model.rows)),5000)
        if self.local_catalog and self.project_proxy.rowCount():self.project_table.selectRow(0)
    def load_failed(self,error):
        self.loading=False; self._finish_project_scan(); self.project_notice.setText('Не удалось обновить список проектов. Подробности в журнале.');self.project_notice.show(); self.update_refresh_button(); self.log('FACT: обновление отклонено; сохранён предыдущий snapshot.\n'+error); self.statusBar().showMessage('Обновление не принято. Подробности в Журнале.')

    def populate_checks(self):
        if self._checks_generation==self.snapshot_generation:
            return
        self._checks_generation=self.snapshot_generation
        self.check_project.blockSignals(True)
        self.check_project.clear()
        for project in sorted(self.snapshot.get('projects',()),key=lambda row:natural_key(row['name'])):
            self.check_project.addItem(project['name']+' · '+str(project.get('version','')),project)
        self.check_project.blockSignals(False)
        self.populate_raw_choices()

    def populate_raw_choices(self,*_):
        project=self.check_project.currentData() or {}
        self.check_raw.clear()
        self.check_raw.addItem('Выберите файл RAW','')
        for record in self.snapshot.get('raws',()):
            if record.get('project_id')==project.get('id'):
                self.check_raw.addItem(str(record.get('name') or record['id'])+' · '+str(record.get('owner','')),record['id'])
    def refresh_progress(self):
        if self.progress_loading or (hasattr(self,'auto_progress') and not self.auto_progress.isChecked() and self.sender() is self.timer):return
        if hasattr(self,'job_tabs'):
            self._refresh_operator_progress()
            return
        self.progress_loading=True
        history_job_id = self._history_job_id
        def read():
            from factory_desktop.adapters.progress import read_progress
            if time.monotonic()-self._legacy_read>15:
                self._legacy_progress=read_progress(self.workspace);self._legacy_read=time.monotonic()
            rows=list(self._legacy_progress)
            from factory_desktop.services.coordinator_jobs import queue_rows
            coordinator_rows=queue_rows(self.workspace)
            rows=coordinator_rows+rows
            try:
                import psutil
                memory=psutil.Process().memory_info().rss
                portals=sum(1 for p in psutil.process_iter(['name']) if 'siemens.automation.portal' in (p.info.get('name') or '').lower())
            except Exception:memory=None;portals=None
            local=[]
            for path in sorted((APP_ROOT/'storage'/'jobs').glob('*.json'))[-500:]:
                try:
                    d=json.loads(path.read_text(encoding='utf-8-sig')); d.setdefault('name',d.get('project_name') or d.get('source_descriptor',{}).get('name',d.get('job_id',path.stem))); d.setdefault('stage','Ожидание координатора'); local.append(d)
                except (OSError,ValueError):continue
            from factory_desktop.services.export_progress import observe
            progress=observe(self.workspace, coordinator_rows=coordinator_rows, history_job_id=history_job_id)
            return rows,local,memory,portals,progress
        def ready(result):
            if history_job_id != self._history_job_id:
                self.progress_loading=False
                self.refresh_progress()
            else:
                self.apply_progress(result)
        self.tasks.start(read,ready,lambda e:self.progress_failed(e))
    def progress_failed(self,error):self.progress_loading=False; self.log(error)

    def toggle_queue_history(self, checked):
        if not checked and self._history_job_id is not None:
            self._history_job_id = None
            self.refresh_progress()
        else:
            self.update_job_table()

    def open_history_job(self, index):
        if not self.queue_history.isChecked():
            return
        row = self.job_proxy.record(index)
        job_id = row.get('job_id')
        if not row.get('execution_kind') or not job_id or job_id == self._history_job_id:
            return
        self._history_job_id = job_id
        self.stop_batch_action.setEnabled(False)
        self.refresh_progress()

    def update_job_table(self):
        if self._progress_snapshot and self._progress_snapshot.get('managed'):
            self.update_operator_table();return
        progress = self._progress_snapshot or {}
        rows = self.live_jobs + self.local_jobs
        if progress.get('batch_id') and not self.queue_history.isChecked():
            active = {row['job_id'] for row in progress['rows']}
            rows = [row for row in rows if row.get('job_id') in active]
            present = {row['job_id'] for row in rows}
            rows += [dict(row, status=row['state']) for row in progress['rows'] if row['job_id'] not in present]
        from factory_desktop.services.coordinator_jobs import QUEUE_STATES
        from factory_desktop.services.classic_history import previous_export_label
        from factory_desktop.services.job_diagnostics import explain_job
        summaries = {row['job_id']: row['worker_block_summary'] for row in progress.get('rows', [])
                     if row.get('worker_block_summary') is not None}
        history = {row['job_id']:row['previous_classic_export'] for row in progress.get('rows', [])
                   if row.get('previous_classic_export')}
        skipped_tips = {row['job_id']: row['skipped_block_tooltip'] for row in progress.get('rows', [])
                        if row.get('skipped_block_tooltip')}
        column_labels = {key: label for label, key in JOB_COLUMNS}
        display_rows = []
        for row in rows:
            state = row.get('state')
            status = row.get('status')
            if status not in QUEUE_STATES.values() and not str(status).startswith(
                    tuple(label + ' · ' for label in QUEUE_STATES.values())):
                status = QUEUE_STATES.get(state, 'Статус неизвестен')
            stage = row.get('queue_stage')
            if state in ('FAILED', 'BLOCKED', 'INTERRUPTED'):
                stage = 'См. диагностику'
            elif row.get('details', {}).get('outcome') == 'SKIPPED':
                stage = 'Уже выгружено'
            summary = summaries.get(row.get('job_id'))
            prior=history.get(row.get('job_id'))
            if prior and state in ('SUBMITTED','QUEUED'):
                stage=previous_export_label(prior)
                summary=prior['summary']
            else:
                prior=None
            total = skipped = None
            success = row.get('success')
            remaining = row.get('remaining')
            errors = row.get('errors')
            if summary is not None:
                total, success, remaining = (summary[key] for key in ('total', 'exported', 'remaining'))
                skipped = summary['protected'] + summary['unavailable']
                errors = summary.get('errors', errors)
            tip = skipped_tips.get(row.get('job_id'))
            if not tip and summary is not None:
                tip = '\n'.join(f'{summary[key]} — {label}' for key, label in
                                (('protected', 'Защищены'), ('unavailable', 'Без AWL, причина не уточнена'))
                                if summary[key])
            source = row.get('source_path') or row.get('path')
            explanation, action = explain_job(row)
            tooltips = {
                'name': f'{row["name"]}\n{JOB_COLUMN_TIPS["name"]}' + (f'\nИсходный путь: {source}' if source else ''),
                'status': f'{status}\n{explanation}\n{action}',
                'queue_stage': f'{stage}\n{JOB_COLUMN_TIPS["queue_stage"]}' if stage else 'Этап ещё не определён.',
            }
            values = {'queue_total': total, 'queue_success': success, 'queue_errors': errors,
                      'queue_skipped': skipped, 'queue_remaining': remaining}
            count_labels = {'queue_total': 'Найдено блоков', 'queue_success': 'Записано блоков в AWL',
                            'queue_errors': 'Блоков со сбоем', 'queue_skipped': 'Пропущено блоков',
                            'queue_remaining': 'Блоков без итогового результата'}
            for key, value in values.items():
                label = count_labels[key] if summary is not None else column_labels[key]
                if value is None:
                    heading = ('Счётчик появится после запуска задания.' if state in ('SUBMITTED', 'QUEUED')
                               else 'Счётчик для этого задания пока недоступен.')
                else:
                    heading = f'{label}: {value}'
                lines = [heading]
                if key == 'queue_skipped' and tip:
                    lines.append(tip)
                lines.append(JOB_COLUMN_TIPS[key])
                if prior:
                    lines.append(previous_export_label(prior))
                tooltips[key] = '\n'.join(lines)
            display_rows.append(dict(row, status=status, queue_stage=stage,
                _tooltips=tooltips,
                queue_total=total, queue_success=success, queue_errors=errors,
                queue_skipped=skipped, queue_remaining=remaining))
        rows = display_rows
        if rows == self.job_model.rows:
            return
        selected = self.job_proxy.record(self.job_table.currentIndex())
        selected_id = selected.get('job_id') or selected.get('id')
        vertical = self.job_table.verticalScrollBar()
        horizontal = self.job_table.horizontalScrollBar()
        v, h = vertical.value(), horizontal.value()
        self.job_model.replace(rows)
        if selected_id:
            for n, row in enumerate(rows):
                if (row.get('job_id') or row.get('id')) == selected_id:
                    index = self.job_proxy.mapFromSource(self.job_model.index(n, 0))
                    self.job_table.setCurrentIndex(index)
                    self.job_table.selectionModel().select(index,QItemSelectionModel.SelectionFlag.ClearAndSelect|QItemSelectionModel.SelectionFlag.Rows)
                    break
        self.job_table.doItemsLayout()
        vertical.setValue(v)
        horizontal.setValue(h)
        self.update_classic_cleanup_control()

    def apply_progress(self,result):
        self.progress_loading=False; rows,local,_,_=result[:4]
        rows=[dict(row,completed=row.get('processed',row.get('completed')),success=row.get('successful',row.get('success'))) for row in rows]
        self.live_jobs=rows; self.local_jobs=local
        live_errors=[]
        for row in rows:
            for error in row.get('recent_errors',[]):
                live_errors.append(dict(message=error.get('message') or error.get('native_api_response') or str(error),stage=error.get('stage') or error.get('phase'),severity=error.get('severity','UNKNOWN'),timestamp=error.get('timestamp') or error.get('timestamp_utc'),project_id=row.get('project_id'),worker_version=error.get('worker_version','UNKNOWN'),retry_eligibility=error.get('retry_eligibility','UNKNOWN'),evidence=row.get('evidence'),metadata=error))
        self.error_model.replace(self.snapshot.get('errors',[])+live_errors)
        progress=result[4] if len(result)>4 else None
        if progress is None:
            from coordinator.progress import batch_progress
            observed=[{**r,'job_id':r.get('job_id',r.get('id',str(i))),'state':r.get('state','RUNNING'),'details':
                {'processed':r.get('completed'),'total':r.get('total'),'exported':r.get('success'),'errors':r.get('errors'),'phase':r.get('stage','RUNNING')}} for i,r in enumerate(rows)]
            progress={'name':'Отдельные запуски',**batch_progress(observed)}
        self._progress_snapshot=progress;self._progress_observed=time.monotonic()
        self.stop_batch_action.setEnabled(bool(progress.get('batch_id')) and not progress.get('viewing_history'))
        self.watch_worker_attempt(progress.get('current'))
        self.update_job_table()
        self.render_progress(progress)
        self._observe_raw_history(rows)
        if self.statusBar().currentMessage() == 'Подготовка…':
            self.statusBar().clearMessage()

    def _observe_raw_history(self, rows):
        """Refresh RAW when queue receipts change, including on the operator job page."""
        refs=frozenset((row['job_id'],row['details']['receipt']['sha256']) for row in rows
                       if row.get('sealed') and row.get('details',{}).get('receipt'))
        previous=self._classic_history_refs
        self._classic_history_refs=refs
        if not self.local_catalog or refs==previous:return False
        browser=self.engineering_browser
        destination=self.browser_config.get('destination')
        requested=browser.catalogue_requested(destination)
        # The first queue read often reports history already covered by the scan.
        if previous is None and (not requested or browser.catalogue_requested(destination,check_changes=True)):
            return False
        self._classic_history_dirty=True
        self._raw_tree_dirty=True
        if self.pages.currentIndex()==2 or requested:self.load_raw_tree()
        if hasattr(browser, 'notify_index_library_changed'):
            browser.notify_index_library_changed('export_completed')
        return True
    def render_progress(self,progress):
        if progress.get('managed'):
            self.render_operator_progress(progress);return
        from coordinator.progress import clock
        total=progress['total'];done=progress['done']
        self.overall_progress_title.setText(progress.get('name','Общая выгрузка'))
        self.overall_progress_bar.show_progress(int(progress['percent']))
        self.overall_progress_bar.setFormat(f'Обработано {done} / {total} проектов · %p%' if total else 'Нет выбранного пакета')
        self.overall_progress_details.setText(f'Успешно: {progress["succeeded"]} · пропущено: {progress.get("skipped",0)} · неполных: {progress["partial"]} · ошибок: {progress["failed"]} · требуют действия: {progress["blocked"]} · остановлено: {progress["cancelled"]}')
        current=progress.get('current')
        tia = current and (current.get('phase','').startswith('TIA_') or current.get('unit') == 'объекты TIA')
        classic = current and any(row.get('source_format') == 'STEP7_CLASSIC' and row.get('job_id') == current['job_id']
                                  for row in progress.get('rows', []))
        counters=lambda x:'—' if x is None else str(x)
        live = bool(current and current['state'] in ACTIVE and progress.get('rows'))
        stopping = live and (self._live_stop_pending or current.get('stop_requested'))
        self.stop_live_button.setVisible(live)
        self.stop_live_button.setEnabled(live and not stopping)
        self.stop_live_button.setText('Остановка…' if stopping else 'Остановить выгрузку')
        status = progress.get('queue_pause_message') or progress.get('cleanup_wait') or 'Выгрузка не выполняется'
        block_summary = ''
        if current and (progress.get('batch_id') or progress.get('rows')):
            label = next((row['name'] for row in self.live_jobs if row.get('job_id') == current['job_id']), current['name'])
            step = current.get('worker_status') or current['phase_label']
            if live:
                status = f'{label}  |  {step}'
                if stopping:
                    status += ' · Запрошена остановка'
            if classic and current.get('execution_kind') != 'SIMULATED':
                summary = current.get('worker_block_summary') or {}
                block_summary = (f'Всего блоков: {counters(summary.get("total"))} · Защищено: {counters(summary.get("protected"))}'
                                 f' · Выгружено в AWL: {counters(summary.get("exported"))}'
                                 f' · Осталось: {counters(summary.get("remaining"))}')
                if summary.get('unavailable'):
                    block_summary += f' · Прочие без AWL: {summary["unavailable"]}'
                estimate = summary.get('eta_seconds')
                if live:
                    block_summary += f' · До конца AWL ≈ {clock(estimate)}' if estimate is not None else ' · До конца AWL: —'
                    status += '\n' + block_summary
            elif tia and live:
                place = current.get('current_object') or ''
                scope = current.get('current_program') or ''
                status += '\n' + ' · '.join(p for p in (scope, place,
                    f'Обработано: {counters(current["processed"])}',
                    f'Выгружено: {counters(current["success"])}') if p)
        self._export_status=status
        self._export_stage=(current.get('worker_status') or current['phase_label']) if live and current else ''
        self._export_running=live
        self._render_bottom_status()
        current_job_id = current.get('job_id') if isinstance(current, dict) else None
        active_row = next((row for row in self.live_jobs if current_job_id and row.get('job_id') == current_job_id), {})
        self._check_live_low_memory(live and active_row.get('classic_engine') != 'native_reader')
        if not current:
            self.progress_title.setText('Текущий проект · ожидание');self.progress_bar.setRange(0,100);self.progress_bar.show_progress(0);self.progress_bar.setFormat('Ожидание завершения Siemens' if progress.get('cleanup_wait') else 'Ожидание задания');self.progress_details.setText('Прошло: —');return
        elapsed=current['elapsed_seconds']
        if elapsed is not None and not current['finished']:elapsed+=int(time.monotonic()-self._progress_observed)
        label=next((row['name'] for row in self.live_jobs if current_job_id and row.get('job_id') == current_job_id), current['name'])
        if current.get('execution_kind')=='SIMULATED':label='ИМИТАЦИЯ · '+label
        block = current.get('worker_block')
        suffix = f' · {block}' if block else ''
        self.progress_title.setText(f'{label} · {current["phase_label"]}{suffix}')
        if current['busy'] and (classic or tia):
            self.progress_bar.setRange(0,100)
            self.progress_bar.show_progress(0)
            stage = current.get('worker_status') or current['phase_label']
            if tia and current['processed'] is not None:
                stage += f' · обработано {current["processed"]}'
            self.progress_bar.setFormat(stage)
        elif current['busy'] or current['phase'] in ('BACKUP','SNAPSHOT'):
            self.progress_bar.show_busy();self.progress_bar.setFormat('')
        elif current['percent'] is not None:
            if classic:
                self.progress_bar.setRange(0, current['total'])
                self.progress_bar.show_progress(current['processed'])
            else:
                self.progress_bar.setRange(0, 100)
                self.progress_bar.show_progress(int(current['percent']))
            self.progress_bar.setFormat(f'{current["processed"]} / {current["total"]} {current["unit"]} · %p%')
        else:
            self.progress_bar.setRange(0,100);self.progress_bar.show_progress(100 if current['state']=='SUCCEEDED' else 0);self.progress_bar.setFormat(current['phase_label'])
        location=' · '.join(str(current.get(k) or '') for k in ('current_program','current_object')).strip(' ·')
        details=f'Прошло: {clock(elapsed)}'+(' · '+location if location else '')
        if current.get('postprocessing_error'):details+='\nКопирование или сохранение очереди прервано: '+str(current['postprocessing_error'])
        if not classic or current.get('execution_kind') == 'SIMULATED':
            details+=f'\nПолучено: {counters(current["success"])} · ошибок: {counters(current["errors"])} · защищённых: {counters(current["protected"])} · недоступно/осталось: {counters(current["remaining"])}'
        elif not live and current.get('worker_block_summary'):
            details += '\n' + block_summary
        if current.get('previous_classic_export') and current['state'] in ('SUBMITTED','QUEUED'):
            from factory_desktop.services.classic_history import previous_export_label
            history=current['previous_classic_export']
            prior=history['summary']
            details+=f'\n{previous_export_label(history)}\nAWL: {prior["exported"]} · осталось: {prior["remaining"]}'
        if current['error']:details+='\n'+str(current['error'])[:700]
        counter_age=current.get('counter_age_seconds')
        if not current['finished'] and counter_age is not None and counter_age>=10:details+=f'\nПоследнее изменение счётчиков: {clock(counter_age)} назад. Текущий этап ещё не завершён.'
        self.progress_details.setText(details)

    def watch_worker_attempt(self, current):
        attempt = current.get('worker_attempt') if current and not current['finished'] else None
        watched = self.worker_watcher.directories()
        if watched and watched != [attempt]:
            self.worker_watcher.removePaths(watched)
        if attempt and attempt not in watched:
            self.worker_watcher.addPath(attempt)

    def schedule_worker_block_refresh(self, _path):
        if self.automatic_reads and self.auto_progress.isChecked():
            self.worker_refresh.start()

    def refresh_worker_block(self):
        progress = self._progress_snapshot or {}
        current = progress.get('current') or {}
        attempt = current.get('worker_attempt')
        if self.tasks.closing or not self.auto_progress.isChecked() or not attempt or current['finished']:
            return
        if self._worker_reading:
            self.worker_refresh.start()
            return
        self._worker_reading = True
        from factory_desktop.services.export_progress import observe_recovery_attempt

        def ready(result):
            self._worker_reading = False
            latest = self._progress_snapshot.get('current') or {}
            if self.auto_progress.isChecked() and latest.get('job_id') == current['job_id'] and latest.get('worker_attempt') == attempt:
                latest.update(result)
                for row in (getattr(self, '_operator_snapshot', None) or {}).get('rows', ()):
                    if row.get('job_id') == current['job_id']:
                        row.update(result)
                        break
                if hasattr(self, 'update_operator_table'):
                    self.update_operator_table()
                self.render_progress(self._progress_snapshot)

        def failed(_error):
            self._worker_reading = False

        self.tasks.start(lambda: observe_recovery_attempt(Path(attempt), current['worker_program'],
                                                           current['worker_group_size']), ready, failed)
    def open_project(self,*args):
        p=self.selected_project()
        if not p:return
        dialog=ProjectDialog(self,p,[r for r in self.snapshot.get('raws',[]) if r.get('project_id')==p['id']],self.workspace); dialog.show(); self.dialogs.append(dialog)
    def preview_record(self,raw):
        if not raw:return
        self.statusBar().showMessage('Загрузка ограниченного preview в фоне…')
        from factory_desktop.services.preview import preview_raw
        def ready(result):
            title='RAW · только чтение · '+str(raw.get('name',''))
            text=result.get('text','') or json_text(result)
            if result.get('truncated'):text+='\n\n[Preview ограничен 256 KiB. Оригинальный файл не изменён.]'
            show_text(self,title,text); self.statusBar().showMessage('RAW preview готов')
        self.tasks.start(lambda:preview_raw(raw,workspace=self.workspace),ready,self.log)
    def select_for_verification(self):
        p=self.selected_project()
        if not p:return
        for i in range(self.check_project.count()):
            if (self.check_project.itemData(i) or {}).get('id')==p['id']:self.check_project.setCurrentIndex(i);break
        for i in range(self.check_raw.count()):
            if self.raw_by_id.get(self.check_raw.itemData(i),{}).get('project_id')==p['id']:self.check_raw.setCurrentIndex(i);break
        else:self.check_raw.setCurrentIndex(0)
        self.show_page(4)
    def raw_for_verification(self):
        """Open verification and select the file after its project populates the choices."""
        raw = self.selected_raw()
        if not raw.get('path'):
            return
        self.show_page(4)
        for i in range(self.check_project.count()):
            if (self.check_project.itemData(i) or {}).get('id') == raw.get('project_id'):
                self.check_project.setCurrentIndex(i)
                break
        index = self.check_raw.findData(raw['id'])
        if index >= 0:
            self.check_raw.setCurrentIndex(index)
    def record_verification(self,result,project_id,raw_id,generation):
        result=dict(result); result['selected_project_id']=project_id; result['selected_raw_id']=raw_id
        current=(generation==self.snapshot_generation)
        project=next((p for p in self.snapshot.get('projects',[]) if p['id']==project_id),None)
        raw=next((r for r in self.snapshot.get('raws',[]) if r['id']==raw_id),None)
        def signature(path):
            try:
                info=Path(path).stat(); return [info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]
            except (OSError,TypeError):return None
        facts=result.get('facts',{})
        signatures_current=(signature(raw.get('path'))==facts.get('raw_observed_signature') and signature(project.get('path'))==facts.get('source_observed_signature')) if project and raw else False
        result['applies_to_current_snapshot']=bool(current and project and raw and signatures_current)
        if not signatures_current:result['observation_rejected_reason']='Selected file signatures changed or current records are unavailable.'
        result['observation_scope']='Observed selected files at the recorded timestamp; refresh clears live verification state.'
        self.verifications.append(result); self.verifications=self.verifications[-200:]
        if result['applies_to_current_snapshot']:
            raw['verification']=result.get('status','VERIFICATION_ERROR'); raw['verification_observed_utc']=result.get('timestamp')
            raw.setdefault('metadata',{})['gui_verification_observation']=result.get('facts',{})
            project['last_check']=str(result.get('timestamp',''))+' '+str(result.get('status',''))
            self.project_model.layoutChanged.emit(); self.raw_model.layoutChanged.emit()
            from factory_desktop.services.statistics import compute_statistics
            from factory_desktop.ui.metrics import rows
            stats=compute_statistics(self.snapshot); self.snapshot['statistics']=stats
            self.stats_model.replace(rows(stats)); self.overview_model.replace(rows(stats,overview=True))
        self.check_result.setPlainText(json_text(result)); self.log('FACT: offline verification → '+str(result.get('status')))
    def run_verification(self):
        p=self.check_project.currentData() or {}; r=self.raw_by_id.get(self.check_raw.currentData(),{})
        if not p:return
        from factory_desktop.services.verification import verify
        generation=self.snapshot_generation; project_id=p.get('id'); raw_id=r.get('id')
        self.verify_button.setEnabled(False); self.check_result.setPlainText('Проверка evidence и потоковое SHA256 выбранных файлов…')
        def work():
            def signature(path):
                try:
                    info=Path(path).stat(); return [info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]
                except (OSError,TypeError):return None
            before_raw=signature(r.get('path')); before_source=signature(p.get('path'))
            result=verify(p,r,hash_raw=True,hash_source=True)
            after_raw=signature(r.get('path')); after_source=signature(p.get('path'))
            result.setdefault('facts',{}).update(raw_observed_signature=after_raw,source_observed_signature=after_source)
            if before_raw!=after_raw or before_source!=after_source:
                result['status']='VERIFICATION_ERROR'; result['facts']['observation_error']='Selected file changed around verification.'
            return result
        def ready(result):
            self.verify_button.setEnabled(True); self.record_verification(result,project_id,raw_id,generation)
        def failed(error):self.verify_button.setEnabled(True); self.check_result.setPlainText('VERIFICATION_ERROR\n'+error); self.log(error)
        self.tasks.start(work,ready,failed)
    def verify_raw_hash(self):
        """Check the selected file off-thread and discard stale header updates."""
        raw = self.selected_raw()
        preview = self.raw_browser.preview
        if not raw.get('path') or preview.receipt_badge.property('tone') == 'running':
            return
        from .raw_preview import check_artifact_hash

        project = next((p for p in self.snapshot.get('projects', []) if p['id'] == raw.get('project_id')),
                       {'id': 'UNKNOWN'})
        generation = preview.raw_selection_generation
        preview.set_hash_status('running', 'Проверка SHA-256…')

        def ready(result):
            if generation == preview.raw_selection_generation:
                tone, caption, details = result
                preview.set_hash_status(tone, caption)
                show_text(self, 'Проверка RAW SHA256', details)

        def failed(error):
            if generation == preview.raw_selection_generation:
                preview.set_hash_status('error', 'Ошибка SHA-256', str(error))
                self.statusBar().showMessage('Не удалось проверить SHA-256 RAW', 8000)
            self.log(error)

        self.tasks.start(lambda: check_artifact_hash(project, raw, workspace=self.workspace), ready, failed)
    def prepare_request(self):
        self.queue_projects(self.selected_projects())
    @staticmethod
    def _scoped_project_issue(project, scope):
        """Check every source behind a displayed project row for the chosen scope."""
        from factory_desktop.services.operator_jobs import project_queue_issue
        members = project.get('_members') or ()
        if len(members) < 2:
            return project_queue_issue(project, scope)
        # The table treats archive members without a readiness decision as
        # blocked. Keep that behavior when checking a group member by member.
        members = [dict(member, ready=member.get('ready') is True) for member in members]
        return '\n'.join(dict.fromkeys(issue for member in members
                                      if (issue := project_queue_issue(member, scope))))

    def queue_filtered_projects(self):
        """Queue the visible projects using the same scope as explicit selection."""
        rows = self.project_proxy.visible_projects()
        scope = self.starter_scope.currentData()
        has_direct_starter = ('plc' not in scope and any(is_integrated_starter(p) or
                              (p.get('metadata') or {}).get('has_wincc_flex') for p in rows))
        if rows and all(p.get('format')=='WINCC_FLEXIBLE' for p in rows):
            has_direct_starter = True
        use_com_list = self.using_classic_catalog() and not has_direct_starter
        if use_com_list and self._classic_raw_rows is None:
            self.refresh_classic_catalog(export_after=True)
            return
        checked = [(row, self._scoped_project_issue(row, scope)) for row in rows]
        if use_com_list:
            unavailable = [f"{row['name']}: {issue}" for row, issue in checked if issue]
            if unavailable:
                self.show_page(3)
                self.request_failed(f'Недоступных проектов в списке: {len(unavailable)} из {len(rows)}. '
                                    + '\n'.join(unavailable))
                return
            self.queue_projects(rows)
        else:
            self.queue_projects([row for row, issue in checked if not issue] or rows)

    def queue_projects(self,projects):
        """Apply route-specific blockers before forwarding a captured queue request."""
        if not projects:
            self.show_page(3);self.request_failed('Выберите проекты для выгрузки.');return
        starter_scope = self.starter_scope.currentData()
        checked = [(project, self._scoped_project_issue(project, starter_scope)) for project in projects]
        unavailable = [dict(project, ready=False, issues=issue) for project, issue in checked if issue]
        if unavailable:
            if not self.local_catalog:
                self.show_page(3);self.request_failed('PROJECT_NOT_READY: '+ '; '.join(p.get('issues','') for p in unavailable));return
            ready = [project for project, issue in checked if not issue]
            dialog=NotReadyProjectsDialog(ready,unavailable,self)
            if dialog.exec()!=QDialog.DialogCode.Accepted:return
            projects=ready
        from factory_desktop.services.operator_jobs import add_projects
        import copy
        projects=copy.deepcopy([member for project in projects for member in
                               (project['_members'] if len(project.get('_members',()))>1 else [project])]);local=self.local_catalog;destination=self.browser_config.get('destination')
        for item in projects:
            if is_integrated_starter(item) or (item.get('metadata') or {}).get('has_wincc_flex'):
                item.setdefault('metadata', {})['starter_scope'] = starter_scope
        mode = self.classic_mode.currentData() if any(
            p.get('metadata', {}).get('classic_route') == 'LEGACY_ORIGINAL'
            and 'plc' in p.get('metadata', {}).get('starter_scope', 'plc_only')
            for p in projects
        ) else None
        tia_mode = self.tia_mode.currentData() if any(
            (p.get('metadata', {}).get('engineering_format') or p.get('format')) == 'TIA_PORTAL'
            for p in projects
        ) else None
        def work():
            """Validate and enqueue the captured projects in the worker thread."""
            return add_projects(self.workspace,projects,destination=destination if local else None,
                classic_mode=mode,tia_mode=tia_mode,sources=self.browser_config.get('sources',[]))
        self.request_preparing('Проектов: '+str(len(projects))+'. Проверка исходников и параметров выгрузки.')
        self.tasks.start(work,self.request_ready,self.request_failed)
    def preview_missing_blocks(self):
        project = self.selected_project()
        if not project:
            self.statusBar().showMessage('Выберите проект для просмотра недостающих блоков.')
            return
        destination = self.browser_config.get('destination')
        if not destination:
            self.statusBar().showMessage('Выберите папку выгрузки.')
            return
        from coordinator.classic_legacy import preview_legacy_missing

        def ready(report):
            if not report['export']:
                text = 'Проверенная предыдущая выгрузка отсутствует. Список появится после инвентаризации.'
            elif not report['blocks']:
                text = 'По последней проверенной выгрузке недостающих блоков нет.'
            else:
                rows = [f'{row["Program"]} [{row["ProgramInstanceId"]}] · {row["Block"]} · {row["Status"]}'
                        for row in report['blocks']]
                text = '\n'.join(rows)
            show_text(self, 'Блоки без AWL · ' + report['project'], text)

        self.tasks.start(lambda:preview_legacy_missing(self.workspace, project, destination),ready,self.request_failed)
    def queue_demo(self):
        from factory_desktop.services.coordinator_jobs import submit_demo_batch,start_coordinator
        destination=self.browser_config.get('destination') or None
        source_paths=list(self.browser_config.get('sources',[]))
        def work():
            if destination:
                from coordinator.delivery import validate_destination
                for source in source_paths:validate_destination(destination,self.workspace,source)
            result=submit_demo_batch(self.workspace,destination=destination);result['coordinator']=start_coordinator(self.workspace,simulation_delay=.35,batch_id=result['batch_id']);return result
        self.request_preparing('ИМИТАЦИЯ · 3 проекта. Подготовка проверки хода выгрузки.')
        self.tasks.start(work,self.request_ready,self.request_failed)
    def queue_stop_batch(self):
        batch_id = (self._progress_snapshot or {}).get('batch_id')
        if not batch_id or self._history_job_id is not None:
            return
        from coordinator.batches import stop_batch
        self.tasks.start(lambda:stop_batch(self.workspace,batch_id),lambda result:(self.log(str(result)),self.refresh_progress()),self.log)
    def stop_live_export(self):
        if self._progress_snapshot and self._progress_snapshot.get('managed'):
            self.pause_operator_queue();return
        progress = self._progress_snapshot or {}
        current = progress.get('current') or {}
        if current.get('state') not in ACTIVE or current.get('stop_requested') or self._live_stop_pending:
            return
        from coordinator.batches import stop_batch
        from coordinator.client import request_stop
        job_id, batch_id = current['job_id'], progress.get('batch_id')
        self._live_stop_pending = True
        self.render_progress(progress)

        def work():
            return stop_batch(self.workspace, batch_id) if batch_id else request_stop(job_id, self.workspace)

        def ready(result):
            self._live_stop_pending = False
            latest = self._progress_snapshot.get('current') or {}
            if latest.get('job_id') == job_id:
                latest['stop_requested'] = True
            self.log(str(result))
            self.refresh_progress()

        def failed(error):
            self._live_stop_pending = False
            self.statusBar().showMessage('Не удалось отправить запрос на остановку. Подробности в журнале.', 8000)
            self.log(error)
            self.render_progress(self._progress_snapshot)

        self.tasks.start(work, ready, failed)
    def update_classic_cleanup_control(self,*args):
        row=self.job_proxy.record(self.job_table.currentIndex())
        details=row.get('details',{})
        self.classic_cleanup_button.setVisible(not row.get('cleanup_proven',details.get('cleanup_proven')) and
            details.get('error')=='RuntimeError:CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN' and
            bool(details.get('classic_legacy_job_path')))
    def queue_classic_cleanup(self):
        row=self.job_proxy.record(self.job_table.currentIndex());identifier=row.get('job_id')
        if not identifier:return
        from coordinator.recovery import review_classic_cleanup
        self.tasks.start(lambda:review_classic_cleanup(self.workspace,identifier),
            lambda result:(self.log('Завершение STEP 7 подтверждено.'),self.refresh_progress()),self.classic_cleanup_failed)
    def classic_cleanup_failed(self, error):
        if 'CLASSIC_CLEANUP_STILL_UNPROVEN' in error:
            message = 'Проверка остановки: фоновый процесс STEP 7 ещё работает.'
        elif 'CLASSIC_OTHER_EXPORTER_ACTIVE' in error:
            message = 'Проверка остановки: обнаружена другая выгрузка STEP 7.'
        else:
            message = 'Не удалось подтвердить остановку STEP 7. Подробности в журнале.'
        self.queue_submission_status.setText(message)
        self.queue_submission_status.show()
        self.log(error)
    def classic_identity(self):
        registry,_=QFileDialog.getOpenFileName(self,'Реестр подтверждённых физических машин','','CSV (*.csv)')
        if not registry:return
        bindings,_=QFileDialog.getOpenFileName(self,'Подтверждённые связи проектов с машинами','','CSV (*.csv)')
        if not bindings:return
        from factory_desktop.services.coordinator_jobs import configure_classic_identity
        self.tasks.start(lambda:configure_classic_identity(self.workspace,Path(registry),Path(bindings)),lambda result:show_text(self,'Привязки Classic подключены',result),self.log)
    def check_tia(self):
        from coordinator.tia_v17 import configure_environments
        from factory_desktop.services.environment import probe_environment

        controls = (self.tia_check_button, self.project_inspector.tia_button)

        def set_enabled(enabled):
            """Keep both TIA diagnostic entry points in the same busy state."""
            for control in controls:
                control.setEnabled(enabled)

        def work():
            return configure_environments(self.workspace, probe_environment(self.workspace)['tia']['apis'])

        def done(result):
            set_enabled(True)
            self._environment_capabilities=None
            ready = ', '.join('V' + v for v in result['ready'])
            issues = ', '.join('V' + v for v in result['issues'])
            parts = [part for part in ('Готовы ' + ready if ready else '',
                                       'Требуют действия ' + issues if issues else '') if part]
            message = ' · '.join(parts) or 'Поддерживаемые версии TIA Portal не обнаружены.'
            self._set_status_pill(self.tia_environment_pill,
                                  'Требуется действие' if issues else 'Готова' if ready else 'Не обнаружена',
                                  'partial' if issues or not ready else 'ready')
            self.tia_environment_pill.setToolTip(message)
            self.environment_status.setText(message)
            self.log(message)
            for generation, detail in result['issues'].items():
                self.log(f'TIA V{generation} · {detail}')
            self.statusBar().showMessage(message, 15000)
            self.refresh(only_sources=[])

        def failed(error):
            set_enabled(True)
            self.log(str(error))
            message = 'Проверка среды TIA не завершилась. Подробности в журнале.'
            self._set_status_pill(self.tia_environment_pill, 'Ошибка проверки', 'error')
            self.tia_environment_pill.setToolTip(message)
            self.environment_status.setText(message)
            self.statusBar().showMessage(message)

        set_enabled(False)
        self._set_status_pill(self.tia_environment_pill, 'Проверка…', 'running')
        self.statusBar().showMessage('Проверяются установленные версии TIA и доступ Openness…')
        self.tasks.start(work, done, failed)

    def _sync_starter_environment_pill(self, capabilities):
        """Reflect passive read-only STARTER readiness on the Settings diagnostics card."""
        if not hasattr(self, 'starter_environment_pill') or not isinstance(capabilities, dict):
            return
        if capabilities.get('discovery_only'):
            return
        cap = capabilities.get('starter')
        if not isinstance(cap, dict):
            return
        if cap.get('static_ready'):
            version = str(cap.get('version') or '').strip()
            label = f'Готова · {version}' if version else 'Готова'
            self._set_status_pill(self.starter_environment_pill, label, 'ready')
            self.starter_environment_pill.setToolTip('32-bit COM Siemens STARTER проверен и готов к выгрузке.')
        elif cap.get('available'):
            detail = '; '.join(cap.get('reasons') or ()) or 'Нажмите «Проверить среду STARTER».'
            self._set_status_pill(self.starter_environment_pill, 'Требуется проверка', 'partial')
            self.starter_environment_pill.setToolTip(detail)
        else:
            detail = '; '.join(cap.get('reasons') or ()) or 'Siemens STARTER (COM x86) не обнаружен.'
            self._set_status_pill(self.starter_environment_pill, 'Не обнаружена', 'neutral')
            self.starter_environment_pill.setToolTip(detail)

    def check_winccflex(self):
        from coordinator.winccflex_readiness import prepare_winccflex_readiness
        from coordinator.lock import ExecutionLock
        controls = (self.winccflex_check_button,self.project_inspector.winccflex_button)
        for control in controls:
            control.setEnabled(False)
        self._set_status_pill(self.winccflex_environment_pill,'Проверка…','running')

        def work():
            with ExecutionLock(self.workspace):
                return prepare_winccflex_readiness(self.workspace)

        def finish(profile=None, error=None):
            for control in controls:
                control.setEnabled(True)
            instance = str((profile or {}).get('instance') or '').strip()
            version = str((profile or {}).get('version') or '').strip()
            pill_label = ' · '.join(v for v in (instance, version) if v) or 'Готова'
            message = ('WinCC flexible · SQL Server ' + pill_label if profile
                       else 'Ошибка проверки WinCC flexible. ' + str(error))
            self._set_status_pill(self.winccflex_environment_pill, pill_label if profile else 'Ошибка проверки',
                                  'ready' if profile else 'error')
            self.winccflex_environment_pill.setToolTip(message)
            self.environment_status.setText(message)
            self.log(message)
            if profile:
                self._environment_capabilities = None
                self.refresh(only_sources=[])

        self.tasks.start(work,finish,lambda error: finish(error=error))

    def check_starter(self):
        """Run an explicit 32-bit x86 COM smoke check for Siemens STARTER."""
        from coordinator.starter_readiness import prepare_starter_readiness

        controls = (self.starter_check_button, self.project_inspector.starter_button)

        def set_enabled(enabled):
            for control in controls:
                control.setEnabled(enabled)

        def work():
            return prepare_starter_readiness(self.workspace)

        def done(profile):
            set_enabled(True)
            self._environment_capabilities = None
            version = str(profile.get('starter_version') or '').strip()
            label = f'Готова · {version}' if version else 'Готова'
            message = f'Проверка среды Siemens STARTER ({version or "COM x86"}) пройдена.'
            self._set_status_pill(self.starter_environment_pill, label, 'ready')
            self.starter_environment_pill.setToolTip(message)
            self.environment_status.setText(message)
            self.log(message)
            self.statusBar().showMessage(message, 12000)
            self.refresh(only_sources=[])

        def failed(error):
            set_enabled(True)
            self.log(str(error))
            message = 'Проверка среды Siemens STARTER не пройдена. Подробности в журнале.'
            self._set_status_pill(self.starter_environment_pill, 'Ошибка проверки', 'error')
            self.starter_environment_pill.setToolTip(str(error))
            self.environment_status.setText(message)
            self.statusBar().showMessage(message, 12000)

        set_enabled(False)
        self._set_status_pill(self.starter_environment_pill, 'Проверка…', 'running')
        self.statusBar().showMessage('Проверяется 32-bit COM-сервер Siemens STARTER…')
        self.tasks.start(work, done, failed)

    def initialize_classic_installation(self):
        self._start_classic_readiness(if_needed=True)

    def classic_readiness(self):
        self._start_classic_readiness(if_needed=False)

    @staticmethod
    def _set_status_pill(pill, message, tone):
        """Update a diagnostics pill using the active theme's semantic QSS tokens."""
        pill.setText(tr(message))
        if pill.property('tone') != tone:
            pill.setProperty('tone', tone)
            pill.style().unpolish(pill)
            pill.style().polish(pill)

    def _refresh_shell_ram(self):
        """Sample physical RAM once for both the status bar and settings card."""
        from .jobs_v01 import _read_system_ram, LOW_MEMORY_WARN_BYTES, CLASSIC_LOW_MEMORY_BYTES

        reading = _read_system_ram()
        if reading is None:
            free, detail, tone = '—', tr('Нет данных об ОЗУ'), 'neutral'
        else:
            available, total = reading
            gb = tr('ГБ')
            sep = ',' if self.language in ('ru', 'de', 'es') else '.'
            free, installed = (f'{value / 1024**3:.1f}'.replace('.', sep) + ' ' + gb
                               for value in (available, total))
            detail = tr(f'Свободно {free} из {installed}')
            tone = ('error' if available < LOW_MEMORY_WARN_BYTES else
                    'partial' if available < CLASSIC_LOW_MEMORY_BYTES else 'ready')
        self.ram_status_label.setText(f"{tr('ОЗУ')}: {free}")
        self.ram_status_label.setToolTip(detail)
        self._set_status_pill(self.ram_environment_pill, detail, tone)

    def _set_index_status(self, connected):
        """Display connection state published by the current engineering library."""
        self._index_connected = connected
        caption = {True: 'подключён', False: 'не подключён', None: '—'}[connected]
        self.index_status_label.setText(f"{tr('Индекс')}: {tr(caption)}")
        self.index_status_label.setToolTip(
            tr('Не удалось прочитать состояние поискового индекса.')
            if connected is None else f"{tr('Поисковый индекс')}: {tr(caption)}"
        )

    def _render_bottom_status(self):
        import html
        if self._queue_badge_rows is not self.live_jobs:
            self._queue_badge_rows = self.live_jobs
            pending = sum(row.get('state') in ACTIVE or row.get('state') == 'QUEUED' or bool(row.get('pending_resume'))
                          for row in self.live_jobs)
            self.nav.set_badge(ShellSection.JOBS, pending)
        status=self._classic_check_status or self._export_status
        if self._classic_check_status and self._export_running:
            status+='\n'+self._export_status
        if self._classic_check_status:
            compact=' '.join(self._classic_check_status.splitlines())
        elif self._export_running:
            title=self._export_status.split(' | ',1)[0].split('\n',1)[0]
            if len(title)>64:title=title[:61]+'…'
            from .jobs_v01 import human_object
            stage=self._export_stage
            if human_object(stage)!=stage:stage=''
            if len(stage)>90:stage=stage[:87]+'…'
            obj = getattr(self, '_export_object', '') or ''
            if human_object(obj) != obj or obj in ('Объект проекта', 'Объект ещё не указан'):
                obj = ''
            if len(obj) > 48:
                obj = obj[:45] + '…'
            vol = getattr(self, '_export_volume', '') or ''
            parts = [stage or 'Идёт выгрузка']
            if title:
                parts.append(title)
            if obj and obj not in (stage or ''):
                parts.append(obj)
            if vol:
                parts.append(vol)
            compact = '● ' + ' · '.join(parts)
        else:
            compact=' '.join(status.splitlines())
        compact_display = tr(compact)
        self.worker_status_label.setProperty('plainStatus',compact_display)
        color=palette(hud_theme(getattr(self,'theme','dark')))['ready']
        self.worker_status_label.setText(('<a href="current" style="color:'+color+';text-decoration:none">'+html.escape(compact_display)+'</a>')
                                         if self._export_running else html.escape(compact_display))
        self.worker_status_label.setToolTip(tr(status))
        self.worker_status_label.setVisible(bool(status))
        if hasattr(self,'stop_live_button'):
            self.stop_live_button.setVisible(self._export_running and self.pages.currentIndex()!=3)
        if hasattr(self,'live_job_link'):self.live_job_link.hide()

    def _set_classic_check_status(self,message):
        self._classic_check_status=message
        self._render_bottom_status()

    def _start_classic_readiness(self,*,if_needed):
        from factory_desktop.services.classic_readiness import run_classic_readiness
        if self._classic_check_running:
            return
        self._classic_check_running=True
        controls=(self.classic_check_button,self.classic_settings_check_button,self.project_inspector.classic_button)
        for control in controls:
            control.setEnabled(False)
        self.classic_check_feedback_timer.stop()
        self.statusBar().clearMessage()
        self._set_status_pill(self.classic_environment_pill, 'Проверка…', 'running')
        self._set_classic_check_status('Проверка среды STEP 7 Classic…')

        def finish(message):
            self._classic_check_running=False
            for control in controls:
                control.setEnabled(True)
            self._set_classic_check_status(message)
            if message:
                self.classic_check_feedback_timer.start(15000)

        def ready(result):
            message='Проверка среды STEP 7 Classic пройдена.' if result['checked'] else ''
            if result['resume']:
                message=(message or 'Среда STEP 7 Classic готова.')+' Очередь продолжится автоматически.'
            elif result.get('resume_error'):
                message=(message or 'Проверка среды STEP 7 Classic завершена.')+' Не удалось продолжить очередь. Подробности в журнале.'
                self.log(result['resume_error'])
            finish(message)
            self._set_status_pill(self.classic_environment_pill, 'Готова', 'ready')
            self.classic_environment_pill.setToolTip(message)
            if result['checked']:
                self._environment_capabilities=None
                self.refresh(only_sources=[])
            if result['resume'] and self.automatic_reads:
                self.refresh_progress()

        def failed(error):
            if 'COORDINATOR_BUSY' in error:
                message='Проверка среды STEP 7 Classic не началась. Дождитесь завершения текущего задания.'
            elif 'TimeoutExpired' in error:
                message='Истекло время проверки среды STEP 7 Classic. Подробности в журнале.'
            else:
                message='Проверка среды STEP 7 Classic не пройдена. Подробности в журнале.'
            finish(message)
            self._set_status_pill(self.classic_environment_pill, 'Ошибка проверки', 'error')
            self.classic_environment_pill.setToolTip(message)
            self.environment_status.setText(message)
            self.log(error)

        self.tasks.start(lambda:run_classic_readiness(self.workspace,if_needed=if_needed,auto_resume_legacy=False),ready,failed)
    def configure_backup(self):
        path=QFileDialog.getExistingDirectory(self,'Каталог резервной копии вне виртуалки')
        if not path:return
        from factory_desktop.services.coordinator_jobs import configure_backup
        self.tasks.start(lambda:configure_backup(self.workspace,Path(path)),lambda result:show_text(self,'Резервирование',result),self.log)
    def snapshot_now(self):
        from factory_desktop.services.coordinator_jobs import snapshot_now
        self.tasks.start(lambda:snapshot_now(self.workspace),lambda result:show_text(self,'Снимок очереди сохранён · сохрани SHA манифеста',result),self.log)
    def restore_workspace(self):
        path,_=QFileDialog.getOpenFileName(self,'Манифест снимка очереди','','JSON (*.json)')
        if not path:return
        pin,ok=QInputDialog.getText(self,'Проверка снимка','SHA256 манифеста из квитанции резервирования')
        if not ok or not pin:return
        target=QFileDialog.getExistingDirectory(self,'Пустой каталог для восстановления')
        if not target:return
        from coordinator.workspace_backup import restore_workspace
        manifest=Path(path)
        self.tasks.start(lambda:restore_workspace(manifest.parent.parent,'manifests/'+manifest.name,pin.strip(),Path(target)),lambda result:show_text(self,'Восстановлено · native отключён',result),self.log)
    def configure_consumer(self):
        path,_=QFileDialog.getOpenFileName(self,'CATALOG.json сохранённых Machine Packs','','JSON (*.json)')
        if not path:return
        from coordinator.consumer_bridge import TRUSTED_SEAL
        pin,ok=QInputDialog.getText(self,'Принятый каталог','SHA256 из квитанции; указан SHA сохранённого PRC1',text=TRUSTED_SEAL)
        if not ok or not pin:return
        from factory_desktop.services.coordinator_jobs import configure_consumer
        self.tasks.start(lambda:configure_consumer(self.workspace,Path(path).parent,pin.strip()),lambda result:show_text(self,'Machine Packs подключены',result),self.log)
    def queue_rebuild(self):
        from factory_desktop.services.coordinator_jobs import consumer_assets,submit_rebuild,start_coordinator
        def choose(assets):
            labels=[a['name']+' · '+a['asset_uuid'] for a in assets]
            if not labels:return
            label,ok=QInputDialog.getItem(self,'Пересборка общего индекса','Контрольная машина; индекс строится для всего принятого каталога',labels,0,False)
            if not ok:return
            asset=assets[labels.index(label)]['asset_uuid']
            def work():
                result=submit_rebuild(self.workspace,asset);start_coordinator(self.workspace);return result
            self.tasks.start(work,self.request_ready,self.log)
        self.tasks.start(lambda:consumer_assets(self.workspace),choose,self.log)
    def adopt_index(self):
        row=self.job_proxy.record(self.job_table.currentIndex());identifier=row.get('job_id')
        if not identifier:return
        from factory_desktop.services.coordinator_jobs import adopt_rebuilt_index
        self.tasks.start(lambda:adopt_rebuilt_index(self.workspace,identifier),lambda result:show_text(self,'Индекс подключён к Consumer',result),self.log)
    def verify_consumer_index(self):
        from factory_desktop.services.coordinator_jobs import query_consumer
        self.tasks.start(lambda:query_consumer(self.workspace),lambda result:show_text(self,'Проверка подключённого индекса Consumer',result),self.log)
    def queue_resume(self):
        if not self.resume_button.isEnabled():
            return
        row=self.job_proxy.record(self.job_table.currentIndex());identifier=row.get('job_id')
        viewing_history=self.queue_history.isChecked()
        to_start = [row] if viewing_history else (self.live_jobs or [row])
        native_sessions = [job for job in to_start if job.get('classic_engine') != 'native_reader'
                           and job.get('execution_kind') not in ('SIMULATED', 'OFFLINE')]
        has_classic = any(job.get('source_format') == 'STEP7_CLASSIC' for job in native_sessions)
        if native_sessions and not self._confirm_low_memory_for_start(has_classic=has_classic):
            return
        from coordinator.batches import batch_status, resume_stopped_batch
        from factory_desktop.services.classic_readiness import _live_batch_watcher
        from factory_desktop.services.coordinator_jobs import retry_job,start_coordinator

        def work():
            result = None
            if not viewing_history:
                batch = batch_status(self.workspace)
                batch_id = batch['batch_id']
                if batch_id:
                    result = resume_stopped_batch(self.workspace, batch_id)
                    selected_active = any(job['job_id'] == identifier and job['state'] in ACTIVE
                                          for job in batch['jobs'])
                    if result is None and not selected_active and any(
                            job['state'] in ACTIVE | {'QUEUED', 'SUBMITTED'} for job in batch['jobs']):
                        result = {'batch_id': batch_id, 'status': 'BATCH_CONTINUE_REQUESTED',
                                  'retry_paused': bool(batch.get('pause'))}
            if result is None:
                if not identifier:
                    raise ValueError('Выберите задание или откройте остановленный пакет.')
                result=retry_job(identifier,self.workspace)
            if result.get('batch_id'):
                batch_id = result['batch_id']
                if result.get('retry_paused'):
                    start_coordinator(self.workspace, batch_id=batch_id, retry_paused=True)
                elif not _live_batch_watcher(self.workspace, batch_id):
                    start_coordinator(self.workspace, batch_id=batch_id)
                elif result.get('status') == 'BATCH_CONTINUE_REQUESTED':
                    result['status'] = 'BATCH_ALREADY_RUNNING'
            else:
                start_coordinator(self.workspace,job_id=identifier)
            return result

        def ready(result):
            self.resume_button.setEnabled(True)
            if result.get('batch_id'):
                self.request_ready(result)
            else:
                self.queue_submission_status.setText('Задание возвращено в очередь.')
                self.log(str(result))
                self.refresh_progress()

        def failed(error):
            self.resume_button.setEnabled(True)
            self.request_failed(error)

        self.resume_button.setEnabled(False)
        self.request_preparing('Продолжение выгрузки.')
        self.tasks.start(work, ready, failed)
    def queue_stop(self):
        row=self.job_proxy.record(self.job_table.currentIndex());identifier=row.get('job_id')
        if not identifier:return
        from coordinator.client import request_stop
        self.tasks.start(lambda:request_stop(identifier,self.workspace),lambda result:(self.log(str(result)),self.refresh_progress()),self.log)
    def queue_diagnostics(self):
        row = self.job_proxy.record(self.job_table.currentIndex())
        if row.get('job_id'):
            self.operator_technical_details(row['job_id'])
    def request_preparing(self,message):
        self.show_page(3)
        self.queue_submission_status.setText('Подготовка задания…\n'+message);self.queue_submission_status.show()
        self.statusBar().showMessage('Подготовка задания…')
    def request_failed(self,error):
        lines=str(error).strip().splitlines();reason=lines[-1] if lines else 'Причина не указана'
        self.queue_submission_status.setText('Не удалось подготовить или запустить выгрузку.\n'+reason[:1200]);self.queue_submission_status.show()
        self.statusBar().showMessage('Ошибка подготовки или запуска выгрузки.');self.log(error)
        if self.automatic_reads:self.refresh_progress()
    def request_ready(self,result):
        self.queue_history.setChecked(False)
        self.log('Пакет поставлен в очередь: '+str(result))
        message = {
            'QUEUE_APPENDED': f'Добавлено заданий: {result.get("added",0)}. Уже ожидают: {result.get("duplicates",0)}. Для простаивающей очереди нажмите «Запустить очередь».',
            'BATCH_RESUMED': f"Пакет возобновлён. Заданий возвращено: {result.get('jobs_resumed', 0)}",
            'BATCH_CONTINUE_REQUESTED': 'Продолжение пакета. Ожидание статуса координатора.',
            'BATCH_ALREADY_RUNNING': 'Координатор уже обрабатывает этот пакет.',
        }.get(result.get('status'), 'Пакет поставлен в очередь. Ожидание статуса координатора.')
        self.queue_submission_status.setText(message);self.queue_submission_status.show()
        if self.automatic_reads:self.refresh_progress()
        self.show_page(3)
    def save_report(self,name,data):
        def save():
            root=self.workspace/'state/ui/reports'; root.mkdir(parents=True,exist_ok=True)
            path=root/(name+'_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.json'); path.write_text(json_text(data),encoding='utf-8'); return path
        self.tasks.start(save,lambda p:self.statusBar().showMessage('Отчёт сохранён: '+str(p)),self.log)
    def export_verifications(self):self.save_report('verification',self.verifications)
    def export_diagnostics(self):
        self.save_report('diagnostics',{'timestamp':datetime.now(timezone.utc).isoformat(),'facts':self.snapshot.get('errors',[]),'warnings':self.snapshot.get('warnings',[]),'gui_log':self.local_log,'sources':self.snapshot.get('sources',[]),'jobs':self.live_jobs,'hypothesis':'UNKNOWN','recommended_action':'Проверить evidence; native действия только через штатный координатор.'})
    def show_document(self,name):
        path=APP_ROOT/'docs'/name
        try:show_text(self,name,path.read_text(encoding='utf-8-sig'))
        except OSError as exc:self.log(str(exc))
    def log(self,message):
        self.local_log.append(datetime.now().isoformat(timespec='seconds')+' '+str(message)); self.local_log=self.local_log[-200:]; self.log_view.setPlainText('\n\n'.join(self.local_log))
    def set_theme(self, theme):
        self.theme = theme if isinstance(theme, str) and theme in THEME_LABELS else 'dark'
        self.setProperty('projectDark', self.theme == 'dark')
        self.setStyleSheet(stylesheet(self.theme))
        self.sidebar_brand.set_theme(hud_theme(self.theme))

        control = self.sidebar_theme_button
        for target, action in self._theme_actions.items():
            action.setIcon(theme_icon(target, self.theme))
        selection = self._theme_actions[self.theme]
        selection.setChecked(True)
        control.setIcon(selection.icon())
        tooltip = f"{tr('Тема оформления')}: {selection.text()}"
        control.setToolTip(tooltip)
        control.setAccessibleName(tooltip)
        with QSignalBlocker(self.theme_combo):
            self.theme_combo.setCurrentIndex(self.theme_combo.findData(self.theme))

        self.settings['theme'] = self.theme
        self.project_table.viewport().update()
        if hasattr(self, 'source_icon'):
            self.source_icon.update()
        self._render_bottom_status()
        self.save_ui_settings()

    def toggle_theme(self):
        theme_reveal.switch_theme(self, 'light' if self.theme == 'dark' else 'dark')

    def _refresh_animations_hint(self):
        from factory_desktop.ui.motion import _system_motion_enabled
        system_ok = _system_motion_enabled()
        if hasattr(self, 'animations_system_hint'):
            self.animations_system_hint.setVisible(not system_ok)
        if hasattr(self, 'animations_toggle'):
            self.animations_toggle.setToolTip(
                'Плавное переключение темы, вкладок и прогресса.'
                if system_ok else
                'Анимации ограничены настройкой Windows «Эффекты анимации».'
            )

    def set_animations(self,enabled):
        from factory_desktop.ui.motion import set_motion_enabled
        set_motion_enabled(enabled)
        self._refresh_animations_hint()
        if not enabled:
            reveal=getattr(self,'_theme_reveal',None)
            if reveal is not None:reveal.finish()
            self.job_table.finish_active_transition()
            self.job_table.focus_animation.stop();self.job_table.clear_focus_highlight()
            self.clear_page_transition()
            self.project_table.expansion_animation.stop()
            self.project_table.animate_rows(self.project_table.verticalHeader().defaultSectionSize())
            checkbox_animation = getattr(self.project_table.itemDelegate(), 'animation', None)
            if checkbox_animation is not None:
                checkbox_animation.stop()
            self.project_table.viewport().update()
        self.settings['animations']=bool(enabled)
        self.save_ui_settings()

    def save_ui_settings(self):
        from coordinator.files import atomic_json
        try:atomic_json(self.settings_path,self.settings)
        except OSError as error:
            self.statusBar().showMessage('Не удалось сохранить настройки интерфейса. '+str(error),8000)
    def _finish_close(self):
        if self._close_pending:self.close()
    def closeEvent(self,event):
        self._cancel_project_scan()
        self._set_classic_catalog_activity(False)
        self.timer.stop()
        self.shell_ram_timer.stop()
        if hasattr(self, 'engineering_browser') and hasattr(self.engineering_browser, '_index_refresh_timer'):
            self.engineering_browser._index_refresh_timer.stop()
            if hasattr(self.engineering_browser, '_index_refresher'):
                self.engineering_browser._index_refresher.cancel_active()
        for dialog in self.dialogs:dialog.close()
        children_busy=any(dialog.tasks.active for dialog in self.dialogs)
        if self.tasks.active or children_busy:
            if not self._close_pending:
                self._close_pending=True
                for dialog in self.dialogs:dialog.tasks.idle.connect(self._finish_close)
            self.tasks.shutdown(); self.statusBar().showMessage('Завершение фоновых задач…'); event.ignore(); return
        self.tasks.shutdown()
        try:
            self.save_ui_settings()
        except OSError:pass
        super().closeEvent(event)
