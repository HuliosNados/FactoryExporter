"""Read-only engineering tree backed by exported project records."""
import re
from collections import defaultdict
from pathlib import Path

from PySide6.QtCore import QEvent, QModelIndex, QSignalBlocker, QSortFilterProxyModel, Qt, QTimer, Signal, QSize
from PySide6.QtGui import QStandardItem, QStandardItemModel, QIcon, QPixmap, QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSplitter, QTreeView, QVBoxLayout, QWidget

from factory_desktop.i18n import tr
from factory_desktop.services.coordinator_jobs import classic_path_labels
from factory_desktop.services.raw_artifacts import block_title

from .raw_preview import RawPreview, prepare_artifact
from .hardware_presentation import hardware_projection
from .motion import MotionButton
from .tables import natural_key
from .theme import palette


NODE_ROLE = Qt.ItemDataRole.UserRole
BLOCK_ORDER = {kind: i for i, kind in enumerate(('OB', 'FB', 'FC', 'DB', 'SFB', 'SFC', 'UDT', 'VAT', 'SDB'))}
_BLOCK_KINDS = ('block', 'block_unavailable')
_TYPE_PATTERNS = {
    'Drive': re.compile(r'\b(?:drive\w*|sinamics\w*|inverter\w*|starter\w*|bico\w*|dcc\w*|инвертор\w*|привод\w*)\b', re.I),
    'HMI': re.compile(r'\b(?:hmi\w*|wincc\w*|screen\w*|panels?|экран\w*|панел\w*)\b', re.I),
    'HW': re.compile(r'\b(?:hw|hardware|networks?|subnet\w*|communication\w*|interfaces?|topology|modules?|racks?|'
                     r'аппарат\w*|сет[ьи]\w*|топологи\w*|интерфейс\w*|модул\w*|рейк\w*)\b', re.I),
    'PLC': re.compile(r'\b(?:plc\w*|cpu\w*|плк|controller\w*|контроллер\w*|program\w*|программ\w*|'
                      r'blocks?|блок\w*|(?:s?[of]b|s?fc|db|udt|vat|sdb)\s*\d*|symbols?|символ\w*)\b', re.I),
}


def _object_type(node, preview, inherited):
    """Classify a node from exported type, engineering labels, or its section.

    RAW leaves share the generic tree kind 'block'. Use that kind only as a
    Classic fallback after examining metadata, name and enclosing section.
    """
    kind = node['kind']
    if kind in ('machine', 'project'):
        return None
    metadata = {**(preview.get('metadata') or {}), **(node.get('metadata') or {})}
    native = ' '.join(str(metadata.get(key) or '') for key in ('tia_native_type', 'native_type', 'tia_role'))
    category = ' '.join(str(value or '') for value in (node.get('category'), preview.get('category'),
                                                     metadata.get('category'), metadata.get('kind'),
                                                     metadata.get('type')))
    labels = f"{node['name']} {preview.get('title', '')}"
    if kind == 'block_unavailable' or metadata.get('block_symbol'):
        labels = preview.get('name') or node['name']
    if kind in ('tia_section', 'tia_group'):
        labels += f" {node['id']}"
    typed = f"{category} {native} {kind if kind != 'block' else ''}".replace('_', ' ')
    labels = labels.replace('_', ' ')
    # Explicit HMI or PLC software types keep their domain even when a screen,
    # tag, or FB name contains the word "Drive" (e.g. "Drive_Status" on HMI).
    if metadata.get('winccflex_member') or kind=='hmi':
        return 'HMI'
    if _TYPE_PATTERNS['HMI'].search(typed) or (inherited == 'HMI' and kind != 'drive'):
        return 'HMI'
    if re.search(r'\bSW\.(?:Blocks|Tags|Types)\b', native, re.I):
        return 'PLC'
    # Keep STARTER drive subtrees (including TOPOLOGY.json and source XMLs) in Drive
    # instead of letting "TOPOLOGY" create a spurious HW filter chip.
    if kind == 'drive' or inherited == 'Drive' or metadata.get('starter_member') or node.get('drive_identity'):
        return 'Drive'
    # A drive can have a generic HW native type. HMI connections and tags
    # likewise belong to HMI even when their generic type mentions networking.
    for engineering_type in ('Drive', 'HMI'):
        if _TYPE_PATTERNS[engineering_type].search(f'{typed} {labels}'):
            return engineering_type
    # Hardware stations (e.g. "CPU 317 PN/DP") live under Hardware with racks
    # or topology; keep them in HW instead of letting "CPU"/"controller" move them to PLC.
    if (preview.get('racks') or preview.get('hardware_stations') or preview.get('topology')
            or (inherited == 'HW' and kind not in ('program', 'table', *_BLOCK_KINDS))):
        return 'HW'
    for hints in (typed, labels):
        for engineering_type in ('HW', 'PLC'):
            if _TYPE_PATTERNS[engineering_type].search(hints):
                return engineering_type
    if kind in _BLOCK_KINDS and not native.strip() and not metadata.get('tia_inventory_status'):
        return inherited or 'PLC'
    return inherited


class _RawFilterProxy(QSortFilterProxyModel):
    """Apply matches computed over the catalog, including unmaterialized rows."""

    def __init__(self, parent):
        super().__init__(parent)
        self._accepted = None
        self.branches = set()

    def set_matches(self, accepted, branches):
        """Publish matching keys and the parents whose placeholders remain."""
        self.beginFilterChange()
        self._accepted = accepted
        self.branches = branches
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, row, parent):
        if self._accepted is None:
            return True
        key = self.sourceModel().index(row, 0, parent).data(NODE_ROLE)
        return key in self._accepted if key is not None else parent.data(NODE_ROLE) in self.branches


def _machine_and_station(project):
    machine = project.get('machine') or ''
    if machine.casefold() in ('unknown', 'самостоятельный проект', 'локальный проект'):
        machine = ''
    from_path, station = classic_path_labels(project.get('path') or '')
    return machine or from_path, station

def _node(kind, identifier, name, *, children=None, fields=()):
    return {'kind': kind, 'id': identifier, 'name': name, 'children': children or [],
            'preview': {'title': name, 'fields': fields}}


def _program_order(node):
    if node['kind'] not in _BLOCK_KINDS:
        return (0, 0, 0, ())
    name = (node.get('preview') or {}).get('name') or node['name'].partition(' · ')[0]
    match = re.match(r'^([A-Z]+)\s*(\d+)', name.upper())
    if match:
        return (1, BLOCK_ORDER.get(match[1], len(BLOCK_ORDER)), int(match[2]), natural_key(name))
    return (1, len(BLOCK_ORDER), 0, natural_key(name))


