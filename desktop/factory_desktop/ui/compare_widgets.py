"""Unified comparison UI components shared by Library (VersionComparison) and Backup History (BackupComparisonDialog).

Provides one consistent engineering diff experience across the entire desktop app:
- Compact horizontal KPI filter chips (~34px tall) with active/tone QSS styling.
- Theme-aware, non-truncated status pills with full descriptive text preserved in
  model data and tooltips.
- Monospace code/diff viewer with line-number gutters, Unified + synchronized
  Side-by-Side («Было / Стало») modes, hunk navigation (↑/↓), inline find, copy,
  full-width expand toggle, and large-diff pagination via ``SourcePager``.
- Reusable ``RawComparisonPanel`` shared verbatim by both RAW version comparison
  in the Library and the Engineering Objects (RAW) tab in Backup Comparison.
"""
from __future__ import annotations

from collections import Counter
import difflib
import math
from typing import Callable

from PySide6.QtCore import QEvent, QRect, QSignalBlocker, QSize, QTimer, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QPainter,
    QPalette,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from factory_desktop.i18n import current_language, tr
from factory_desktop.services.pack_compare import (
    STARTER_SEMANTIC_MEMBERS,
    compare_members,
    is_tia_xml_raw,
    starter_semantic_diff,
    text_diff,
    tia_xml_semantic_diff,
    winccflex_comparable,
    winccflex_semantic_diff,
)
from factory_desktop.services.preview import MAX_SELECTED_BYTES, preview_raw
from .source_pager import SourcePager
from .theme import (
    FONT_MONO_FAMILIES,
    FONT_UI_FAMILIES,
    palette,
    status_pill_tokens,
)
from .ui_kit import LoadingIndicator, paint_status_pill

LABELS = {
    'SAME': 'Совпадает SHA-256',
    'SAME_CONTENT': 'Совпадает содержимое XML',
    'CHANGED': 'Изменён',
    'ADDED': 'Есть только в новой версии',
    'ABSENT': 'Нет в полной новой версии',
    'MISSING_UNKNOWN': 'Нет в частичной версии: удаление не доказано',
    'EXCLUDED_BY_PROFILE': 'Исключено профилем Compact',
}

STATE_TONES = {
    'SAME': 'neutral',
    'SAME_CONTENT': 'neutral',
    'CHANGED': 'partial',
    'ADDED': 'ready',
    'ABSENT': 'error',
    # Absence in a partial export is never proven deletion, so keep amber warning tone.
    'MISSING_UNKNOWN': 'partial',
    'EXCLUDED_BY_PROFILE': 'neutral',
}

SHORT_PILL_LABELS = {
    'SAME': 'Совпадает',
    'SAME_CONTENT': 'XML совп.',
    'CHANGED': 'Изменён',
    'ADDED': 'Новый',
    'REMOVED': 'Удалён',
    'ABSENT': 'Нет в новой',
    'MISSING_UNKNOWN': 'Нет (неполн.)',
    'EXCLUDED_BY_PROFILE': 'Вне Compact',
}

FILTER_ALL = 'ALL'
FILTER_DIFF = 'DIFF'
FILTER_CHANGED = 'CHANGED'
FILTER_ADDED = 'ADDED'
FILTER_MISSING = 'MISSING'
FILTER_SAME = 'SAME'

FILTER_LABELS = {
    FILTER_ALL: 'Все',
    FILTER_DIFF: 'Только отличия',
    FILTER_CHANGED: 'Изменены',
    FILTER_ADDED: 'Новые',
    FILTER_MISSING: 'Нет в новой',
    FILTER_SAME: 'Совпадают',
}

FILTER_STATES = {
    FILTER_ALL: None,
    FILTER_DIFF: frozenset({'CHANGED', 'ADDED', 'ABSENT', 'MISSING_UNKNOWN'}),
    FILTER_CHANGED: frozenset({'CHANGED'}),
    FILTER_ADDED: frozenset({'ADDED'}),
    FILTER_MISSING: frozenset({'ABSENT', 'MISSING_UNKNOWN'}),
    FILTER_SAME: frozenset({'SAME', 'SAME_CONTENT'}),
}

FILTER_ALIASES = {
    'ALL': FILTER_ALL,
    'DIFF': FILTER_DIFF,
    'DIFFS': FILTER_DIFF,
    'CHANGED': FILTER_CHANGED,
    'ADDED': FILTER_ADDED,
    'MISSING': FILTER_MISSING,
    'ABSENT': FILTER_MISSING,
    'MISSING_UNKNOWN': FILTER_MISSING,
    'SAME': FILTER_SAME,
}

_DIFF_ALPHA_DARK = 180
_DIFF_ALPHA_LIGHT = 215
_SBS_MAX_DIFF_LINES = 8000

_DIFF_SUMMARY_PREFIXES = (
    '--- ', '+++ ', '@@ ', 'Изменено', 'Добавлено', 'Удалено', 'Нет наблюдения',
    'Без изменений', 'Ограничения', 'Полнота', 'Текст совпадает', 'Выберите объект',
    'Нет объектов', 'Чтение выбранного', 'Файл пуст', '// Показана только часть',
    'Не удалось открыть исходник:', 'Для этого объекта ', 'Сравнение ',
    'Инженерное содержимое XML',
    'Привод:', 'Параметры:', 'Теги:', 'Экраны:', 'Аварии:', 'Скрипты:', 'Соединения:',
)


def enable_dialog_window_controls(dialog: QDialog, width: int, height: int) -> None:
    """Enable minimize/maximize controls and size a dialog comfortably within screen bounds."""
    dialog.setWindowFlags(
        dialog.windowFlags()
        | Qt.WindowType.WindowMinimizeButtonHint
        | Qt.WindowType.WindowMaximizeButtonHint
        | Qt.WindowType.WindowCloseButtonHint
    )
    target_w, target_h = int(width), int(height)
    screen = QApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        if avail.width() > 0 and avail.height() > 0:
            target_w = min(target_w, max(dialog.minimumWidth(), avail.width() - 48))
            target_h = min(target_h, max(dialog.minimumHeight(), avail.height() - 60))
    dialog.resize(target_w, target_h)


def resolve_widget_theme(widget) -> str:
    """Resolve active UI theme (``'dark'`` or ``'light'``) for a widget."""
    explicit = getattr(widget, 'theme', None)
    if explicit in ('dark', 'light'):
        return explicit
    widget.ensurePolished()
    if widget.testAttribute(Qt.WidgetAttribute.WA_SetPalette) or bool(widget.styleSheet()):
        return 'dark' if widget.palette().color(QPalette.ColorRole.Base).lightness() < 128 else 'light'
    owner = widget.parentWidget()
    while owner is not None:
        owner_theme = getattr(owner, 'theme', None)
        if owner_theme in ('dark', 'light'):
            return owner_theme
        owner = owner.parentWidget()
    return 'dark' if widget.palette().color(QPalette.ColorRole.Base).lightness() < 128 else 'light'


