"""Master-detail catalogue for Project Packs and their System Pack memberships."""

from datetime import datetime, timezone
from html import escape

from PySide6.QtCore import (
    QAbstractTableModel, QCollator, QItemSelectionModel, QLocale, QModelIndex,
    QPoint, QRectF, QSignalBlocker, QSize, Qt, Signal,
)
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMenu, QSizePolicy, QSplitter,
    QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableView, QVBoxLayout, QWidget,
)

from factory_desktop.i18n import current_language, tr
from .motion import MotionButton
from .theme import palette
from .ui_kit import ProjectIcon, StatusLabel, paint_status_pill


_collator = QCollator(QLocale('ru_RU'))
_collator.setNumericMode(True)
_collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)


def natural_key(value):
    """Sort Cyrillic before Latin, with locale-aware numeric ordering within each script."""
    text = str(value or '')
    # Windows NLS places Latin first even for ru_RU. Preserve the catalogue's script order.
    first = text[:1].casefold()
    group = 0 if not first.isalpha() else 1 if 'а' <= first <= 'я' or first == 'ё' else 2
    return group, _collator.sortKey(text)


ROLE = Qt.ItemDataRole.UserRole
ROUTE = ROLE + 1
RAW_STATUS = ROLE + 2
NAV_ENTRY = ROLE + 3
MODES = ('Все проекты', 'В системах', 'Без системы', 'С предупреждениями')
ALL, IN_SYSTEMS, STANDALONE, WARNINGS = range(len(MODES))
ENVIRONMENTS = (
    ('Все среды', ''), ('TIA Portal', 'tia portal'), ('STEP 7 Classic', 'step 7 classic'),
    ('WinCC', 'wincc'), ('STARTER', 'starter'),
)


def _environment_key(value):
    """Resolve canonical environment codes and labels to the same catalogue filter."""
    key = ' '.join(str(value or '').casefold().replace('_', ' ').split())
    if key.startswith('wincc '):
        return 'wincc'
    if key.startswith('tia portal') or key.startswith('tia '):
        return 'tia portal'
    return {'tia': 'tia portal', 'step7 classic': 'step 7 classic', 'simatic manager': 'step 7 classic', 'siemens starter': 'starter'}.get(key, key)


def _set_navigation_entry(item, label, count, color='secondary', *, translate=False):
    """Retain the complete item text for Qt and store independent fields for painting."""
    display_label = tr(label) if translate else label
    item.setText(f'{display_label}  ·  {count}')
    item.setData(NAV_ENTRY, (display_label, str(count), color))


def _name(row):
    return str(row.get('display_name') or tr('Без названия'))


def _size(value):
    """Format nonnegative library sizes in binary units."""
    if type(value) is not int or value < 0:
        return '—'
    sep = ',' if current_language() in ('ru', 'de', 'es') else '.'
    for unit in ('Б', 'КБ', 'МБ', 'ГБ', 'ТБ'):
        if value < 1024 or unit == 'ТБ':
            u = tr(unit)
            if unit == 'Б':
                return f'{value} {u}'
            return f'{value:.2f}'.rstrip('0').rstrip('.').replace('.', sep) + ' ' + u
        value /= 1024


def completeness(row):
    """Accept both canonical completeness codes and labels supplied by the browser."""
    value = row.get('completeness')
    return {
        'COMPLETE': 'Полная', 'PARTIAL': 'Частичная', 'UNKNOWN': 'Неизвестна',
        'Не определена': 'Неизвестна',
    }.get(value, value or 'Неизвестна')


def _marker_issues(row):
    """Count Classic marker failures from the version records in the snapshot."""
    return sum((version.get('raw_marker') or {}).get('state') in ('FAILED', 'MISSING')
               for version in (row.get('versions') or ()))


def _version_count(row):
    count = row.get('version_count')
    return count if isinstance(count, int) else len(row.get('versions') or ())


