"""Read-only cross-system signal tracing UI (PDF -> HW -> PLC -> HMI -> Drive)."""
from __future__ import annotations

from collections import defaultdict

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coordinator.signal_trace import (
    normalize_siemens_addr,
    SIGNAL_GROUP_LABELS,
    SIGNAL_GROUP_ORDER,
    STAGE_LABELS,
    STAGE_ORDER,
)
from factory_desktop.i18n import tr
from .motion import MotionButton
from .ui_kit import StatusLabel

ROLE_KIND = Qt.ItemDataRole.UserRole
ROLE_DATA = Qt.ItemDataRole.UserRole + 1

_PAGE_CHUNK = 250

_DOMAIN_SHORT = {
    'PDF': 'PDF',
    'HARDWARE': 'HW',
    'SYMBOL': 'Символ',
    'LOGIC': 'ПЛК',
    'HMI': 'HMI',
    'DRIVE': 'Привод',
}

_STAGE_TONE = {
    'PDF': 'neutral',
    'HARDWARE': 'neutral',
    'SYMBOL': 'primary',
    'LOGIC': 'primary',
    'HMI': 'running',
    'DRIVE': 'ready',
}

_ACCESS_LABELS = {
    'R': ('Чтение (R)', 'neutral'),
    'W': ('Запись (W)', 'partial'),
    'RW': ('R / W', 'primary'),
}

_FILTER_SPECS: tuple[tuple[str, str], ...] = (
    ('ALL', 'Все'),
    ('IO', 'I/O'),
    ('MEMORY', 'M'),
    ('DB', 'DB'),
    ('DRIVE', 'Приводы'),
    ('HMI', 'HMI'),
    ('PDF', 'PDF'),
)


