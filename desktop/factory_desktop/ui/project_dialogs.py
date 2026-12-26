"""UI Kit modal dialogs for the Projects tab (grouped readiness blockers)."""
import ntpath
from pathlib import Path
from html import escape
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from .jobs_progress import CompactLabel
from .library_widgets import LibraryDialog
from .motion import MotionButton
from .projects import _abbreviate_issue, _split_issues, _STATUS_TONES
from .tables import natural_key


def _project_display_name(project):
    return (
        project.get('display_name')
        or ntpath.basename(str(project.get('path') or ''))
        or project.get('name')
        or 'Проект'
    )


def _parent_segments(path, depth=1):
    if not path:
        return ''
    parts = []
    current = ntpath.dirname(ntpath.normpath(str(path)))
    for _ in range(depth):
        name = ntpath.basename(current)
        if not name:
            break
        parts.append(name)
        parent = ntpath.dirname(current)
        if parent == current:
            break
        current = parent
    if not parts:
        return ''
    return '…\\' + '\\'.join(reversed(parts))


def _plural_projects(count):
    mod100 = count % 100
    mod10 = count % 10
    if 11 <= mod100 <= 14:
        return 'проектов'
    if mod10 == 1:
        return 'проект'
    if 2 <= mod10 <= 4:
        return 'проекта'
    return 'проектов'


def _format_starter_drive_line(drive):
    """Format one offline-detected STARTER drive entry for the inspector card."""
    name = str(drive.get('name') or drive.get('order_number') or 'Привод')
    parts = [f'• {name}']
    version = str(drive.get('version') or '').strip()
    if version:
        parts[0] += f' ({version})'
    order_number = str(drive.get('order_number') or '').strip()
    if order_number and order_number.casefold() not in name.casefold():
        parts.append(order_number)
    drive_objects = drive.get('drive_objects') or ()
    if drive_objects:
        parts.append(f'DO: {len(drive_objects)}')
    return ' · '.join(parts)


def _composition_summary(project):
    """Build a concise offline composition summary for STARTER / HW-drive projects.

    Returns an empty string for ordinary TIA or PLC-only Classic projects so
    the inspector stays uncluttered when no drive-specific nuance applies.
    """
    meta = project.get('metadata') or {}
    kind = meta.get('classic_kind')
    if not meta.get('has_wincc_flex') and kind not in ('PLC_AND_STARTER', 'STARTER_ONLY', 'PLC_WITH_HW_DRIVES', 'UNDETERMINED'):
        return ''

    lines = []
    panels = meta.get('wincc_flex_projects') or []
    if panels:
        lines.append(f'WinCC flexible 2008 · панелей {len(panels)}')
        for panel in panels:
            lines.append(' · '.join(filter(None, (panel.get('station') or Path(panel['path']).stem,
                                                 panel.get('model'), panel.get('version'), *panel.get('errors', [])))))
    stations = meta.get('plc_stations') or ()
    block_count = int(meta.get('plc_block_count') or 0)
    starter_drives = meta.get('starter_drives') or ()
    hw_drives = meta.get('hw_drives') or ()

    if kind == 'UNDETERMINED':
        lines.append('Состав проекта не удалось определить по сохранённым данным.')
        if meta.get('has_starter'):
            lines.append('База STARTER обнаружена. Наличие ПЛК требует проверки.')
        errors = meta.get('classic_inspection_errors') or ()
        if errors:
            files = ', '.join(dict.fromkeys(error['source'] for error in errors[:4]))
            lines.append(f'Не удалось прочитать: {files}.')

    if kind in ('PLC_AND_STARTER', 'PLC_WITH_HW_DRIVES'):
        if stations:
            station_text = ', '.join(
                f"{item.get('name') or 'Станция'} ({item.get('station_family')})"
                if item.get('station_family') else str(item.get('name') or 'Станция')
                for item in stations[:4]
            )
            if len(stations) > 4:
                station_text += f' и ещё {len(stations) - 4}'
            plc_line = f'ПЛК: {station_text}'
            if block_count:
                plc_line += f' · блоков: {block_count}'
            lines.append(plc_line)
        elif block_count:
            lines.append(f'ПЛК: блоков {block_count}')
        elif kind == 'PLC_AND_STARTER':
            lines.append('ПЛК: обнаружен в контейнере STEP 7')

    if kind == 'STARTER_ONLY':
        if meta.get('legacy_mcp_only'):
            lines.append('Автономный проект STARTER (≤ V3.0, формат .mcp), без ПЛК.')
        else:
            lines.append('Автономный проект приводов STARTER (.s7p), без ПЛК.')

    if (kind in ('PLC_AND_STARTER', 'STARTER_ONLY') or meta.get('has_starter')) and not meta.get('legacy_mcp_only'):
        if starter_drives:
            lines.append(f'Записи о приводах STARTER ({len(starter_drives)}):')
            for drive in starter_drives[:6]:
                lines.append(_format_starter_drive_line(drive))
            if len(starter_drives) > 6:
                lines.append(f'… и ещё {len(starter_drives) - 6}')
        elif kind != 'UNDETERMINED':
            lines.append('Приводы STARTER: обнаружена база STARTER (без детального списка осей)')

    if kind == 'PLC_WITH_HW_DRIVES':
        lines.append('Приводы настроены только в HW Config (GSD/GSDML), базы STARTER в проекте нет.')
        if hw_drives:
            for drive in hw_drives[:6]:
                label = str(drive.get('name') or drive.get('order_number') or 'Привод')
                order_number = str(drive.get('order_number') or '').strip()
                suffix = f' · {order_number}' if order_number and order_number.casefold() not in label.casefold() else ''
                lines.append(f'• {label}{suffix}')
            if len(hw_drives) > 6:
                lines.append(f'… и ещё {len(hw_drives) - 6}')

    return '\n'.join(lines)