def diff_line_background(marker: str, theme_name: str) -> QColor:
    """Return a soft, WCAG-friendly background ``QColor`` for ``+`` / ``-`` diff lines."""
    tone = 'ready' if marker == '+' else 'error'
    tokens = status_pill_tokens(tone, theme_name)
    color = QColor(tokens['bg'])
    color.setAlpha(_DIFF_ALPHA_DARK if theme_name == 'dark' else _DIFF_ALPHA_LIGHT)
    return color


def build_diff_extra_selections(document, theme_name: str) -> list[QTextEdit.ExtraSelection]:
    """Build full-width ``ExtraSelection`` highlights for ``+`` and ``-`` diff blocks."""
    plus_fmt = QTextCharFormat()
    plus_fmt.setBackground(diff_line_background('+', theme_name))
    plus_fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)

    minus_fmt = QTextCharFormat()
    minus_fmt.setBackground(diff_line_background('-', theme_name))
    minus_fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)

    selections: list[QTextEdit.ExtraSelection] = []
    block = document.begin()
    while block.isValid():
        text = block.text()
        if text.startswith('+') and not text.startswith('+++ '):
            fmt = plus_fmt
        elif text.startswith('-') and not text.startswith('--- '):
            fmt = minus_fmt
        else:
            fmt = None
        if fmt is not None:
            selection = QTextEdit.ExtraSelection()
            selection.format = fmt
            cursor = QTextCursor(block)
            cursor.clearSelection()
            selection.cursor = cursor
            selections.append(selection)
        block = block.next()
    return selections


def localize_diff_text(text: str) -> str:
    """Translate generated diff/header summary lines without altering user PLC comments."""
    if not text or current_language() == 'ru':
        return text
    out = []
    for line in text.split('\n'):
        stripped = line.lstrip()
        if stripped.startswith(_DIFF_SUMMARY_PREFIXES):
            out.append(tr(line))
        else:
            out.append(line)
    return '\n'.join(out)


class DiffHighlighter(QSyntaxHighlighter):
    """Color unified diff markers using ``theme.py`` palette tokens."""

    def __init__(self, document):
        super().__init__(document)
        self._styles: dict[str, QTextCharFormat] = {}

    def set_theme(self, dark: bool) -> None:
        theme_name = 'dark' if dark else 'light'
        colors = {
            '+': status_pill_tokens('ready', theme_name)['fg'],
            '-': status_pill_tokens('error', theme_name)['fg'],
            '@': status_pill_tokens('running', theme_name)['fg'],
        }
        self._styles = {}
        for marker, value in colors.items():
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(value))
            self._styles[marker] = fmt
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        if text and text[0] in self._styles:
            self.setFormat(0, len(text.encode('utf-16-le')) // 2, self._styles[text[0]])


def build_side_by_side_alignment(
    before_text: str,
    after_text: str,
) -> tuple[list[str], list[str], list[str], list[str], list[str], list[str], list[int]]:
    """Build synchronized side-by-side lines, line-number labels, row kinds, and hunk start lines."""
    old_lines = before_text.splitlines() if before_text else []
    new_lines = after_text.splitlines() if after_text else []

    left_lines: list[str] = []
    right_lines: list[str] = []
    left_nums: list[str] = []
    right_nums: list[str] = []
    left_kinds: list[str] = []
    right_kinds: list[str] = []
    hunk_rows: list[int] = []

    if len(old_lines) + len(new_lines) > _SBS_MAX_DIFF_LINES:
        n = max(len(old_lines), len(new_lines))
        for i in range(n):
            ol = old_lines[i] if i < len(old_lines) else ''
            nl = new_lines[i] if i < len(new_lines) else ''
            left_lines.append(ol)
            right_lines.append(nl)
            left_nums.append(str(i + 1) if i < len(old_lines) else '')
            right_nums.append(str(i + 1) if i < len(new_lines) else '')
            same = (i < len(old_lines) and i < len(new_lines) and ol == nl)
            left_kinds.append('equal' if same else ('minus' if i < len(old_lines) else 'pad'))
            right_kinds.append('equal' if same else ('plus' if i < len(new_lines) else 'pad'))
            if not same and (not hunk_rows or hunk_rows[-1] != i - 1):
                hunk_rows.append(i)
        return left_lines, right_lines, left_nums, right_nums, left_kinds, right_kinds, hunk_rows

    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            for k in range(i2 - i1):
                left_lines.append(old_lines[i1 + k])
                right_lines.append(new_lines[j1 + k])
                left_nums.append(str(i1 + k + 1))
                right_nums.append(str(j1 + k + 1))
                left_kinds.append('equal')
                right_kinds.append('equal')
        else:
            hunk_rows.append(len(left_lines))
            span = max(i2 - i1, j2 - j1)
            for k in range(span):
                has_l = (i1 + k) < i2
                has_r = (j1 + k) < j2
                left_lines.append(old_lines[i1 + k] if has_l else '')
                right_lines.append(new_lines[j1 + k] if has_r else '')
                left_nums.append(str(i1 + k + 1) if has_l else '')
                right_nums.append(str(j1 + k + 1) if has_r else '')
                left_kinds.append('minus' if has_l else 'pad')
                right_kinds.append('plus' if has_r else 'pad')

    return left_lines, right_lines, left_nums, right_nums, left_kinds, right_kinds, hunk_rows


class CompactFilterChip(QFrame):
    """Compact horizontal KPI filter chip (~34px tall) with active/tone QSS state."""

    clicked = Signal(str)

    def __init__(self, filter_key: str, caption: str, value: str, tone: str, tooltip: str = '', parent=None):
        super().__init__(parent)
        self.filter_key = filter_key
        self.setObjectName('backupCompactChip')
        self.setProperty('filterCard', True)
        self.setProperty('tone', tone)
        self.setProperty('active', False)
        self.setFixedHeight(34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(f'{caption}: {value}')
        if tooltip:
            self.setToolTip(tooltip)

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 10, 4)
        row.setSpacing(6)
        self.value = QLabel(value)
        self.value.setObjectName('kitMetricValue')
        self.value.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.caption = QLabel(caption)
        self.caption.setObjectName('kitMetricCaption')
        self.caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.value)
        row.addWidget(self.caption, 1)

    def is_active(self) -> bool:
        return bool(self.property('active'))

    def set_active(self, active: bool) -> None:
        flag = bool(active)
        if bool(self.property('active')) == flag:
            return
        self.setProperty('active', flag)
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.filter_key)
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.clicked.emit(self.filter_key)
            event.accept()
            return
        super().keyPressEvent(event)


