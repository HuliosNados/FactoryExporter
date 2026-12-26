"""Explicit RAW versions/PDF revisions and page ranges; no data or file writes.

Groups member Project Packs directly under their parent System Pack so users
can inspect, filter, and check an entire System Pack (its member projects' RAW
and PDF sources plus direct system PDFs) from a single branch without
duplicating member projects into the standalone list.
"""
import re
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)
from .motion import MotionButton
from .tables import natural_key
from .library_widgets import LibraryDialog
from .ui_kit import KitIcon

ROLE = Qt.ItemDataRole.UserRole


def page_range(text, page_count=None):
    """Parse a 1-based user page range string (`1-5, 8`) into sorted 0-based indices."""
    if not text.strip():
        return None
    result = set()
    for token in text.split(','):
        match = re.fullmatch(r'\s*(\d+)(?:\s*-\s*(\d+))?\s*', token)
        if not match:
            raise ValueError('Страницы указываются как 1-5, 8, 12.')
        start = int(match[1])
        end = int(match[2] or start)
        if start < 1 or end < start or end - start > 10000 or end > (page_count if isinstance(page_count, int) else 100000):
            raise ValueError('Диапазон страниц выходит за пределы документа.')
        result.update(range(start - 1, end))
        if len(result) > 10000:
            raise ValueError('Выберите не более 10 000 страниц за одно действие.')
    return sorted(result)


def format_page_range(pages):
    """Format 0-based page indices back into a compact 1-based range string."""
    ranges = []
    for page in sorted(set(pages)):
        n = page + 1
        if ranges and n == ranges[-1][1] + 1:
            ranges[-1][1] = n
        else:
            ranges.append([n, n])
    return ', '.join(str(a) if a == b else f'{a}-{b}' for a, b in ranges)


def _choice_key(choice):
    """Return a canonical deduplication key for a RAW version or PDF revision choice."""
    owner = 'system:' + choice['system_id'] if choice.get('system_id') else choice['project_pack_id']
    return (owner, choice.get('receipt_sha256') or choice.get('revision_id'))


