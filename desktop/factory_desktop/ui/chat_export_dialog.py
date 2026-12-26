"""Native single-target dialog for exporting an indexed pack or project for AI chats.

Lets the user pick exactly one System Pack OR one Project Pack from the
currently opened index snapshot, choose the chat preset via compact clickable
cards synchronized with ``mode_full`` / ``mode_light``, inspect honest metadata
quota estimates (up to 15 files and 100 MiB without heavy disk reads) along
with a compact preview of generated files, and launch the background export.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont

from factory_desktop.i18n import tr
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QRadioButton,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from .library_widgets import LibraryDialog
from .tables import natural_key
from .theme import FONT_MONO_FAMILIES
from .ui_kit import KitIcon

ROLE = Qt.ItemDataRole.UserRole

MAX_CHAT_FILES = 15
MAX_CHAT_MB = 100
# Conservative metadata heuristic for cleaned Markdown output per indexed object
# (used only when exact byte totals are absent from snapshot target metadata).
_EST_KB_PER_OBJECT = 6.0


def _repolish(widget) -> None:
    """Force Qt to re-evaluate dynamic property QSS selectors on ``widget``."""
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def _quota_state(value: float, limit: float) -> str:
    """Classify quota usage into ``'ok'``, ``'warn'`` (>=75%), or ``'limit'`` (>=95%)."""
    if limit <= 0:
        return 'ok'
    ratio = value / limit
    if ratio >= 0.95:
        return 'limit'
    if ratio >= 0.75:
        return 'warn'
    return 'ok'


def estimate_chat_export_plan(
    target: dict[str, Any] | None,
    *,
    mode: str,
    attach_pdfs: bool,
    max_files: int = MAX_CHAT_FILES,
    max_mb: int = MAX_CHAT_MB,
) -> dict[str, Any]:
    """Build honest AI-chat quota estimates and planned file structure from target metadata.

    Performs zero disk or SQLite reads; relies strictly on the metadata dict
    produced by ``coordinator.ai_pack.list_snapshot_chat_targets`` (plus optional
    ``estimated_bytes`` / ``total_bytes`` / ``pdf_count`` hints if present).
    When exact byte size is unavailable, labels the volume explicitly as an
    estimate/limit rather than a measured file size.

    Parameters:
        target: Selected target dict (``kind``, ``folder_name``, ``object_count``,
            optional ``environment``, ``member_count``, ``indexed_member_count``,
            ``estimated_bytes`` / ``total_bytes`` / ``bytes``, ``pdf_count``),
            or ``None`` when nothing is selected.
        mode: Export preset (``'full'`` or ``'light'``).
        attach_pdfs: Whether original ``.pdf`` schematics are requested
            (effective only in ``'full'`` mode).
        max_files: Hard file-count limit enforced by the exporter (default 15).
        max_mb: Hard volume limit in MiB enforced by the exporter (default 100).

    Returns:
        Dict with progress-bar values, human-readable quota captions, QSS
        ``quotaState`` tags, header pill text/tone, and compact preview lines.
    """
    is_full = mode == 'full'
    effective_pdfs = bool(is_full and attach_pdfs)
    if not isinstance(target, dict):
        return {
            'files_bar_value': 0,
            'files_max': max_files,
            'files_text': f'— / {max_files}',
            'files_quota_state': 'ok',
            'size_bar_value': 0,
            'size_max': max_mb,
            'size_text': f'— / {max_mb} МБ',
            'size_quota_state': 'ok',
            'badge_text': f'До {max_files} файлов · до {max_mb} МБ' if is_full else f'1 файл · до {max_mb} МБ',
            'badge_tone': 'neutral',
            'structure_lines': ['Выберите систему или проект для предпросмотра состава файлов.'],
        }

    folder_name = str(target.get('folder_name') or 'Export')
    kind = str(target.get('kind') or 'project')
    env = str(target.get('environment') or '').upper()
    starter_project = kind == 'project' and 'STARTER' in env
    obj_count = max(0, int(target.get('object_count') or 0))
    explicit_pdfs = target.get('pdf_count')
    pdf_count = max(0, int(explicit_pdfs)) if explicit_pdfs is not None else None

    # 1. File count estimate (strictly capped by exporter at <= max_files).
    if not is_full:
        files_bar_value = 1
        files_text = f'1 / {max_files} (единый файл)'
    elif obj_count == 0 and not pdf_count:
        files_bar_value = 2
        files_text = f'~2 / {max_files} (ориентир · 0 объектов)'
    else:
        if kind == 'system':
            low, high = 7, 10
        elif starter_project:
            low = high = 3
        elif 'WINCC_FLEX' in env:
            low,high = 2,5
        elif 'CLASSIC' in env:
            low, high = (4, 7) if obj_count < 15 else (6, 8)
        elif 'TIA' in env:
            low, high = (4, 7) if obj_count < 15 else (6, 9)
        else:
            low, high = 5, 8
        if pdf_count is not None:
            extra_pdf_md = (1 + pdf_count) if pdf_count > 0 else 0
            extra_pdf_bin = pdf_count if effective_pdfs else 0
            low = min(max_files, low + extra_pdf_md + extra_pdf_bin)
            high = min(max_files, high + extra_pdf_md + extra_pdf_bin)
        elif effective_pdfs:
            low = min(max_files, low + 1)
            high = max_files
        files_bar_value = max(1, min(max_files, round((low + high) / 2)))
        suffix = ' + .pdf' if effective_pdfs else ''
        if low == high:
            files_text = f'~{low} / {max_files} (ориентир{suffix})'
        else:
            files_text = f'~{low}–{high} / {max_files} (ориентир{suffix})'
    files_state = _quota_state(files_bar_value, max_files)

    # 2. Honest size estimate (never reads disk; states clearly when size is unknown/estimated).
    raw_bytes = None
    for key in ('estimated_bytes', 'total_bytes', 'bytes'):
        candidate = target.get(key)
        if isinstance(candidate, (int, float)) and candidate > 0:
            raw_bytes = float(candidate)
            break

    pdf_tail = ' + .pdf' if effective_pdfs else ''
    if raw_bytes is not None:
        est_mb = raw_bytes / (1024.0 * 1024.0)
        size_bar_value = min(max_mb, max(1, round(est_mb)))
        if est_mb < 1.0:
            size_text = f'< 1 / {max_mb} МБ{pdf_tail}'
        elif est_mb > max_mb:
            size_text = f'~{est_mb:.1f} → лимит {max_mb} МБ{pdf_tail}'
        else:
            size_text = f'~{est_mb:.1f} / {max_mb} МБ{pdf_tail}'
        size_state = _quota_state(est_mb, max_mb)
    elif obj_count > 0:
        est_mb = (obj_count * _EST_KB_PER_OBJECT) / 1024.0
        # Slight upward buffer for multi-file prompt/index headers and potential binary PDFs.
        bar_mb = est_mb + (8.0 if effective_pdfs else 0.0)
        size_bar_value = min(max_mb, max(2, round(bar_mb)))
        if est_mb < 1.0:
            size_text = f'< 1 МБ · ориентир ({obj_count} об.){pdf_tail} · лимит {max_mb} МБ'
        elif est_mb > max_mb:
            size_text = f'ориентир >{max_mb} МБ → усечение до {max_mb} МБ{pdf_tail}'
        else:
            size_text = f'~{est_mb:.1f} / {max_mb} МБ · ориентир ({obj_count} об.){pdf_tail}'
        size_state = _quota_state(bar_mb, max_mb)
    else:
        size_bar_value = 0
        size_text = f'размер неизвестен · лимит {max_mb} МБ'
        size_state = 'ok'

    # 3. Header pill summary.
    if not is_full:
        badge_text = f'1 файл · до {max_mb} МБ'
        badge_tone = 'ready' if size_state == 'ok' else 'partial'
    elif effective_pdfs:
        badge_text = f'До {max_files} файлов (+ PDF) · до {max_mb} МБ'
        badge_tone = 'partial' if (files_state != 'ok' or size_state != 'ok') else 'running'
    else:
        badge_text = f'До {max_files} файлов · до {max_mb} МБ'
        badge_tone = 'partial' if (files_state != 'ok' or size_state != 'ok') else 'running'

    # 4. Compact preview of planned output files (kept concise to avoid horizontal wrapping).
    if not is_full:
        structure_lines = [
            f'{folder_name}/{folder_name}.md — системный промпт + все слои (A/B/C) в одном файле',
        ]
    else:
        layer_a = '01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ · 02_ТЕГИ · 05_XREF · 06_СХЕМЫ_ИНДЕКС (.md)'
        if starter_project:
            layer_a = '01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md'
            layer_b = '05b_ПРИВОДА_STARTER.md'
        elif 'WINCC_FLEX' in env and kind == 'project':
            layer_a = '01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md · 05_СВЯЗИ_XREF_СВОДКА.md'
            layer_b = '07_HMI_ЭКРАНЫ_И_СКРИПТЫ.md · 08_HMI_ВСЕ_ТЕГИ.md'
        elif 'CLASSIC' in env and kind == 'project':
            layer_b = '03_ЛОГИКА_ПЛК.md · 04_БЛОКИ_ДАННЫХ_DB.md · 09_XREF_ПОСТРОЧНЫЙ.csv'
        elif 'TIA' in env and kind == 'project':
            layer_b = '03_ЛОГИКА_ПЛК.md · 04_БЛОКИ_ДАННЫХ_DB.md · 07–08_HMI_*.md'
        else:
            layer_b = '03_ЛОГИКА_ПЛК.md · 04_БЛОКИ_ДАННЫХ_DB.md · 07–08_HMI_*.md · 09_XREF.csv'
            if kind == 'system' and 'STARTER' in env:
                layer_b += ' · 05b_ПРИВОДА_STARTER.md'
        if effective_pdfs:
            layer_c = 'Слой C (+ PDF): 10+_СХЕМА_*.md + NN_PDF_*.pdf (оригиналы ≤ 15 файлов / 100 МБ)'
        else:
            layer_c = 'Слой C (схемы): 10+_СХЕМА_*.md (очищенный текст PDF, авто-упаковка ≤ 15 файлов)'
        structure_lines = [
            f'{folder_name}/00_ИНСТРУКЦИЯ_И_ПРОМПТ.md — системный промпт, карта слоёв и пробелы',
            f'  ├─ Слой A (ядро): {layer_a}',
            f'  ├─ Слой B (исходники): {layer_b}',
        ]
        if starter_project and pdf_count != 0:
            structure_lines.append('  └─ При наличии PDF: 06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС.md и файлы слоя C')
            structure_lines.append(f'     {layer_c}')
        elif not starter_project:
            structure_lines.append(f'  └─ {layer_c}')

    return {
        'files_bar_value': files_bar_value,
        'files_max': max_files,
        'files_text': files_text,
        'files_quota_state': files_state,
        'size_bar_value': size_bar_value,
        'size_max': max_mb,
        'size_text': size_text,
        'size_quota_state': size_state,
        'badge_text': badge_text,
        'badge_tone': badge_tone,
        'structure_lines': structure_lines,
    }


class _PresetCard(QFrame):
    """Clickable export preset card synchronized with an embedded ``QRadioButton``."""

    def __init__(
        self,
        radio: QRadioButton,
        badge_text: str,
        badge_tone: str,
        description: str,
        parent=None,
    ) -> None:
        """Build a compact clickable preset card.

        Parameters:
            radio: Bound ``QRadioButton`` (``mode_full`` or ``mode_light``).
            badge_text: Short limit badge shown in the top-right status pill.
            badge_tone: Canonical status pill tone (e.g. ``'running'``, ``'neutral'``).
            description: Concise explanatory caption shown under the radio title.
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.radio = radio
        self.setObjectName('chatPresetCard')
        self.setProperty('selected', radio.isChecked())
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(68)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        box = QVBoxLayout(self)
        box.setContentsMargins(10, 8, 10, 8)
        box.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        top.addWidget(self.radio, 1)

        self.badge = QLabel(badge_text)
        self.badge.setObjectName('statusPill')
        self.badge.setProperty('tone', badge_tone)
        self.badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        top.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        box.addLayout(top)

        self.description = QLabel(description)
        self.description.setObjectName('chatPresetMeta')
        self.description.setWordWrap(True)
        self.description.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        box.addWidget(self.description)

        self.radio.toggled.connect(self.set_selected)

    def set_selected(self, selected: bool) -> None:
        """Sync visual card border/fill with the bound radio button state."""
        flag = bool(selected)
        if bool(self.property('selected')) == flag:
            return
        self.setProperty('selected', flag)
        _repolish(self)

    def is_selected(self) -> bool:
        """Return ``True`` when this preset card is currently active."""
        return bool(self.property('selected'))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.radio.setChecked(True)
            self.radio.setFocus()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.radio.setChecked(True)
            event.accept()
            return
        super().keyPressEvent(event)