def _fallback_nodes(records):
    controllers = {}
    for raw in records:
        metadata=raw.get('metadata') or {}
        owner = ('Файлы проекта без описи объектов' if metadata.get('tia_inventory_status')=='UNAVAILABLE' else
                 raw.get('owner') or raw.get('device') or 'Объекты проекта')
        controller = controllers.setdefault(owner, _node('controller', f'owner:{owner}', owner))
        software = raw.get('software_id')
        if software:
            programs = controller.setdefault('_programs', {})
            if software not in programs:
                label = (raw.get('metadata') or {}).get('program') or software
                programs[software] = _node('program', f'program:{owner}:{software}', label)
                controller['children'].append(programs[software])
            parent = programs[software]
        else:
            parent = controller
        parent['children'].append({'kind': 'block', 'id': raw['id'], 'name': block_title(raw), 'preview': raw})
    for owner,controller in controllers.items():
        count=sum(1 for _ in _artifact_raw_ids(controller['children']))
        controller['preview']['fields']=[('Объект',owner),('Сохранённых файлов',str(count))]
    return list(controllers.values())


def _artifact_raw_ids(nodes):
    for node in nodes:
        if node['kind'] == 'block' and (node.get('preview') or {}).get('id'):
            yield node['preview']['id']
        yield from _artifact_raw_ids(node.get('children', ()))


def _project_topology(children):
    for child in children:
        topology = child.get('preview', {}).get('topology')
        if topology and topology.get('nodes'):
            return topology
    return None



def _engineering_icon(node):
    """Small readable vector glyph shared by all TIA tree categories."""
    name=str(node.get('name') or '').casefold();kind=node.get('kind')
    pixmap=QPixmap(18,18);pixmap.fill(Qt.GlobalColor.transparent)
    painter=QPainter(pixmap);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen=QPen(QColor('#00AFA7'),1.45);painter.setPen(pen);painter.setBrush(QColor('#103C4540'))
    if kind in ('tia_section','tia_group'):
        if any(x in name for x in ('сети','интерфейс')):
            painter.drawEllipse(2,2,5,5);painter.drawEllipse(11,2,5,5);painter.drawEllipse(6,11,5,5)
            painter.drawLine(6,5,11,5);painter.drawLine(5,7,8,11);painter.drawLine(13,7,9,11)
        elif any(x in name for x in ('контроллер','аппарат','plc')):
            painter.drawRoundedRect(4,4,10,10,2,2);painter.drawRect(7,7,4,4)
            for v in (6,10):
                painter.drawLine(v,1,v,4);painter.drawLine(v,14,v,17)
        else:
            painter.drawRoundedRect(2,5,14,11,2,2)
            painter.drawLine(3,5,7,5);painter.drawLine(4,3,8,3)
    else:
        painter.drawRoundedRect(4,2,11,14,2,2)
        if kind in ('tia_tag','block'):
            for y in (7,10,13):painter.drawLine(7,y,12,y)
        else:painter.drawRect(7,6,5,5)
    painter.end()
    return QIcon(pixmap)


class _LazyTreeItem(QStandardItem):
    """Explicit Python child access keeps the legacy inspection API usable."""
    def __init__(self,text,browser,key):
        super().__init__(text);self.browser=browser;self.key=key
    def child(self,row,column=0):
        self.browser._ensure_children(self.key)
        return super().child(row,column)


