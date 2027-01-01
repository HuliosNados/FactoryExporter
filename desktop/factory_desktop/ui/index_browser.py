"""Snapshot-owned index explorer, metadata pages and exact source jumps."""
import copy
import re
import html
import threading
import time
from pathlib import PurePosixPath
from PySide6.QtCore import QEvent, QSignalBlocker, Signal, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QTextCursor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QHeaderView, QLabel, QComboBox,
    QLineEdit, QSpinBox, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QPlainTextEdit, QSplitter,
    QProgressBar, QMessageBox, QPushButton, QFrame, QStackedWidget, QMenu, QDialog, QDialogButtonBox, QScrollArea, QSizePolicy, QLayout)
from factory_desktop.i18n import tr
from .motion import MotionButton
from .ui_kit import MetricCard, KitIcon, BusyIcon
from .tables import natural_key

ROLE = Qt.ItemDataRole.UserRole


class _CompactStatus(QLabel):
    """Display one line of status while preserving the full message for callers and tooltips."""

    def __init__(self):
        super().__init__()
        self._message = ''
        self.setObjectName('muted')
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, text):
        self._message = tr(str(text))
        self.setToolTip(self._message)
        self._elide()

    def text(self):
        return self._message

    def _elide(self):
        width = self.contentsRect().width()
        super().setText(self.fontMetrics().elidedText(self._message, Qt.TextElideMode.ElideRight, width))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._elide()