class CompactStatePillDelegate(QStyledItemDelegate):
    """Render concise, non-truncated status pills while keeping full descriptive text in tooltips."""

    def __init__(self, theme_resolver, tones_map: dict[str, str], parent=None):
        super().__init__(parent)
        self._theme_resolver = theme_resolver
        self._tones = tones_map

    def _pill_text_and_tone(self, index) -> tuple[str, str]:
        row = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
        state = row.get('state') if isinstance(row, dict) else 'SAME'
        short = SHORT_PILL_LABELS.get(state)
        text = tr(short) if short else str(index.data(Qt.ItemDataRole.DisplayRole) or '')
        tone = self._tones.get(state, 'neutral')
        return text, tone

    def paint(self, painter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ''
        opt.icon = QIcon()
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        text, tone = self._pill_text_and_tone(index)
        colors = palette(self._theme_resolver())
        paint_status_pill(painter, option.rect.adjusted(6, 3, -6, -3), text, tone, colors, show_dot=True)

    def sizeHint(self, option, index) -> QSize:
        base = super().sizeHint(option, index)
        text, _ = self._pill_text_and_tone(index)
        font = QFont()
        font.setFamilies(list(FONT_UI_FAMILIES))
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        text_w = math.ceil(QFontMetricsF(font).horizontalAdvance(text))
        return QSize(max(min(176, text_w + 40), 94), max(base.height(), 30))


class _LineNumberGutter(QWidget):
    """Lightweight line-number margin attached to ``CodeDiffEditor``."""

    def __init__(self, editor: 'CodeDiffEditor'):
        super().__init__(editor)
        self._editor = editor

    def sizeHint(self) -> QSize:
        return QSize(self._editor.gutter_width(), 0)

    def paintEvent(self, event) -> None:
        self._editor.paint_gutter(event)


class CodeDiffEditor(QPlainTextEdit):
    """Read-only monospace code/diff editor with theme-aware line-number gutter."""

    def __init__(self, obj_name: str, theme_resolver, parent=None):
        super().__init__(parent)
        self._theme_resolver = theme_resolver
        self._custom_line_nums: list[str] | None = None
        self.setObjectName(obj_name)
        self.setProperty('mono', True)
        font = QFont()
        font.setFamilies(list(FONT_MONO_FAMILIES))
        font.setPixelSize(13)
        self.setFont(font)
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)

        self._gutter = _LineNumberGutter(self)
        self.blockCountChanged.connect(self._update_gutter_width)
        self.updateRequest.connect(self._update_gutter_area)
        self._update_gutter_width(0)

    def set_custom_line_numbers(self, numbers: list[str] | None) -> None:
        self._custom_line_nums = numbers
        self._update_gutter_width(self.blockCount())
        self._gutter.update()

    def gutter_width(self) -> int:
        digits = max(3, len(str(max(1, self.blockCount()))))
        return 14 + self.fontMetrics().horizontalAdvance('9') * digits

    def _update_gutter_width(self, _count: int) -> None:
        self.setViewportMargins(self.gutter_width(), 0, 0, 0)

    def _update_gutter_area(self, rect: QRect, dy: int) -> None:
        if dy:
            self._gutter.scroll(0, dy)
        else:
            self._gutter.update(0, rect.y(), self._gutter.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_gutter_width(0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._gutter.setGeometry(QRect(cr.left(), cr.top(), self.gutter_width(), cr.height()))

    def paint_gutter(self, event) -> None:
        colors = palette(self._theme_resolver())
        painter = QPainter(self._gutter)
        bg = QColor(colors.get('kit_panel', colors.get('side', '#121821')))
        fg = QColor(colors.get('muted', '#647385'))
        border = QColor(colors.get('kit_line', colors.get('line', '#263244')))
        painter.fillRect(event.rect(), bg)
        painter.setPen(border)
        painter.drawLine(self._gutter.width() - 1, event.rect().top(), self._gutter.width() - 1, event.rect().bottom())

        block = self.firstVisibleBlock()
        block_num = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + round(self.blockBoundingRect(block).height())
        font_h = self.fontMetrics().height()
        painter.setFont(self.font())
        painter.setPen(fg)

        custom = self._custom_line_nums
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                if custom is not None:
                    label = custom[block_num] if block_num < len(custom) else ''
                else:
                    label = str(block_num + 1)
                if label:
                    painter.drawText(
                        0, top, self._gutter.width() - 7, font_h,
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                        label,
                    )
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())
            block_num += 1


class DualDiffPane(QWidget):
    """Engineering diff viewer supporting Unified and synchronized Side-by-Side («Было / Стало») views,
    hunk navigation (↑/↓), inline search, copy, full-width expand toggle, and optional paging."""

    expand_toggled = Signal(bool)

    def __init__(self, obj_prefix: str, theme_resolver, *, initial_hint: str, parent=None):
        super().__init__(parent)
        self._theme_resolver = theme_resolver
        self._unified_hunks: list[int] = []
        self._sbs_hunks: list[int] = []
        self._hunk_index = -1
        self._sbs_available = False
        self._sbs_left_kinds: list[str] = []
        self._sbs_right_kinds: list[str] = []
        self._syncing_scroll = False
        self._old_title = tr('Было (база)')
        self._new_title = tr('Стало (новая)')
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(1800)
        self._copy_reset_timer.timeout.connect(lambda: self.copy_btn.setText(tr('Копировать')))

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(5)

        # Full-width single-line status caption (always readable, even in Expanded mode)
        self.state_label = QLabel(initial_hint)
        self.state_label.setObjectName('kitCompareNotice')
        self.state_label.setWordWrap(False)
        self.state_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.state_label)

        # Compact 1-row viewer toolbar
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)

        self.unified_btn = QPushButton(tr('Единый diff'))
        self.unified_btn.setObjectName('backupSegBtn')
        self.unified_btn.setCheckable(True)
        self.unified_btn.setChecked(True)
        self.sbs_btn = QPushButton(tr('Было / Стало'))
        self.sbs_btn.setObjectName('backupSegBtn')
        self.sbs_btn.setCheckable(True)
        self.sbs_btn.setToolTip(tr('Двухпанельный просмотр «Было / Стало» с синхронной прокруткой'))
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_group.addButton(self.unified_btn, 0)
        self._mode_group.addButton(self.sbs_btn, 1)
        self.unified_btn.clicked.connect(lambda: self.set_view_mode(0))
        self.sbs_btn.clicked.connect(lambda: self.set_view_mode(1))
        bar.addWidget(self.unified_btn)
        bar.addWidget(self.sbs_btn)

        self.extra_toggle_slot = QHBoxLayout()
        self.extra_toggle_slot.setContentsMargins(0, 0, 0, 0)
        self.extra_toggle_slot.setSpacing(4)
        bar.addLayout(self.extra_toggle_slot)

        self.prev_hunk_btn = QPushButton('↑')
        self.prev_hunk_btn.setObjectName('backupSegBtn')
        self.prev_hunk_btn.setFixedWidth(28)
        self.prev_hunk_btn.setToolTip(tr('Предыдущее изменение'))
        self.prev_hunk_btn.clicked.connect(lambda: self.jump_hunk(-1))
        bar.addWidget(self.prev_hunk_btn)

        self.hunk_counter = QLabel('0/0')
        self.hunk_counter.setObjectName('kitCompareCounter')
        bar.addWidget(self.hunk_counter)

        self.next_hunk_btn = QPushButton('↓')
        self.next_hunk_btn.setObjectName('backupSegBtn')
        self.next_hunk_btn.setFixedWidth(28)
        self.next_hunk_btn.setToolTip(tr('Следующее изменение'))
        self.next_hunk_btn.clicked.connect(lambda: self.jump_hunk(1))
        bar.addWidget(self.next_hunk_btn)

        bar.addStretch()

        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText(tr('Найти в коде…'))
        self.find_input.setClearButtonEnabled(True)
        self.find_input.setFixedWidth(160)
        self.find_input.returnPressed.connect(self.find_next)
        bar.addWidget(self.find_input)

        self.copy_btn = QPushButton(tr('Копировать'))
        self.copy_btn.setObjectName('backupSegBtn')
        self.copy_btn.clicked.connect(self.copy_visible_text)
        bar.addWidget(self.copy_btn)

        self.expand_btn = QPushButton(tr('Шире'))
        self.expand_btn.setObjectName('backupSegBtn')
        self.expand_btn.setCheckable(True)
        self.expand_btn.setToolTip(tr('Развернуть просмотрщик на всю ширину окна'))
        self.expand_btn.toggled.connect(self._on_expand_toggled)
        bar.addWidget(self.expand_btn)
        root.addLayout(bar)

        # Optional slot above the code stack (for LoadingIndicator / SourcePager)
        self.aux_slot = QVBoxLayout()
        self.aux_slot.setContentsMargins(0, 0, 0, 0)
        self.aux_slot.setSpacing(4)
        root.addLayout(self.aux_slot)

        self.stack = QStackedWidget()

        self.unified_edit = CodeDiffEditor(f'{obj_prefix}Diff', theme_resolver, self)
        self.highlighter = DiffHighlighter(self.unified_edit.document())
        self.stack.addWidget(self.unified_edit)

        sbs_page = QWidget()
        sbs_layout = QVBoxLayout(sbs_page)
        sbs_layout.setContentsMargins(0, 0, 0, 0)
        sbs_layout.setSpacing(4)
        self.sbs_splitter = QSplitter(Qt.Orientation.Horizontal)

        left_col = QWidget()
        ll = QVBoxLayout(left_col)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(4)
        self.old_header = QLabel(self._old_title)
        self.old_header.setObjectName('backupSideHeader')
        ll.addWidget(self.old_header)
        self.old_edit = CodeDiffEditor('backupSbsOld', theme_resolver, self)
        ll.addWidget(self.old_edit, 1)

        right_col = QWidget()
        rl = QVBoxLayout(right_col)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        self.new_header = QLabel(self._new_title)
        self.new_header.setObjectName('backupSideHeader')
        rl.addWidget(self.new_header)
        self.new_edit = CodeDiffEditor('backupSbsNew', theme_resolver, self)
        rl.addWidget(self.new_edit, 1)

        self.sbs_splitter.addWidget(left_col)
        self.sbs_splitter.addWidget(right_col)
        self.sbs_splitter.setStretchFactor(0, 1)
        self.sbs_splitter.setStretchFactor(1, 1)
        sbs_layout.addWidget(self.sbs_splitter, 1)
        self.stack.addWidget(sbs_page)

        root.addWidget(self.stack, 1)

        self.old_edit.verticalScrollBar().valueChanged.connect(lambda v: self._sync_bar(self.new_edit.verticalScrollBar(), v))
        self.new_edit.verticalScrollBar().valueChanged.connect(lambda v: self._sync_bar(self.old_edit.verticalScrollBar(), v))
        self.old_edit.horizontalScrollBar().valueChanged.connect(lambda v: self._sync_bar(self.new_edit.horizontalScrollBar(), v))
        self.new_edit.horizontalScrollBar().valueChanged.connect(lambda v: self._sync_bar(self.old_edit.horizontalScrollBar(), v))
        self._update_hunk_controls()

    def _sync_bar(self, target_bar, value: int) -> None:
        if self._syncing_scroll:
            return
        self._syncing_scroll = True
        try:
            if target_bar.value() != value:
                target_bar.setValue(value)
        finally:
            self._syncing_scroll = False

    def _on_expand_toggled(self, checked: bool) -> None:
        self.expand_btn.setText(tr('Список') if checked else tr('Шире'))
        self.expand_toggled.emit(checked)

    def set_side_headers(self, old_title: str, new_title: str) -> None:
        self._old_title = old_title
        self._new_title = new_title
        self.old_header.setText(old_title)
        self.new_header.setText(new_title)

    def set_view_mode(self, mode: int) -> None:
        if mode == 1 and not self._sbs_available:
            mode = 0
        self.stack.setCurrentIndex(mode)
        with QSignalBlocker(self.unified_btn):
            self.unified_btn.setChecked(mode == 0)
        with QSignalBlocker(self.sbs_btn):
            self.sbs_btn.setChecked(mode == 1)
        self._hunk_index = 0 if self._active_hunks() else -1
        self._update_hunk_controls()

    def set_unified_page(self, text: str, line: int = 1, start: int = -1, end: int = -1) -> None:
        """Render a single paginated chunk into the Unified editor (used by ``SourcePager``)."""
        self._copy_reset_timer.stop()
        self.copy_btn.setText(tr('Копировать'))
        localized = localize_diff_text(text or '')
        self.unified_edit.setPlainText(localized)
        self.unified_edit.set_custom_line_numbers(None)
        self._unified_hunks = self._detect_unified_hunks(localized)
        self._hunk_index = 0 if self._active_hunks() else -1
        self._update_hunk_controls()
        self.refresh_theme()
        cursor = self.unified_edit.textCursor()
        if start >= 0 and end > start:
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        else:
            block = self.unified_edit.document().findBlockByNumber(max(0, line - 1))
            if block.isValid():
                cursor.setPosition(block.position())
        self.unified_edit.setTextCursor(cursor)
        self.unified_edit.centerCursor()

    def set_side_by_side_texts(self, before_text: str | None, after_text: str | None) -> None:
        """Populate (or clear) the synchronized Side-by-Side panes without disturbing Unified text."""
        if before_text is not None or after_text is not None:
            l_lines, r_lines, l_nums, r_nums, l_kinds, r_kinds, sbs_hunks = build_side_by_side_alignment(
                before_text or '', after_text or ''
            )
            self._sbs_available = True
            self._sbs_left_kinds = l_kinds
            self._sbs_right_kinds = r_kinds
            self._sbs_hunks = sbs_hunks
            self.old_edit.setPlainText('\n'.join(l_lines))
            self.new_edit.setPlainText('\n'.join(r_lines))
            self.old_edit.set_custom_line_numbers(l_nums)
            self.new_edit.set_custom_line_numbers(r_nums)
            self.sbs_btn.setEnabled(True)
        else:
            self._sbs_available = False
            self._sbs_left_kinds = []
            self._sbs_right_kinds = []
            self._sbs_hunks = []
            self.old_edit.clear()
            self.new_edit.clear()
            self.sbs_btn.setEnabled(False)
            if self.stack.currentIndex() == 1:
                self.set_view_mode(0)
        self._hunk_index = 0 if self._active_hunks() else -1
        self._update_hunk_controls()
        self.refresh_theme()

    def set_content(
        self,
        unified_text: str,
        *,
        before_text: str | None = None,
        after_text: str | None = None,
    ) -> None:
        self._copy_reset_timer.stop()
        self.copy_btn.setText(tr('Копировать'))
        localized = localize_diff_text(unified_text or '')
        self.unified_edit.setPlainText(localized)
        self.unified_edit.set_custom_line_numbers(None)
        self._unified_hunks = self._detect_unified_hunks(localized)
        self.set_side_by_side_texts(before_text, after_text)

    @staticmethod
    def _detect_unified_hunks(text: str) -> list[int]:
        lines = text.splitlines()
        change_hunks: list[int] = []
        header_hunks: list[int] = []
        in_change = False
        for idx, line in enumerate(lines):
            if line.startswith('@@ '):
                header_hunks.append(idx)
                in_change = False
            elif (line.startswith('+') and not line.startswith('+++ ')) or (line.startswith('-') and not line.startswith('--- ')):
                if not in_change:
                    change_hunks.append(idx)
                    in_change = True
            else:
                in_change = False
        return change_hunks or header_hunks

    def _active_hunks(self) -> list[int]:
        return self._sbs_hunks if self.stack.currentIndex() == 1 else self._unified_hunks

    def _update_hunk_controls(self) -> None:
        hunks = self._active_hunks()
        n = len(hunks)
        has_hunks = n > 0
        self.prev_hunk_btn.setEnabled(has_hunks)
        self.next_hunk_btn.setEnabled(has_hunks)
        cur = (self._hunk_index + 1) if (has_hunks and 0 <= self._hunk_index < n) else (1 if has_hunks else 0)
        self.hunk_counter.setText(f'{cur}/{n}')

    def jump_hunk(self, step: int) -> None:
        hunks = self._active_hunks()
        if not hunks:
            return
        if self._hunk_index < 0:
            self._hunk_index = 0
        else:
            self._hunk_index = (self._hunk_index + step) % len(hunks)
        line_no = hunks[self._hunk_index]
        self._update_hunk_controls()
        if self.stack.currentIndex() == 1:
            for ed in (self.old_edit, self.new_edit):
                block = ed.document().findBlockByNumber(line_no)
                if block.isValid():
                    cursor = QTextCursor(block)
                    ed.setTextCursor(cursor)
                    ed.centerCursor()
        else:
            block = self.unified_edit.document().findBlockByNumber(line_no)
            if block.isValid():
                cursor = QTextCursor(block)
                self.unified_edit.setTextCursor(cursor)
                self.unified_edit.centerCursor()

    def find_next(self) -> None:
        needle = self.find_input.text().strip()
        if not needle:
            return
        if self.stack.currentIndex() == 1:
            for target in (self.new_edit, self.old_edit):
                if target.find(needle):
                    return
                cursor = target.textCursor()
                cursor.movePosition(QTextCursor.MoveOperation.Start)
                target.setTextCursor(cursor)
                if target.find(needle):
                    return
            return
        target = self.unified_edit
        if not target.find(needle):
            cursor = target.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.Start)
            target.setTextCursor(cursor)
            target.find(needle)

    def copy_visible_text(self) -> None:
        cb = QApplication.clipboard()
        if cb is None:
            return
        text = self.new_edit.toPlainText() if self.stack.currentIndex() == 1 else self.unified_edit.toPlainText()
        cb.setText(text)
        self.copy_btn.setText(tr('Скопировано'))
        self._copy_reset_timer.start()

    def _build_sbs_selections(self, document, kinds: list[str], theme_name: str) -> list[QTextEdit.ExtraSelection]:
        colors = palette(theme_name)
        plus_fmt = QTextCharFormat()
        plus_fmt.setBackground(diff_line_background('+', theme_name))
        plus_fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)

        minus_fmt = QTextCharFormat()
        minus_fmt.setBackground(diff_line_background('-', theme_name))
        minus_fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)

        pad_color = QColor(colors.get('kit_panel', colors.get('side', '#121821')))
        pad_color.setAlpha(155 if theme_name == 'dark' else 180)
        pad_fmt = QTextCharFormat()
        pad_fmt.setBackground(pad_color)
        pad_fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)

        sels: list[QTextEdit.ExtraSelection] = []
        block = document.begin()
        idx = 0
        while block.isValid() and idx < len(kinds):
            k = kinds[idx]
            fmt = plus_fmt if k == 'plus' else (minus_fmt if k == 'minus' else (pad_fmt if k == 'pad' else None))
            if fmt is not None:
                sel = QTextEdit.ExtraSelection()
                sel.format = fmt
                cur = QTextCursor(block)
                cur.clearSelection()
                sel.cursor = cur
                sels.append(sel)
            block = block.next()
            idx += 1
        return sels

    def refresh_theme(self) -> None:
        theme_name = self._theme_resolver()
        self.highlighter.set_theme(theme_name == 'dark')
        self.unified_edit.setExtraSelections(
            build_diff_extra_selections(self.unified_edit.document(), theme_name)
        )
        if self._sbs_available:
            self.old_edit.setExtraSelections(
                self._build_sbs_selections(self.old_edit.document(), self._sbs_left_kinds, theme_name)
            )
            self.new_edit.setExtraSelections(
                self._build_sbs_selections(self.new_edit.document(), self._sbs_right_kinds, theme_name)
            )
        self.unified_edit._gutter.update()
        self.old_edit._gutter.update()
        self.new_edit._gutter.update()