class RawBrowser(QWidget):
    selection_changed = Signal()
    trace_signal_requested = Signal(str)

    def __init__(self, workspace, tasks, parent=None):
        super().__init__(parent)
        self.workspace = workspace
        self.tasks = tasks
        self._nodes = {}
        self._items = {}
        self._raw_ids = {}
        self._children = {}
        self._parents = {}
        self._search_text = {}
        self._types = {}
        self._loaded = set()
        self._scopes={};self._component_loader=None;self._component_tasks={};self._catalog_epoch=0;self._available_raws={}
        self._expanded = set()
        self._searching = False
        self._request = 0
        self._pending = None
        self._tab_request = 0
        self._suppress_default_tab = False
        self._starter_drive_keys = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._split_initialized = False
        tree_panel = QWidget()
        tree_panel.setObjectName('rawTreePane')
        tree_layout = QVBoxLayout(tree_panel)
        tree_layout.setContentsMargins(0, 0, 0, 0)
        tree_layout.setSpacing(6)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Поиск блока, тега, станции…')
        self.search.setClearButtonEnabled(True)
        tree_layout.addWidget(self.search)
        self._chip_strip = QWidget()
        chips = QHBoxLayout(self._chip_strip)
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setSpacing(5)
        self._chip_group = QButtonGroup(self)
        self.type_chips = {}
        for label in ('Все', 'PLC', 'HW', 'HMI', 'Drive'):
            chip = QPushButton(tr(label))
            chip.setObjectName('rawTypeChip')
            chip.setProperty('typeKey', label)
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setAccessibleName(f"{tr('Тип RAW')}: {tr(label)}")
            self._chip_group.addButton(chip)
            chips.addWidget(chip)
            self.type_chips[label] = chip
        self.type_chips['Все'].setChecked(True)
        chips.addStretch()
        tree_layout.addWidget(self._chip_strip)

        self.view = QTreeView()
        self.view.setObjectName('rawProjectTree')
        self.view.setUniformRowHeights(True)
        self.view.setAlternatingRowColors(True)
        self.view.setHeaderHidden(True)
        self.view.setIconSize(QSize(18,18))
        self.view.setIndentation(12)
        self.model = QStandardItemModel(self)
        self.proxy = _RawFilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self.view.setModel(self.proxy)
        tree_layout.addWidget(self.view, 1)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(6)
        self.count = QLabel()
        self.count.setObjectName('muted')
        self.count.setWordWrap(True)
        footer.addWidget(self.count, 1)
        self.trace_button = MotionButton('Проследить сигнал')
        self.trace_button.setObjectName('smallGhost')
        self.trace_button.setToolTip('Открыть сквозную навигацию для выбранного объекта')
        self.trace_button.setEnabled(False)
        self.trace_button.clicked.connect(self._emit_trace_signal)
        footer.addWidget(self.trace_button)
        tree_layout.addLayout(footer)
        self.preview = RawPreview()
        self.preview.node_activated.connect(self.select_node)
        self.preview.context_requested.connect(self._select_context_tab)
        self.preview.source_requested.connect(self._open_context_source)
        self._splitter.addWidget(tree_panel)
        self._splitter.addWidget(self.preview)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.setStretchFactor(1, 1)
        layout.addWidget(self._splitter, 1)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(35)
        self._preview_timer.timeout.connect(self._load_preview)
        self.search.textChanged.connect(self._filter)
        self._chip_group.buttonToggled.connect(self._type_toggled)
        self.view.expanded.connect(lambda index: self._remember(index, True))
        self.view.collapsed.connect(lambda index: self._remember(index, False))
        self.view.selectionModel().currentChanged.connect(self._select)
        self._empty_preview()

    def showEvent(self, event):
        """Allocate the tree once to the measured chips and keep user resizing afterward."""
        super().showEvent(event)
        if not self._split_initialized:
            self._split_initialized = True
            total = self._splitter.width()
            width = max(270, self._splitter.widget(0).minimumSizeHint().width())
            if total >= 692 and total - width < 476:
                width = max(216, total - 476)
            self._splitter.setSizes([width, max(0, total - width)])

    def resizeEvent(self, event):
        """Keep the preview header unclipped when the window shrinks toward 980px."""
        super().resizeEvent(event)
        if self._split_initialized:
            total = self._splitter.width()
            sizes = self._splitter.sizes()
            if len(sizes) == 2 and total >= 692 and sizes[1] < 476 and sizes[0] > 216:
                new_left = max(216, total - 476)
                self._splitter.setSizes([new_left, total - new_left])

    def _unavailable_color(self):
        dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        return QColor(palette('dark' if dark else 'light')['secondary'])

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, '_items'):
            color = self._unavailable_color()
            for key, item in self._items.items():
                if self._nodes[key]['kind'] == 'block_unavailable':
                    item.setForeground(color)

    def _empty_preview(self):
        self.preview.show_empty('Просмотр выгрузки', 'Выберите объект в дереве слева.')

    def _type_toggled(self, _button, checked):
        """Reapply filtering once the group's new type becomes active."""
        if checked:
            self._filter(self.search.text())

    def set_component_loader(self,loader):
        self.cancel_component_loads();self._component_loader=loader

    def cancel_component_loads(self):
        self._catalog_epoch+=1
        self._tab_request += 1
        for handle in self._component_tasks.values():
            if handle is not None and hasattr(handle,'cancel_event'):handle.cancel_event.set()
        self._component_tasks.clear()

    def _remember(self, index, expanded):
        identifier = index.data(NODE_ROLE)
        if expanded and identifier is not None:self._ensure_children(identifier)
        if self._searching:
            return
        identifier = index.data(NODE_ROLE)
        if identifier is not None:
            if expanded:
                self._expanded.add(identifier)
            else:
                self._expanded.discard(identifier)

    def _filter(self, query):
        """Apply type and text together, preserving the user's expansion state."""
        text = query.strip().casefold()
        self._searching = bool(text)
        checked_btn = self._chip_group.checkedButton()
        chip = (checked_btn.property('typeKey') or checked_btn.text()) if checked_btn is not None else 'Все'
        wanted = None if chip == 'Все' else chip
        with QSignalBlocker(self.view):
            if text and wanted in (None, 'PLC'):
                # Only request the pinned Programs inventory to resolve block
                # names that are not yet indexed. Source and tables stay lazy.
                for key, node in list(self._nodes.items()):
                    if node.get('lazy', {}).get('kind') == 'programs':
                        self._ensure_path(key)
                        self._request_component(key, preview_only=False)
            if text or wanted:
                accepted, branches = self._filter_matches(text, wanted)
                self.proxy.set_matches(accepted, branches)
                if text:
                    for key in self._nodes:
                        if key in accepted:
                            self._ensure_path(key)
            else:
                self.proxy.set_matches(None, set())
            self._restore_expansion()

    def _filter_matches(self, text, wanted):
        """Find matches and retain just the paths needed to reach them.

        A text hit on a parent also counts for its descendants, which still
        have to satisfy the type chip. Keep unresolved sections expandable
        when their inventory could contain an eligible object.
        """
        text_matches, accepted, branches = set(), set(), set()
        for key, node in self._nodes.items():
            if text and (self._parents[key] in text_matches or text in self._search_text[key]):
                text_matches.add(key)
            category = self._types[key]
            type_matches = wanted is None or category == wanted
            if wanted == 'Drive' and self._starter_drive_keys:
                type_matches = bool(node.get('drive_identity') or
                                    node.get('lazy_preview', {}).get('kind') == 'starter_do_passport')
            lazy = node.get('lazy')
            text_matches_row = not text or key in text_matches
            if lazy and (text_matches_row or (key, False) in self._component_tasks) and (
                    type_matches or category is None or
                    wanted == 'Drive' and not self._starter_drive_keys and lazy.get('kind') in ('hardware', 'networks')):
                accepted.add(key)
                branches.add(key)
            elif type_matches and text_matches_row:
                accepted.add(key)
        for key in reversed(self._nodes):
            parent = self._parents[key]
            if key in accepted and parent is not None:
                accepted.add(parent)
                branches.add(parent)
        return accepted, branches

    def _restore_expansion(self):
        self.view.collapseAll()
        if self._searching:
            # Leave unresolved branches collapsed so a click still requests
            # the component via the view's expanded signal.
            for key in self.proxy.branches:
                if key in self._items and self._children[key]:
                    self.view.expand(self.proxy.mapFromSource(self._items[key].index()))
        else:
            for identifier in tuple(self._expanded):
                self._ensure_path(identifier)
                item = self._items.get(identifier)
                if item is not None and self.proxy.mapFromSource(item.index()).isValid():
                    self._ensure_children(identifier)
                    self.view.expand(self.proxy.mapFromSource(item.index()))

    def _update_type_chips(self):
        """Show only engineering categories available in the loaded tree."""
        present = {category for category in self._types.values() if category}
        for label, button in self.type_chips.items():
            button.setVisible(label == 'Все' or label in present)
        with QSignalBlocker(self._chip_group):
            checked_btn = self._chip_group.checkedButton()
            checked_key = (checked_btn.property('typeKey') or checked_btn.text()) if checked_btn is not None else None
            if checked_btn is None or (checked_key not in present or len(present) <= 1):
                self.type_chips['Все'].setChecked(True)
        self._chip_strip.setVisible(len(present) > 1)

    def set_catalog(self, projects, records, artifacts=None, *, pack_display_name=None, system=False):
        self.cancel_component_loads();self._available_raws={r['id']:r for r in records}
        self._system_catalog = system
        artifacts = artifacts or {}
        saved = self.view.currentIndex().data(NODE_ROLE)
        scroll = self.view.verticalScrollBar().value()
        selected_raw = self.selected_raw()
        selected_raw_id = selected_raw.get('id')
        selected_winccflex_member = (selected_raw.get('metadata') or {}).get('winccflex_member')
        saved_node = self._nodes.get(saved) if saved else None
        saved_pack_id = (saved_node or {}).get('project_pack_id')
        saved_hmi_suffix = None
        if saved_node and saved_node.get('kind') == 'hmi' and ':' in str(saved_node.get('id') or ''):
            saved_hmi_suffix = str(saved_node['id']).split(':', 1)[1]
        by_project = defaultdict(list)
        for raw in records:
            by_project[raw.get('project_id')].append(raw)
        project_ids = {p['id'] for p in projects}
        projects = list(projects) + [
            {'id': key, 'name': rows[0].get('project_name') or 'Проект без названия'}
            for key, rows in by_project.items() if key not in project_ids
        ]
        roots, machines = [], {}
        flatten = len(projects) == 1 and (bool(pack_display_name) or system)
        project_count = 0
        for project in sorted(projects, key=lambda p: natural_key(p['name'])):
            key = project['id']
            raw_rows = by_project.get(key, [])
            children = list(artifacts.get(key, ()))
            if project.get('format') == 'TIA_PORTAL':
                from factory_desktop.services.tia_smart import project_tree
                children = project_tree(raw_rows)
            if children:
                represented = set(_artifact_raw_ids(children))
                extra = [raw for raw in raw_rows if raw['id'] not in represented]
                if extra:
                    children.append(_node('group', 'retained-files', 'Файлы из сохранённой выгрузки',
                                          children=_fallback_nodes(extra)))
            else:
                children = _fallback_nodes(raw_rows)
            if not children:
                continue
            project_count += 1
            machine, station = _machine_and_station(project)
            display_name = pack_display_name if pack_display_name and len(projects)==1 else project['name']
            has_station = bool(station and re.search(r'(?:^|[·\s])(?:НС|NS)\s*' + re.escape(station[2:]) + r'(?!\d)', display_name.upper()))
            name = f'{station} · {display_name}' if station and not has_station else display_name
            fields = [('Проект', project['name']), ('Машина', machine),
                      ('Формат', project.get('format')), ('Исходный путь', project.get('path')),
                      ('Дата выгрузки', next((r['acquired'] for r in raw_rows if r.get('acquired')), None)),
                      ('Файлов в каталоге', str(len(raw_rows)))]
            project_node = _node('project', key, name, children=children,
                                 fields=[(label, value) for label, value in fields if value])
            project_node['project_pack_id'] = project.get('project_pack_id', key)
            if flatten:
                roots.extend(dict(child, project_pack_id=project_node['project_pack_id']) for child in children)
                continue
            topology = _project_topology(children)
            if topology:
                project_node['preview']['topology'] = topology
            elif project.get('format') == 'STEP7_CLASSIC':
                project_node['preview']['message'] = 'В сохранённой выгрузке нет данных для схемы сети.'
            if project.get('_raw_deferred'):
                if project.get('format') == 'WINCC_FLEXIBLE':
                    project_node['preview'].update(children[0]['preview'])
                elif project.get('format') == 'STARTER':
                    project_node['preview']['fields'] = [
                        (label, value) for label, value in project_node['preview']['fields']
                        if label != 'Файлов в каталоге'
                    ]
                    project_node['preview']['fields'].extend(project.get('_starter_overview_fields') or ())
                    if project.get('_starter_overview_columns'):
                        project_node['preview']['columns'] = project.get('_starter_overview_columns')
                        project_node['preview']['rows'] = project.get('_starter_overview_rows') or []
                    project_node['preview']['message'] = (
                        'Паспорт выгрузки Siemens STARTER. Выберите привод в дереве слева для просмотра '
                        'паспорта железа, двигателя, клемм I/O и экспертного списка.'
                    )
                else:
                    project_node['lazy_preview']={'kind':'network_overview'}
                    project_node['preview'].pop('message',None)
                    project_node['preview']['fields']=[(label,value) for label,value in project_node['preview']['fields'] if label!='Файлов в каталоге']
                    project_node['preview']['fields'].append(('Выгружено блоков по квитанции',str(project.get('raw_count',0))))
            if system:
                role = {'WINCC_FLEXIBLE':'WinCC flexible 2008', 'STARTER': 'Приводы STARTER', 'STEP7_CLASSIC': 'Контроллер PLC',
                        'TIA_PORTAL': 'TIA Portal'}.get(project.get('format'))
                project_node['name'] = f'{role} · {display_name}' if role else display_name
                project_node['preview']['title'] = project_node['name']
                roots.append(project_node)
            elif machine:
                if machine not in machines:
                    machines[machine] = _node('machine', machine, machine, fields=[('Машина', machine)])
                    roots.append(machines[machine])
                machines[machine]['children'].append(project_node)
                if project.get('_raw_deferred') and project.get('format') not in ('STARTER','WINCC_FLEXIBLE'):
                    machines[machine]['lazy_preview'] = {'kind': 'network_overview'}
            else:
                roots.append(project_node)

        for machine_node in machines.values():
            groups = []
            starter_children = [
                pn for pn in machine_node['children']
                if pn['preview'].get('columns') and not pn['preview'].get('topology')
            ]
            if starter_children and len(starter_children) == len(machine_node['children']):
                if len(starter_children) == 1:
                    child_preview = starter_children[0]['preview']
                    machine_node['preview']['fields'] = list(child_preview.get('fields') or ())
                    machine_node['preview']['columns'] = child_preview['columns']
                    machine_node['preview']['rows'] = child_preview.get('rows') or []
                    if child_preview.get('message'):
                        machine_node['preview']['message'] = child_preview['message']
            else:
                for project_node in machine_node['children']:
                    topology = project_node['preview'].get('topology') or {}
                    groups.append(dict(topology, title=project_node['name']))
                machine_node['preview']['topology'] = {'groups': groups}

        self._project_count = project_count
        self.count.setText(tr(f'Проектов: {project_count} · файлов загружено: {len(records):,}') if any(p.get('_raw_deferred') for p in projects) else tr(f'Проектов: {project_count} · файлов: {len(records):,}'))
        with QSignalBlocker(self.view), QSignalBlocker(self.view.selectionModel()):
            self.model.clear()
            self._items.clear()
            self._nodes.clear()
            self._raw_ids.clear()
            self._children.clear();self._parents.clear();self._search_text.clear();self._types.clear();self._loaded.clear()
            self._scopes.clear()
            self._starter_drive_keys.clear()
            for node in roots if flatten else sorted(roots, key=lambda row: natural_key(row['name'])):
                self._append(self.model.invisibleRootItem(), node, ())
            self._update_type_chips()
            self._expanded.intersection_update(self._nodes)
            self._filter(self.search.text())
            if saved not in self._nodes and selected_raw_id:
                saved = self._raw_ids.get(selected_raw_id)
            if saved not in self._nodes and selected_winccflex_member:
                # WinCC flexible node IDs include version UUID; match by stable member path on version switch.
                candidates = [
                    k for k, n in self._nodes.items()
                    if ((n.get('preview') or {}).get('metadata') or {}).get('winccflex_member') == selected_winccflex_member
                ]
                saved = next((k for k in candidates if self._nodes[k].get('project_pack_id') == saved_pack_id),
                             candidates[0] if len(candidates) == 1 else None)
            if saved not in self._nodes and saved_hmi_suffix is not None:
                # Preserve WinCC flexible branch nodes (panel/alarms/screens/scripts) across version switches.
                candidates = [
                    k for k, n in self._nodes.items()
                    if n.get('kind') == 'hmi' and ':' in str(n.get('id') or '')
                    and str(n['id']).split(':', 1)[1] == saved_hmi_suffix
                ]
                saved = next((k for k in candidates if self._nodes[k].get('project_pack_id') == saved_pack_id),
                             candidates[0] if len(candidates) == 1 else None)
            if saved in self._nodes:
                self._ensure_path(saved)
                index = self.proxy.mapFromSource(self._items[saved].index())
                self._expand_ancestors(index)
                self.view.setCurrentIndex(index)
        if (flatten or system) and not self.view.currentIndex().isValid() and self.proxy.rowCount():
            with QSignalBlocker(self.view.selectionModel()):
                self.view.setCurrentIndex(self.proxy.index(0, 0))
        self.view.verticalScrollBar().setValue(scroll)
        self._select(self.view.currentIndex(), QModelIndex())
        if not project_count:
            self.preview.show_empty('Просмотр выгрузки', 'Нет результатов выгрузки для просмотра.')

    def _append(self, parent, node, scope):
        key=self._index_node(node,scope,None)
        self._create_item(parent,key)

    def _index_node(self,node,scope,parent_key):
        identifier=scope+((node['kind'],node['id']),);key=repr(identifier)
        self._scopes[key]=identifier
        preview=node.get('preview') or {}
        if preview.get('topology') and not preview['topology'].get('title') and not preview['topology'].get('groups'):
            ancestor=parent_key
            while ancestor is not None:
                parent_node=self._nodes[ancestor]
                if parent_node.get('kind')=='project':
                    preview=dict(preview,topology=dict(preview['topology'],title=parent_node['name']));break
                ancestor=self._parents.get(ancestor)
        self._nodes[key]={name:value for name,value in node.items() if name not in ('children','_programs')}
        self._nodes[key]['preview']=preview
        project_id = node.get('project_pack_id') or self._nodes.get(parent_key, {}).get('project_pack_id')
        if project_id:
            self._nodes[key]['project_pack_id'] = project_id
        if node.get('drive_identity'):
            self._starter_drive_keys.append(key)
        self._parents[key]=parent_key
        metadata = preview.get('metadata') or {}
        self._search_text[key] = ' '.join(str(value or '') for value in (
            node['name'], preview.get('name'), metadata.get('block_symbol'),
            preview.get('path'), preview.get('sha256'), preview.get('object_id'),
            ' '.join(preview.get('chips') or ()),
        )).casefold()
        if node['kind']=='block' and preview.get('id'):self._raw_ids[preview['id']]=key
        children=node.get('children',())
        self._nodes[key]['preview'],children=hardware_projection(node,children,preview)
        self._types[key] = _object_type(node, self._nodes[key]['preview'], self._types.get(parent_key))
        if node['kind']=='program' and children:
            # Describe only the blocks present in this loaded inventory. Do not
            # claim a complete export for a deferred or partial RAW version.
            count=sum(1 for child in children if child.get('kind') in _BLOCK_KINDS)
            if count:
                details=dict(self._nodes[key]['preview'])
                fields=list(details.get('fields') or ())
                fields.append(('Блоков в доступной описи',str(count)))
                details['fields']=fields
                self._nodes[key]['preview']=details
        if self._nodes[key]['preview'].get('racks'):
            self._search_text[key]+=' '+ ' '.join(str(m.get('name','')) for r in self._nodes[key]['preview']['racks'] for m in r.get('children',())).casefold()
        if node['kind']=='program':children=sorted(children,key=_program_order)
        self._children[key]=[self._index_node(child,identifier,key) for child in children]
        return key

    def _create_item(self,parent,key):
        node=self._nodes[key];preview=node.get('preview') or {}
        display_name = tr(str(node['name']))
        item=_LazyTreeItem(display_name,self,key);item.setEditable(False)
        item.setData(key,NODE_ROLE)
        metadata = preview.get('metadata') or {}
        if node.get('kind','').startswith('tia_') or node.get('kind')=='block' and metadata.get('tia_native_type'):
            item.setIcon(_engineering_icon(node))
        if node['kind'] == 'block_unavailable':
            item.setForeground(self._unavailable_color())
        context = ' · '.join(tr(str(c)) for c in (preview.get('chips') or ()))
        item.setToolTip(tr(str(metadata.get('source_reason') or preview.get('path') or
                            (' · '.join(filter(None, (display_name, context)))))))
        self._items[key]=item;parent.appendRow(item)
        if self._children[key] or node.get('lazy'):
            placeholder=QStandardItem(tr('Загрузка…') if node.get('lazy') else '')
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            if node.get('lazy'):
                font=placeholder.font();font.setItalic(True);placeholder.setFont(font)
            item.appendRow(placeholder)
        else:self._loaded.add(key)
        return item

    def _ensure_path(self,key):
        if key not in self._nodes or key in self._items:return
        parent=self._parents.get(key)
        if parent is not None:
            self._ensure_path(parent);self._ensure_children(parent)

    def _ensure_children(self,key):
        if key not in self._nodes or key in self._loaded:return
        self._ensure_path(key);item=self._items.get(key)
        if item is None:return
        if self._nodes[key].get('lazy'):
            self._request_component(key,preview_only=False);return
        self._loaded.add(key)
        item.removeRows(0,item.rowCount())
        for child in self._children[key]:self._create_item(item,child)

    def _request_component(self,key,*,preview_only):
        request=(key,preview_only)
        if request in self._component_tasks:return
        node=self._nodes[key];spec=dict(node.get('lazy_preview') if preview_only else node['lazy'])
        if spec.get('kind')=='tia_xml_members' and not preview_only:
            from factory_desktop.services.tia_smart import load_children
            loader=lambda request:load_children(request['raw'],self.workspace)
        else:
            loader=self._component_loader
            if loader is None:return
            if node.get('project_pack_id'):
                spec['project_pack_id'] = node['project_pack_id']
        epoch=self._catalog_epoch
        # _LazyTreeItem.child() requests a load, so read the existing item directly.
        item=self._items.get(key)
        placeholder=QStandardItem.child(item,0) if item is not None and not preview_only else None
        if placeholder is not None:
            placeholder.setText(tr('Загрузка…'));placeholder.setToolTip('')
        # Reserve before dispatch, including synchronous test task runners.
        self._component_tasks[request]=None
        def ready(result):
            if epoch!=self._catalog_epoch or key not in self._nodes:return
            self._component_tasks.pop(request,None);node=self._nodes[key]
            if result.get('preview'):node['preview']={**node.get('preview',{}),**result['preview']}
            if not preview_only:
                node.pop('lazy',None)
                node['preview'],children=hardware_projection(node,result.get('children',()),node.get('preview') or {})
                self._children[key]=[self._index_node(child,self._scopes[key],key) for child in children]
                self._loaded.discard(key);self._ensure_children(key)
                self._update_type_chips()
                self._available_raws.update((raw['id'],raw) for raw in result.get('raws',()))
                self.count.setText(tr(f'Проектов: {self._project_count} · файлов загружено: {len(self._available_raws):,}'))
                if self._searching or not self.type_chips['Все'].isChecked():
                    self._filter(self.search.text())
            if self.view.currentIndex().data(NODE_ROLE)==key and node.get('kind')!='block':self._show_node(node)
        def failed(error):
            if epoch!=self._catalog_epoch:return
            self._component_tasks.pop(request,None)
            details=str(error).strip().splitlines()
            message=details[-1] if details else ''
            item=self._items.get(key)
            placeholder=QStandardItem.child(item,0) if item is not None and not preview_only else None
            if placeholder is not None:
                placeholder.setText(tr('Не удалось загрузить'));placeholder.setToolTip(message)
            if self.view.currentIndex().data(NODE_ROLE)==key:
                self.preview.show_message(node['name'],tr('Не удалось прочитать раздел.')+' '+message)
        handle=self.tasks.start(lambda:loader(spec),ready,failed)
        if request in self._component_tasks:self._component_tasks[request]=handle

    def selected_raw(self):
        node = self._nodes.get(self.view.currentIndex().data(NODE_ROLE), {})
        if node.get('kind') == 'block':
            return node.get('preview') or {}
        return node.get('source_raw') or {}

    def select_raw(self, identifier):
        self._ensure_path(self._raw_ids.get(identifier))
        item = self._items.get(self._raw_ids.get(identifier))
        if item is None:
            return False
        index = self.proxy.mapFromSource(item.index())
        if not index.isValid():
            return False
        self._expand_ancestors(index)
        self.view.setCurrentIndex(index)
        self.view.scrollTo(index)
        return True

    def focus_highlight(self, needle='', *, line_no=0):
        """Highlight a target line or matching row in the active preview once loaded."""
        self.preview.focus_highlight(needle, line_no=line_no)

    def select_native_target(self, jump):
        """Locate and select the real native engineering node for a signal-trace jump."""
        if not isinstance(jump, dict):
            return False
        highlight = str(jump.get('highlight') or '').strip()
        line_no = int(jump.get('line_no') or 0)
        member = str(jump.get('member') or '').replace('\\', '/')
        member_low = member.casefold()
        fname_low = Path(member).name.casefold() if member else ''
        sha = str(jump.get('raw_sha256') or '').strip()
        obj_name = str(jump.get('object_name') or '').strip()
        drive_do = str(jump.get('drive_do') or '').strip()
        drive_device = str(jump.get('drive_device') or '').strip()
        drive_tab = str(jump.get('drive_tab') or '').strip()

        def _select_key(key):
            if key is None or key not in self._nodes:
                return False
            self._ensure_path(key)
            item = self._items.get(key)
            if item is None:
                return False
            index = self.proxy.mapFromSource(item.index())
            if not index.isValid():
                self.type_chips['Все'].setChecked(True)
                self.search.clear()
                index = self.proxy.mapFromSource(item.index())
            if not index.isValid():
                return False
            self._expand_ancestors(index)
            self.view.setCurrentIndex(index)
            self.view.scrollTo(index)
            return True

        # 1. Native STARTER Drive Object tab jump (BICO / Expert list)
        if drive_do:
            want_kind = {'bico': 'starter_do_bico', 'expert': 'starter_do_expert'}.get(drive_tab, '')
            do_key = None
            for key, node in self._nodes.items():
                tabs = node.get('tabs') or ()
                if not tabs:
                    continue
                specs = [spec for _, spec in tabs if isinstance(spec, dict)]
                if any(
                    str(sp.get('do') or '').casefold() == drive_do.casefold()
                    and (not drive_device or str(sp.get('device') or '').casefold() == drive_device.casefold())
                    for sp in specs
                ):
                    do_key = key
                    break
            if do_key is not None:
                node = self._nodes[do_key]
                tabs = node.get('tabs') or ()
                tab_idx = next(
                    (i for i, (_, sp) in enumerate(tabs) if isinstance(sp, dict) and sp.get('kind') == want_kind),
                    0,
                )
                self._suppress_default_tab = tab_idx > 0
                try:
                    ok = _select_key(do_key)
                finally:
                    self._suppress_default_tab = False
                if ok:
                    if tab_idx > 0:
                        self._select_context_tab(tab_idx)
                    if highlight or line_no:
                        self.preview.focus_highlight(highlight, line_no=line_no)
                    return True

        # 2. Classic stored symbol table (stored_symbols/<id>/SYMBOLS.csv -> native table node)
        m_sym = re.search(r'stored_symbols/([0-9]{1,10})/symbols\.csv$', member_low)
        if m_sym:
            table_id = m_sym.group(1)
            for key, node in self._nodes.items():
                lp = node.get('lazy_preview') or {}
                if lp.get('kind') == 'stored_symbol' and str(lp.get('table_id') or '') == table_id:
                    ok = _select_key(key)
                    if ok and (highlight or line_no):
                        self.preview.focus_highlight(highlight, line_no=line_no)
                    return ok

        # 3. Classic hardware / network JSON -> native Hardware root node
        if fname_low == 'step7_hardware_network.json':
            for key, node in self._nodes.items():
                if node.get('kind') in ('hardware', 'station', 'controller'):
                    ok = _select_key(key)
                    if ok and (highlight or line_no):
                        self.preview.focus_highlight(highlight, line_no=line_no)
                    return ok

        # 4. Native WinCC flexible leaf matched by winccflex_member
        if member_low:
            flex_rel = member_low.split('winccflex/', 1)[-1] if 'winccflex/' in member_low else member_low
            if '/panels/' in flex_rel:
                flex_rel = 'panels/' + flex_rel.split('/panels/', 1)[1]
            for key, node in self._nodes.items():
                meta = ((node.get('preview') or {}).get('metadata') or {})
                wm = str(meta.get('winccflex_member') or '').replace('\\', '/').casefold()
                if wm and (wm == flex_rel or flex_rel.endswith('/' + wm) or wm.endswith('/' + fname_low) and fname_low in flex_rel):
                    ok = _select_key(key)
                    if ok and (highlight or line_no):
                        self.preview.focus_highlight(highlight, line_no=line_no)
                    return ok

        # 5. Native block/artifact leaf matched by SHA-256 + filename (skipping 'retained-files' fallback!)
        def _is_retained(k):
            cur = self._parents.get(k)
            while cur is not None:
                if (self._nodes.get(cur) or {}).get('id') == 'retained-files':
                    return True
                cur = self._parents.get(cur)
            return False

        candidates = []
        for key, node in self._nodes.items():
            if node.get('kind') != 'block':
                continue
            prev = node.get('preview') or {}
            p_sha = str(prev.get('sha256') or '')
            p_path = str(prev.get('path') or '').replace('\\', '/').casefold()
            p_name = str(prev.get('name') or node.get('name') or '').casefold()
            p_fname = Path(p_path).name if p_path else ''
            score = 0
            if sha and p_sha == sha:
                score += 10
            if fname_low and p_fname == fname_low:
                score += 6
            elif obj_name and (p_name == obj_name.casefold() or p_name.startswith(obj_name.casefold() + ' ·')):
                score += 5
            if score >= 10 or (score >= 5 and not sha):
                candidates.append((0 if not _is_retained(key) else 1, -score, key))
        if candidates:
            candidates.sort()
            best_key = candidates[0][2]
            ok = _select_key(best_key)
            if ok and (highlight or line_no):
                self.preview.focus_highlight(highlight, line_no=line_no)
            return ok
        return False

    def select_node(self, node):
        """Follow a preview link to the original tree node in its owning project."""
        current = self._nodes.get(self.view.currentIndex().data(NODE_ROLE), {})
        route = node.get('project_pack_id') or current.get('project_pack_id')
        matches = [(key, value) for key, value in self._nodes.items()
                   if value.get('id') == node.get('id') and value.get('kind') == node.get('kind')]
        key = next((key for key, value in matches if value.get('project_pack_id') == route),
                   matches[0][0] if len(matches) == 1 else None)
        if key is None:
            return False
        self._ensure_path(key)
        index = self.proxy.mapFromSource(self._items[key].index())
        if not index.isValid():
            self.type_chips['Все'].setChecked(True)
            self.search.clear()
            index = self.proxy.mapFromSource(self._items[key].index())
        if not index.isValid():
            return False
        self._expand_ancestors(index)
        self.view.setCurrentIndex(index)
        self.view.scrollTo(index)
        return True

    def _show_node(self, node):
        """Render a node using the current system's links and classification."""
        preview = node.get('preview') or {}
        topology = preview.get('topology')
        if topology and self._system_catalog and self._starter_drive_keys:
            preview = dict(preview, topology=self._link_network_drives(topology))
        context = {'PLC': 'plc', 'HMI': 'plc', 'HW': 'hardware', 'Drive': 'drive'}
        category = self._types.get(self.view.currentIndex().data(NODE_ROLE))
        self.preview.show_node(dict(node, preview=preview, search_context=context.get(category)))

    def _link_network_drives(self, topology):
        """Link exact, unique device names within the active System Pack.

        Bus addresses alone are insufficient because independent buses may reuse them.
        Preserve the cached network model and attach session-specific navigation targets.
        """
        by_name = defaultdict(list)
        for key in self._starter_drive_keys:
            identity = self._nodes[key]['drive_identity']
            by_name[' '.join(identity['name'].casefold().split())].append(key)

        def link_group(group):
            """Add routes only to recorded bus members with a unique STARTER name."""
            relations = group.get('edge_kinds', ())
            members = {edge[1] for index, edge in enumerate(group.get('edges', ()))
                       if len(edge) == 2 and (index >= len(relations) or relations[index] == 'membership')}

            def link(device):
                keys = by_name.get(' '.join(device.get('label', '').casefold().split()), ())
                role = device.get('role') or device.get('kind')
                if device['id'] not in members or role not in ('device', 'slave') or len(keys) != 1:
                    return device
                key, = keys
                controller = next((child for child in self._children[key]
                                   if self._nodes[child]['name'].casefold() == 'control_unit'), key)
                target = self._nodes[controller]
                return dict(device, passport_target={field: target[field] for field in
                                                      ('id', 'kind', 'project_pack_id')})

            return dict(group, nodes=[link(device) for device in group.get('nodes', ())])

        if 'groups' in topology:
            return dict(topology, groups=[link_group(group) for group in topology['groups']])
        return link_group(topology)

    def _select_context_tab(self, index):
        """Load a DO tab through its owning pack, ignoring results after navigation."""
        key = self.view.currentIndex().data(NODE_ROLE)
        node = self._nodes.get(key)
        tabs = node.get('tabs') if node else None
        if not tabs or not 0 <= index < len(tabs) or self._component_loader is None:
            return
        loader = self._component_loader
        spec = dict(tabs[index][1], project_pack_id=node.get('project_pack_id'))
        self._load_context(node, index, lambda: loader(spec)['preview'])

    def _open_context_source(self):
        """Open the verified original for a passport using the existing RAW reader."""
        node = self._nodes.get(self.view.currentIndex().data(NODE_ROLE))
        if node and node.get('source_raw'):
            self._load_context(node, -1, lambda: prepare_artifact(node['source_raw'], workspace=self.workspace))

    def _load_context(self, node, index, read):
        """Keep the original object heading and tabs visible while a view loads."""
        self._tab_request += 1
        request = self._tab_request
        base = node.get('preview') or {}
        heading = base.get('title') or node['name']
        context = dict(node, active_tab=index, tab_counts=base.get('tab_counts'),
                       preview={'title': heading, 'chips': base.get('chips')})
        self._show_node(dict(context, loading=True))

        def ready(result):
            if request != self._tab_request:
                return
            if index < 0:
                self._show_node(dict(context, prepared_source=result))
            else:
                payload = dict(result, title=heading, chips=result.get('chips') or base.get('chips'))
                if index == 0:
                    node['preview'] = payload
                    context['tab_counts'] = payload.get('tab_counts')
                self._show_node(dict(context, preview=payload))

        def failed(error):
            if request == self._tab_request:
                details = str(error).strip().splitlines()
                self._show_node(dict(context, preview=dict(
                    context['preview'], message='Не удалось прочитать раздел. ' + (details[-1] if details else ''))))

        self.tasks.start(read, ready, failed)

    def select_parent(self):
        parent=self.view.currentIndex().parent()
        if not parent.isValid():return False
        self.view.setCurrentIndex(parent);self.view.scrollTo(parent);return True

    def _expand_ancestors(self, index):
        ancestor = index.parent()
        while ancestor.isValid():
            self.view.expand(ancestor)
            self._remember(ancestor, True)
            ancestor = ancestor.parent()
    def _selected_trace_query(self, *, use_preview=True):
        # During tree changes the preview may still belong to the previous node.
        if use_preview and self.preview.loading.isHidden():
            from coordinator.signal_trace import normalize_siemens_addr, normalize_drive_param
            editor = self.preview._source_editor
            if editor is not None and editor.isVisibleTo(self.preview):
                cursor = editor.textCursor()
                if not cursor.hasSelection() and cursor.position() > 0:
                    line = cursor.block().text()
                    pos = cursor.positionInBlock()
                    for match in re.finditer(r'[%#]?[\w]+(?:\.[\w]+)*(?:\[\d+\])?', line):
                        if match.start() <= pos <= match.end():
                            return match.group().lstrip('#')
                selection = cursor.selectedText().strip().strip('"')
                if selection and len(selection) <= 256 and '\u2029' not in selection:
                    return selection
            table = self.preview._table
            if table.isVisibleTo(self.preview) and table.selectionModel() is not None:
                rows = table.selectionModel().selectedIndexes()
                if rows:
                    values = [str(idx.data() or '').strip() for idx in rows if idx.row() == rows[0].row()]
                    for value in values:
                        if normalize_siemens_addr(value) or normalize_drive_param(value):
                            return value
                    if values and values[0] and not values[0].isdigit():
                        return values[0]

        node = self._nodes.get(self.view.currentIndex().data(NODE_ROLE))
        if not node or node.get('kind') in ('machine', 'project', 'hardware', 'networks', 'programs', 'tia_section', 'tia_group'):
            return ''
        preview = node.get('preview') or {}
        meta = preview.get('metadata') or {}
        for candidate in (meta.get('block_symbol'), preview.get('block_name'), node.get('name')):
            text = str(candidate or '').strip()
            if not text:
                continue
            cleaned = re.split(r'\s*·\s*', text, maxsplit=1)[0].strip()
            if cleaned and len(cleaned) >= 2:
                return cleaned
        return ''

    def _emit_trace_signal(self):
        query = self._selected_trace_query()
        if query:
            self.trace_signal_requested.emit(query)

    def _select(self, index, _previous):
        self._request += 1
        self._tab_request += 1
        self._preview_timer.stop()
        self._pending = None
        node = self._nodes.get(index.data(NODE_ROLE))
        self.trace_button.setEnabled(bool(self._selected_trace_query(use_preview=False)))
        self.selection_changed.emit()
        if node is None:
            self._empty_preview()
        elif node.get('tabs'):
            if not self._suppress_default_tab:
                self._select_context_tab(0)
        elif node.get('lazy_preview'):
            self.preview.set_loading(node['name']);self._request_component(index.data(NODE_ROLE),preview_only=True)
        elif node.get('lazy') and node['kind']!='block':
            self.preview.set_loading(node['name']);self._ensure_children(index.data(NODE_ROLE))
        elif node['kind'] != 'block':
            self._show_node(node)
        else:
            raw = node.get('preview') or {}
            if not raw.get('path'):
                self.preview.show_file_summary(node['name'], raw)
                return
            self.preview.set_loading(node['name'], raw=raw)
            self._pending = (self._request, raw)
            self._preview_timer.start()

    def _load_preview(self):
        if self._pending is None:
            return
        sequence, raw = self._pending
        self._pending = None

        def ready(prepared):
            if sequence == self._request:
                self.preview.show_artifact(raw, prepared)

        def failed(_error):
            if sequence == self._request:
                self.preview.show_message(block_title(raw) or 'Просмотр выгрузки',
                                          'Не удалось прочитать или подтвердить файл выгрузки.', raw=raw)

        # Берём только уже загруженные записи той же программы. Рабочий поток
        # не обращается к дереву Qt и не ищет файлы по именам из исходника.
        siblings = ()
        if Path(raw['path']).suffix.lower() in {'.awl', '.stl'}:
            parent = self._parents.get(self.view.currentIndex().data(NODE_ROLE))
            if self._nodes.get(parent, {}).get('kind') == 'program':
                siblings = tuple(self._nodes[key]['preview'] for key in self._children[parent]
                                 if self._nodes[key]['kind'] == 'block')
        workspace = self.workspace
        self.tasks.start(lambda: prepare_artifact(raw, workspace=workspace, siblings=siblings), ready, failed)