def _size_sort_key(row):
    value = row.get('size_bytes')
    return value if type(value) is int and value >= 0 else -1


def _export_date(row):
    """Return a sortable instant for ISO export dates, treating old naive dates as UTC."""
    value = row.get('latest_exported_at') or row.get('last_export')
    try:
        date = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    return date if date.tzinfo else date.replace(tzinfo=timezone.utc)


def _plain_tooltip(value):
    """Escape imported text before Qt's tooltip renderer interprets its markup."""
    return '<qt>' + escape(str(value)).replace('\n', '<br>') + '</qt>'


def transparent():
    widget = QWidget()
    widget.setObjectName('transparentContainer')
    return widget


class ProjectModel(QAbstractTableModel):
    """Provide one row per canonical project and cache status data for visible-cell painting."""

    HEADERS = ('ПРОЕКТ', 'СРЕДА', 'СОСТОЯНИЕ RAW', 'СИСТЕМЫ', 'РАЗМЕР')
    PROJECT, ENVIRONMENT, STATUS, SYSTEMS, SIZE = range(len(HEADERS))

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []
        self._row_ids = []
        self._memberships = {}
        self._marker_issues = {}
        self._system_id = ''

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return tr(self.HEADERS[section])

    def _value(self, row, column):
        if column == self.PROJECT:
            return _name(row)
        if column == self.ENVIRONMENT:
            return row.get('environment') or '—'
        if column == self.STATUS:
            return f"{tr(self._status(row)[0])} · {tr(f'{_version_count(row)} вер.')}"
        if column == self.SYSTEMS:
            return self._memberships.get(row['project_pack_id'], '—')
        return _size(row.get('size_bytes'))

    def _status(self, row):
        if self._marker_issues.get(row['project_pack_id']):
            return 'Ошибка целостности', 'error'
        full = completeness(row)
        return full, {'Полная': 'ready', 'Частичная': 'partial'}.get(full, 'neutral')

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        column = index.column()
        if role == ROLE:
            return row
        if role == ROUTE:
            return ('project', row['project_pack_id'], self._system_id)
        if role == RAW_STATUS and column == self.STATUS:
            return self._status(row)
        if role == Qt.ItemDataRole.DisplayRole:
            return self._value(row, column)
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == self.STATUS:
                return _plain_tooltip(
                    f"{tr('Версий с ошибкой маркера Classic')}: {self._marker_issues.get(row['project_pack_id'], 0)}\n"
                    f"{tr('Полнота')}: {tr(completeness(row))}\n"
                    f"{tr('Целостность')}: {tr(row.get('integrity', 'Не проверена'))}\n"
                    f"{tr('Последняя выгрузка')}: {row.get('last_export') or row.get('latest_exported_at') or tr('неизвестна')}\n"
                    f"{tr('Версий')}: {_version_count(row)}"
                )
            return _plain_tooltip(self._value(row, column))
        return None

    def set_rows(self, rows, memberships, marker_issues, system_id):
        """Apply the visible snapshot and report whether row indexes were reset."""
        row_ids = [row['project_pack_id'] for row in rows]
        reset = row_ids != self._row_ids
        changed = (rows != self.rows or memberships != self._memberships
                   or marker_issues != self._marker_issues or system_id != self._system_id)
        if reset:
            self.beginResetModel()
        self.rows = rows
        self._row_ids = row_ids
        self._memberships = memberships
        self._marker_issues = marker_issues
        self._system_id = system_id
        if reset:
            self.endResetModel()
        elif changed and rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(rows) - 1, self.SIZE))
        return reset