class RawComparisonPanel(QWidget):
    """Unified engineering RAW comparison workspace shared by Library and Backup History.

    Contains:
    - Optional contextual warning banner (e.g. PARTIAL export or shifted baseline).
    - Compact 34px clickable KPI filter chips (defaults to ``DIFF`` when differences exist).
    - Search bar + ``Все (N)`` toggle + live item counter.
    - Horizontal splitter with object tree (short non-truncated pills + full tooltips +
      keyboard ``↑``/``↓`` navigation) and ``DualDiffPane`` (Unified + Side-by-Side
      «Было / Стало», line numbers, hunk jumps, inline find, copy, expand toggle,
      semantic/raw diff toggle, and ``SourcePager`` for large multi-page diffs).
    """

    def __init__(
        self,
        workspace,
        tasks,
        *,
        theme_resolver,
        preview_loader: Callable | None = None,
        obj_prefix: str = 'kitCompare',
        parent=None,
    ):
        super().__init__(parent)
        self.workspace = workspace
        self.tasks = tasks
        self._theme_resolver = theme_resolver
        self._preview_loader = preview_loader
        self._request = 0
        self._after_complete = True
        self._selected_item: QTreeWidgetItem | None = None
        self._state_filter = FILTER_DIFF
        self._rows: list[dict] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Optional contextual notice banner (PARTIAL / unavailable / shifted baseline)
        self.banner_frame = QFrame()
        self.banner_frame.setObjectName('card')
        bl = QHBoxLayout(self.banner_frame)
        bl.setContentsMargins(10, 6, 10, 6)
        bl.setSpacing(8)
        self.banner_label = QLabel('')
        self.banner_label.setObjectName('kitCompareNotice')
        self.banner_label.setWordWrap(True)
        bl.addWidget(self.banner_label, 1)
        self.banner_frame.hide()
        layout.addWidget(self.banner_frame)

        # Compact horizontal KPI chips (34px tall)
        summary = QHBoxLayout()
        summary.setSpacing(6)
        self.filter_cards: dict[str, CompactFilterChip] = {}
        card_specs = (
            (FILTER_DIFF, 'Только отличия', 'running', 'Показать все изменённые, новые и отсутствующие объекты без совпадений SHA-256.'),
            (FILTER_CHANGED, 'Изменены', 'partial', 'Показать только объекты с различающимся SHA-256.'),
            (FILTER_ADDED, 'Новые', 'ready', 'Показать только объекты, появившиеся в новой версии.'),
            (FILTER_MISSING, 'Нет в новой', 'error', 'Отсутствуют в новой версии (при частичной выгрузке удаление не доказано).'),
            (FILTER_SAME, 'Совпадают', 'neutral', 'Показать объекты с идентичным SHA-256 или совпадающим содержимым XML.'),
        )
        for key, card_title, tone, tip in card_specs:
            chip = CompactFilterChip(key, tr(card_title), '0', tone, tr(tip), self)
            chip.clicked.connect(self._on_filter_card_clicked)
            self.filter_cards[key] = chip
            summary.addWidget(chip, 1)
        layout.addLayout(summary)

        # Search + Show All + Counter bar
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('Поиск объекта по имени или состоянию…'))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self._apply_filters())
        filter_bar.addWidget(self.search, 1)

        self.show_all_button = QPushButton(f"{tr('Все')} (0)")
        self.show_all_button.setObjectName('kitCompareAllBtn')
        self.show_all_button.setCheckable(True)
        self.show_all_button.setToolTip(tr('Показать все объекты обеих версий без фильтрации по состоянию.'))
        self.show_all_button.clicked.connect(lambda _checked=False: self.set_state_filter(FILTER_ALL))
        filter_bar.addWidget(self.show_all_button)

        self.filter_summary = QLabel('')
        self.filter_summary.setObjectName('kitCompareCounter')
        filter_bar.addWidget(self.filter_summary)
        layout.addLayout(filter_bar)

        # Main splitter: object list | DualDiffPane
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setObjectName('kitCompareTree')
        self.tree.setHeaderLabels([tr('Объект'), tr('Различие')])
        self.tree.setRootIsDecorated(False)
        self.tree.setMinimumWidth(290)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._state_delegate = CompactStatePillDelegate(self._theme_resolver, STATE_TONES, self.tree)
        self.tree.setItemDelegateForColumn(1, self._state_delegate)
        self.tree.itemClicked.connect(self._on_item_clicked)
        self.tree.currentItemChanged.connect(self._on_current_item_changed)
        self.splitter.addWidget(self.tree)

        self.viewer = DualDiffPane(
            obj_prefix,
            self._theme_resolver,
            initial_hint=tr('Выберите объект слева для просмотра различий или сохранённого исходника.'),
            parent=self,
        )
        self.viewer.layout().setContentsMargins(6, 0, 0, 0)
        self.viewer.expand_toggled.connect(self._on_expand_toggled)
        self.selection_state = self.viewer.state_label
        self.diff = self.viewer.unified_edit
        self.highlighter = self.viewer.highlighter

        self.raw_diff_toggle = QPushButton(tr('Исходный diff'))
        self.raw_diff_toggle.setObjectName('backupSegBtn')
        self.raw_diff_toggle.setCheckable(True)
        self.raw_diff_toggle.setToolTip(
            tr('Переключить между инженерным сравнением STARTER или WinCC flexible и построчным сравнением исходного файла.')
        )
        self.raw_diff_toggle.hide()
        self.raw_diff_toggle.toggled.connect(self._on_raw_diff_toggled)
        self.viewer.extra_toggle_slot.addWidget(self.raw_diff_toggle)

        self.busy = LoadingIndicator()
        self.viewer.aux_slot.addWidget(self.busy)
        self.pager = SourcePager(self)
        self.pager.page_changed.connect(self.show_page)
        self.pager.hide()
        self.viewer.aux_slot.addWidget(self.pager)

        self.splitter.addWidget(self.viewer)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setSizes([360, 960])
        layout.addWidget(self.splitter, 1)

    def _on_expand_toggled(self, expanded: bool) -> None:
        self.tree.setVisible(not expanded)

    def _on_item_clicked(self, item: QTreeWidgetItem, column: int = 0) -> None:
        if item is not None and item is not self._selected_item:
            self.select(item, column)

    def _on_current_item_changed(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        if current is not None and current is not self._selected_item and not current.isHidden():
            self.select(current, 0)

    def set_banner(self, text: str) -> None:
        clean = (text or '').strip()
        if clean:
            self.banner_label.setText(clean)
            self.banner_frame.show()
        else:
            self.banner_label.clear()
            self.banner_frame.hide()

    def set_side_headers(self, old_title: str, new_title: str) -> None:
        self.viewer.set_side_headers(old_title, new_title)

    def _load_paged_text(self, text: str, pages=None) -> None:
        if pages is not None:
            self.pager.load(text, pages)
        else:
            self.pager.load(text)
        self.pager.setVisible(self.pager.page.maximum() > 1)

    def clear_with_message(self, message: str, *, banner_text: str = '') -> None:
        self._request += 1
        self._selected_item = None
        self._rows = []
        self.busy.finish()
        with QSignalBlocker(self.tree):
            self.tree.clear()
        self.set_banner(banner_text)
        for chip in self.filter_cards.values():
            chip.value.setText('0')
        self.show_all_button.setText(f"{tr('Все')} (0)")
        self.filter_summary.setText(tr('Показано 0 из 0 · Все'))
        self.raw_diff_toggle.hide()
        self.selection_state.setText(message)
        self._load_paged_text(message)
        self.viewer.set_side_by_side_texts(None, None)

    def load_rows(
        self,
        before,
        after,
        after_complete: bool,
        *,
        before_profile=None,
        after_profile=None,
        precomputed_rows=None,
        banner_text: str = '',
        auto_select: bool = False,
    ) -> dict[str, int]:
        """Populate the panel with comparison rows and return summary counts."""
        self._request += 1
        self._selected_item = None
        self.busy.finish()
        self._after_complete = bool(after_complete) and not any(
            (raw.get('metadata') or {}).get('starter_parse_completeness') in ('PARTIAL', 'FAILED', 'UNKNOWN')
            or (raw.get('metadata') or {}).get('winccflex_parse_completeness') in ('PARTIAL', 'FAILED', 'UNKNOWN')
            for raw in (after or ())
        )
        rows = (
            list(precomputed_rows) if precomputed_rows is not None
            else compare_members(
                before, after, after_complete=self._after_complete,
                before_profile=before_profile, after_profile=after_profile,
            )
        )
        self._rows = rows
        self.set_banner(banner_text)

        counts = Counter(row['state'] for row in rows)
        missing_count = counts['ABSENT'] + counts['MISSING_UNKNOWN']
        diff_count = counts['CHANGED'] + counts['ADDED'] + missing_count
        same_count = counts['SAME'] + counts['SAME_CONTENT']

        self.filter_cards[FILTER_DIFF].value.setText(str(diff_count))
        self.filter_cards[FILTER_CHANGED].value.setText(str(counts['CHANGED']))
        self.filter_cards[FILTER_ADDED].value.setText(str(counts['ADDED']))
        self.filter_cards[FILTER_MISSING].value.setText(str(missing_count))
        self.filter_cards[FILTER_SAME].value.setText(str(same_count))
        self.show_all_button.setText(f"{tr('Все')} ({len(rows)})")

        with QSignalBlocker(self.tree):
            self.tree.clear()
            for row in rows:
                state_label = tr(LABELS[row['state']])
                item = QTreeWidgetItem([row['name'], state_label])
                item.setData(0, Qt.ItemDataRole.UserRole, row)
                item.setToolTip(0, row['name'])
                item.setToolTip(1, state_label)
                self.tree.addTopLevelItem(item)

        self._state_filter = FILTER_DIFF if diff_count > 0 else FILTER_ALL
        self._sync_filter_controls()
        self._apply_filters()
        self.refresh_theme_visuals()

        if not rows:
            self._load_paged_text(tr('Нет объектов для сравнения.'))
            self.viewer.set_side_by_side_texts(None, None)
        elif auto_select:
            first_visible = self._first_visible_item()
            if first_visible is not None:
                with QSignalBlocker(self.tree):
                    self.tree.setCurrentItem(first_visible)
                self.select(first_visible)
            else:
                self._load_paged_text(tr('Выберите объект слева. Сравнение откроет только сохранённые исходники RAW.'))
                self.viewer.set_side_by_side_texts(None, None)
        else:
            self._load_paged_text(tr('Выберите объект слева. Сравнение откроет только сохранённые исходники RAW.'))
            self.viewer.set_side_by_side_texts(None, None)

        return {
            'total': len(rows),
            'diff': diff_count,
            'changed': counts['CHANGED'],
            'added': counts['ADDED'],
            'missing': missing_count,
            'same': same_count,
            'excluded': counts['EXCLUDED_BY_PROFILE'],
        }

    def _first_visible_item(self) -> QTreeWidgetItem | None:
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if not it.isHidden():
                return it
        return None

    def refresh_theme_visuals(self) -> None:
        theme_name = self._theme_resolver()
        colors = palette(theme_name)
        self.viewer.refresh_theme()
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            row = item.data(0, Qt.ItemDataRole.UserRole)
            tone = STATE_TONES.get(row['state'], 'neutral') if isinstance(row, dict) else 'neutral'
            item.setForeground(1, QColor(status_pill_tokens(tone, colors)['fg']))
        self.tree.viewport().update()

    def active_state_filter(self) -> str:
        return self._state_filter

    def set_state_filter(self, filter_key: str) -> None:
        normalized = FILTER_ALIASES.get(str(filter_key or '').strip().upper(), FILTER_ALL)
        self._state_filter = normalized
        self._sync_filter_controls()
        self._apply_filters()

    def _on_filter_card_clicked(self, filter_key: str) -> None:
        if self._state_filter == filter_key:
            self.set_state_filter(FILTER_ALL)
        else:
            self.set_state_filter(filter_key)

    def _sync_filter_controls(self) -> None:
        for key, chip in self.filter_cards.items():
            chip.set_active(self._state_filter == key)
        with QSignalBlocker(self.show_all_button):
            self.show_all_button.setChecked(self._state_filter == FILTER_ALL)

    def _apply_filters(self) -> None:
        query = self.search.text().strip().casefold()
        allowed_states = FILTER_STATES.get(self._state_filter)
        total = self.tree.topLevelItemCount()
        visible = 0
        for index in range(total):
            item = self.tree.topLevelItem(index)
            row = item.data(0, Qt.ItemDataRole.UserRole)
            state = row.get('state') if isinstance(row, dict) else None
            state_ok = allowed_states is None or state in allowed_states
            text_ok = not query or query in item.text(0).casefold() or query in item.text(1).casefold()
            hidden = not (state_ok and text_ok)
            item.setHidden(hidden)
            if not hidden:
                visible += 1
        filter_caption = tr(FILTER_LABELS.get(self._state_filter, 'Все'))
        self.filter_summary.setText(tr(f'Показано {visible} из {total} · {filter_caption}'))

    def _on_raw_diff_toggled(self, _checked: bool) -> None:
        if self._selected_item is not None:
            self.select(self._selected_item)

    def _read_raw(self, raw, max_bytes: int):
        loader = self._preview_loader or preview_raw
        return loader(raw, max_bytes, workspace=self.workspace, expanded=True)

    def select(self, item: QTreeWidgetItem, column: int = 0) -> None:
        """Load unified diff (paginated for large sources) and Side-by-Side texts for one row."""
        if item is None:
            return
        self._selected_item = item
        with QSignalBlocker(self.tree):
            self.tree.setCurrentItem(item)
        row = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(row, dict):
            return
        self._request += 1
        request = self._request
        self.busy.finish()
        state = row['state']
        starter_member = (
            ((row.get('after') or {}).get('metadata') or {}).get('starter_member')
            or ((row.get('before') or {}).get('metadata') or {}).get('starter_member')
        )
        flex_member = ((row.get('after') or row.get('before') or {}).get('metadata') or {}).get('winccflex_member')
        starter_diff = state == 'CHANGED' and (starter_member in STARTER_SEMANTIC_MEMBERS or winccflex_comparable(flex_member))
        tia_xml_diff = (
            state in ('CHANGED', 'SAME_CONTENT')
            and is_tia_xml_raw(row.get('before'))
            and is_tia_xml_raw(row.get('after'))
        )
        semantic_available = starter_diff or tia_xml_diff
        self.raw_diff_toggle.setVisible(semantic_available)
        use_raw_diff = semantic_available and self.raw_diff_toggle.isChecked()
        self.raw_diff_toggle.setText(tr('Семантический diff') if use_raw_diff else tr('Исходный diff'))

        selection_text = (
            tr('Изменён: показаны строки двух сохранённых версий.') if state == 'CHANGED' else
            tr('Исходники совпадают по SHA-256. Ниже показан сохранённый файл выбранной версии.') if state == 'SAME' else
            tr('Содержимое XML совпадает (различается только дата экспорта). Ниже показан файл выбранной версии.') if state == 'SAME_CONTENT' else
            tr('Объект исключён профилем Compact (дубль тега из TagTable, графика или цикл) и не считается удалённым.') if state == 'EXCLUDED_BY_PROFILE' else
            tr('Файл имеется только в новой версии: показан доступный исходник.') if state == 'ADDED' else
            tr('Файл отсутствует в выбранной версии. Удаление не подтверждено.') if state == 'MISSING_UNKNOWN' else
            tr('Файл отсутствует в выбранной версии. Ниже показан исходник из предыдущей.')
        )
        if starter_diff:
            selection_text = (
                tr('Исходный текстовый diff двух сохранённых версий.') if use_raw_diff else
                tr('Семантический diff WinCC flexible.') if flex_member else tr('Семантический diff STARTER.')
            )
            if not self._after_complete:
                selection_text += ' ' + tr('Новая выгрузка неполная. Отсутствие строки не подтверждает её удаления.')
        elif tia_xml_diff and state == 'CHANGED':
            selection_text = (
                tr('Исходный текстовый diff двух сохранённых версий.') if use_raw_diff else
                tr('Сравнение XML TIA Portal без служебной даты экспорта <Created>.')
            )
        labeled_status = f"{row['name']} · {selection_text}"
        self.selection_state.setText(labeled_status)
        self.selection_state.setToolTip(labeled_status)

        available = [raw for raw in (row.get('before'), row.get('after')) if raw is not None]
        if not available:
            self._load_paged_text(tr('Для этого объекта сохранённый первоисточник отсутствует.'))
            self.viewer.set_side_by_side_texts(None, None)
            return
        self._load_paged_text(tr('Чтение выбранного сохранённого исходника…'))
        self.busy.start(tr('Чтение исходных файлов'), str(row['name']))

        def read():
            from factory_desktop.services.text_pages import text_pages
            if (state == 'CHANGED' or (state == 'SAME_CONTENT' and use_raw_diff)) and len(available) == 2:
                values = [
                    self._read_raw(raw, MAX_SELECTED_BYTES)
                    for raw in (row['before'], row['after'])
                ]
                for value in values:
                    if value.get('error') or value.get('binary') or value.get('truncated'):
                        raise ValueError(value.get('error') or 'Файл недоступен для полного текстового сравнения.')
                old_t = values[0].get('text') or ''
                new_t = values[1].get('text') or ''
                if starter_diff and not use_raw_diff:
                    semantic = winccflex_semantic_diff if flex_member else starter_semantic_diff
                    result = semantic(
                        flex_member or starter_member, old_t, new_t, after_complete=self._after_complete,
                    )
                elif tia_xml_diff and not use_raw_diff:
                    result = tia_xml_semantic_diff(old_t, new_t)
                else:
                    result = text_diff(old_t, new_t) or 'Текст совпадает; различаются байты или кодировка.'
                return result, text_pages(result), old_t, new_t

            raw = row.get('after') or row.get('before')
            value = self._read_raw(raw, MAX_SELECTED_BYTES)
            if value.get('error') or value.get('binary'):
                raise ValueError(value.get('error') or 'Для этого объекта нет текстового представления.')
            raw_txt = value.get('text') or ''
            text = raw_txt or 'Файл пуст.'
            if value.get('truncated'):
                text = '// Показана только часть исходного файла: достигнут предел чтения.\n' + text
            before_t = raw_txt if row.get('before') is not None else ''
            after_t = raw_txt if row.get('after') is not None else ''
            return text, text_pages(text), before_t, after_t

        def ready(payload):
            if request != self._request:
                return
            self.busy.finish()
            text, pages, old_t, new_t = payload
            self._load_paged_text(text, pages)
            self.viewer.set_side_by_side_texts(old_t, new_t)

        def failed(error):
            if request != self._request:
                return
            self.busy.finish()
            self._load_paged_text(tr('Не удалось открыть исходник: ') + str(error))
            self.viewer.set_side_by_side_texts(None, None)

        self.tasks.start(read, ready, failed)

    def show_page(self, text: str, line: int = 1, start: int = -1, end: int = -1) -> None:
        self.viewer.set_unified_page(text, line, start, end)