def group_not_ready_by_reason(unavailable):
    """Group non-ready projects by unique blocker line.

    Groups are ordered by descending project count, then natural text order.
    Projects inside each group are deduplicated by ``(normalized_path, id)``
    and naturally sorted. When multiple projects in the same group share a
    ``display_name``, each receives a concise ``parent_hint`` (``…\\<folder>``).
    """
    buckets = {}
    for project in unavailable:
        lines = _split_issues(project.get('issues')) or ['Причина не определена']
        path = str(project.get('path') or '')
        norm_path = ntpath.normcase(ntpath.normpath(path)) if path else ''
        pid = str(project.get('id') or '')
        name = _project_display_name(project)
        dedup_key = (norm_path, pid) if (norm_path or pid) else ('', name.casefold())
        item = {'display_name': name, 'path': path, 'id': pid}
        for reason in lines:
            group = buckets.setdefault(reason, {})
            if dedup_key not in group:
                group[dedup_key] = item

    groups = []
    for reason, members in buckets.items():
        ordered = sorted(
            members.values(),
            key=lambda row: (natural_key(row['display_name']), natural_key(row['path']), row['id']),
        )
        name_counts = {}
        for row in ordered:
            key = row['display_name'].casefold()
            name_counts[key] = name_counts.get(key, 0) + 1

        # Compute single-folder hints for duplicate display_names; escalate to
        # two folder segments only when the immediate folder name also collides.
        hints = [
            _parent_segments(row['path'], 1) if name_counts[row['display_name'].casefold()] > 1 else ''
            for row in ordered
        ]
        pair_counts = {}
        for row, hint in zip(ordered, hints):
            if hint:
                pair = (row['display_name'].casefold(), hint.casefold())
                pair_counts[pair] = pair_counts.get(pair, 0) + 1

        enriched = []
        for row, hint in zip(ordered, hints):
            if hint and pair_counts.get((row['display_name'].casefold(), hint.casefold()), 0) > 1:
                hint = _parent_segments(row['path'], 2) or hint
            enriched.append({**row, 'parent_hint': hint})

        groups.append({'reason': reason, 'count': len(enriched), 'projects': enriched})

    groups.sort(key=lambda group: (-group['count'], natural_key(group['reason'])))
    return groups