class ProjectDelegate(QStyledItemDelegate):
    """Paint the project name, new-arrival marker and shared RAW pill in visible rows."""

    def paint(self, painter, option, index):
        column = index.column()
        if column not in (ProjectModel.PROJECT, ProjectModel.STATUS):
            super().paint(painter, option, index)
            return

        colors = palette(getattr(self.parent().window(), 'theme', 'dark'))
        rect = option.rect
        painter.save()
        painter.setClipRect(rect)
        painter.setFont(option.font)
        selected = option.state & QStyle.StateFlag.State_Selected
        hovered = option.state & QStyle.StateFlag.State_MouseOver
        painter.fillRect(rect, QColor(colors['selected' if selected else 'hover' if hovered else 'panel']))
        painter.setPen(QColor(colors['soft']))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        area = rect.adjusted(8, 0, -6, 0)

        project = index.data(ROLE)
        if column == ProjectModel.PROJECT:
            self._paint_name(painter, area, project, colors)
        else:
            text, tone = index.data(RAW_STATUS)
            count = tr(f'{_version_count(project)} вер.')
            count_width = painter.fontMetrics().horizontalAdvance(count)
            pill = paint_status_pill(painter, area.adjusted(0, 0, -count_width - 6, 0), text, tone, colors)
            painter.setPen(QColor(colors['secondary']))
            count_area = QRectF(area)
            count_area.setLeft(pill.right() + 6 if not pill.isEmpty() else area.left())
            painter.drawText(count_area, Qt.AlignmentFlag.AlignVCenter, count)
        painter.restore()

    @staticmethod
    def _paint_name(painter, rect, row, colors):
        """Keep project names literal and elide them within the allocated column."""
        new = row.get('has_new_arrivals')
        font = painter.font()
        font.setWeight(QFont.Weight.DemiBold)
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(QColor(colors['fg']))
        name = painter.fontMetrics().elidedText(_name(row), Qt.TextElideMode.ElideRight, rect.width())
        name_rect = rect.adjusted(0, 3, 0, -16) if new else rect
        painter.drawText(name_rect, Qt.AlignmentFlag.AlignVCenter, name)
        if new:
            font.setWeight(QFont.Weight.Normal)
            font.setPixelSize(10)
            painter.setFont(font)
            painter.setPen(QColor(colors['ready']))
            painter.drawText(rect.adjusted(0, 21, 0, -3), Qt.AlignmentFlag.AlignVCenter, tr('• новое'))


class NavigationDelegate(QStyledItemDelegate):
    """Paint left-aligned scope names and a right-aligned count inside each list item."""

    def paint(self, painter, option, index):
        entry = index.data(NAV_ENTRY)
        if entry is None:
            super().paint(painter, option, index)
            return
        label, count, color = entry
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        styled.text = ''
        view = self.parent()
        view.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, view)

        colors = palette(getattr(view.window(), 'theme', 'dark'))
        area = option.rect.adjusted(8, 0, -8, 0)
        painter.save()
        painter.setClipRect(option.rect, Qt.ClipOperation.IntersectClip)
        font = QFont(styled.font)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        count_width = painter.fontMetrics().horizontalAdvance(count)
        painter.setPen(QColor(colors[color]))
        painter.drawText(area, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, count)
        label_area = area.adjusted(0, 0, -count_width - 8, 0)
        painter.setFont(styled.font)
        painter.setPen(QColor(colors['fg']))
        name = painter.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, label_area.width())
        painter.drawText(label_area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)
        painter.restore()


class ProjectTable(QTableView):
    """Keep the five columns visible when the catalogue shares the main window width."""

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.model() is None:
            return
        compact = self.viewport().width() < 520
        self.setColumnWidth(ProjectModel.ENVIRONMENT, 112 if compact else 156)
        self.setColumnWidth(ProjectModel.STATUS, 154 if compact else 164)
        self.setColumnWidth(ProjectModel.SIZE, 62 if compact else 82)