class IndexAutoRefreshDialog(QDialog):
    """Stage I1 dialog: configure coalesced background FTS5 index auto-refresh and per-project policies."""

    def __init__(self, workspace, projects=(), parent=None):
        super().__init__(parent)
        from pathlib import Path
        from coordinator.settings import load_settings
        self.workspace = Path(workspace).resolve()
        self._projects = list(projects or ())
        policy = load_settings(self.workspace).index_refresh_policy

        self.setObjectName('indexAutoRefreshDialog')
        self.setWindowTitle(tr('Автообновление поискового индекса'))
        self.setMinimumSize(720, 600)
        self.resize(780, 680)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # General auto-refresh card
        gen_card = QFrame()
        gen_card.setObjectName('card')
        gl = QVBoxLayout(gen_card)
        gl.setContentsMargins(12, 10, 12, 10)
        gl.setSpacing(8)

        self.auto_enabled_check = QCheckBox(tr('Включить фоновое автообновление поискового индекса'))
        self.auto_enabled_check.setChecked(bool(policy.get('auto_enabled', False)))
        gl.addWidget(self.auto_enabled_check)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 0)
        grid.setColumnStretch(1, 1)

        grid.addWidget(QLabel(tr('Окно объединения изменений (сек., 60–180):')), 0, 0)
        self.coalesce_spin = QSpinBox()
        self.coalesce_spin.setRange(60, 180)
        self.coalesce_spin.setSingleStep(15)
        self.coalesce_spin.setValue(int(policy.get('coalesce_seconds', 90)))
        grid.addWidget(self.coalesce_spin, 0, 1)

        grid.addWidget(QLabel(tr('Политика версий по умолчанию:')), 1, 0)
        self.default_policy_combo = QComboBox()
        self.default_policy_combo.setMinimumWidth(320)
        self.default_policy_combo.addItem(tr('Отслеживать свежую проверенную версию'), 'track_latest')
        self.default_policy_combo.addItem(tr('Фиксировать выбранную версию'), 'pinned')
        idx = self.default_policy_combo.findData(str(policy.get('default_project_policy', 'track_latest')))
        self.default_policy_combo.setCurrentIndex(idx if idx >= 0 else 0)
        grid.addWidget(self.default_policy_combo, 1, 1)

        grid.addWidget(QLabel(tr('Минимальный запас свободной ОЗУ (МиБ):')), 2, 0)
        self.min_ram_spin = QSpinBox()
        self.min_ram_spin.setRange(256, 65536)
        self.min_ram_spin.setSingleStep(256)
        self.min_ram_spin.setValue(int(policy.get('min_free_ram_mb', 1536)))
        grid.addWidget(self.min_ram_spin, 2, 1)
        gl.addLayout(grid)

        self.allow_partial_check = QCheckBox(tr('Разрешить замену полной версии частичной (PARTIAL)'))
        self.allow_partial_check.setChecked(bool(policy.get('allow_partial_replace', False)))
        gl.addWidget(self.allow_partial_check)

        self.include_new_check = QCheckBox(tr('Добавлять новые проекты каталога при автообновлении'))
        self.include_new_check.setChecked(bool(policy.get('include_new_projects', False)))
        gl.addWidget(self.include_new_check)

        safety_hint = QLabel(
            tr('Выбранные редакции PDF и состав систем сохраняются. Если во время сборки снимок переключён вручную, автоактивация не перетирает выбор пользователя.')
        )
        safety_hint.setObjectName('muted')
        safety_hint.setWordWrap(True)
        gl.addWidget(safety_hint)
        root.addWidget(gen_card)

        # Safe pruning card
        prune_card = QFrame()
        prune_card.setObjectName('card')
        pl = QVBoxLayout(prune_card)
        pl.setContentsMargins(12, 10, 12, 10)
        pl.setSpacing(6)
        self.auto_prune_check = QCheckBox(tr('Автоочистка старых неактивных снимков (без активных читателей)'))
        self.auto_prune_check.setChecked(bool(policy.get('auto_prune', False)))
        pl.addWidget(self.auto_prune_check)
        keep_row = QHBoxLayout()
        keep_row.setContentsMargins(24, 0, 0, 0)
        keep_row.setSpacing(10)
        keep_row.addWidget(QLabel(tr('Хранить снимков:')))
        self.keep_snapshots_spin = QSpinBox()
        self.keep_snapshots_spin.setRange(2, 100)
        self.keep_snapshots_spin.setFixedWidth(96)
        self.keep_snapshots_spin.setValue(int(policy.get('keep_snapshots', 3)))
        keep_row.addWidget(self.keep_snapshots_spin)
        keep_row.addStretch()
        pl.addLayout(keep_row)
        root.addWidget(prune_card)

        # Per-project policy table
        proj_lbl = QLabel(tr('Политика по проектам (зафиксированная версия или отслеживание свежей):'))
        root.addWidget(proj_lbl)
        self.project_table = QTableWidget(0, 3, self)
        self.project_table.setObjectName('indexPolicyTable')
        self.project_table.setMinimumHeight(180)
        self.project_table.setHorizontalHeaderLabels([tr('Проект'), tr('Среда'), tr('Политика версии')])
        self.project_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.project_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.project_table.setShowGrid(False)
        self.project_table.verticalHeader().hide()
        self.project_table.verticalHeader().setDefaultSectionSize(38)
        hdr = self.project_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.project_table.setColumnWidth(2, 236)

        saved_map = dict(policy.get('project_policies') or {})
        self._project_combos: dict[str, QComboBox] = {}
        sorted_projs = sorted(self._projects, key=lambda p: natural_key(str(p.get('display_name') or '')))
        self.project_table.setRowCount(len(sorted_projs))
        for r_idx, proj in enumerate(sorted_projs):
            pid = str(proj.get('project_pack_id') or '')
            self.project_table.setItem(r_idx, 0, QTableWidgetItem(str(proj.get('display_name') or pid)))
            self.project_table.setItem(r_idx, 1, QTableWidgetItem(str(proj.get('environment') or '')))
            combo = QComboBox()
            combo.setMinimumWidth(220)
            combo.addItem(tr('По умолчанию'), '')
            combo.addItem(tr('Отслеживать свежую'), 'track_latest')
            combo.addItem(tr('Зафиксированная версия'), 'pinned')
            cur_val = saved_map.get(pid, '')
            c_idx = combo.findData(cur_val)
            combo.setCurrentIndex(c_idx if c_idx >= 0 else 0)
            self._project_combos[pid] = combo
            self.project_table.setCellWidget(r_idx, 2, combo)
        root.addWidget(self.project_table, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = MotionButton(tr('Отмена'))
        cancel_btn.clicked.connect(self.reject)
        save_btn = MotionButton(tr('Сохранить правила'))
        save_btn.setObjectName('primaryButton')
        save_btn.clicked.connect(self._save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        root.addLayout(btns)

    def _save(self):
        from coordinator.settings import set_index_refresh_policy
        proj_map = {}
        for pid, combo in self._project_combos.items():
            val = str(combo.currentData() or '')
            if pid and val in ('track_latest', 'pinned'):
                proj_map[pid] = val
        try:
            set_index_refresh_policy(self.workspace, {
                'auto_enabled': self.auto_enabled_check.isChecked(),
                'coalesce_seconds': int(self.coalesce_spin.value()),
                'default_project_policy': str(self.default_policy_combo.currentData() or 'track_latest'),
                'allow_partial_replace': self.allow_partial_check.isChecked(),
                'include_new_projects': self.include_new_check.isChecked(),
                'min_free_ram_mb': int(self.min_ram_spin.value()),
                'auto_prune': self.auto_prune_check.isChecked(),
                'keep_snapshots': int(self.keep_snapshots_spin.value()),
                'project_policies': proj_map,
            })
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('Автообновление поискового индекса'), str(exc))
            return
        self.accept()


class IndexBrowser(QWidget):
    source_requested = Signal(dict)
    choose_sources_requested = Signal()
    auto_refresh_requested = Signal()
    auto_refresh_cancel_requested = Signal()
    auto_refresh_policy_changed = Signal()
    progress = Signal(dict)

    def __init__(self, tasks, catalog, selections, objects, parent=None,
                 prepare_catalog=None, selection_snapshot=None, workspace=None):
        super().__init__(parent)
        self.tasks=tasks; self.catalog=catalog; self.write_catalog=prepare_catalog or catalog
        self.selections=selections; self.objects=objects; self.selection_snapshot=selection_snapshot
        self.workspace=workspace
        self._cancel=threading.Event(); self._request=0; self._preview_request=0; self._busy=False
        self.page_size=100; self._manifest=None; self._view_catalog=None
        self._query=''; self._projects={}; self._project_items={}; self._dates={}
        self._active_snapshot = None
        self._building=False;self._started=0.0;self._last_event=0.0
        layout=QVBoxLayout(self); layout.setContentsMargins(0,0,0,0); layout.setSpacing(10)
        self._create_build_dialog()
        layout.addWidget(self._create_snapshot_header())
        # Stage I1 auto-refresh live status banner (hidden when IDLE so compact header invariant stays intact)
        self.auto_refresh_banner = QFrame()
        self.auto_refresh_banner.setObjectName('kitIndexPanel')
        ar_row = QHBoxLayout(self.auto_refresh_banner)
        ar_row.setContentsMargins(12, 6, 12, 6)
        ar_row.setSpacing(8)
        self.auto_refresh_pill = QLabel(tr('Ожидает индексации'))
        self.auto_refresh_pill.setObjectName('statusPill')
        self.auto_refresh_pill.setProperty('tone', 'neutral')
        ar_row.addWidget(self.auto_refresh_pill)
        self.auto_refresh_label = QLabel('')
        self.auto_refresh_label.setObjectName('selectionSummary')
        self.auto_refresh_label.setWordWrap(True)
        ar_row.addWidget(self.auto_refresh_label, 1)
        self.auto_refresh_run_button = MotionButton(tr('Обновить сейчас'))
        self.auto_refresh_run_button.setObjectName('kitSecondaryButton')
        self.auto_refresh_run_button.clicked.connect(self.auto_refresh_requested.emit)
        ar_row.addWidget(self.auto_refresh_run_button)
        self.auto_refresh_cancel_button = MotionButton(tr('Отмена'))
        self.auto_refresh_cancel_button.setObjectName('smallGhost')
        self.auto_refresh_cancel_button.clicked.connect(self.auto_refresh_cancel_requested.emit)
        ar_row.addWidget(self.auto_refresh_cancel_button)
        self.auto_refresh_dismiss_button = MotionButton('×')
        self.auto_refresh_dismiss_button.setObjectName('smallGhost')
        self.auto_refresh_dismiss_button.setFixedWidth(28)
        self.auto_refresh_dismiss_button.setToolTip(tr('Скрыть уведомление'))
        self.auto_refresh_dismiss_button.clicked.connect(self.auto_refresh_banner.hide)
        self.auto_refresh_dismiss_button.hide()
        ar_row.addWidget(self.auto_refresh_dismiss_button)
        self.auto_refresh_banner.hide()
        layout.addWidget(self.auto_refresh_banner)
        self.build_panel=QFrame();self.build_panel.setObjectName('kitIndexPanel');bar=QVBoxLayout(self.build_panel);bar.setContentsMargins(13,10,13,10);bar.setSpacing(6)
        head=QHBoxLayout();head.addWidget(BusyIcon());self.operation_title=QLabel('Построение новой версии индекса');self.operation_title.setObjectName('kitIndexTitle');head.addWidget(self.operation_title,1);self.elapsed=QLabel('00:00');self.elapsed.setObjectName('selectionSummary');head.addWidget(self.elapsed)
        self.progress_toggle=MotionButton('Подробности');self.progress_toggle.setObjectName('kitSecondaryButton');self.progress_toggle.clicked.connect(lambda:self._set_progress_expanded(not self._progress_expanded));head.addWidget(self.progress_toggle)
        self.stop=MotionButton('Отменить');self.stop.setToolTip('Отменить построение новой версии индекса');self.stop.clicked.connect(self._request_cancel);head.addWidget(self.stop);bar.addLayout(head)
        self.progress_stage=QLabel();self.progress_stage.setWordWrap(True);self.progress_stage.setObjectName('selectionSummary');bar.addWidget(self.progress_stage)
        self.source_progress=QProgressBar();self.source_progress.setObjectName('kitIndexTrack');self.source_progress.setTextVisible(False);bar.addWidget(self.source_progress)
        self.bar=QProgressBar();self.bar.setObjectName('kitIndexTrack');self.bar.setTextVisible(False);bar.addWidget(self.bar)
        self.object_progress=QLabel();self.object_progress.setTextFormat(Qt.TextFormat.PlainText);self.object_progress.setWordWrap(True);bar.addWidget(self.object_progress)
        self.progress_detail=QLabel();self.progress_detail.setWordWrap(True);self.progress_detail.setObjectName('selectionSummary');bar.addWidget(self.progress_detail)
        self._progress_expanded=False;self.progress_detail.hide();self.bar.hide()
        layout.addWidget(self.build_panel);self.build_panel.hide();self.timer=QTimer(self);self.timer.setInterval(1000);self.timer.timeout.connect(self._tick)
        self.build_result_panel=QFrame();self.build_result_panel.setObjectName('kitIndexPanel');result_row=QHBoxLayout(self.build_result_panel);result_row.setContentsMargins(12,7,12,7)
        self.build_result=QLabel();self.build_result.setObjectName('selectionSummary');self.build_result.setWordWrap(True);result_row.addWidget(self.build_result,1)
        self._last_chat_dir=None
        self.open_chat_folder=MotionButton('Открыть папку Chat');self.open_chat_folder.setObjectName('kitSecondaryButton');self.open_chat_folder.clicked.connect(self._open_last_chat_dir);self.open_chat_folder.hide();result_row.addWidget(self.open_chat_folder)
        self.dismiss_result=MotionButton('Закрыть');self.dismiss_result.setObjectName('kitSecondaryButton');self.dismiss_result.clicked.connect(self.hide_build_result);result_row.addWidget(self.dismiss_result)
        layout.addWidget(self.build_result_panel);self.hide_build_result()
        self.split=QSplitter()
        self.results=QTreeWidget(); self.results.setHeaderLabels(['Содержимое снимка','Версия','Состояние'])
        self.results.setObjectName('indexTree'); self.results.setUniformRowHeights(True)
        self.results.setHeaderHidden(True);self.results.hideColumn(1);self.results.hideColumn(2)
        self.results.setAnimated(True); self.results.setIndentation(18)
        self.results.setColumnWidth(0,195); self.results.setColumnWidth(1,108); self.results.setColumnWidth(2,110)
        self.split.addWidget(self.results)
        source=QFrame(); source.setObjectName('workflowPanel')
        source_layout=QVBoxLayout(source); source_layout.setContentsMargins(16,16,16,16)
        heading=QHBoxLayout(); heading.addWidget(QLabel('Индексированный текст'),1)
        self.original=MotionButton('Посмотреть исходник'); self.original.clicked.connect(self.open_source); self.original.setEnabled(False); heading.addWidget(self.original)
        source_layout.addLayout(heading)
        self.detail=QLabel('Выберите объект в проводнике. Источник откроется в точной сохранённой версии.')
        self.detail.setWordWrap(True); self.detail.setObjectName('muted'); source_layout.addWidget(self.detail)
        from .source_pager import SourcePager
        self.source_pager=SourcePager(self); self.source_pager.page_changed.connect(self.show_page); source_layout.addWidget(self.source_pager)
        self.source_pager.search.setPlaceholderText('Поиск по тексту индекса')
        self.source_pager.copy_button.setToolTip('Копировать текст индекса')
        self.text=QPlainTextEdit(); self.text.setReadOnly(True); self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text.setObjectName('indexText'); source_layout.addWidget(self.text,1)
        self.preview_stack=QStackedWidget();self.preview_stack.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Ignored);self.overview=QFrame();self.overview.setObjectName('kitOverviewBody')
        overview_layout=QVBoxLayout(self.overview);overview_layout.setContentsMargins(20,20,20,20);overview_layout.setSpacing(14);overview_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.overview_title=QLabel('Обзор содержимого индекса');self.overview_title.setObjectName('kitOverviewTitle');overview_layout.addWidget(self.overview_title)
        self.overview_context=QLabel();self.overview_context.setTextFormat(Qt.TextFormat.PlainText);self.overview_context.setObjectName('selectionSummary');self.overview_context.setWordWrap(True);overview_layout.addWidget(self.overview_context);self.overview_context.hide()
        self.overview_text=QLabel('Выберите сохранённый снимок индекса.');self.overview_text.setWordWrap(True);self.overview_text.setAlignment(Qt.AlignmentFlag.AlignTop);overview_layout.addWidget(self.overview_text)
        self.metrics=QLabel();self.metrics.hide();self.metric_values=[];metric_row=QHBoxLayout();metric_row.setSpacing(12)
        for caption in ('Project Pack','Объектов в снимке','Документов PDF','System Pack'):
            tile=MetricCard(caption);self.metric_values.append(tile.value);metric_row.addWidget(tile,1)
        overview_layout.addLayout(metric_row)
        self.source_notice=QLabel('Каждая запись хранит ссылку на конкретную RAW-версию либо PDF-редакцию. Нажмите на объект слева, чтобы увидеть содержимое и открыть первоисточник.');self.source_notice.setWordWrap(True);self.source_notice.setObjectName('libraryNotice');overview_layout.addWidget(self.source_notice);overview_layout.addStretch()
        self.overview_scroll=QScrollArea();self.overview_scroll.setObjectName('kitOverviewScroll');self.overview_scroll.setWidgetResizable(True);self.overview_scroll.setFrameShape(QFrame.Shape.NoFrame);self.overview_scroll.setWidget(self.overview);self.overview_scroll.setMinimumHeight(0);self.preview_stack.addWidget(self.overview_scroll);self.preview_stack.addWidget(source)
        self.split.addWidget(self.preview_stack); self.split.setStretchFactor(0,2); self.split.setStretchFactor(1,3)
        self.split.setChildrenCollapsible(False);self.split.setSizes([300,820]); layout.addWidget(self.split,1)
        self.results.currentItemChanged.connect(self.show_hit); self.results.itemExpanded.connect(self._expanded)
        self.results.itemActivated.connect(self._activated); self.progress.connect(self.show_progress)
        self.snapshots.currentIndexChanged.connect(self._open_snapshot)
        self._sync_snapshot_controls()

    def _create_snapshot_header(self):
        """Build the two permanent rows of snapshot actions, search and status."""
        header = QFrame()
        header.setObjectName('indexSnapshotHeader')
        layout = QVBoxLayout(header)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        tools = QHBoxLayout()
        tools.setSpacing(4)
        self.active_info = QLabel()
        self.active_info.setObjectName('statusPill')
        tools.addWidget(self.active_info, 0, Qt.AlignmentFlag.AlignVCenter)
        self.snapshots = QComboBox()
        self.snapshots.setAccessibleName('Сохранённый снимок индекса')
        self.snapshots.setToolTip('Сохранённые снимки индекса')
        self.snapshots.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.snapshots.setMinimumWidth(252)
        tools.addWidget(self.snapshots, 1)

        self.activate = MotionButton('Подключить')
        self.activate.clicked.connect(lambda: self.action('activate'))
        tools.addWidget(self.activate)
        self.export_chat = MotionButton('Экспорт для чата…')
        self.export_chat.setObjectName('primaryButton')
        self.export_chat.setToolTip('Выгрузить систему или проект из выбранного снимка в папку Chat')
        self.export_chat.clicked.connect(self.open_chat_export)
        tools.addWidget(self.export_chat)
        self.new_snapshot = MotionButton('+ Новый снимок…')
        self.new_snapshot.clicked.connect(self.show_build_dialog)
        tools.addWidget(self.new_snapshot)

        self.maintenance = MotionButton('⋯')
        self.maintenance.setObjectName('indexMaintenance')
        self.maintenance.setAccessibleName('Обслуживание снимка')
        self.maintenance.setToolTip('Обслуживание снимка')
        menu = QMenu(self.maintenance)
        self.verify = menu.addAction('Проверить целостность', lambda: self.action('verify'))
        self.report = menu.addAction('Отчёт', self.show_report)
        self.rollback = menu.addAction('Откатить подключение', lambda: self.action('rollback'))
        self.remove = menu.addAction('Удалить снимок', lambda: self.action('remove'))
        self.maintenance.setMenu(menu)
        tools.addWidget(self.maintenance)
        layout.addLayout(tools)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Поиск по содержимому снимка')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda text: self.find() if not text and self._query else None)
        self.search.returnPressed.connect(self.find)
        search_row.addWidget(self.search, 3)
        find = MotionButton('Найти')
        find.clicked.connect(self.find)
        search_row.addWidget(find)
        self.auto_refresh_button = MotionButton(tr('Авто…'))
        self.auto_refresh_button.setObjectName('smallGhost')
        self.auto_refresh_button.setToolTip(tr('Настройка автообновления поискового индекса и политик версий'))
        self.auto_refresh_button.clicked.connect(self.open_auto_refresh_policy)
        self.auto_refresh_button.setVisible(self.workspace is not None)
        self._sync_auto_refresh_button()
        search_row.addWidget(self.auto_refresh_button)
        self.status = _CompactStatus()
        self.status.setText('Снимков пока нет. Соберите новый снимок.')
        search_row.addWidget(self.status, 2)
        layout.addLayout(search_row)
        return header

    def _sync_auto_refresh_button(self):
        if self.workspace is None or not hasattr(self, 'auto_refresh_button'):
            return
        from coordinator.settings import load_settings
        try:
            enabled = bool(load_settings(self.workspace).index_refresh_policy.get('auto_enabled', False))
        except (OSError, ValueError):
            enabled = False
        self.auto_refresh_button.setText(tr('Авто: вкл.') if enabled else tr('Авто…'))
        self.auto_refresh_button.setProperty('active', enabled)
        style = self.auto_refresh_button.style()
        if style is not None:
            style.unpolish(self.auto_refresh_button)
            style.polish(self.auto_refresh_button)

    def open_auto_refresh_policy(self):
        """Open the Stage I1 background index auto-refresh policy dialog."""
        if self.workspace is None:
            return
        projects = []
        try:
            cat = self.catalog()
            if cat is not None:
                projects = cat.list_projects()
        except (OSError, ValueError):
            projects = []
        dlg = IndexAutoRefreshDialog(self.workspace, projects=projects, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._sync_auto_refresh_button()
            self.auto_refresh_policy_changed.emit()

    def update_auto_refresh_status(self, snap: dict):
        """Reflect live Stage I1 background index refresh status without altering compact header height when idle."""
        from coordinator import index_refresh as ir
        st = str((snap or {}).get('status') or ir.STATUS_IDLE)
        if st == ir.STATUS_IDLE:
            self.auto_refresh_banner.hide()
            return
        labels = {
            ir.STATUS_PENDING: (tr('Ожидает индексации'), 'partial'),
            ir.STATUS_DEFERRED_LOW_RAM: (tr('Отложено (мало ОЗУ)'), 'partial'),
            ir.STATUS_BUILDING: (tr('Сборка'), 'running'),
            ir.STATUS_READY: (tr('Доступно'), 'ready'),
            ir.STATUS_SKIPPED_MANUAL_OVERRIDE: (tr('Ручной выбор сохранён'), 'partial'),
            ir.STATUS_FAILED: (tr('Ошибка'), 'error'),
            ir.STATUS_CANCELLED: (tr('Отменено'), 'neutral'),
        }
        pill_text, tone = labels.get(st, (tr('Доступно'), 'neutral'))
        self.auto_refresh_pill.setText(pill_text)
        if self.auto_refresh_pill.property('tone') != tone:
            self.auto_refresh_pill.setProperty('tone', tone)
            style = self.auto_refresh_pill.style()
            if style is not None:
                style.unpolish(self.auto_refresh_pill)
                style.polish(self.auto_refresh_pill)
        prog = snap.get('progress') or {}
        if st == ir.STATUS_PENDING:
            due = int(round(float(snap.get('due_in_seconds') or 0)))
            detail = tr('Фоновое обновление индекса запланировано (через {seconds} с).').format(seconds=due)
        elif st == ir.STATUS_BUILDING:
            done = prog.get('processed', 0)
            tot = prog.get('total', 0)
            detail = (
                tr('Фоновая сборка индекса: {done} / {total} · действующий снимок доступен для поиска и MCP.').format(done=done, total=tot)
                if tot else tr('Фоновая сборка индекса… действующий снимок остаётся доступен.')
            )
        elif st == ir.STATUS_DEFERRED_LOW_RAM:
            detail = tr('Фоновая индексация отложена из-за нехватки свободной ОЗУ. Действующий индекс работает.')
        elif st == ir.STATUS_SKIPPED_MANUAL_OVERRIDE:
            detail = tr('Новый снимок собран, но ручное переключение индекса пользователем сохранено.')
        elif st == ir.STATUS_FAILED:
            detail = tr('Ошибка фонового обновления индекса (действующий индекс сохранён): {error}').format(
                error=str(snap.get('last_error') or '—')[:240]
            )
        elif st == ir.STATUS_READY:
            res = snap.get('last_result') or {}
            detail = tr('Поисковый индекс обновлён и активирован ({count} объектов).').format(
                count=int(res.get('object_count') or 0)
            )
        else:
            detail = tr('Фоновое обновление индекса отменено. Действующий индекс сохранён.')
        self.auto_refresh_label.setText(detail)
        self.auto_refresh_run_button.setVisible(st in (ir.STATUS_PENDING, ir.STATUS_DEFERRED_LOW_RAM, ir.STATUS_FAILED))
        self.auto_refresh_cancel_button.setVisible(st == ir.STATUS_BUILDING)
        self.auto_refresh_dismiss_button.setVisible(
            st in (ir.STATUS_READY, ir.STATUS_SKIPPED_MANUAL_OVERRIDE, ir.STATUS_FAILED, ir.STATUS_CANCELLED)
        )
        self.auto_refresh_banner.show()

    def _create_build_dialog(self):
        """Keep the source selection and its live counts in a separate window-modal dialog."""
        self.build_dialog = QDialog(self)
        self.build_dialog.setObjectName('libraryDialog')
        self.build_dialog.setWindowTitle('Сборка нового снимка индекса')
        self.build_dialog.resize(620, 220)
        layout = QVBoxLayout(self.build_dialog)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        metrics = QHBoxLayout()
        self.selection_metrics = []
        for caption in ('Проектов в каталоге', 'Проектов выбрано', 'Источников выбрано'):
            tile = MetricCard(caption, '0')
            metrics.addWidget(tile, 1)
            self.selection_metrics.append(tile.value)
        layout.addLayout(metrics)
        self.selection_info = QLabel()
        self.selection_info.setObjectName('selectionSummary')
        self.selection_info.setWordWrap(True)
        layout.addWidget(self.selection_info)
        self.set_selection_count(0)
        layout.addStretch()

        actions = QHBoxLayout()
        self.choose_sources = MotionButton('Выбрать источники…')
        self.choose_sources.clicked.connect(self.choose_sources_requested.emit)
        actions.addWidget(self.choose_sources)
        actions.addStretch()
        close = MotionButton('Закрыть')
        close.clicked.connect(self.build_dialog.reject)
        actions.addWidget(close)
        self.build = MotionButton('Собрать снимок')
        self.build.setObjectName('primaryButton')
        self.build.clicked.connect(self.build_index)
        actions.addWidget(self.build)
        layout.addLayout(actions)

    def show_build_dialog(self):
        """Show the wizard without starting a build or changing the selected snapshot."""
        if not self._busy and not self.build_dialog.isVisible():
            self.build_dialog.open()

    def _sync_snapshot_controls(self):
        """Reflect the connected snapshot and gate actions for the current selection."""
        selected = self.snapshots.currentData()
        active = self._active_snapshot
        connected = bool(active and selected == active['index_id'])
        if connected:
            caption, tone = 'Подключён', 'ready'
        elif active and selected:
            caption, tone = 'Другой снимок', 'partial'
        else:
            caption, tone = 'Не подключён', 'neutral'
        self.active_info.setText(tr(caption))
        if active and selected:
            date = active['created_at'][:19].replace('T', ' ')
            self.active_info.setToolTip(tr(f'Подключённый снимок: {date} · {active["object_count"]} объектов'))
        else:
            self.active_info.setToolTip(tr('Подключение выполняется кнопкой «Подключить».'))
        if self.active_info.property('tone') != tone:
            self.active_info.setProperty('tone', tone)
            self.active_info.style().unpolish(self.active_info)
            self.active_info.style().polish(self.active_info)

        available = bool(selected) and not self._busy
        self.activate.setEnabled(available and not connected)
        self.maintenance.setEnabled(available)
        self.verify.setEnabled(available)
        self.rollback.setEnabled(available and not connected)
        self.remove.setEnabled(available and not connected)
        ready = available and bool(self._manifest)
        self.report.setEnabled(ready)
        self.export_chat.setEnabled(ready)

    def clear_results(self,*args):
        self._request+=1; self._preview_request+=1
        self._manifest=None; self._view_catalog=None; self._projects={}; self._project_items={}; self._dates={};self.report.setEnabled(False);self.export_chat.setEnabled(False)
        self.preview_stack.setCurrentIndex(0);self.overview_context.hide();self.overview_title.setText(tr('Обзор содержимого индекса'));self.overview_text.setText(tr('Выберите сохранённый снимок индекса.'));self.metrics.clear()
        for metric in self.metric_values:metric.setText('—')
        self.results.clear(); self.text.clear(); self.source_pager.clear(); self.original.setEnabled(False)
        self.detail.setText(tr('Выберите объект в проводнике. Источник откроется в точной сохранённой версии.'))

    def refresh(self,on_empty=None,preferred=None):
        self._request+=1; request=self._request
        try:catalog=self.catalog()
        except (ValueError,OSError) as error:self.failed(error); return
        def read():
            from coordinator.pack_index import list_indexes,get_active_index
            return list_indexes(catalog),get_active_index(catalog)
        def ready(value):
            if request!=self._request:return
            previous=preferred or self.snapshots.currentData(); rows,active=value
            self._active_snapshot = active
            with QSignalBlocker(self.snapshots):
                self.snapshots.clear()
                for item in rows:
                    date = item['created_at'][:19].replace('T', ' ')
                    connected = bool(active and item['index_id'] == active['index_id'])
                    self.snapshots.addItem(date,item['index_id'])
                    detail = f'{date} · {item["object_count"]} объектов'
                    if connected:
                        detail += ' · подключён'
                        font = self.snapshots.font()
                        font.setBold(True)
                        self.snapshots.setItemData(self.snapshots.count()-1, font, Qt.ItemDataRole.FontRole)
                    self.snapshots.setItemData(self.snapshots.count()-1, detail, Qt.ItemDataRole.ToolTipRole)
                if rows:
                    self.snapshots.setCurrentIndex(max(0, self.snapshots.findData(previous)))
            self._open_snapshot()
            if not rows and on_empty:on_empty()
        self.tasks.start(read,ready,lambda error:self.failed(error) if request==self._request else None)

    def failed(self,error):
        lines=str(error).strip().splitlines()
        self.status.setText('Действие не выполнено. '+(lines[-1] if lines else 'Причина не определена.'))

    def set_available_projects(self,count):
        """Update the wizard's count of projects available in the catalogue."""
        self.selection_metrics[0].setText(str(count))

    def set_selection_count(self,count,projects=0,raw=None,pdf=None):
        """Update the selected project and source totals and the optional RAW/PDF breakdown."""
        self.selection_metrics[1].setText(str(projects))
        self.selection_metrics[2].setText(str(count))
        if not count:
            summary = 'Выберите версии RAW или редакции PDF для сборки снимка.'
        elif raw is not None:
            summary = f'RAW-версий: {raw} · PDF-редакций: {pdf}'
        else:
            summary = 'Источники готовы к сборке.'
        self.selection_info.setText(summary)

    def _set_progress_expanded(self,expanded):
        self._progress_expanded=expanded;self.progress_detail.setVisible(expanded)
        self.progress_toggle.setText('Скрыть подробности' if expanded else 'Подробности')

    def hide_build_result(self):
        self.build_result.hide();self.open_chat_folder.hide();self.build_result_panel.hide()

    def _show_build_result(self,text,*,chat_dir=None):
        self._last_chat_dir=chat_dir
        self.open_chat_folder.setVisible(bool(chat_dir))
        self.build_result.setText(text);self.build_result.show();self.build_result_panel.show()

    def _open_last_chat_dir(self):
        if self._last_chat_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_chat_dir)))

    def set_busy(self,value):
        """Lock snapshot actions during work and show progress only during a build."""
        self._busy=value
        for control in (self.new_snapshot,self.build,self.snapshots,self.choose_sources):control.setEnabled(not value)
        self._sync_snapshot_controls()
        self.stop.setEnabled(value and self._building)
        self.build_panel.setVisible(value and self._building)
        if not value:
            self.timer.stop()
            self._building=False

    def _request_cancel(self):
        self._cancel.set();self.stop.setEnabled(False);self.progress_detail.setText('Запрошена отмена. Завершение текущей операции…');self._set_progress_expanded(True)

    def _tick(self):
        seconds=max(0,int(time.monotonic()-self._started));self.elapsed.setText(f'{seconds//3600:02d}:{seconds//60%60:02d}:{seconds%60:02d}')
        if not self._cancel.is_set():self.progress_detail.setText(f'С последнего сообщения о ходе: {max(0,int(time.monotonic()-self._last_event))} с. Действующий индекс остаётся без изменений.')

    def show_progress(self,value):
        if not self._building or value.get('run')!=getattr(self,'_build_run',None):return
        self._last_event=time.monotonic();stage=value.get('stage','write')
        total=value.get('total',0);done=value.get('processed',0)
        if stage=='prepare':
            self.progress_stage.setText('Этап: подготовка и проверка выбранных версий');self.source_progress.setRange(0,0);self.source_progress.show();self.bar.setRange(0,0);self.bar.hide();self.object_progress.setText('Проверка квитанций и состава источников…')
        elif stage=='read':
            self.progress_stage.setText(f'Этап: чтение и проверка RAW/PDF · источников завершено {value["sources_done"]} / {value["sources_total"]}')
            self.source_progress.setRange(0,max(1,value['sources_total']));self.source_progress.setValue(value['sources_done']);self.source_progress.show();self.bar.setRange(0,0);self.bar.hide()
            self.object_progress.setText(f'Текущий источник: {value["name"]} · всего прочитано объектов: {value["objects"]}')
        elif stage=='write':
            self.progress_stage.setText('Этап: запись поисковой базы');self.source_progress.setRange(0,1);self.source_progress.setValue(1);self.source_progress.hide();self.bar.show()
            self.bar.setRange(0,total if total else 0);self.bar.setValue(done);self.object_progress.setText(f'Записано объектов: {done} / {total}')
            if total and done>=total:self.progress_stage.setText('Этап: завершение записи и проверка снимка');self.bar.setRange(0,0)
        self._tick()

    def build_index(self):
        """Freeze the source choices and start background assembly from the selected snapshot."""
        if self._busy:
            return
        snapshot = None
        if self.selection_snapshot is not None:
            choices = self.selection_snapshot()
            if not choices:
                self.selection_info.setText('Сначала выберите источники будущего снимка.')
                self.choose_sources_requested.emit()
                return
            snapshot = copy.deepcopy(choices)
        previous = self.snapshots.currentData()
        self._cancel = cancel = threading.Event()
        self._build_run = run = getattr(self, '_build_run', 0) + 1
        self._building = True
        self._started = self._last_event = time.monotonic()
        self.set_busy(True)
        if self.build_dialog.isVisible():
            self.build_dialog.accept()
        self._set_progress_expanded(False)
        self.hide_build_result();self.show_progress(dict(run=run,stage='prepare'));self.timer.start()
        def work():
            from coordinator.pack_index import build_index
            catalog=self.write_catalog(snapshot) if snapshot is not None else self.write_catalog()
            choices=list(self.selections(catalog,snapshot) if snapshot is not None else self.selections(catalog))
            def sources():
                count=0;last=0.0
                for n,choice in enumerate(choices):
                    if cancel.is_set():raise InterruptedError('INDEX_CANCELLED')
                    owner=catalog.get_system(choice['system_id']) if choice.get('system_id') else catalog.get_project(choice['project_pack_id'])
                    name=owner.get('display_name','Источник')+(' · PDF' if choice.get('revision_id') else ' · RAW')
                    self.progress.emit(dict(run=run,stage='read',sources_done=n,sources_total=len(choices),name=name,objects=count))
                    for obj in self.objects(catalog,[choice]):
                        if cancel.is_set():raise InterruptedError('INDEX_CANCELLED')
                        count+=1;now=time.monotonic()
                        if now-last>=0.25:
                            self.progress.emit(dict(run=run,stage='read',sources_done=n,sources_total=len(choices),name=name,objects=count));last=now
                        yield obj
                self.progress.emit(dict(run=run,stage='read',sources_done=len(choices),sources_total=len(choices),name='Чтение завершено; подготовка записи',objects=count))
            last_write=[0.0]
            def report(value):
                now=time.monotonic()
                if now-last_write[0]>=0.25 or value.get('processed')==value.get('total'):
                    self.progress.emit(dict(value,run=run,stage='write'));last_write[0]=now
            return build_index(catalog,choices,sources,previous,cancel=cancel.is_set,progress=report)
        def ready(manifest):
            self.set_busy(False)
            self._show_build_result(f'Снимок готов: {manifest["object_count"]} объектов; повторно использовано {manifest["reused"]}; пропущено {len(manifest.get("skipped_objects",[]))}; страниц PDF без текста: {len(manifest.get("document_gaps",[]))}. Подключение вручную.');self.refresh(preferred=manifest['index_id'])
        def failed(error):
            self.set_busy(False);self.failed(error);self._show_build_result(self.status.text())
        self.tasks.start(work,ready,failed)

    def show_report(self):
        if not self._manifest or self._busy:return
        m=self._manifest;nav=m.get('navigation',{});names={p['project_pack_id']:p.get('display_name',p['project_pack_id']) for p in nav.get('projects',[])}
        systems={p['system_id']:p.get('display_name',p['system_id']) for p in nav.get('systems',[])}
        lines=[f'Снимок: {m.get("created_at", "—")}',f'Объектов: {m.get("object_count",0)} · повторно использовано: {m.get("reused",0)}',f'Пропущено объектов: {len(m.get("skipped_objects",[]))} · страниц PDF без текста/с проблемами: {len(m.get("document_gaps",[]))}',f'Сохранено объектов прежних источников: {m.get("retained_missing",0)}','', 'Полнота исходной RAW не равна технической полноте индекса.', '', 'СОСТАВ СНИМКА:']
        for pid in sorted(names,key=lambda key:natural_key(names[key])):
            lines.append(names[pid]);coverage=[v for v in m.get('raw_source_coverage',[]) if v.get('project_pack_id')==pid]
            for v in coverage:
                fullness={'COMPLETE':'полная','PARTIAL':'частичная','UNKNOWN':'не доказана'}.get(v.get('completeness'),'не доказана')
                lines.append(f'  RAW {v.get("exported_at", "—")} · полнота: {fullness} · {v.get("version_id", "—")}')
            revisions=[v for v in m.get('selections',[]) if v.get('project_pack_id')==pid and v.get('revision_id')];lines.append(f'  Выбранных PDF-редакций: {len(revisions)}')
        for sid in sorted(systems,key=lambda key:natural_key(systems[key])):
            docs=[v for v in m.get('selections',[]) if v.get('system_id')==sid and v.get('revision_id')]
            if docs:lines.append(f'{systems[sid]} · PDF системы: {len(docs)}')
        for title,key in (('ПРОПУЩЕННЫЕ ОБЪЕКТЫ','skipped_objects'),('ПРОБЛЕМЫ PDF','document_gaps')):
            lines.extend(['',title])
            for item in m.get(key,[]):
                owner=names.get(item.get('project_pack_id')) or systems.get(item.get('system_id')) or item.get('project_pack_id') or item.get('system_id') or '—'
                label=item.get('object_id') or (str(item.get('revision_id',''))+' · лист '+str(item.get('page_number','—')))
                lines.append(str(owner)+' · '+str(label)+' · '+str(item.get('reason') or item.get('status') or '—'))
            if not m.get(key):lines.append('Нет записей')
        dialog=QDialog(self);dialog.setWindowTitle('Отчёт по выбранному снимку');dialog.resize(900,640);layout=QVBoxLayout(dialog);layout.setContentsMargins(16,16,16,16);layout.setSpacing(10)
        report_header=QHBoxLayout();report_header.addWidget(KitIcon('file'));title=QLabel('Отчёт по выбранному снимку');title.setObjectName('kitOverviewTitle');report_header.addWidget(title,1);layout.addLayout(report_header)
        cards=QHBoxLayout()
        for caption,n in (('Объектов',m.get('object_count',0)),('Пропущено объектов',len(m.get('skipped_objects',[]))),('Проблемы страниц PDF',len(m.get('document_gaps',[])))):
            cards.addWidget(MetricCard(caption,f'{n:,}'.replace(',',' ')),1)
        layout.addLayout(cards)
        text=QPlainTextEdit();text.setReadOnly(True);text.setPlainText('\n'.join(lines));layout.addWidget(text,1)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Close);buttons.button(QDialogButtonBox.StandardButton.Close).setText('Закрыть');buttons.rejected.connect(dialog.reject);layout.addWidget(buttons);dialog.exec()

    def action(self,name):
        if self._busy:return
        index_id=self.snapshots.currentData()
        if not index_id:return
        request=self._request
        try:catalog=self.catalog()
        except (ValueError,OSError) as error:self.failed(error); return
        if name!='verify':
            questions={'remove':('Удалить индекс','Удалить выбранный снимок? Исходные RAW и PDF сохранятся. Подключённый индекс защищён от удаления.'),
                'activate':('Подключить индекс','Подключить выбранную версию индекса? RAW и документация не изменятся.'),
                'rollback':('Откатить индекс','Подключить выбранную прежнюю версию индекса? RAW и документация не изменятся.')}
            title,message=questions[name]
            if QMessageBox.question(self,title,message+"\n\nВыбранный снимок: "+self.snapshots.currentText())!=QMessageBox.StandardButton.Yes:return
        if request!=self._request:return
        self.set_busy(True)
        def work():
            from coordinator.pack_index import activate_index,rollback_index,remove_index,verify_index
            return {'activate':activate_index,'rollback':rollback_index,'remove':remove_index,'verify':verify_index}[name](catalog,index_id)
        def ready(_):
            self.set_busy(False)
            if name=='verify':self.status.setText('Целостность выбранного индекса подтверждена. Источники и подключение не изменены.')
            else:self.refresh()
        def failed(error):self.set_busy(False); self.failed(error)
        self.tasks.start(work,ready,failed)

    def _open_snapshot(self,*args):self._load_outline(self.search.text().strip())
    def find(self):self._load_outline(self.search.text().strip())

    def _load_outline(self,query):
        index_id=self.snapshots.currentData(); self.clear_results();self._sync_snapshot_controls()
        self.snapshots.setToolTip(self.snapshots.currentData(Qt.ItemDataRole.ToolTipRole) or 'Сохранённые снимки индекса')
        if not index_id:
            self.status.setText('Снимков пока нет. Соберите новый снимок.'); return
        try:catalog=self.catalog()
        except (ValueError,OSError) as error:self.failed(error); return
        request=self._request; self._view_catalog=catalog; self._query=query
        self.status.setText('Поиск в снимке…' if query else 'Чтение состава снимка…')
        def read():
            from coordinator.pack_index import browse_index,get_index
            return get_index(catalog,index_id),browse_index(catalog,index_id,query=query,limit=0)
        def ready(value):
            if request!=self._request:return
            manifest,page=value; self._manifest=manifest;self._sync_snapshot_controls()
            self._dates={choice['version_id']:choice.get('exported_at','')[:10] for choice in manifest.get('raw_source_coverage',())}
            self._render_outline(manifest,page['project_counts'],page.get('system_counts',{}))
            self.overview_title.setText('Обзор содержимого индекса')
            self.overview_text.setText('Выбранный снимок: '+manifest.get('created_at','')[:19].replace('T',' ')+'. Просмотр объектов не меняет действующий индекс.')
            self.metrics.setText(f"Проектов: {len(page['project_counts'])}     ·     Объектов: {page['total']}     ·     Систем: {len(manifest.get('navigation',{}).get('systems',[]))}")
            pdf_ids={choice.get('document_id') or choice.get('revision_id') for choice in manifest.get('selections',()) if choice.get('revision_id')}
            for metric,value in zip(self.metric_values,(len(manifest.get('navigation',{}).get('projects',[])) or len({choice['project_pack_id'] for choice in manifest.get('selections',()) if choice.get('project_pack_id')}),manifest.get('object_count',page['total']),len(pdf_ids),len(manifest.get('navigation',{}).get('systems',[])))):metric.setText(f'{value:,}'.replace(',',' '))
            self.status.setText(f'Найдено объектов: {page["total"]}' if query else f'В снимке: {page["total"]} объектов')
        self.tasks.start(read,ready,lambda error:self.failed(error) if request==self._request else None)

    @staticmethod
    def _item(parent,texts,metadata):
        item=QTreeWidgetItem(texts); item.setData(0,ROLE,metadata)
        if isinstance(parent,QTreeWidget):parent.addTopLevelItem(item)
        else:parent.addChild(item)
        return item

    def _render_outline(self,manifest,counts,system_counts=None):
        system_counts=system_counts or {};navigation=manifest.get('navigation') or {}; projects={}
        for project in navigation.get('projects',()):projects[project['project_pack_id']]=project
        for choice in manifest.get('selections',()):
            if choice.get('project_pack_id'):
                pid=choice['project_pack_id'];projects.setdefault(pid,dict(project_pack_id=pid,display_name='Project Pack · '+pid[:8]))
        for pid in counts:projects.setdefault(pid,dict(project_pack_id=pid,display_name='Project Pack · '+pid[:8]))
        visible={pid:project for pid,project in projects.items() if not self._query or counts.get(pid,0)}
        self._projects={pid:dict(rows=[],total=counts.get(pid,0),next_offset=0,loaded=False,loading=False) for pid in visible}
        self._project_items={pid:[] for pid in visible}; assigned=set()
        def project_item(parent,pid):
            count=counts.get(pid,0); name=visible[pid].get('display_name') or 'Project Pack · '+pid[:8]
            item=self._item(parent,[name,'',f'{count} объектов'],dict(node_kind='project',project_pack_id=pid))
            item.setToolTip(0,'Project Pack: '+pid); self._project_items[pid].append(item)
            self._item(item,['Раскрыть содержимое' if count else 'В этом снимке нет индексированных объектов','',''],dict(node_kind='placeholder'))
        with QSignalBlocker(self.results):
            systems={row['system_id']:row for row in navigation.get('systems',())}
            for choice in manifest.get('selections',()):
                if choice.get('system_id'):
                    sid=choice['system_id'];systems.setdefault(sid,dict(system_id=sid,display_name=choice.get('display_name') or 'System Pack · '+sid[:8]))
            for system in sorted(systems.values(),key=lambda row:natural_key(row.get('display_name',''))):
                sid=system['system_id'];members=[pid for pid in system.get('selected_member_project_pack_ids',()) if pid in visible];own_count=system_counts.get(sid,0)
                if not members and not own_count:continue
                item=self._item(self.results,[system['display_name'],'',f'{len(members)} проектов · {own_count} объектов документации'],dict(node_kind='system',system_id=sid))
                for pid in members:project_item(item,pid);assigned.add(pid)
                if own_count:
                    scope='system:'+sid;self._projects[scope]=dict(rows=[],total=own_count,next_offset=0,loaded=False,loading=False)
                    documents=self._item(item,['Документация системы','',f'{own_count} объектов'],dict(node_kind='system_documents',system_id=sid,scope_key=scope))
                    self._project_items[scope]=[documents];self._item(documents,['Раскрыть документы','',''],dict(node_kind='placeholder'))
                item.setExpanded(True)
            standalone=sorted(set(visible)-assigned,key=lambda value:natural_key(visible[value].get('display_name',value)))
            if standalone:
                group=self._item(self.results,['Отдельные проекты','',f'{len(standalone)} проектов'],dict(node_kind='standalone'))
                for pid in standalone:project_item(group,pid)
                group.setExpanded(True)

    def _expanded(self,item):
        data=item.data(0,ROLE) or {}
        if data.get('node_kind') in ('project','system_documents'):self._load_project(data.get('scope_key') or data['project_pack_id'])

    def _activated(self,item,column):
        data=item.data(0,ROLE) or {}
        if data.get('node_kind')=='more':self._load_project(data.get('scope_key') or data['project_pack_id'],more=True)
        elif data.get('node_kind')=='source':self.open_source()

    def _load_project(self,pid,*,more=False):
        state=self._projects.get(pid)
        if state is None or state['loading'] or not state['total'] or state['loaded'] and (not more or state['next_offset'] is None):return
        state['loading']=True; request=self._request; catalog=self._view_catalog
        index_id=self._manifest['index_id']; offset=len(state['rows']); query=self._query; page_size=self.page_size
        def read():
            from coordinator.pack_index import browse_index
            return browse_index(catalog,index_id,system_id=pid[7:],query=query,offset=offset,limit=page_size) if pid.startswith('system:') else browse_index(catalog,index_id,project_pack_id=pid,query=query,offset=offset,limit=page_size)
        def ready(page):
            if request!=self._request or self._projects.get(pid) is not state:return
            state.update(loading=False,loaded=True,next_offset=page['next_offset']); state['rows'].extend(page['objects']); self._render_project(pid)
        def failed(error):
            if request==self._request:state['loading']=False; self.failed(error)
        self.tasks.start(read,ready,failed)

    def _source_date(self,hit):
        if hit.get('version_id') in self._dates:return self._dates[hit['version_id']]
        page=hit.get('provenance',{}).get('page_number')
        return 'PDF · страница '+str(page) if page is not None else 'Сохранённая версия'

    @staticmethod
    def _visual_group(hit):
        """Group verified index members by engineering domain in the browser."""
        from coordinator.starter_catalog import starter_index_artifact
        kind=str(hit.get('kind') or '').upper();provenance=hit.get('provenance') or {}
        member=str(provenance.get('member') or '').replace('\\','/');parts={part.casefold() for part in member.split('/')}
        if kind.startswith('PDF') or kind in ('DOCUMENT','DOCUMENTATION'):return 'Документация'
        from coordinator.winccflex_catalog import winccflex_index_artifact
        if winccflex_index_artifact(hit):return 'HMI'
        if starter_index_artifact(hit):return 'Drive'
        if kind in ('HMI','HMI_TAG','HMI_SCREEN') or parts.intersection(('hmi','hmis','hmi_tags','hmi_screens')):return 'HMI'
        if kind in ('DRIVE','SINAMICS','DRIVE_PARAMETER') or parts.intersection(('drives','sinamics','drive_parameters')):return 'Drive'
        name=PurePosixPath(member).stem
        if kind in ('AWL','STL','SCL','PLC','PLC_BLOCK') or re.fullmatch(r'(?:OB|S?FB|S?FC|DB|SDB|UDT)\s*\d+',name,re.I) or parts.intersection(('controllers','plc')):return 'PLC'
        return None

    def _render_project(self,pid):
        scope_meta={'system_id':pid[7:]} if pid.startswith('system:') else {'project_pack_id':pid}
        state=self._projects[pid]; selected=self.results.currentItem(); selected_data=selected.data(0,ROLE) if selected else None
        selected_project=selected
        while selected_project and (selected_project.data(0,ROLE) or {}).get('node_kind') not in ('project','system_documents'):selected_project=selected_project.parent()
        with QSignalBlocker(self.results):
            for parent in self._project_items[pid]:
                parent.takeChildren();groups={}
                present={self._visual_group(hit) for hit in state['rows']}
                for category in ('PLC','HMI','Drive','Документация'):
                    if category in present:groups[category]=self._item(parent,[category,'',''],dict(scope_meta,node_kind='category',scope_key=pid,category=category));groups[category].setExpanded(True)
                for hit in state['rows']:
                    provenance=hit.get('provenance') or {}
                    name=provenance.get('name') or PurePosixPath(str(provenance.get('member') or '').replace('\\','/')).name or hit['object_id']
                    label={'AVAILABLE':'Доступен','MISSING_NOT_DELETED':'Сохранён из прежней выгрузки; отсутствие не доказывает удаление'}.get(hit.get('source_status'),'Состояние неизвестно')
                    group=self._visual_group(hit);owner=parent
                    if group:
                        if group not in groups:groups[group]=self._item(parent,[group,'',''],dict(scope_meta,node_kind='category',scope_key=pid,category=group));groups[group].setExpanded(True)
                        owner=groups[group]
                    item=self._item(owner,[name,self._source_date(hit),label],dict(scope_meta,node_kind='object',scope_key=pid,hit=hit))
                    item.setToolTip(0,str(hit['object_id'])); item.setToolTip(1,'Точная версия: '+str(hit.get('version_id') or hit.get('revision_id'))); item.setToolTip(2,label)
                    source=self._item(item,['Точный источник',self._source_date(hit),hit.get('kind','')],dict(scope_meta,node_kind='source',scope_key=pid,hit=hit))
                    source.setToolTip(0,str(provenance.get('member') or hit['object_id']))
                    if parent is selected_project and selected_data and selected_data.get('hit')==hit:self.results.setCurrentItem(source if selected_data.get('node_kind')=='source' else item)
                if state['next_offset'] is not None:self._item(parent,[f'Показать ещё · осталось {state["total"]-len(state["rows"])}','',''],dict(scope_meta,node_kind='more',scope_key=pid))

    @staticmethod
    def _hit(item):
        data=item.data(0,ROLE) if item else None
        return data.get('hit') if isinstance(data,dict) and data.get('node_kind') in ('object','source') else None

    def show_hit(self,item,previous):
        self._preview_request+=1; sequence=self._preview_request
        self.text.clear(); self.source_pager.clear(); hit=self._hit(item); self.original.setEnabled(bool(hit))
        self.preview_stack.setCurrentIndex(1 if hit else 0)
        if not hit:
            data=item.data(0,ROLE) if item else {}
            self.overview_title.setText('Обзор содержимого индекса');self.overview_context.setText('Выбранный раздел: '+item.text(0) if item else '');self.overview_context.setVisible(bool(item))
            return
        self.detail.setText(str(hit.get('kind') or 'Объект')+' · '+self._source_date(hit))
        self.detail.setToolTip('Источник: '+str(hit.get('provenance',{}).get('member') or hit['object_id']))
        catalog=self._view_catalog
        def read():
            from coordinator.pack_index import get_index_object
            from factory_desktop.services.text_pages import text_pages
            obj=get_index_object(catalog,hit['index_id'],hit.get('project_pack_id'),hit.get('version_id') or hit['revision_id'],hit['object_id'],system_id=hit['system_id']) if hit.get('system_id') else get_index_object(catalog,hit['index_id'],hit['project_pack_id'],hit.get('version_id') or hit['revision_id'],hit['object_id'])
            return obj['text'],text_pages(obj['text'])
        def ready(value):
            if sequence==self._preview_request:self.source_pager.load(*value)
        self.tasks.start(read,ready,lambda error:self.failed(error) if sequence==self._preview_request else None)

    def show_page(self,text,line,first,last):
        self.text.setPlainText(text)
        if first>=0:
            cursor=self.text.textCursor(); cursor.setPosition(len(text[:first].encode('utf-16-le'))//2)
            cursor.setPosition(len(text[:last].encode('utf-16-le'))//2,QTextCursor.MoveMode.KeepAnchor); self.text.setTextCursor(cursor); self.text.ensureCursorVisible()

    def open_source(self):
        hit=self._hit(self.results.currentItem())
        if hit:self.source_requested.emit(copy.deepcopy(hit))

    def _selected_chat_preselect(self):
        """Infer `(kind, id)` from the currently highlighted node in the index tree."""
        item=self.results.currentItem()
        while item is not None:
            data=item.data(0,ROLE) or {}
            kind=data.get('node_kind')
            if kind=='system' and data.get('system_id'):
                return ('system',data['system_id'])
            if kind=='project' and data.get('project_pack_id'):
                return ('project',data['project_pack_id'])
            item=item.parent()
        return None

    def open_chat_export(self):
        """Open single-pack/single-project AI chat exporter for the selected index snapshot."""
        if self._busy or not self._manifest:
            return
        index_id=self._manifest['index_id']
        try:
            catalog=self._view_catalog or self.catalog()
        except (ValueError,OSError) as error:
            self.failed(error); return
        preselect=self._selected_chat_preselect()
        self.set_busy(True)
        self.status.setText('Подготовка списка систем и проектов для экспорта в Chat…')

        def load_targets():
            from coordinator.ai_pack import list_snapshot_chat_targets
            return list_snapshot_chat_targets(catalog,index_id)

        def ready_targets(targets):
            self.set_busy(False)
            if not targets.get('systems') and not targets.get('projects'):
                self.status.setText('В выбранном снимке нет систем и проектов для экспорта в Chat.')
                return
            from .chat_export_dialog import ChatExportDialog
            dialog=ChatExportDialog(targets,self,preselect=preselect)
            if dialog.exec()!=QDialog.DialogCode.Accepted:
                self.status.setText('Экспорт для ИИ-чата отменён.')
                return
            choice=dialog.selection()
            if not choice:
                return
            self._run_chat_export(catalog,index_id,choice)

        def failed_targets(error):
            self.set_busy(False); self.failed(error)

        self.tasks.start(load_targets,ready_targets,failed_targets)

    def _run_chat_export(self,catalog,index_id,choice):
        """Publish in the background and open the actual folder chosen by the exporter."""
        self.set_busy(True)
        mode=choice['mode']
        attach_pdfs=bool(choice.get('attach_source_pdfs',False))
        mode_caption='1 файл (.md)' if mode=='light' else ('пакет для ИИ (+ PDF)' if attach_pdfs else 'пакет для ИИ')
        self.status.setText(f'Экспорт «{choice["display_name"]}» для чата ({mode_caption})…')

        def work():
            from coordinator.ai_pack import export_ai_pack
            kwargs=dict(index_id=index_id,mode=mode,attach_source_pdfs=attach_pdfs,overwrite=True)
            if choice['kind']=='system':
                kwargs['system']=choice['id']
            else:
                kwargs['projects']=[choice['id']]
            return export_ai_pack(catalog,**kwargs)

        def ready(summary):
            self.set_busy(False)
            size_kb=summary['total_bytes']/1024.0
            size_txt=f'{size_kb/1024.0:.2f} МБ' if size_kb>=1024 else f'{size_kb:.0f} КБ'
            fcount=len(summary['files'])
            msg=(
                f'Готово для чата: «{summary["scope"]}» ({mode_caption}) · '
                f'файлов: {fcount} · размер: {size_txt} · папка: {summary["destination"]}'
            )
            if summary['folder_name'] != choice['folder_name']:
                msg += ' · Из-за конфликта имён использована папка с суффиксом.'
            if summary.get('cleanup_warning'):
                msg += f' · Временная папка не удалена: {summary["cleanup_warning"]}'
            self.status.setText(msg)
            self._show_build_result(msg,chat_dir=summary['destination'])

        def failed(error):
            self.set_busy(False)
            details = str(error).strip().splitlines()
            reason = details[-1] if details else 'Причина не определена.'
            if 'AI_PACK_BUSY:' in reason:
                reason = 'В этой библиотеке уже выполняется публикация. Повторите экспорт после её завершения.'
            self.status.setText(f'Экспорт для чата не выполнен. {reason}')
            self._show_build_result(self.status.text())

        self.tasks.start(work,ready,failed)