class IndexSelection(LibraryDialog):
    """Dialog for selecting exact RAW versions and PDF revisions for indexing or transfer."""

    selection_saved = Signal(list)

    def __init__(
        self,
        projects,
        parent=None,
        *,
        defaults=(),
        page_ranges=True,
        title='Выбор источников индекса',
        required_project_ids=(),
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1080, 700)
        self.leaves = []
        self._groups = {}
        self._leaf_by_key = {}
        self._containers = []
        self._container_leaves = {}
        self._page_edits_by_key = {}
        self.page_inputs = {}
        self._page_ranges = page_ranges

        projects = list(projects)
        self._required_projects = set(required_project_ids)
        self._project_names = {
            p['project_pack_id']: p['display_name']
            for p in projects
            if p.get('project_pack_id')
        }

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.addWidget(KitIcon('list'))
        heading = QLabel(title)
        heading.setObjectName('dialogTitle')
        header.addWidget(heading, 1)
        layout.addLayout(header)

        hint = QLabel(
            'Выберите версии RAW и редакции PDF для включения. Проекты-участники сгруппированы '
            'внутри своих System Pack — можно отметить всю систему одним флажком. Основные — только '
            'назначенные ранее. Последние доступные — по одной доступной RAW-версии на проект и '
            'редакции на документ. Частичные RAW допускаются. OCR не запускается.'
        )
        hint.setWordWrap(True)
        hint.setObjectName('selectionSummary')
        layout.addWidget(hint)

        row = QHBoxLayout()
        primary = MotionButton('Отметить основные')
        primary.clicked.connect(self.select_primary)
        row.addWidget(primary)
        recent = MotionButton('Последние доступные')
        recent.clicked.connect(self.select_latest)
        row.addWidget(recent)
        all_button = MotionButton('Отметить все')
        all_button.clicked.connect(self.select_all)
        row.addWidget(all_button)
        clear = MotionButton('Снять все отметки')
        clear.clicked.connect(self.clear_selection)
        row.addWidget(clear)
        row.addStretch()
        layout.addLayout(row)

        search_row = QHBoxLayout()
        self.filter = QLineEdit()
        self.filter.setPlaceholderText('Найти проект или систему…')
        self.filter.setClearButtonEnabled(True)
        search_row.addWidget(self.filter, 1)
        self.summary = QLabel()
        self.summary.setObjectName('selectionSummary')
        self.summary.setWordWrap(True)
        layout.addLayout(search_row)
        expand = MotionButton('Раскрыть все')
        expand.clicked.connect(lambda: self.tree.expandAll())
        search_row.addWidget(expand)
        collapse = MotionButton('Свернуть все')
        collapse.clicked.connect(lambda: self.tree.collapseAll())
        search_row.addWidget(collapse)
        layout.addWidget(self.summary)

        self.tree = QTreeWidget()
        self.tree.setObjectName('sourceSelectionTree')
        self.tree.setHeaderLabels(
            ['Пакет / источник', 'Дата / редакция', 'Состояние', 'Страницы PDF (пусто — все)']
            if page_ranges
            else ['Пакет / источник', 'Дата / редакция', 'Состояние']
        )
        self.tree.setColumnWidth(0, 320)
        self.tree.setColumnWidth(1, 165)
        self.tree.setColumnWidth(2, 290)
        self.tree.header().setStretchLastSection(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        layout.addWidget(self.tree, 1)

        default_map = {_choice_key(v): v for v in defaults}
        chosen = set(default_map)

        # Separate System Packs and Project Packs so member projects render inside their System Pack.
        project_map = {
            p['project_pack_id']: p
            for p in projects
            if p.get('project_pack_id') and not p.get('system_id')
        }
        system_rows = [p for p in projects if p.get('system_id')]
        assigned_pids = set()

        for system in sorted(system_rows, key=lambda p: natural_key(p['display_name'])):
            sid = system['system_id']
            member_ids = [
                pid for pid in system.get('member_project_pack_ids', ())
                if pid in project_map
            ]
            members = sorted(
                (project_map[pid] for pid in dict.fromkeys(member_ids)),
                key=lambda p: natural_key(p['display_name']),
            )
            assigned_pids.update(m['project_pack_id'] for m in members)

            sys_docs = list(system.get('documents', ()))
            status_parts = []
            if members:
                status_parts.append(f'Проектов: {len(members)}')
            if sys_docs:
                status_parts.append(f'PDF системы: {len(sys_docs)}')
            sys_root = QTreeWidgetItem([
                system['display_name'] + ' · System Pack',
                '',
                ' · '.join(status_parts),
            ])
            self.tree.addTopLevelItem(sys_root)
            font = sys_root.font(0)
            font.setBold(True)
            sys_root.setFont(0, font)
            sys_root.setToolTip(0, sys_root.text(0))

            sys_leaves = []
            for member in members:
                sys_leaves.extend(
                    self._add_project_branch(sys_root, member, default_map, chosen, bold=False)
                )
            sys_leaves.extend(
                self._add_documents(sys_root, 'system:' + sid, {'system_id': sid}, sys_docs, default_map, chosen)
            )
            self._register_container(sys_root, sys_leaves)
            sys_root.setExpanded(True)

        standalone = [
            p for pid, p in project_map.items()
            if pid not in assigned_pids
        ]
        for project in sorted(standalone, key=lambda p: natural_key(p['display_name'])):
            self._add_project_branch(self.tree, project, default_map, chosen, bold=True)

        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setObjectName('notice')
        layout.addWidget(self.error)
        self.error.hide()

        self._sync_containers()
        self.tree.itemChanged.connect(self._on_item_changed)
        self.filter.textChanged.connect(self._filter_roots)
        self._update_summary()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Подтвердить выбор')
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName('primaryButton')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.accepted.connect(self.submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _add_project_branch(self, parent, project, default_map, chosen, *, bold):
        """Render a Project Pack branch (either top-level or nested inside a System Pack)."""
        pid = project['project_pack_id']
        scope = {'project_pack_id': pid}
        versions = sorted(project.get('versions', ()), key=lambda v: v['exported_at'], reverse=True)
        docs = list(project.get('documents', ()))
        summary_parts = []
        if versions:
            summary_parts.append(f'RAW: {len(versions)}')
        if docs:
            summary_parts.append(f'PDF: {len(docs)}')
        node = QTreeWidgetItem([project['display_name'], '', ' · '.join(summary_parts)])
        if isinstance(parent, QTreeWidget):
            parent.addTopLevelItem(node)
        else:
            parent.addChild(node)
        if bold:
            font = node.font(0)
            font.setBold(True)
            node.setFont(0, font)
        node.setToolTip(0, node.text(0))

        branch_leaves = []
        for version in versions:
            choice = dict(project_pack_id=pid, receipt_sha256=version['receipt_sha256'])
            status = (
                ('Основная' if version.get('is_primary') else 'Сохранённая версия')
                + ' · '
                + {'COMPLETE': 'полная', 'PARTIAL': 'частичная', 'UNKNOWN': 'полнота неизвестна'}.get(
                    version.get('completeness'), 'полнота неизвестна'
                )
            )
            marker = version.get('raw_marker') or {}
            blocked = marker.get('state') in ('FAILED', 'MISSING')
            item = QTreeWidgetItem([
                'RAW',
                version['exported_at'][:19].replace('T', ' '),
                'Ошибка маркера · ' + status if blocked else status,
            ])
            key = (pid, version['receipt_sha256'])
            self._leaf(
                node,
                item,
                choice,
                version.get('is_primary', False) and not blocked,
                key in chosen and not blocked,
            )
            if blocked:
                item.setToolTip(0, marker['reason'])
                item.setToolTip(2, marker['reason'])
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                item.setData(2, ROLE, True)
            branch_leaves.append(item)

        branch_leaves.extend(self._add_documents(node, pid, scope, docs, default_map, chosen))
        self._register_container(node, branch_leaves)
        node.setExpanded(True)
        return branch_leaves

    def _add_documents(self, parent, owner_key, scope, documents, default_map, chosen):
        """Render PDF document groups and revision leaves under a project or System Pack."""
        added = []
        for document in documents:
            group = QTreeWidgetItem([document['display_name']])
            parent.addChild(group)
            group.setExpanded(True)
            for revision in document['revisions']:
                rid = revision['revision_id']
                primary = rid == document.get('primary_revision_id')
                item = QTreeWidgetItem([
                    revision.get('source_name') or 'PDF',
                    revision['created_at'][:19].replace('T', ' '),
                    'Основная для проекта' if primary else 'PDF редакция',
                ])
                key = (owner_key, rid)
                self._leaf(group, item, dict(scope, revision_id=rid), primary, key in chosen)
                if self._page_ranges:
                    edit = QLineEdit()
                    edit.setPlaceholderText('Например: 1-5, 8')
                    edit.setMaxLength(1024)
                    self.tree.setItemWidget(item, 3, edit)
                    item.setData(1, ROLE, (edit, revision.get('page_count')))
                    self.page_inputs[owner_key, rid] = edit
                    if key in default_map and default_map[key].get('pages') is not None:
                        edit.setText(format_page_range(default_map[key]['pages']))
                    self.page_inputs.setdefault(rid, edit)
                    peers = self._page_edits_by_key.setdefault(key, [])
                    peers.append(edit)
                    if len(peers) > 1:
                        self._bind_shared_page_edits(key)
                added.append(item)
        return added

    def _bind_shared_page_edits(self, key):
        """Keep PDF page range inputs synchronized if a project appears in multiple System Packs."""
        peers = self._page_edits_by_key[key]
        def sync(text, source):
            for other in peers:
                if other is not source and other.text() != text:
                    other.blockSignals(True)
                    other.setText(text)
                    other.blockSignals(False)
        for edit in peers:
            try:
                edit.textChanged.disconnect()
            except (TypeError, RuntimeError):
                pass
            edit.textChanged.connect(lambda text, src=edit: sync(text, src))

    def _register_container(self, item, descendant_leaves):
        """Register a System Pack or Project Pack branch as a group checkable container."""
        self._containers.append(item)
        self._container_leaves[id(item)] = list(descendant_leaves)
        has_available = any(not leaf.data(2, ROLE) for leaf in descendant_leaves)
        if has_available:
            item.setFlags((item.flags() | Qt.ItemFlag.ItemIsUserCheckable) & ~Qt.ItemFlag.ItemIsUserTristate)
            item.setCheckState(0, Qt.CheckState.Unchecked)
        else:
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)

    def _leaf(self, parent, item, choice, primary, selected):
        item.setData(0, ROLE, (choice, bool(primary)))
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)
        item.setToolTip(0, str(choice))
        item.setToolTip(1, item.text(1))
        item.setToolTip(2, item.text(2))
        parent.addChild(item)
        self.leaves.append(item)
        self._groups[id(item)] = id(parent)
        self._leaf_by_key.setdefault(_choice_key(choice), []).append(item)

    def _group_available_leaves(self, leaves):
        """Partition non-blocked leaves by source group (project RAW set or PDF document)."""
        groups = {}
        for leaf in leaves:
            if leaf.data(2, ROLE):
                continue
            groups.setdefault(self._groups[id(leaf)], []).append(leaf)
        return groups

    @staticmethod
    def _preferred_group_leaf(group_leaves):
        """Pick one default leaf for a source group: primary first, else newest by timestamp."""
        for leaf in group_leaves:
            if leaf.data(0, ROLE)[1]:
                return leaf
        return max(group_leaves, key=lambda item: item.text(1))

    def _sync_containers(self):
        """Show Checked as soon as every available RAW/PDF source group under a node has >=1 choice."""
        self.tree.blockSignals(True)
        try:
            for item in self._containers:
                avail_groups = self._group_available_leaves(self._container_leaves.get(id(item), ()))
                if not avail_groups:
                    continue
                covered = sum(
                    any(leaf.checkState(0) == Qt.CheckState.Checked for leaf in group_leaves)
                    for group_leaves in avail_groups.values()
                )
                if covered == 0:
                    state = Qt.CheckState.Unchecked
                elif covered == len(avail_groups):
                    state = Qt.CheckState.Checked
                else:
                    state = Qt.CheckState.PartiallyChecked
                if item.checkState(0) != state:
                    item.setCheckState(0, state)
        finally:
            self.tree.blockSignals(False)

    def _on_item_changed(self, item, column):
        if column != 0:
            return
        self.tree.blockSignals(True)
        try:
            if id(item) in self._container_leaves:
                # Checking a System Pack or Project picks 1 preferred (primary/latest) version per
                # RAW/PDF group instead of forcing old historical backups to be checked too.
                target = (
                    Qt.CheckState.Checked
                    if item.checkState(0) != Qt.CheckState.Unchecked
                    else Qt.CheckState.Unchecked
                )
                leaves = self._container_leaves[id(item)]
                if target == Qt.CheckState.Unchecked:
                    for leaf in leaves:
                        if leaf.data(2, ROLE):
                            continue
                        key = _choice_key(leaf.data(0, ROLE)[0])
                        for mirror in self._leaf_by_key.get(key, (leaf,)):
                            if not mirror.data(2, ROLE):
                                mirror.setCheckState(0, Qt.CheckState.Unchecked)
                else:
                    for group_leaves in self._group_available_leaves(leaves).values():
                        if any(leaf.checkState(0) == Qt.CheckState.Checked for leaf in group_leaves):
                            continue
                        chosen = self._preferred_group_leaf(group_leaves)
                        key = _choice_key(chosen.data(0, ROLE)[0])
                        for mirror in self._leaf_by_key.get(key, (chosen,)):
                            if not mirror.data(2, ROLE):
                                mirror.setCheckState(0, Qt.CheckState.Checked)
            elif item.data(0, ROLE) is not None:
                key = _choice_key(item.data(0, ROLE)[0])
                state = item.checkState(0)
                for mirror in self._leaf_by_key.get(key, ()):
                    if mirror is not item and not mirror.data(2, ROLE):
                        mirror.setCheckState(0, state)
        finally:
            self.tree.blockSignals(False)
        self._sync_containers()
        self._update_summary()

    def _apply_selection(self, selected):
        self.tree.blockSignals(True)
        try:
            for item in self.leaves:
                item.setCheckState(
                    0,
                    Qt.CheckState.Checked
                    if id(item) in selected and not item.data(2, ROLE)
                    else Qt.CheckState.Unchecked,
                )
        finally:
            self.tree.blockSignals(False)
        self._sync_containers()
        self._update_summary()

    def select_primary(self):
        self._apply_selection({id(item) for item in self.leaves if item.data(0, ROLE)[1]})

    def select_all(self):
        self._apply_selection({id(item) for item in self.leaves})

    def clear_selection(self):
        self._apply_selection(set())

    def select_latest(self):
        # RAW leaves are sorted newest first; PDF revisions use their displayed date.
        groups = {}
        for item in self.leaves:
            if item.data(2, ROLE):
                continue
            parent = self._groups[id(item)]
            old = groups.get(parent)
            if old is None or item.text(1) > old.text(1):
                groups[parent] = item
        self._apply_selection({id(item) for item in groups.values()})

    def _filter_roots(self, text):
        """Filter by System Pack name OR nested member project / document name."""
        query = text.casefold().strip()
        for n in range(self.tree.topLevelItemCount()):
            root = self.tree.topLevelItem(n)
            if not query:
                root.setHidden(False)
                for c in range(root.childCount()):
                    root.child(c).setHidden(False)
                continue
            if query in root.text(0).casefold():
                # System Pack (or standalone project) itself matched -> show entire branch!
                root.setHidden(False)
                for c in range(root.childCount()):
                    root.child(c).setHidden(False)
                continue
            any_child_visible = False
            for c in range(root.childCount()):
                child = root.child(c)
                matched = query in child.text(0).casefold()
                child.setHidden(not matched)
                if matched:
                    any_child_visible = True
            root.setHidden(not any_child_visible)

    def _unique_leaves(self):
        """Return deduplicated representative leaves (handles projects shared across System Packs)."""
        seen = set()
        unique = []
        for item in self.leaves:
            key = _choice_key(item.data(0, ROLE)[0])
            if key in seen:
                continue
            seen.add(key)
            unique.append(item)
        return unique

    def _update_summary(self, *args):
        unique = self._unique_leaves()
        available = [item for item in unique if not item.data(2, ROLE)]
        selected = [item.data(0, ROLE)[0] for item in available if item.checkState(0) == Qt.CheckState.Checked]
        chosen = len(selected)
        main = sum(bool(item.data(0, ROLE)[1]) for item in available)
        self.summary.setText(
            f'Выбрано источников: {chosen} / {len(available)} · '
            f'проектов: {len({v["project_pack_id"] for v in selected if v.get("project_pack_id")})} · '
            f'RAW: {sum(bool(v.get("receipt_sha256")) for v in selected)} · '
            f'PDF: {sum(bool(v.get("revision_id")) for v in selected)} · '
            f'основных доступно: {main} · '
            f'недоступно: {len(unique) - len(available)}'
        )

    def choices(self):
        result = []
        seen_keys = set()
        for item in self.leaves:
            if item.checkState(0) != Qt.CheckState.Checked:
                continue
            if item.data(2, ROLE):
                raise ValueError(
                    'Выбрана RAW-версия с ошибкой маркера. Обновите каталог после восстановления '
                    'или выберите другую версию.'
                )
            choice = dict(item.data(0, ROLE)[0])
            key = _choice_key(choice)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            paging = item.data(1, ROLE)
            if paging:
                pages = page_range(paging[0].text(), paging[1])
                if pages is not None:
                    choice['pages'] = pages
            result.append(choice)
        if not result:
            raise ValueError('Выберите хотя бы одну версию RAW или редакцию PDF.')
        missing = self._required_projects - {
            choice['project_pack_id'] for choice in result if choice.get('project_pack_id')
        }
        if missing:
            names = [self._project_names.get(pid, 'Проект без выбранных источников') for pid in sorted(missing)]
            raise ValueError(
                'Для каждого выбранного проекта нужна хотя бы одна версия RAW или редакция PDF. '
                'Не выбрано: ' + ', '.join(names) + '.'
            )
        return result

    def submit(self):
        try:
            choices = self.choices()
        except ValueError as error:
            self.error.setText(str(error))
            self.error.show()
            return
        self.selection_saved.emit(choices)
        self.accept()