class ProjectLink(QFrame):
    """Project shortcut used by the System Pack detail page."""

    activated=Signal()
    def __init__(self,row,matched=False,parent=None):
        super().__init__(parent);self.setObjectName('systemProject');self.setProperty('match',matched);self.setFocusPolicy(Qt.FocusPolicy.StrongFocus);self.setCursor(Qt.CursorShape.PointingHandCursor);self.setAccessibleName(_name(row));self.setMinimumHeight(66);self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        layout=QHBoxLayout(self);layout.setContentsMargins(12,10,12,10);layout.setSpacing(12);layout.addWidget(ProjectIcon())
        text=transparent();labels=QVBoxLayout(text);labels.setContentsMargins(0,0,0,0);labels.setSpacing(3)
        self.title=QLabel(_name(row));self.title.setTextFormat(Qt.TextFormat.PlainText);self.title.setObjectName('kitProjectTitle');self.title.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);self.title.setToolTip(_plain_tooltip(_name(row)));labels.addWidget(self.title)
        env={'TIA_PORTAL':'TIA Portal','STEP7_CLASSIC':'STEP 7 Classic','WINCC_FLEXIBLE':'WinCC flexible','STARTER':'STARTER'}.get(row.get('environment'),row.get('environment','—'))
        tia_label = row.get('tia_profile_label') or ''
        if not tia_label and row.get('environment') == 'TIA_PORTAL':
            from factory_desktop.services.pack_sources import project_tia_profile_summary
            _, tia_label = project_tia_profile_summary(row)
        if tia_label and tia_label.casefold() not in str(env).casefold():
            env = f'{env} · {tia_label}'
        count=row.get('version_count',0);meta=QHBoxLayout();meta.setSpacing(10);sub=QLabel(f'{env} · RAW: {count}');sub.setTextFormat(Qt.TextFormat.PlainText);sub.setObjectName('kitProjectMeta');meta.addWidget(sub)
        full=completeness(row);issues=_marker_issues(row);status=StatusLabel(full,'ready' if full=='Полная' else 'partial' if full=='Частичная' else 'neutral');meta.addWidget(status)
        if issues:meta.addWidget(StatusLabel('Ошибка целостности','error'))
        meta.addStretch();labels.addLayout(meta);layout.addWidget(text,1)
        for label in (self.title,sub):label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.open_button=MotionButton(tr('Открыть ›'));self.open_button.setObjectName('kitSecondaryButton');self.open_button.clicked.connect(lambda:self.activated.emit());layout.addWidget(self.open_button)
    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:self.activated.emit()
        super().mousePressEvent(event)
    def keyPressEvent(self,event):
        if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter,Qt.Key.Key_Space):self.activated.emit();event.accept()
        else:super().keyPressEvent(event)