class ChatExportDialog(LibraryDialog):
    """Modal picker for single System Pack or Project Pack AI-chat export."""

    def __init__(
        self,
        targets: dict[str, Any],
        parent=None,
        *,
        preselect: tuple[str, str] | None = None,
    ) -> None:
        """Build the dialog from ``coordinator.ai_pack.list_snapshot_chat_targets`` output.

        Parameters:
            targets: Dict containing ``chat_root``, ``systems``, and ``projects``.
            parent: Parent QWidget for modal centering/backdrop.
            preselect: Optional ``(kind, id)`` tuple (e.g. ``('system', sid)`` or
                ``('project', pid)``) to highlight initially.
        """
        super().__init__(parent)
        self.setWindowTitle('Экспорт для ИИ-чата')
        self.resize(860, 640)
        self.setMinimumSize(720, 560)
        self._chat_root = Path(targets.get('chat_root') or 'Chat')
        self._selected: dict[str, Any] | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(KitIcon('file'))
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        heading = QLabel('Экспорт для ИИ-чата')
        heading.setObjectName('dialogTitle')
        title_col.addWidget(heading)
        hint = QLabel(
            'Выберите одну систему (System Pack) или один проект для экспорта в Chat.'
        )
        hint.setWordWrap(True)
        hint.setObjectName('selectionSummary')
        title_col.addWidget(hint)
        header.addLayout(title_col, 1)
        layout.addLayout(header)

        self.filter = QLineEdit()
        self.filter.setPlaceholderText('Найти систему или проект…')
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._apply_filter)
        layout.addWidget(self.filter)

        self.tree = QTreeWidget()
        self.tree.setObjectName('sourceSelectionTree')
        self.tree.setHeaderLabels([tr('Система / Проект'), tr('Тип'), tr('Объектов в снимке')])
        self.tree.setRootIsDecorated(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.tree.setMinimumHeight(130)
        self.tree.setColumnWidth(0, 380)
        self.tree.setColumnWidth(1, 160)
        self.tree.header().setStretchLastSection(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        layout.addWidget(self.tree, 1)

        first_selectable: QTreeWidgetItem | None = None
        preselected_item: QTreeWidgetItem | None = None

        systems = sorted(targets.get('systems', ()), key=lambda x: natural_key(x.get('display_name', '')))
        projects = sorted(targets.get('projects', ()), key=lambda x: natural_key(x.get('display_name', '')))

        if systems:
            sys_group = QTreeWidgetItem([tr('Системы (System Pack)'), '', tr(f'{len(systems)} шт.')])
            font = sys_group.font(0)
            font.setBold(True)
            sys_group.setFont(0, font)
            sys_group.setFlags(sys_group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.tree.addTopLevelItem(sys_group)
            for s in systems:
                info = tr(f'{s["indexed_member_count"]}/{s["member_count"]} проектов · {s["object_count"]} объектов')
                item = QTreeWidgetItem([s['display_name'], 'System Pack', info])
                item.setData(0, ROLE, s)
                sys_group.addChild(item)
                if first_selectable is None:
                    first_selectable = item
                if preselect == ('system', s['id']):
                    preselected_item = item
            sys_group.setExpanded(True)

        if projects:
            proj_group = QTreeWidgetItem([tr('Отдельные проекты (Project Pack)'), '', tr(f'{len(projects)} шт.')])
            font = proj_group.font(0)
            font.setBold(True)
            proj_group.setFont(0, font)
            proj_group.setFlags(proj_group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.tree.addTopLevelItem(proj_group)
            for p in projects:
                env_label = p.get('environment') or 'Project Pack'
                item = QTreeWidgetItem([p['display_name'], env_label, tr(f'{p["object_count"]} объектов')])
                item.setData(0, ROLE, p)
                proj_group.addChild(item)
                if first_selectable is None:
                    first_selectable = item
                if preselect == ('project', p['id']):
                    preselected_item = item
            proj_group.setExpanded(True)

        # Compact export preset cards synchronized with mode_full / mode_light
        preset_frame = QFrame()
        preset_frame.setObjectName('kitIndexPanel')
        preset_box = QVBoxLayout(preset_frame)
        preset_box.setContentsMargins(10, 8, 10, 8)
        preset_box.setSpacing(6)

        preset_title = QLabel('Формат выгрузки')
        preset_title.setObjectName('kitIndexTitle')
        preset_box.addWidget(preset_title)

        self.mode_group = QButtonGroup(self)
        self.mode_full = QRadioButton('Пакет для ИИ')
        self.mode_light = QRadioButton('Единый файл (.md)')
        self.mode_full.setChecked(True)
        self.mode_group.addButton(self.mode_full)
        self.mode_group.addButton(self.mode_light)

        cards_row = QHBoxLayout()
        cards_row.setContentsMargins(0, 0, 0, 0)
        cards_row.setSpacing(8)
        self.card_full = _PresetCard(
            self.mode_full,
            f'до {MAX_CHAT_FILES} файлов',
            'running',
            '00_ИНСТРУКЦИЯ_И_ПРОМПТ.md + 3 слоя исходников (без ZIP, до 100 МБ).',
            preset_frame,
        )
        self.card_light = _PresetCard(
            self.mode_light,
            '1 файл',
            'neutral',
            'Вся выгрузка и промпт в одном .md-файле (удобно для небольших проектов).',
            preset_frame,
        )
        cards_row.addWidget(self.card_full, 1)
        cards_row.addWidget(self.card_light, 1)
        preset_box.addLayout(cards_row)

        self.mode_full.toggled.connect(self._update_preview)
        self.mode_light.toggled.connect(self._update_preview)

        self.attach_pdfs = QCheckBox(
            'Приложить оригиналы PDF-схем (для визуальной проверки контактов, в рамках 15 файлов и 100 МБ)'
        )
        self.attach_pdfs.setChecked(False)
        self.attach_pdfs.toggled.connect(self._update_preview)
        preset_box.addWidget(self.attach_pdfs)
        layout.addWidget(preset_frame)

        # AI chat quota estimates & compact file structure preview
        self.quota_panel = QFrame()
        self.quota_panel.setObjectName('chatQuotaPanel')
        quota_box = QVBoxLayout(self.quota_panel)
        quota_box.setContentsMargins(10, 8, 10, 8)
        quota_box.setSpacing(6)

        quota_header = QHBoxLayout()
        quota_header.setContentsMargins(0, 0, 0, 0)
        quota_header.setSpacing(8)
        quota_heading = QLabel('Лимиты ИИ-чата и состав выгрузки')
        quota_heading.setObjectName('chatQuotaHeading')
        quota_header.addWidget(quota_heading, 1)
        self.quota_badge = QLabel(f'До {MAX_CHAT_FILES} файлов · до {MAX_CHAT_MB} МБ')
        self.quota_badge.setObjectName('statusPill')
        self.quota_badge.setProperty('tone', 'running')
        quota_header.addWidget(self.quota_badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        quota_box.addLayout(quota_header)

        bars_row = QHBoxLayout()
        bars_row.setContentsMargins(0, 0, 0, 0)
        bars_row.setSpacing(14)

        files_col = QVBoxLayout()
        files_col.setContentsMargins(0, 0, 0, 0)
        files_col.setSpacing(4)
        files_head = QHBoxLayout()
        files_head.setContentsMargins(0, 0, 0, 0)
        files_title = QLabel(f'Файлы (до {MAX_CHAT_FILES})')
        files_title.setObjectName('chatQuotaLabel')
        self.files_quota_label = QLabel(f'— / {MAX_CHAT_FILES}')
        self.files_quota_label.setObjectName('chatQuotaValue')
        files_head.addWidget(files_title)
        files_head.addStretch(1)
        files_head.addWidget(self.files_quota_label)
        files_col.addLayout(files_head)
        self.files_bar = QProgressBar()
        self.files_bar.setObjectName('kitIndexTrack')
        self.files_bar.setRange(0, MAX_CHAT_FILES)
        self.files_bar.setValue(0)
        self.files_bar.setTextVisible(False)
        files_col.addWidget(self.files_bar)
        bars_row.addLayout(files_col, 1)

        size_col = QVBoxLayout()
        size_col.setContentsMargins(0, 0, 0, 0)
        size_col.setSpacing(4)
        size_head = QHBoxLayout()
        size_head.setContentsMargins(0, 0, 0, 0)
        size_title = QLabel(f'Оценка объёма (до {MAX_CHAT_MB} МБ)')
        size_title.setObjectName('chatQuotaLabel')
        self.size_quota_label = QLabel(f'— / {MAX_CHAT_MB} МБ')
        self.size_quota_label.setObjectName('chatQuotaValue')
        size_head.addWidget(size_title)
        size_head.addStretch(1)
        size_head.addWidget(self.size_quota_label)
        size_col.addLayout(size_head)
        self.size_bar = QProgressBar()
        self.size_bar.setObjectName('kitIndexTrack')
        self.size_bar.setRange(0, MAX_CHAT_MB)
        self.size_bar.setValue(0)
        self.size_bar.setTextVisible(False)
        size_col.addWidget(self.size_bar)
        bars_row.addLayout(size_col, 1)

        quota_box.addLayout(bars_row)

        self.structure_preview = QLabel()
        self.structure_preview.setObjectName('chatStructurePreview')
        self.structure_preview.setProperty('mono', True)
        self.structure_preview.setTextFormat(Qt.TextFormat.PlainText)
        self.structure_preview.setWordWrap(True)
        self.structure_preview.setMinimumHeight(74)
        self.structure_preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        mono_font = QFont()
        mono_font.setFamilies(list(FONT_MONO_FAMILIES))
        mono_font.setPixelSize(11)
        self.structure_preview.setFont(mono_font)
        quota_box.addWidget(self.structure_preview)

        layout.addWidget(self.quota_panel)

        self.destination_preview = QLabel()
        self.destination_preview.setObjectName('selectionSummary')
        self.destination_preview.setWordWrap(True)
        layout.addWidget(self.destination_preview)

        self.error = QLabel()
        self.error.setObjectName('notice')
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setText('Выгрузить в Chat')
        self.ok_button.setObjectName('primaryButton')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.tree.currentItemChanged.connect(self._on_current_changed)
        self.tree.itemDoubleClicked.connect(lambda item, _col: self._submit() if item and item.data(0, ROLE) else None)

        initial = preselected_item or first_selectable
        if initial is not None:
            self.tree.setCurrentItem(initial)
        self._update_preview()

    def _apply_filter(self, text: str) -> None:
        query = text.casefold().strip()
        for idx in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(idx)
            visible_children = 0
            for c_idx in range(group.childCount()):
                child = group.child(c_idx)
                hide = bool(query) and (query not in child.text(0).casefold())
                child.setHidden(hide)
                if not hide:
                    visible_children += 1
            group.setHidden(bool(query) and visible_children == 0)

    def _on_current_changed(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        data = current.data(0, ROLE) if current is not None else None
        self._selected = data if isinstance(data, dict) else None
        self.error.hide()
        self._update_preview()

    def _apply_quota_bar(self, bar: QProgressBar, value: int, limit: int, state: str) -> None:
        bar.setRange(0, max(1, limit))
        bar.setValue(max(0, min(limit, value)))
        if bar.property('quotaState') != state:
            bar.setProperty('quotaState', state)
            _repolish(bar)

    def _update_preview(self, *_args) -> None:
        is_full = self.mode_full.isChecked()
        self.card_full.set_selected(is_full)
        self.card_light.set_selected(not is_full)

        self.attach_pdfs.setEnabled(is_full)
        self.attach_pdfs.setToolTip(
            '' if is_full else 'Оригинальные .pdf файлы можно приложить только в многофайловом режиме «Пакет для ИИ».'
        )

        plan = estimate_chat_export_plan(
            self._selected,
            mode='full' if is_full else 'light',
            attach_pdfs=bool(self.attach_pdfs.isChecked()),
        )
        self._apply_quota_bar(self.files_bar, plan['files_bar_value'], plan['files_max'], plan['files_quota_state'])
        self.files_quota_label.setText(plan['files_text'])
        self._apply_quota_bar(self.size_bar, plan['size_bar_value'], plan['size_max'], plan['size_quota_state'])
        self.size_quota_label.setText(plan['size_text'])
        self.quota_badge.setText(plan['badge_text'])
        if self.quota_badge.property('tone') != plan['badge_tone']:
            self.quota_badge.setProperty('tone', plan['badge_tone'])
            _repolish(self.quota_badge)
        self.structure_preview.setText('\n'.join(plan['structure_lines']))

        if not self._selected:
            self.destination_preview.setText('Выберите одну систему или один проект из списка выше.')
            self.ok_button.setEnabled(False)
            return
        folder_name = self._selected['folder_name']
        target_dir = self._chat_root / folder_name
        if not is_full:
            preview = f'Обычный путь к файлу: {target_dir / (folder_name + ".md")}'
        elif self.attach_pdfs.isChecked():
            preview = f'Обычный путь к папке: {target_dir} (до 15 файлов: 00_ИНСТРУКЦИЯ_И_ПРОМПТ.md … + оригиналы .pdf)'
        else:
            preview = f'Обычный путь к папке: {target_dir} (до 15 файлов: 00_ИНСТРУКЦИЯ_И_ПРОМПТ.md … 10+_СХЕМА_*.md)'
        self.destination_preview.setText(
            preview + '\nПри конфликте имён папка получит суффикс. Точный путь появится после выгрузки.'
        )
        self.ok_button.setEnabled(True)

    def selection(self) -> dict[str, Any] | None:
        """Return ``{kind, id, display_name, folder_name, mode, attach_source_pdfs}`` for the accepted choice."""
        if not self._selected:
            return None
        is_full = self.mode_full.isChecked()
        return {
            **self._selected,
            'mode': 'full' if is_full else 'light',
            'attach_source_pdfs': bool(is_full and self.attach_pdfs.isChecked()),
        }

    def _submit(self) -> None:
        if not self._selected:
            self.error.setText('Выберите одну систему (System Pack) или один проект.')
            self.error.show()
            return
        self.accept()