class ProjectInspector(QFrame):
    """Show one project's details or grouped blockers from the current view."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('projectInspector')
        self.setAccessibleName('Инспектор проектов')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        header = QHBoxLayout()
        self.title = CompactLabel('Причины неготовности')
        self.title.setObjectName('projectInspectorTitle')
        header.addWidget(self.title, 1)
        self.close_button = MotionButton('×')
        self.close_button.setObjectName('smallGhost')
        self.close_button.setFixedSize(28, 28)
        self.close_button.setAccessibleName('Свернуть инспектор проектов')
        self.close_button.setToolTip(self.close_button.accessibleName())
        header.addWidget(self.close_button)
        layout.addLayout(header)

        metadata = QHBoxLayout()
        metadata.setSpacing(6)
        self.environment = QLabel()
        self.environment.setObjectName('projectInspectorCaption')
        self.environment.setTextFormat(Qt.TextFormat.PlainText)
        self.environment.setWordWrap(True)
        self.environment.hide()
        metadata.addWidget(self.environment, 1)
        self.status_pill = QLabel()
        self.status_pill.setObjectName('statusPill')
        self.status_pill.setProperty('tone', 'neutral')
        self.status_pill.hide()
        metadata.addWidget(self.status_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(metadata)

        self.details = QScrollArea()
        self.details.setObjectName('projectInspectorScroll')
        self.details.setAccessibleName('Сведения о проектах и причины неготовности')
        self.details.setFrameShape(QFrame.Shape.NoFrame)
        self.details.setWidgetResizable(True)
        self.details.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.details.setMinimumSize(0, 60)
        body = QWidget()
        body.setObjectName('transparentContainer')
        self._card_layout = QVBoxLayout(body)
        self._card_layout.setContentsMargins(0, 0, 3, 0)
        self._card_layout.setSpacing(6)
        self._card_layout.addStretch()
        self.details.setWidget(body)
        layout.addWidget(self.details, 1)
        self._cards = []

        self.output_button = MotionButton('Выбрать папку выгрузки…')
        self.com_button = MotionButton('Обновить список COM')
        self.classic_button = MotionButton('Проверить среду Classic')
        self.tia_button = MotionButton('Проверить среду TIA')
        self.winccflex_button = MotionButton('Проверить среду WinCC flexible')
        self.starter_button = MotionButton('Проверить среду STARTER')
        self.settings_button = MotionButton('Настройки среды…')
        for action in (self.output_button, self.com_button, self.classic_button,
                       self.tia_button, self.starter_button, self.winccflex_button, self.settings_button):
            action.setObjectName('kitSecondaryButton')
            layout.addWidget(action)

    def set_projects(self, current, unavailable):
        """Show the current project or summarize the visible unavailable projects."""
        projects = ([] if current.get('ready') is True else [current]) if current else unavailable
        groups = group_not_ready_by_reason(projects)
        title = _project_display_name(current) if current else 'Причины неготовности'
        environment = current.get('environment_label') or ''
        if current.get('environment') == 'Simatic Manager':
            environment = 'STEP 7 / ' + environment
        elif current.get('environment') == 'TIA':
            version = str(current.get('version') or '').lstrip('vV')
            environment = 'TIA Portal' + (f' V{version}' if version else '')
        status = current.get('readiness_label') or ''
        self.title.setText(title)
        self.title.setToolTip('<qt>' + escape(title) + '</qt>')
        self.environment.setText(environment)
        self.environment.setVisible(bool(environment))
        self.status_pill.setText(status)
        self.status_pill.setVisible(bool(status))
        self._set_style_property(self.status_pill, 'tone', _STATUS_TONES.get(status, 'neutral'))

        cards = []
        if current:
            cards.append(('projectInspectorPathCard', 'Полный путь', current.get('path') or 'Путь не указан'))
            if groups:
                reasons = '\n'.join('• ' + group['reason'] for group in groups)
                cards.append(('projectInspectorBlockerCard', 'Причина блокировки', reasons))
            else:
                cards.append(('projectInspectorCard', '', 'Проект готов к добавлению в очередь'))
            composition = _composition_summary(current)
            if composition:
                cards.append(('projectInspectorCard', 'Состав проекта', composition))
            components = current.get('components') or ()
            if components:
                names = '\n'.join(str(item.get('name') or item.get('kind') or 'Компонент') for item in components)
                cards.append(('projectInspectorCard', f'Компоненты ({len(components)})', names))
        elif groups:
            for group in groups:
                count = group['count']
                names = '\n'.join(' '.join(filter(None, (item['display_name'], item['parent_hint'])))
                                  for item in group['projects'])
                cards.append(('projectInspectorBlockerCard', group['reason'],
                              f'{count} {_plural_projects(count)}\n{names}'))
        else:
            cards.append(('projectInspectorCard', '', 'Среди показанных проектов нет причин неготовности.'))
        self._show_cards(cards)

        # Match the same short blocker vocabulary used in the table while
        # preserving the full diagnostics above.
        reasons = {_abbreviate_issue(group['reason']) for group in groups}
        actions = (
            (self.output_button, 'Не выбрана папка выгрузки' in reasons),
            (self.com_button, bool(reasons & {'Нет в списке COM', 'Дубликат в списке COM'})),
            (self.classic_button, bool(reasons & {'Проверьте среду Classic', 'Нет STEP 7 / COM'})),
            (self.tia_button, any(reason.startswith(('Нет допуска TIA', 'Проверьте среду TIA', 'Нет TIA'))
                                  for reason in reasons)),
            (self.winccflex_button, bool(current and (current.get('metadata') or {}).get('has_wincc_flex'))
             or any('wincc' in reason.lower() for reason in reasons)),
            (self.starter_button, bool(reasons & {'Проверьте среду STARTER', 'Нет STARTER / COM'})),
        )
        primary = next((button for button, visible in actions if visible), None)
        for button, visible in actions:
            button.setVisible(visible)
            self._set_style_property(button, 'objectName', 'primaryButton' if button is primary else 'kitSecondaryButton')

    def _show_cards(self, cards):
        """Replace the scroll body only when its text changes, retaining the current scroll otherwise."""
        if cards == self._cards:
            return
        while self._card_layout.count() > 1:
            old = self._card_layout.takeAt(0).widget()
            old.setParent(None)
            old.deleteLater()
        self._cards = cards
        for kind, title, text in cards:
            card = QFrame()
            card.setObjectName(kind)
            contents = QVBoxLayout(card)
            contents.setContentsMargins(8, 6, 8, 6)
            contents.setSpacing(3)
            if title:
                caption = QLabel(title)
                caption.setTextFormat(Qt.TextFormat.PlainText)
                caption.setWordWrap(True)
                caption.setObjectName('projectInspectorCaption' if kind == 'projectInspectorPathCard'
                                      else 'projectInspectorCardTitle')
                contents.addWidget(caption)
            detail = QLabel(text)
            detail.setTextFormat(Qt.TextFormat.PlainText)
            detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            detail.setWordWrap(True)
            detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            if kind == 'projectInspectorPathCard':
                detail.setProperty('mono', True)
            contents.addWidget(detail)
            self._card_layout.insertWidget(self._card_layout.count() - 1, card)
        self.details.verticalScrollBar().setValue(0)

    @staticmethod
    def _set_style_property(widget, name, value):
        """Refresh QSS when a pill tone or action emphasis changes."""
        if widget.property(name) != value:
            widget.setProperty(name, value)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def details_text(self):
        """Return the inspector's current header and cards as plain text."""
        header = (self.title.text(), self.environment.text(), self.status_pill.text())
        body = (text for _, title, detail in self._cards for text in (title, detail))
        return '\n'.join(filter(None, (*header, *body)))