class PackCatalogue(QWidget):
    """Browse and activate project and system routes from a live library snapshot."""

    open_project = Signal(str)
    open_system = Signal(str)
    open_system_raw = Signal(str)
    create_system = Signal()
    edit_system = Signal(str)
    delete_system = Signal(str)
    merge_project = Signal(str)
    delete_project = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('libraryCatalogue')
        self.projects = {}
        self.systems = []
        self._systems_by_id = {}
        self._system_items = {}
        self._memberships = {}
        self._marker_issues = {}
        self._slices = (set(), set(), set(), set())
        self._slice_index = ALL
        self._system_id = ''
        self._selection_route = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.catalogue_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.catalogue_splitter.setObjectName('catalogueSplitter')
        self.catalogue_splitter.setChildrenCollapsible(False)
        self.catalogue_splitter.setHandleWidth(8)
        self.catalogue_splitter.addWidget(self._build_navigation())
        self.catalogue_splitter.addWidget(self._build_detail())
        self.catalogue_splitter.setCollapsible(0, False)
        self.catalogue_splitter.setStretchFactor(0, 0)
        self.catalogue_splitter.setStretchFactor(1, 1)
        self.catalogue_splitter.setSizes([244, 700])
        layout.addWidget(self.catalogue_splitter)
        self.slice_list.setCurrentRow(ALL)
        self.search.textChanged.connect(self._render)
        self.sort.currentIndexChanged.connect(self._render)
        self.environment_filter.currentIndexChanged.connect(self._render)
        self._render()

    def _build_navigation(self):
        """Create stable navigation items with counts and a scrollable system list."""
        panel = QFrame()
        panel.setObjectName('catalogueNavigation')
        panel.setMinimumWidth(240)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        for text, object_name in (('Срезы', 'catalogueSlices'), ('Системы (System Pack)', 'catalogueSystems')):
            label = QLabel(text)
            label.setObjectName('librarySection')
            layout.addWidget(label)
            view = QListWidget()
            view.setObjectName(object_name)
            view.setAccessibleName(text)
            view.setUniformItemSizes(True)
            view.setItemDelegate(NavigationDelegate(view))
            view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            layout.addWidget(view, int(object_name == 'catalogueSystems'))
            if object_name == 'catalogueSlices':
                self.slice_list = view
            else:
                self.system_list = view

        for row, label in enumerate(MODES):
            item = QListWidgetItem()
            _set_navigation_entry(item, label, 0, 'partial' if row == WARNINGS else 'secondary', translate=True)
            item.setSizeHint(QSize(0, 30))
            self.slice_list.addItem(item)
        self.slice_list.setFixedHeight(30 * len(MODES) + 2)
        self.slice_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.slice_list.currentRowChanged.connect(self._select_slice)
        self.system_list.currentItemChanged.connect(self._select_system)
        self.system_list.itemActivated.connect(lambda item: self.activate_system(item.data(ROLE)))
        self.system_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.system_list.customContextMenuRequested.connect(self._system_menu)
        self.create_button = MotionButton('+ Создать систему')
        self.create_button.setObjectName('primaryButton')
        self.create_button.clicked.connect(self.create_system.emit)
        layout.addWidget(self.create_button)
        return panel

    def _build_detail(self):
        """Put search, actions, and the expanding table in a single detail pane."""
        panel = transparent()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 0, 0, 0)
        layout.setSpacing(8)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.search = QLineEdit()
        self.search.setObjectName('librarySearch')
        self.search.setAccessibleName('Поиск проектов и систем')
        self.search.setPlaceholderText('Поиск…')
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip('Поиск проекта или системы')
        self.search.setMinimumWidth(76)
        self.search.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        toolbar.addWidget(self.search, 1)
        self.sort = QComboBox()
        self.sort.setObjectName('librarySort')
        self.sort.setAccessibleName('Сортировка проектов')
        self.sort.addItems(('По названию', 'По числу версий', 'По размеру', 'По дате выгрузки'))
        toolbar.addWidget(self.sort)
        self.environment_filter = QComboBox()
        self.environment_filter.setObjectName('librarySort')
        self.environment_filter.setAccessibleName('Среда проекта')
        for label, key in ENVIRONMENTS:
            self.environment_filter.addItem(label, key)
        toolbar.addWidget(self.environment_filter)
        self.count_label = QLabel()
        self.count_label.setObjectName('libraryTiny')
        toolbar.addWidget(self.count_label)
        self.project_actions = MotionButton('⋯')
        self.project_actions.setObjectName('catalogueProjectActions')
        self.project_actions.setAccessibleName('Действия с выбранным Project Pack')
        self.project_actions.setToolTip(self.project_actions.accessibleName())
        self.project_actions.setEnabled(False)
        self.project_actions.clicked.connect(self._project_action_menu)
        toolbar.addWidget(self.project_actions)
        layout.addLayout(toolbar)

        self.system_header = self._build_system_header()
        self.system_header.hide()
        layout.addWidget(self.system_header)
        self.empty_projects = QLabel('Проекты не найдены')
        self.empty_projects.setObjectName('libraryTiny')
        layout.addWidget(self.empty_projects)
        self.project_table = self._build_project_table()
        # Existing streaming consumers can keep reading the catalogue's scrollbar.
        self.scroll = self.project_table
        layout.addWidget(self.project_table, 1)
        return panel

    def _build_system_header(self):
        """Create one reusable context header for the current system scope."""
        header = QFrame()
        header.setObjectName('catalogueSystemHeader')
        layout = QHBoxLayout(header)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(6)
        captions = QVBoxLayout()
        captions.setSpacing(2)
        self.system_title = QLabel()
        self.system_title.setObjectName('catalogueSystemTitle')
        self.system_title.setTextFormat(Qt.TextFormat.PlainText)
        self.system_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        captions.addWidget(self.system_title)
        self.system_count = QLabel()
        self.system_count.setObjectName('libraryTiny')
        captions.addWidget(self.system_count)
        layout.addLayout(captions, 1)
        for label, action in (
            ('Открыть систему в RAW', self.open_system_raw.emit),
            ('Открыть систему', self.activate_system),
            ('Изменить', self.edit_system.emit),
            ('Удалить', self.delete_system.emit),
        ):
            button = MotionButton(label)
            button.setObjectName('catalogueSystemAction')
            button.clicked.connect(lambda checked=False, action=action: action(self._system_id))
            layout.addWidget(button)
        return header

    def _build_project_table(self):
        """Configure fixed row metrics and a pinned header so Qt only paints visible rows."""
        table = ProjectTable()
        table.setObjectName('libraryProjectTable')
        self.model = ProjectModel(self)
        table.setModel(self.model)
        table.setItemDelegate(ProjectDelegate(table))
        table.setShowGrid(False)
        table.setMouseTracking(True)
        table.setWordWrap(False)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.verticalHeader().hide()
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        table.verticalHeader().setDefaultSectionSize(42)

        header = table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setMinimumSectionSize(54)
        header.setFixedHeight(34)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        for column in (ProjectModel.PROJECT, ProjectModel.SYSTEMS):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)

        table.activated.connect(self._activate_project_index)
        table.selectionModel().currentChanged.connect(self._project_selected)
        table.selectionModel().selectionChanged.connect(self._update_project_actions)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._menu)
        return table

    def set_catalog(self, projects, systems):
        """Replace the in-memory snapshot while retaining the current scope and project route."""
        self.projects = {str(row['project_pack_id']): dict(row, project_pack_id=str(row['project_pack_id']))
                         for row in projects}
        rows = [dict(system, system_id=str(system['system_id']),
                     member_project_pack_ids=list(dict.fromkeys(map(str, system.get('member_project_pack_ids', ())))))
                for system in systems]
        if rows != self.systems:
            self.systems = rows
            self._systems_by_id = {row['system_id']: row for row in rows}
            self._populate_system_list()
        if self._system_id and self._system_id not in self._systems_by_id:
            self._system_id = ''
            self._selection_route = None
        if self._selection_route and self._selection_route[0] == 'project':
            if self._selection_route[1] not in self.projects:
                self._selection_route = ('system', self._system_id) if self._system_id else None

        memberships = {}
        for system in self._systems_by_id.values():
            for pid in system['member_project_pack_ids']:
                memberships.setdefault(pid, []).append(_name(system))
        self._memberships = {pid: ' · '.join(names) for pid, names in memberships.items()}
        self._marker_issues = {pid: count for pid, row in self.projects.items() if (count := _marker_issues(row))}
        all_projects = set(self.projects)
        in_systems = all_projects.intersection(memberships)
        warnings = set(self._marker_issues)
        warnings.update(pid for pid, row in self.projects.items() if completeness(row) == 'Частичная')
        self._slices = (all_projects, in_systems, all_projects - in_systems, warnings)
        for row, (label, project_ids) in enumerate(zip(MODES, self._slices)):
            _set_navigation_entry(self.slice_list.item(row), label, len(project_ids),
                                  'partial' if row == WARNINGS else 'secondary', translate=True)
        self._render()

    def _populate_system_list(self):
        """Rebuild the list only when system data changes, preserving its scroll offset."""
        view = self.system_list
        bar = view.verticalScrollBar()
        offset = bar.value()
        with QSignalBlocker(view):
            view.clear()
            self._system_items = {}
            for system in sorted(self.systems, key=lambda row: natural_key(_name(row))):
                sid = system['system_id']
                name = _name(system)
                count = len(system['member_project_pack_ids'])
                item = QListWidgetItem()
                _set_navigation_entry(item, name, count, 'ready')
                item.setSizeHint(QSize(0, 30))
                item.setData(ROLE, sid)
                item.setToolTip(_plain_tooltip(f'{name}\nПроектов: {count}'))
                view.addItem(item)
                self._system_items[sid] = item
            view.setCurrentItem(self._system_items.get(self._system_id))
        view.doItemsLayout()
        bar.setValue(offset)

    def _select_slice(self, row):
        if row >= 0:
            self._set_scope(row, '')

    def _select_system(self, item, previous):
        if item is not None:
            self._set_scope(self._slice_index, item.data(ROLE))

    def _set_scope(self, slice_index, sid):
        """Make the sidebar selections mutually exclusive and start the new scope at its top."""
        if (slice_index, sid) == (self._slice_index, self._system_id):
            return
        self._slice_index = slice_index
        self._system_id = sid
        self._selection_route = ('system', sid) if sid else None
        self._render()
        self.project_table.verticalScrollBar().setValue(0)

    def _update_navigation(self, name_matches, project_matches, query):
        """Show systems matching the query, keeping the active scope available while filtering."""
        with QSignalBlocker(self.slice_list), QSignalBlocker(self.system_list):
            self.slice_list.setCurrentRow(-1 if self._system_id else self._slice_index)
            if not self._system_id and self.system_list.currentItem() is not None:
                self.system_list.setCurrentItem(None)
            for sid, item in self._system_items.items():
                members = self._systems_by_id[sid]['member_project_pack_ids']
                visible = not query or sid == self._system_id or sid in name_matches or not project_matches.isdisjoint(members)
                item.setHidden(not visible)

        system = self._systems_by_id.get(self._system_id)
        if system is not None:
            name = _name(system)
            self.system_title.setText(name)
            self.system_title.setToolTip(_plain_tooltip(name))
            self.system_count.setText(tr(f"Проектов: {len(system['member_project_pack_ids'])}"))
        self.system_header.setVisible(system is not None)

    def _render(self):
        """Filter and sort the snapshot locally, then update the existing views in place."""
        query = self.search.text().strip().casefold()
        environment = self.environment_filter.currentData()
        scope = self._slices[self._slice_index]
        if self._system_id:
            scope = self._systems_by_id[self._system_id]['member_project_pack_ids']
        name_matches = set()
        project_matches = self.projects.keys()
        matching = project_matches
        if query:
            project_matches = {
                pid for pid, row in self.projects.items()
                if query in _name(row).casefold()
                or (row.get('tia_profile_label') and query in str(row.get('tia_profile_label')).casefold())
            }
            name_matches = {sid for sid, row in self._systems_by_id.items() if query in _name(row).casefold()}
            matching = project_matches.union(
                pid for sid in name_matches for pid in self._systems_by_id[sid]['member_project_pack_ids']
            ).intersection(self.projects)

        rows = [
            self.projects[pid] for pid in scope
            if pid in matching and (not environment or _environment_key(self.projects[pid].get('environment')) == environment)
        ]
        rows.sort(key=lambda row: (natural_key(_name(row)), row['project_pack_id']))
        sort_key = (None, _version_count, _size_sort_key, _export_date)[self.sort.currentIndex()]
        if sort_key is not None:
            rows.sort(key=sort_key, reverse=True)

        bar = self.project_table.verticalScrollBar()
        offset = bar.value()
        self._update_navigation(name_matches, project_matches, query)
        self._update_rows(rows)
        self.empty_projects.setVisible(not rows)
        self.count_label.setText(f'{len(rows)} / {len(self.projects)}')
        self.count_label.setToolTip(tr(f'Показано проектов: {len(rows)} из {len(self.projects)}'))
        self.count_label.setAccessibleName(self.count_label.toolTip())
        bar.setValue(offset)

    def _update_rows(self, rows):
        """Restore the selected project by ID even if a streamed row changed its position."""
        table = self.project_table
        selection = table.selectionModel()
        route = self._selection_route
        selected_pid = route[1] if route and route[0] == 'project' else None
        reset = self.model.set_rows(rows, self._memberships, self._marker_issues, self._system_id)
        if reset:
            table.doItemsLayout()
        selected_row = next((i for i, row in enumerate(rows) if row['project_pack_id'] == selected_pid), -1)
        if selected_row < 0:
            selection.clear()
        elif table.currentIndex().row() != selected_row or not selection.hasSelection():
            selection.setCurrentIndex(self.model.index(selected_row, 0),
                                      QItemSelectionModel.SelectionFlag.ClearAndSelect
                                      | QItemSelectionModel.SelectionFlag.Rows)
        self._selection_route = route
        self._update_project_actions()

    def selected_route(self):
        """Return the last project or system route, retaining it during temporary filters."""
        return self._selection_route

    def activate_system(self, sid):
        """Record and emit the requested canonical System Pack ID."""
        self._selection_route = ('system', sid)
        self.open_system.emit(sid)

    def activate_project(self, pid, system_id=''):
        """Record the optional system context and emit the canonical Project Pack ID."""
        self._selection_route = ('project', pid, system_id)
        self.open_project.emit(pid)

    def _activate_project_index(self, index):
        self.activate_project(index.data(ROLE)['project_pack_id'], self._system_id)

    def _project_selected(self, index, previous):
        if index.isValid():
            self._selection_route = index.data(ROUTE)

    def _update_project_actions(self):
        self.project_actions.setEnabled(self.project_table.selectionModel().hasSelection())

    def _build_context_menu(self, pid):
        """Build the same project actions for the table and the selected-row button."""
        menu = QMenu(self)
        system_id = self._system_id
        menu.addAction('Открыть Project Pack', lambda: self.activate_project(pid, system_id))
        menu.addAction('Объединить с другим Project Pack…', lambda: self.merge_project.emit(pid))
        menu.addSeparator()
        menu.addAction('Удалить Project Pack…', lambda: self.delete_project.emit(pid))
        return menu

    @staticmethod
    def _popup(menu, position):
        """Open a transient menu without blocking incoming library snapshots."""
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(position)

    def _menu(self, point):
        """Target the row under a context request, or the current row on a keyboard request."""
        table = self.project_table
        index = table.indexAt(point) if table.viewport().rect().contains(point) else table.currentIndex()
        if index.isValid():
            table.selectRow(index.row())
            self._popup(self._build_context_menu(index.data(ROLE)['project_pack_id']),
                        table.viewport().mapToGlobal(point))

    def _project_action_menu(self):
        index = self.project_table.currentIndex()
        if index.isValid():
            button = self.project_actions
            self._popup(self._build_context_menu(index.data(ROLE)['project_pack_id']),
                        button.mapToGlobal(QPoint(0, button.height())))

    def _system_menu(self, point):
        """Bind the system menu to the item whose context the user requested."""
        view = self.system_list
        item = view.itemAt(point) if view.viewport().rect().contains(point) else view.currentItem()
        if item is not None:
            view.setCurrentItem(item)
            sid = item.data(ROLE)
            menu = QMenu(self)
            menu.addAction('Открыть System Pack', lambda: self.activate_system(sid))
            menu.addAction('Изменить System Pack…', lambda: self.edit_system.emit(sid))
            menu.addSeparator()
            menu.addAction('Удалить System Pack…', lambda: self.delete_system.emit(sid))
            self._popup(menu, view.viewport().mapToGlobal(point))