class SignalTraceView(QWidget):
    """Structured engineering signal tree and confirmed/name-match trace chain viewer."""

    jump_requested = Signal(dict)
    refresh_requested = Signal()
    expand_system_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('transparentContainer')
        self._graph = None
        self._signals: list[dict] = []
        self._search_haystacks: list[str] = []
        self._active_filter = 'ALL'
        self._expand_system_id = ''
        self._last_trace: dict | None = None

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(lambda: self._populate_directory(select_first=False, clear_result=True))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Top search and action bar
        top = QHBoxLayout()
        top.setSpacing(6)
        self._history = []
        self._cursor = -1
        self.prev_signal = MotionButton('←')
        self.next_signal = MotionButton('→')
        for button, step, hint in ((self.prev_signal, -1, 'Предыдущий сигнал'),
                                   (self.next_signal, 1, 'Следующий сигнал')):
            button.setObjectName('smallGhost')
            button.setToolTip(tr(hint))
            button.clicked.connect(lambda checked=False, delta=step: self._navigate(delta))
            button.setEnabled(False)
            top.addWidget(button)
        self.search = QLineEdit()
        self.search.setObjectName('librarySearch')
        self.search.setPlaceholderText(
            tr('Адрес (I0.0, DB120.DBX1.0, PQW602), символ, тег HMI или параметр (p840, r2090.0)…')
        )
        self.search.setClearButtonEnabled(True)
        self.search.returnPressed.connect(self._trace_from_input)
        self.search.textChanged.connect(self._schedule_filter)
        top.addWidget(self.search, 1)

        self.trace_button = MotionButton('Проследить')
        self.trace_button.setObjectName('primaryButton')
        self.trace_button.clicked.connect(self._trace_from_input)
        top.addWidget(self.trace_button)

        self.expand_button = MotionButton('Весь System Pack')
        self.expand_button.setObjectName('smallGhost')
        self.expand_button.setToolTip(tr('Расширить трассировку на все проекты и PDF системы'))
        self.expand_button.clicked.connect(
            lambda: self._expand_system_id and self.expand_system_requested.emit(self._expand_system_id)
        )
        self.expand_button.hide()
        top.addWidget(self.expand_button)

        self.versions_button = MotionButton('Версии RAW')
        self.versions_button.setObjectName('smallGhost')
        self.versions_button.setEnabled(False)
        top.addWidget(self.versions_button)
        self.refresh_button = MotionButton('Перестроить карту')
        self.refresh_button.setObjectName('smallGhost')
        self.refresh_button.clicked.connect(self.refresh_requested.emit)
        top.addWidget(self.refresh_button)
        layout.addLayout(top)

        # Two-pane split: grouped engineering tree on the left, trace chain on the right
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(8)

        left = QFrame()
        left.setObjectName('catalogueNavigation')
        left.setMinimumWidth(290)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(10, 10, 10, 10)
        left_layout.setSpacing(6)

        dir_head = QHBoxLayout()
        dir_title = QLabel(tr('Навигатор сигналов'))
        dir_title.setObjectName('librarySection')
        dir_head.addWidget(dir_title, 1)
        self.dir_count = QLabel('0')
        self.dir_count.setObjectName('libraryTiny')
        dir_head.addWidget(self.dir_count)
        left_layout.addLayout(dir_head)

        # Orthogonal cross-domain toggle + category chips
        modes = QHBoxLayout()
        self.all_signals = QPushButton()
        self.cross_only_check = QPushButton()
        for button in (self.all_signals, self.cross_only_check):
            button.setObjectName('projectTab')
            button.setCheckable(True)
            modes.addWidget(button, 1)
        self.all_signals.setChecked(True)
        self.all_signals.clicked.connect(lambda: self._mode(False))
        self.cross_only_check.clicked.connect(lambda: self._mode(True))
        left_layout.addLayout(modes)
        self.cross_only_check.setToolTip(tr('Сигналы из двух и более разделов'))
        self.cross_only_check.setChecked(False)
        self.cross_only_check.toggled.connect(self._sync_mode)

        chip_row_1 = QHBoxLayout()
        chip_row_1.setSpacing(4)
        chip_row_2 = QHBoxLayout()
        chip_row_2.setSpacing(4)
        self._filter_group = QButtonGroup(self)
        self.filter_chips: dict[str, QPushButton] = {}
        for idx, (code, label) in enumerate(_FILTER_SPECS):
            chip = QPushButton(tr(label))
            chip.setObjectName('rawTypeChip')
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda checked=False, c=code: self._set_filter(c))
            self._filter_group.addButton(chip)
            (chip_row_1 if idx < 4 else chip_row_2).addWidget(chip)
            self.filter_chips[code] = chip
        chip_row_1.addStretch()
        chip_row_2.addStretch()
        self.filter_chips['ALL'].setChecked(True)
        left_layout.addLayout(chip_row_1)
        left_layout.addLayout(chip_row_2)

        self.signal_tree = QTreeWidget()
        self.signal_tree.setObjectName('signalTraceTree')
        self.signal_tree.setColumnCount(2)
        self.signal_tree.setHeaderHidden(True)
        self.signal_tree.setUniformRowHeights(True)
        self.signal_tree.setIndentation(14)
        self.signal_tree.setRootIsDecorated(True)
        self.signal_tree.setExpandsOnDoubleClick(True)
        hdr = self.signal_tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.signal_tree.itemExpanded.connect(self._on_item_expanded)
        self.signal_tree.currentItemChanged.connect(self._on_signal_selected)
        self.signal_tree.itemClicked.connect(self._on_item_clicked)
        self.signal_tree.itemActivated.connect(lambda item, _col=0: self._activate_item(item))
        left_layout.addWidget(self.signal_tree, 1)

        # Right pane: trace summary + scrollable hops
        right = QWidget()
        right.setObjectName('transparentContainer')
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(4, 0, 0, 0)
        right_layout.setSpacing(10)

        self.summary_panel = QFrame()
        self.summary_panel.setObjectName('kitIndexPanel')
        sum_layout = QVBoxLayout(self.summary_panel)
        sum_layout.setContentsMargins(14, 12, 14, 12)
        sum_layout.setSpacing(6)

        self.trace_title = QLabel(tr('Сквозная навигация по сигналу'))
        self.trace_title.setObjectName('kitIndexTitle')
        self.trace_title.setTextFormat(Qt.TextFormat.PlainText)
        self.trace_title.setWordWrap(True)
        sum_layout.addWidget(self.trace_title)

        self.chain_strip = QLabel('')
        self.chain_strip.setObjectName('selectionSummary')
        self.chain_strip.setTextFormat(Qt.TextFormat.PlainText)
        self.chain_strip.setWordWrap(True)
        self.chain_strip.hide()
        self.stage_bar = QWidget()
        flow = QHBoxLayout(self.stage_bar)
        flow.setContentsMargins(0, 0, 0, 0)
        flow.setSpacing(3)
        self.stage_nodes = {}
        for stage, name in [('PDF','PDF'),('HARDWARE','HW'),('PLC','PLC'),('HMI','HMI'),('DRIVE',tr('Привод'))]:
            if self.stage_nodes:
                line = QFrame()
                line.setFrameShape(QFrame.Shape.HLine)
                line.setMaximumHeight(2)
                flow.addWidget(line, 1)
            label = QLabel()
            label.setObjectName('selectionSummary')
            self.stage_nodes[stage] = (name, label)
            flow.addWidget(label)
        self.stage_bar.hide()
        sum_layout.addWidget(self.stage_bar)

        self.trace_meta = QLabel(
            tr('Выберите сигнал в дереве слева или введите адрес (I0.0, DB120.DBX1.0, PQW602, p840).')
        )
        self.trace_meta.setObjectName('muted')
        self.trace_meta.setWordWrap(True)
        sum_layout.addWidget(self.trace_meta)

        self.coverage_label = QLabel()
        self.coverage_label.setObjectName('libraryNotice')
        self.coverage_label.setWordWrap(True)
        self.coverage_label.hide()
        sum_layout.addWidget(self.coverage_label)

        right_layout.addWidget(self.summary_panel)

        self.scroll = QScrollArea()
        self.scroll.setObjectName('transparentContainer')
        self.scroll.viewport().setObjectName('transparentContainer')
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget()
        self.body.setObjectName('transparentContainer')
        self.rows = QVBoxLayout(self.body)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(8)
        self.rows.addStretch()
        self.scroll.setWidget(self.body)
        right_layout.addWidget(self.scroll, 1)

        self.splitter.addWidget(left)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([380, 680])
        layout.addWidget(self.splitter, 1)
        footer = QHBoxLayout()
        self.coverage_summary = QLabel()
        self.coverage_summary.setObjectName('muted')
        footer.addWidget(self.coverage_summary, 1)
        self.coverage_button = MotionButton(tr('Покрытие данных'))
        self.coverage_button.setObjectName('smallGhost')
        self.coverage_button.clicked.connect(self._show_coverage)
        footer.addWidget(self.coverage_button)
        layout.addLayout(footer)

    def set_expand_system(self, system_id: str = '', system_name: str = '') -> None:
        self._expand_system_id = str(system_id or '')
        if self._expand_system_id:
            self.expand_button.setText(tr('Весь System Pack'))
            self.expand_button.setToolTip(
                tr('Расширить трассировку на все проекты и PDF системы')
                + (f': {system_name}' if system_name else '')
            )
            self.expand_button.show()
        else:
            self.expand_button.hide()

    def _mode(self, cross):
        self.all_signals.setChecked(not cross)
        self.cross_only_check.setChecked(cross)

    def _sync_mode(self, checked):
        self.all_signals.setChecked(not checked)
        self._search_timer.stop()
        self._populate_directory()

    def _show_coverage(self):
        graph = self._graph
        if not graph:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Покрытие данных'))
        dialog.resize(740, 410)
        layout = QVBoxLayout(dialog)
        tree = QTreeWidget()
        tree.setRootIsDecorated(False)
        tree.setHeaderLabels([tr('Проект'), tr('Среда'), 'RAW', tr('Прочитано'), tr('Пропущено')])
        for project in graph.projects.values():
            total = project.get('files')
            missed = project.get('skipped', 0)
            row = QTreeWidgetItem([project['display_name'], project['environment'],
                                    str(project.get('exported_at') or '—')[:19],
                                    f'{total-missed} / {total}' if total is not None else '—',
                                    str(missed) if total is not None else '—'])
            tree.addTopLevelItem(row)
        for pdf in graph.pdf_coverage:
            tree.addTopLevelItem(QTreeWidgetItem([pdf['name'], 'PDF', '—',
                f"{pdf['text']} / {pdf['pages']}", str(pdf['pages'] - pdf['text'])]))
        for col in range(5):
            tree.resizeColumnToContents(col)
        layout.addWidget(tree)
        note = QLabel(tr('Учитываются только файлы, отобранные для трассировки.'))
        note.setText(note.text() + ' ' + tr('Для PDF указаны страницы с текстом.'))
        note.setWordWrap(True)
        layout.addWidget(note)
        if graph.coverage_notes:
            from PySide6.QtWidgets import QPlainTextEdit
            notes = QPlainTextEdit()
            notes.setReadOnly(True)
            notes.setPlainText('\n'.join(graph.coverage_notes))
            layout.addWidget(notes)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)
        dialog.exec()
        dialog.deleteLater()

    def set_loading(self, scope_label: str) -> None:
        self._search_timer.stop()
        self._graph = None
        self.versions_button.setEnabled(False)
        self.coverage_summary.clear()
        self.coverage_button.setEnabled(False)
        self._history.clear()
        self._cursor = -1
        self._update_arrows()
        self._signals = []
        self._search_haystacks = []
        self._last_trace = None
        self.signal_tree.clear()
        self.dir_count.setText('…')
        self.trace_title.setText(tr('Построение карты сигналов') + (f' · {scope_label}' if scope_label else ''))
        self.chain_strip.setText('')
        self.trace_meta.setText(tr('Чтение проверенных таблиц символов, блоков ПЛК, HMI, приводов и PDF…'))
        self.coverage_label.hide()
        self._clear_hops()

    def set_graph(self, graph, *, initial_query: str = '') -> None:
        self._search_timer.stop()
        self._history.clear()
        self._cursor = -1
        self._update_arrows()
        self._graph = graph
        self.versions_button.setEnabled(bool(graph and graph.projects))
        self.search.blockSignals(True)
        self.search.setText(initial_query)
        self.search.blockSignals(False)
        self._signals, self._search_haystacks = graph.prepare_directory() if graph is not None else ([], [])
        self.all_signals.setText(f"{tr('Все сигналы')} · {len(self._signals)}")
        count = sum(s['domain_count'] >= 2 for s in self._signals)
        self.cross_only_check.setText(f"{tr('Сквозные')} · {count}")
        self.coverage_button.setEnabled(graph is not None)
        self.coverage_summary.setText(
            f"{tr('Проекты')} · {len(graph.projects)}     {tr('Сигналы')} · {len(self._signals)}     "
            f"{tr('Предупреждения')} · {len(graph.coverage_notes)}" if graph else '')
        versions = [f"{p['display_name']} · {p.get('exported_at') or p.get('version_id')}"
                    for p in getattr(graph, 'projects', {}).values() if p.get('version_id')]
        self.trace_title.setToolTip(tr('Версии RAW') + '\n' + '\n'.join(versions) if versions else '')
        if graph is not None and graph.coverage_notes:
            self.coverage_label.setToolTip('\n'.join(graph.coverage_notes))
            self.coverage_label.setText(tr('Проверьте покрытие данных'))
            self.coverage_label.show()
        else:
            self.coverage_label.hide()

        self.cross_only_check.blockSignals(True)
        self.cross_only_check.setChecked(False)
        self.cross_only_check.blockSignals(False)
        self.all_signals.setChecked(True)
        self._active_filter = 'ALL'
        self.filter_chips['ALL'].setChecked(True)

        self._populate_directory(select_first=not initial_query)
        if initial_query:
            self.trace_query(initial_query)

    def _set_filter(self, code: str) -> None:
        self._search_timer.stop()
        self._active_filter = code
        self._populate_directory()

    def _schedule_filter(self, _text: str) -> None:
        self._search_timer.start()

    def _matches_category(self, sig: dict) -> bool:
        grp = sig.get('group') or ''
        doms = sig.get('domains') or ()
        if self._active_filter == 'ALL':
            return True
        if self._active_filter == 'IO':
            return grp in ('INPUTS', 'OUTPUTS')
        if self._active_filter == 'MEMORY':
            return grp == 'MEMORY'
        if self._active_filter == 'DB':
            return grp == 'DB'
        if self._active_filter == 'DRIVE':
            return grp == 'DRIVE' or 'DRIVE' in doms
        if self._active_filter == 'HMI':
            return grp == 'HMI' or 'HMI' in doms
        if self._active_filter == 'PDF':
            return grp == 'PDF' or 'PDF' in doms
        return True

    def _make_leaf_item(self, sig: dict) -> QTreeWidgetItem:
        addr = sig.get('address') or ''
        label = sig.get('label') or addr or sig.get('query') or ''
        head = f'{addr} · {label}' if (addr and not label.casefold().startswith(addr.casefold() + ' ') and addr.casefold() != label.casefold()) else label
        dom_tags = ' · '.join(tr(_DOMAIN_SHORT.get(d, d)) for d in sig.get('domains') or ())
        item = QTreeWidgetItem([head, dom_tags])
        item.setData(0, ROLE_KIND, 'signal')
        item.setData(0, ROLE_DATA, sig)
        item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        tip_parts = [head]
        if sig.get('subgroup'):
            tip_parts.append(sig['subgroup'])
        if sig.get('detail'):
            tip_parts.append(sig['detail'])
        if dom_tags:
            tip_parts.append(dom_tags)
        tip = '\n'.join(tip_parts)
        item.setToolTip(0, tip)
        item.setToolTip(1, tip)
        return item

    def _make_placeholder(self) -> QTreeWidgetItem:
        ph = QTreeWidgetItem(['…', ''])
        ph.setData(0, ROLE_KIND, 'placeholder')
        ph.setFlags(Qt.ItemFlag.NoItemFlags)
        return ph

    def _append_signal_chunk(self, parent: QTreeWidgetItem, signals: list[dict], offset: int) -> None:
        chunk = signals[offset:offset + _PAGE_CHUNK]
        for sig in chunk:
            parent.addChild(self._make_leaf_item(sig))
        remaining = len(signals) - (offset + len(chunk))
        if remaining > 0:
            more = QTreeWidgetItem([tr(f'Показать ещё ({remaining:,})…').replace(',', '\u00a0'), ''])
            more.setData(0, ROLE_KIND, 'more')
            more.setData(0, ROLE_DATA, (signals, offset + len(chunk)))
            font = more.font(0)
            font.setItalic(True)
            more.setFont(0, font)
            parent.addChild(more)

    def _materialize_folder(self, item: QTreeWidgetItem) -> None:
        kind = item.data(0, ROLE_KIND)
        if kind not in ('group', 'subgroup'):
            return
        if item.childCount() == 1 and item.child(0).data(0, ROLE_KIND) == 'placeholder':
            item.takeChildren()
            payload = item.data(0, ROLE_DATA)
            if kind == 'group':
                subgroups: list[tuple[str, list[dict]]] = payload
                if len(subgroups) == 1 and not subgroups[0][0]:
                    self._append_signal_chunk(item, subgroups[0][1], 0)
                else:
                    sub_font = QFont(self.font())
                    sub_font.setWeight(QFont.Weight.DemiBold)
                    for sub_name, sub_sigs in subgroups:
                        if not sub_name:
                            self._append_signal_chunk(item, sub_sigs, 0)
                            continue
                        sub_item = QTreeWidgetItem([sub_name, str(len(sub_sigs))])
                        sub_item.setData(0, ROLE_KIND, 'subgroup')
                        sub_item.setData(0, ROLE_DATA, sub_sigs)
                        sub_item.setFont(0, sub_font)
                        sub_item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                        sub_item.setToolTip(0, f'{sub_name} ({len(sub_sigs)})')
                        sub_item.addChild(self._make_placeholder())
                        item.addChild(sub_item)
            else:
                self._append_signal_chunk(item, payload, 0)

    def _populate_directory(self, *, select_first=True, clear_result=False) -> None:
        raw = self.search.text().strip()
        needle = (normalize_siemens_addr(raw) or raw).casefold()
        cross_only = self.cross_only_check.isChecked()

        matched: list[dict] = []
        for idx, sig in enumerate(self._signals):
            if not self._matches_category(sig):
                continue
            if needle and needle not in self._search_haystacks[idx]:
                continue
            if cross_only and sig['domain_count'] < 2:
                continue
            matched.append(sig)


        # Bucket matched signals strictly by engineering group -> subgroup (preserving numerical order!)
        by_group: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
        for sig in matched:
            grp = sig.get('group') or 'DB'
            sub = sig.get('subgroup') or ''
            by_group[grp][sub].append(sig)

        self.signal_tree.setUpdatesEnabled(False)
        self.signal_tree.blockSignals(True)
        self.signal_tree.clear()

        group_font = QFont(self.font())
        group_font.setBold(True)

        ordered_groups = sorted(by_group.keys(), key=lambda g: SIGNAL_GROUP_ORDER.get(g, 99))
        for grp_idx, grp in enumerate(ordered_groups):
            sub_map = by_group[grp]
            subgroups = list(sub_map.items())
            total_in_grp = sum(len(v) for _, v in subgroups)
            grp_title = tr(SIGNAL_GROUP_LABELS.get(grp, grp))
            grp_item = QTreeWidgetItem([grp_title, str(total_in_grp)])
            grp_item.setData(0, ROLE_KIND, 'group')
            grp_item.setData(0, ROLE_DATA, subgroups)
            grp_item.setFont(0, group_font)
            grp_item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            grp_item.setToolTip(0, f'{grp_title}: {total_in_grp}')
            grp_item.addChild(self._make_placeholder())
            self.signal_tree.addTopLevelItem(grp_item)

            # Expand first group by default, or all matching groups (up to 6) when actively searching!
            should_expand = (bool(needle) and grp_idx < 6) or (not needle and grp_idx == 0)
            if should_expand:
                self._materialize_folder(grp_item)
                grp_item.setExpanded(True)
                if needle:
                    for c_i in range(min(grp_item.childCount(), 6)):
                        sub_child = grp_item.child(c_i)
                        if sub_child.data(0, ROLE_KIND) == 'subgroup':
                            self._materialize_folder(sub_child)
                            sub_child.setExpanded(True)
                elif grp_item.childCount() > 0 and grp_item.child(0).data(0, ROLE_KIND) == 'subgroup':
                    first_sub = grp_item.child(0)
                    self._materialize_folder(first_sub)
                    first_sub.setExpanded(True)

        count_text = f"{len(matched):,} / {len(self._signals):,}".replace(',', '\u00a0')
        self.dir_count.setText(count_text)
        self.signal_tree.blockSignals(False)
        self.signal_tree.setUpdatesEnabled(True)
        if clear_result:
            self._last_trace = None
            self._clear_hops()
            self.trace_title.setText(tr('Навигатор сигналов') if matched else tr('Нет совпадений с учётом фильтров'))
            self.chain_strip.clear()
            self.trace_meta.setText(tr('Выберите сигнал в дереве слева или введите адрес (I0.0, DB120.DBX1.0, PQW602, p840).'))
        elif select_first:
            leaf = self._first_leaf_item()
            if leaf is not None:
                self.signal_tree.setCurrentItem(leaf)
            elif self._signals:
                self._last_trace = None
                self._clear_hops()
                self.trace_title.setText(tr('Нет совпадений с учётом фильтров'))
                self.chain_strip.clear()
                self.trace_meta.clear()
            else:
                self._show_empty_state()

    def _first_leaf_item(self) -> QTreeWidgetItem | None:
        for i in range(self.signal_tree.topLevelItemCount()):
            top = self.signal_tree.topLevelItem(i)
            self._materialize_folder(top)
            for j in range(top.childCount()):
                ch = top.child(j)
                k = ch.data(0, ROLE_KIND)
                if k == 'signal':
                    return ch
                if k == 'subgroup':
                    self._materialize_folder(ch)
                    for m in range(ch.childCount()):
                        leaf = ch.child(m)
                        if leaf.data(0, ROLE_KIND) == 'signal':
                            return leaf
        return None

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        self._materialize_folder(item)

    def _on_item_clicked(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        if item is None:
            return
        kind = item.data(0, ROLE_KIND)
        if kind == 'more':
            parent = item.parent()
            payload = item.data(0, ROLE_DATA)
            if parent is not None and payload:
                signals, offset = payload
                parent.removeChild(item)
                self._append_signal_chunk(parent, signals, offset)
        elif kind in ('group', 'subgroup'):
            item.setExpanded(not item.isExpanded())

    def _on_signal_selected(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        if current is not None and current.data(0, ROLE_KIND) == 'signal':
            self._trace_item(current)

    def _activate_item(self, item: QTreeWidgetItem | None) -> None:
        if item is None:
            return
        if item.data(0, ROLE_KIND) == 'signal':
            self._trace_item(item)

    def _trace_item(self, item: QTreeWidgetItem) -> None:
        sig = item.data(0, ROLE_DATA)
        if isinstance(sig, dict) and sig.get('query'):
            self.trace_query(sig['query'], scope_key=sig.get('scope_key', ''))

    def _trace_from_input(self) -> None:
        self._search_timer.stop()
        query = self.search.text().strip()
        if query:
            filtered = self._active_filter != 'ALL' or self.cross_only_check.isChecked()
            self._populate_directory(select_first=False, clear_result=filtered)
            if not filtered:
                self.trace_query(query)
            elif self.signal_tree.topLevelItemCount():
                # Do not silently relax the filter or trace an unrelated first result.
                needle = (normalize_siemens_addr(query) or query).casefold()
                matches = [r for r in self._signals if self._matches_category(r)
                           and (not self.cross_only_check.isChecked() or r['domain_count'] >= 2)
                           and needle in (r['query'].casefold(), r['label'].casefold())]
                if len(matches) == 1:
                    self.trace_query(query, scope_key=matches[0].get('scope_key', ''))
                elif matches:
                    self.trace_query(query)
        else:
            cur = self.signal_tree.currentItem()
            if cur is not None and cur.data(0, ROLE_KIND) == 'signal':
                self._trace_item(cur)

    def _update_arrows(self):
        self.prev_signal.setEnabled(self._cursor > 0)
        self.next_signal.setEnabled(0 <= self._cursor < len(self._history) - 1)

    def _navigate(self, delta):
        if not 0 <= self._cursor + delta < len(self._history):
            return
        self._cursor += delta
        query, key = self._history[self._cursor]
        self._search_timer.stop()
        self.search.blockSignals(True)
        self.search.setText(query)
        self.search.blockSignals(False)
        self._active_filter = 'ALL'
        self.filter_chips['ALL'].setChecked(True)
        self.cross_only_check.blockSignals(True)
        self.cross_only_check.setChecked(False)
        self.cross_only_check.blockSignals(False)
        self.all_signals.setChecked(True)
        self._populate_directory(select_first=False)
        self.trace_query(query, scope_key=key)

    def trace_query(self, query: str, *, scope_key='') -> dict | None:
        if self._graph is None:
            return None
        result = self._graph.trace(query, scope_key=scope_key)
        current = (query, scope_key)
        if not self._history or self._history[self._cursor] != current:
            self._history = (self._history[:self._cursor + 1] + [current])[-50:]
            self._cursor = len(self._history) - 1
        self._update_arrows()
        self._last_trace = result
        self._render_trace(result)
        return result

    def _clear_hops(self) -> None:
        self.stage_bar.hide()
        while self.rows.count():
            item = self.rows.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def _show_empty_state(self) -> None:
        self._clear_hops()
        self.trace_title.setText(tr('Сквозная навигация по сигналу'))
        self.chain_strip.setText('')
        self.trace_meta.setText(tr('В выбранной области пока не найдено сигналов RAW или текста PDF.'))
        empty = QLabel(
            tr('Откройте System Pack с выгруженными RAW-версиями или введите адрес/имя сигнала в поле поиска выше.')
        )
        empty.setObjectName('muted')
        empty.setWordWrap(True)
        self.rows.addWidget(empty)
        self.rows.addStretch()

    def _render_trace(self, result: dict) -> None:
        self._search_timer.stop()
        self._clear_hops()
        self.trace_title.setToolTip('')
        self.scroll.verticalScrollBar().setValue(0)
        query = result.get('query') or ''
        canonical = result.get('canonical_address') or ''
        symbols = result.get('anchor_symbols') or []
        summary = result.get('summary') or {}
        confirmed = result.get('confirmed') or []
        name_matches = result.get('name_matches') or []

        if result.get('candidates'):
            self.trace_title.setText(tr('Неоднозначно') + ' · ' + tr('Выберите источник') + ' · ' + query)
            self.chain_strip.clear()
            self.trace_meta.setText(tr('Связь между источниками не подтверждена'))
            for candidate in result['candidates']:
                label = ' · '.join(filter(None, [candidate['label'], candidate['address'], *candidate['symbols']]))
                btn = MotionButton(label)
                btn.clicked.connect(lambda checked=False, key=candidate['scope_key'], q=candidate.get('query', query): self.trace_query(q, scope_key=key))
                self.rows.addWidget(btn)
            self.rows.addStretch()
            return
        title_parts = [result['source_label']] if result.get('source_label') else []
        if canonical and canonical.casefold() != query.casefold():
            title_parts.append(canonical)
        title_parts.append(query)
        extra_syms = [s for s in symbols if s.casefold() not in {p.casefold() for p in title_parts}][:3]
        if extra_syms:
            title_parts.append(' / '.join(extra_syms))
        self.trace_title.setText(' · '.join(title_parts))
        if result.get('controllers'):
            self.trace_title.setToolTip('CPU · ' + ' / '.join(result['controllers']))
        else:
            self.trace_title.setToolTip(self.trace_title.text())

        stages = summary.get('stages_present') or []
        if stages:
            chain_text = '  →  '.join(tr(STAGE_LABELS.get(st, st)) for st in stages)
            self.chain_strip.setText(chain_text)
            self.stage_bar.setToolTip(chain_text)
            self.stage_bar.show()
            for code, (name, label) in self.stage_nodes.items():
                active = bool({'LOGIC','SYMBOL'}.intersection(stages)) if code == 'PLC' else code in stages
                label.setEnabled(active)
                label.setText(('●  ' if active else '○  ') + name)
        else:
            self.chain_strip.setText(tr('Подтверждённая цепочка не обнаружена'))
            if not name_matches:
                self.trace_title.setText(tr('Нет данных') + ' · ' + query)

        self.trace_meta.setText(
            tr(f"Подтверждённых связей: {summary.get('confirmed_count', 0)}")
            + ' · '
            + tr(f"Совпадений по имени: {summary.get('name_match_count', 0)}")
            + (
                f" · {tr('Страниц PDF')}: {summary.get('pdf_pages_count', 0)}"
                if summary.get('pdf_pages_count')
                else ''
            )
        )

        for route in result.get('plc_routes', ()):
            action = 'Открыть ПЛК' if route['evidence'] == 'ENDPOINT' else 'Возможный ПЛК · проверьте привязку'
            button = MotionButton(' · '.join((tr(action), route['connection'], route['label'], route['query'])))
            button.clicked.connect(lambda checked=False, item=route: self.trace_query(
                item['query'], scope_key=item['scope_key']))
            self.rows.addWidget(button)

        if confirmed:
            groups = {
                'Кто формирует сигнал': [], 'Где используется': [],
                'Адреса и привязки': [], 'Документация': [],
            }
            for hop in confirmed:
                if hop['stage'] == 'PDF':
                    group = 'Документация'
                elif hop.get('access') in ('W', 'RW'):
                    group = 'Кто формирует сигнал'
                elif hop.get('access') == 'R' or hop['kind'] in ('HMI_SCREEN', 'HMI_SCRIPT', 'HMI_ALARM'):
                    group = 'Где используется'
                else:
                    group = 'Адреса и привязки'
                groups[group].append(hop)
            for name, items in groups.items():
                if items:
                    heading = QLabel(f"{tr(name)}  ·  {len(items)}")
                    heading.setObjectName('librarySection')
                    self.rows.addWidget(heading)
                    self._append_hops(items, confirmed=True)

        if name_matches:
            sec_nm = QLabel(tr('Совпадения по имени (требует проверки инженера)'))
            sec_nm.setObjectName('librarySection')
            self.rows.addWidget(sec_nm)
            warn = QLabel(
                tr(
                    'Эти объекты найдены только по совпадению имени или периферийному диапазону без подтверждённого адреса. Проверьте связь вручную.'
                )
            )
            warn.setObjectName('libraryNotice')
            warn.setWordWrap(True)
            self.rows.addWidget(warn)
            self._append_hops(name_matches, confirmed=False)

        if not confirmed and not name_matches:
            empty = QLabel(
                tr(
                    'По запросу ничего не найдено. Проверьте написание адреса (например, I0.0, Q1.0, DB120.DBX1.0, PQW602, p840) или имени символа.'
                )
            )
            empty.setObjectName('muted')
            empty.setWordWrap(True)
            self.rows.addWidget(empty)

        self.rows.addStretch()

    def _append_hops(self, hops, *, confirmed, offset=0, position=None):
        # Keep each stage in place when expanding long result sets.
        position = self.rows.count() if position is None else position
        end = min(offset + 30, len(hops))
        for hop in hops[offset:end]:
            self.rows.insertWidget(position, self._build_hop_card(hop, confirmed=confirmed))
            position += 1
        if end < len(hops):
            more = MotionButton(f"{tr('Показать ещё')} · {len(hops) - end}")
            more.setObjectName('smallGhost')

            def expand():
                index = self.rows.indexOf(more)
                if index < 0:
                    return
                self.rows.removeWidget(more)
                more.deleteLater()
                self._append_hops(hops, confirmed=confirmed, offset=end, position=index)

            more.clicked.connect(expand)
            self.rows.insertWidget(position, more)

    def _build_hop_card(self, hop: dict, *, confirmed: bool) -> QFrame:
        card = QFrame()
        card.setObjectName('versionRow')
        outer = QHBoxLayout(card)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(10)

        col = QVBoxLayout()
        col.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(6)
        stage_short = _DOMAIN_SHORT.get(hop['stage'], hop['stage'])
        stage_pill = StatusLabel(stage_short, _STAGE_TONE.get(hop['stage'], 'neutral') if confirmed else 'partial')
        top.addWidget(stage_pill)

        if confirmed:
            top.addWidget(StatusLabel(tr('По адресу') if hop.get('evidence') == 'ADDRESS' else tr('Прямая связь'), 'ready'))
        if not confirmed:
            top.addWidget(StatusLabel('По имени', 'partial'))

        access = hop.get('access') or ''
        if access in _ACCESS_LABELS:
            a_text, a_tone = _ACCESS_LABELS[access]
            top.addWidget(StatusLabel(a_text, a_tone))

        title = QLabel(hop.get('title') or '')
        title.setObjectName('childTitle')
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        top.addWidget(title, 1)
        col.addLayout(top)

        reason = hop.get('match_reason') or ''
        sub_parts = [hop.get('subtitle') or '']
        if not confirmed or not sub_parts[0]:
            sub_parts.append(reason)
        card.setToolTip(reason)
        sub = QLabel(' · '.join(p for p in sub_parts if p))
        sub.setObjectName('muted')
        sub.setTextFormat(Qt.TextFormat.PlainText)
        sub.setWordWrap(True)
        col.addWidget(sub)

        snippet = (hop.get('snippet') or '').strip()
        if snippet:
            code = QLabel(snippet)
            code.setObjectName('rawPassportMono')
            code.setTextFormat(Qt.TextFormat.PlainText)
            code.setWordWrap(True)
            code.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            col.addWidget(code)

        outer.addLayout(col, 1)

        actions = QVBoxLayout()
        actions.setSpacing(4)
        jump = hop.get('jump')
        if jump:
            open_btn = MotionButton(tr('Открыть ›'))
            open_btn.setObjectName('smallGhost')
            open_btn.setToolTip(tr('Перейти к первоисточнику в сохранённой версии RAW или на страницу PDF'))
            open_btn.clicked.connect(lambda checked=False, target=jump: self.jump_requested.emit(target))
            actions.addWidget(open_btn)
        if not confirmed:
            recenter_q = hop.get('address') or hop.get('title', '').split('·')[-1].strip()
            if recenter_q:
                trace_btn = MotionButton(tr('Проследить'))
                trace_btn.setObjectName('smallGhost')
                trace_btn.clicked.connect(
                    lambda checked=False, q=recenter_q: (self.search.setText(q), self._trace_from_input())
                )
                actions.addWidget(trace_btn)
        actions.addStretch()
        outer.addLayout(actions)
        return card