class NotReadyProjectsDialog(LibraryDialog):
    """UI Kit modal grouping blocked projects by readiness reason."""

    def __init__(self, ready_projects, unavailable_projects, parent=None):
        super().__init__(parent)
        self.ready_projects = list(ready_projects)
        self.unavailable_projects = list(unavailable_projects)
        self.groups = group_not_ready_by_reason(self.unavailable_projects)

        self.setWindowTitle('Некоторые проекты не готовы')
        owner = parent.window() if parent is not None else None
        if owner is not None:
            width = min(720, max(540, owner.width() - 60))
            height = min(560, max(380, owner.height() - 80))
        else:
            width, height = 680, 500
        self.setMinimumSize(500, 340)
        self.resize(width, height)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)

        top = QHBoxLayout()
        top.setSpacing(8)
        heading = QLabel(self.windowTitle())
        heading.setObjectName('dialogTitle')
        top.addWidget(heading, 1)
        self.close_button = MotionButton('×')
        self.close_button.setObjectName('smallGhost')
        self.close_button.setFixedWidth(30)
        self.close_button.setAccessibleName('Закрыть окно')
        self.close_button.clicked.connect(self.reject)
        top.addWidget(self.close_button)
        layout.addLayout(top)

        self.intro_label = QLabel(
            'Добавить в очередь можно только готовые проекты. Остальные останутся в списке.'
        )
        self.intro_label.setObjectName('muted')
        self.intro_label.setTextFormat(Qt.TextFormat.PlainText)
        self.intro_label.setWordWrap(True)
        layout.addWidget(self.intro_label)

        self.summary_label = QLabel(
            f'Готово: {len(self.ready_projects)} · '
            f'Не готово: {len(self.unavailable_projects)} · '
            f'Причин: {len(self.groups)}'
        )
        self.summary_label.setObjectName('libraryNotice')
        self.summary_label.setTextFormat(Qt.TextFormat.PlainText)
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName('notReadyScroll')
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)

        body = QWidget(self.scroll)
        body.setObjectName('transparentContainer')
        cards = QVBoxLayout(body)
        cards.setContentsMargins(0, 0, 4, 0)
        cards.setSpacing(10)
        self.reason_cards = []

        for group in self.groups:
            card = QFrame(body)
            card.setObjectName('notReadyReasonCard')
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(14, 12, 14, 12)
            card_layout.setSpacing(8)

            header = QHBoxLayout()
            header.setSpacing(10)
            title = QLabel(group['reason'], card)
            title.setObjectName('notReadyReasonTitle')
            title.setTextFormat(Qt.TextFormat.PlainText)
            title.setWordWrap(True)
            title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            header.addWidget(title, 1)

            badge = QLabel(f"{group['count']} {_plural_projects(group['count'])}", card)
            badge.setObjectName('notReadyReasonBadge')
            badge.setTextFormat(Qt.TextFormat.PlainText)
            badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            header.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
            card_layout.addLayout(header)

            items_layout = QVBoxLayout()
            items_layout.setContentsMargins(0, 0, 0, 0)
            items_layout.setSpacing(3)
            for proj in group['projects']:
                row_widget = QWidget(card)
                row_widget.setObjectName('transparentContainer')
                row_layout = QHBoxLayout(row_widget)
                row_layout.setContentsMargins(2, 1, 2, 1)
                row_layout.setSpacing(8)
                tip = proj['path'] or proj['display_name']
                row_widget.setToolTip(tip)

                name_label = QLabel('•  ' + proj['display_name'], row_widget)
                name_label.setObjectName('notReadyProjectName')
                name_label.setTextFormat(Qt.TextFormat.PlainText)
                name_label.setToolTip(tip)
                row_layout.addWidget(name_label)

                if proj['parent_hint']:
                    hint_label = QLabel(proj['parent_hint'], row_widget)
                    hint_label.setObjectName('notReadyProjectPath')
                    hint_label.setTextFormat(Qt.TextFormat.PlainText)
                    hint_label.setToolTip(tip)
                    row_layout.addWidget(hint_label)

                row_layout.addStretch(1)
                items_layout.addWidget(row_widget)

            card_layout.addLayout(items_layout)
            cards.addWidget(card)
            self.reason_cards.append(card)

        cards.addStretch(1)
        self.scroll.setWidget(body)
        layout.addWidget(self.scroll, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addStretch(1)
        self.cancel_button = MotionButton('Отмена')
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_button)

        self.add_ready_button = MotionButton(f'Добавить готовые · {len(self.ready_projects)}')
        self.add_ready_button.setObjectName('primaryButton')
        self.add_ready_button.setEnabled(bool(self.ready_projects))
        self.add_ready_button.clicked.connect(self._confirm_ready)
        buttons.addWidget(self.add_ready_button)
        layout.addLayout(buttons)

    def _confirm_ready(self):
        if not self.ready_projects:
            return
        self.add_ready_button.setEnabled(False)
        self.accept()

    def text(self):
        return self.intro_label.text() + '\n' + self.summary_label.text()

    def informativeText(self):
        blocks = []
        for group in self.groups:
            names = [
                p['display_name'] + (f" ({p['parent_hint']})" if p['parent_hint'] else '')
                for p in group['projects']
            ]
            blocks.append(group['reason'] + '\n' + '\n'.join(names))
        return '\n\n'.join(blocks)
