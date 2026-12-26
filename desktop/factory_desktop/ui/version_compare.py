"""Read-only, source-preserving comparison of two explicitly chosen RAW versions.

UX 07.2 enhancements:
- Clickable KPI filter cards derived from ``MetricCard`` (defaults to
  ``Только отличия`` whenever differences exist, and shows all rows when there
  are zero differences) plus per-state filters and a quick ``Все`` toggle.
- Theme-aware status pills in the tree state column via ``paint_status_pill``.
- Soft full-width ``+`` / ``-`` diff line highlights via native
  ``QPlainTextEdit.setExtraSelections()`` kept in sync with paging and theme
  switches.
"""
from collections import Counter
import math

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QPalette,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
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
from .theme import (
    FONT_MONO_FAMILIES,
    FONT_UI_FAMILIES,
    palette,
    status_pill_tokens,
)
from .ui_kit import KitIcon, LoadingIndicator, MetricCard, paint_status_pill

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

_FILTER_STATES = {
    FILTER_ALL: None,
    FILTER_DIFF: frozenset({'CHANGED', 'ADDED', 'ABSENT', 'MISSING_UNKNOWN'}),
    FILTER_CHANGED: frozenset({'CHANGED'}),
    FILTER_ADDED: frozenset({'ADDED'}),
    FILTER_MISSING: frozenset({'ABSENT', 'MISSING_UNKNOWN'}),
    FILTER_SAME: frozenset({'SAME', 'SAME_CONTENT'}),
}

_FILTER_ALIASES = {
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
_STATE_PILL_MAX_COL_WIDTH = 220


def resolve_widget_theme(widget) -> str:
    """Resolve active UI theme (``'dark'`` or ``'light'``) for a widget.

    Inspects an explicit stylesheet or palette on ``widget`` first so standalone
    dialogs and theme-switch tests reflect live style changes immediately; falls
    back to ancestor ``.theme`` attributes and finally ``QPalette.Base``
    lightness.

    Parameters:
        widget: Any ``QWidget`` instance.

    Returns:
        ``'dark'`` or ``'light'``.
    """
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
    """Return a soft, WCAG-friendly background ``QColor`` for ``+`` / ``-`` diff lines.

    Derives the tint strictly from UX 07.1 ``status_pill_tokens`` so added lines
    match ``ready`` and removed lines match ``error`` in both themes.

    Parameters:
        marker: ``'+'`` for added lines or ``'-'`` for removed lines.
        theme_name: ``'dark'`` or ``'light'``.

    Returns:
        Semi-transparent ``QColor`` suitable for ``QTextCharFormat.setBackground``.
    """
    tone = 'ready' if marker == '+' else 'error'
    tokens = status_pill_tokens(tone, theme_name)
    color = QColor(tokens['bg'])
    color.setAlpha(_DIFF_ALPHA_DARK if theme_name == 'dark' else _DIFF_ALPHA_LIGHT)
    return color


def build_diff_extra_selections(document, theme_name: str) -> list[QTextEdit.ExtraSelection]:
    """Build full-width ``ExtraSelection`` highlights for ``+`` and ``-`` diff blocks.

    Skips unified diff file headers (``+++ `` / ``--- ``) so only actual added
    and removed content lines receive soft background shading.

    Parameters:
        document: ``QTextDocument`` belonging to ``QPlainTextEdit``.
        theme_name: Active theme name (``'dark'`` or ``'light'``).

    Returns:
        List of configured ``QTextEdit.ExtraSelection`` objects ready for
        ``QPlainTextEdit.setExtraSelections()``.
    """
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


class _DiffHighlighter(QSyntaxHighlighter):
    """Color unified diff markers using ``theme.py`` palette tokens."""

    def __init__(self, document):
        super().__init__(document)
        self._styles: dict[str, QTextCharFormat] = {}

    def set_theme(self, dark: bool) -> None:
        """Update foreground syntax colors for dark or light mode and rehighlight."""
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


class _FilterMetricCard(MetricCard):
    """Clickable KPI filter card extending ``MetricCard`` with active/tone QSS state."""

    clicked = Signal(str)

    def __init__(self, filter_key: str, caption: str, value: str, tone: str, tooltip: str = '', parent=None):
        """Create a compact filterable KPI card.

        Parameters:
            filter_key: Canonical filter identifier emitted on click.
            caption: Human-readable filter title shown below the counter.
            value: Formatted numeric string displayed in the KPI header.
            tone: Semantic status tone (``ready``, ``partial``, ``error``,
                ``running``, ``neutral``) for QSS number accenting.
            tooltip: Optional explanatory tooltip text.
            parent: Optional parent widget.
        """
        super().__init__(caption, value, parent)
        self.filter_key = filter_key
        self.setProperty('filterCard', True)
        self.setProperty('tone', tone)
        self.setProperty('active', False)
        self.setMinimumHeight(74)
        self.setMaximumHeight(92)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(f'{caption}: {value}')
        if tooltip:
            self.setToolTip(tooltip)
        if self.layout() is not None:
            self.layout().setContentsMargins(12, 8, 12, 8)
            self.layout().setSpacing(3)
        self.value.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def is_active(self) -> bool:
        """Return ``True`` when this card is currently the active filter."""
        return bool(self.property('active'))

    def set_active(self, active: bool) -> None:
        """Toggle the QSS ``active`` property and repolish immediately."""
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


class _CompareStateDelegate(QStyledItemDelegate):
    """Render the comparison status column as theme-aware ``paint_status_pill`` badges."""

    def __init__(self, theme_resolver, parent=None):
        """Attach delegate with a callable returning ``'dark'`` or ``'light'``."""
        super().__init__(parent)
        self._theme_resolver = theme_resolver

    def _tone_for_index(self, index) -> str:
        row = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
        state = row.get('state') if isinstance(row, dict) else None
        return STATE_TONES.get(state, 'neutral')

    def paint(self, painter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ''
        opt.icon = QIcon()
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        colors = palette(self._theme_resolver())
        tone = self._tone_for_index(index)
        pill_bounds = option.rect.adjusted(6, 3, -6, -3)
        paint_status_pill(painter, pill_bounds, text, tone, colors, show_dot=True)

    def sizeHint(self, option, index) -> QSize:
        base = super().sizeHint(option, index)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or '').strip()
        font = QFont()
        font.setFamilies(list(FONT_UI_FAMILIES))
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        text_w = math.ceil(QFontMetricsF(font).horizontalAdvance(text))
        # Account for pill inner padding (2 * 8px), status dot (11px), and cell insets (12px).
        needed_w = min(_STATE_PILL_MAX_COL_WIDTH, text_w + 42)
        return QSize(max(needed_w, 96), max(base.height(), 30))


_DIFF_SUMMARY_PREFIXES = (
    '--- ', '+++ ', '@@ ', 'Изменено', 'Добавлено', 'Удалено', 'Нет наблюдения',
    'Без изменений', 'Ограничения', 'Полнота', 'Текст совпадает', 'Выберите объект',
    'Нет объектов', 'Чтение выбранного', 'Файл пуст', '// Показана только часть',
    'Не удалось открыть исходник:', 'Для этого объекта ', 'Сравнение ',
    'Инженерное содержимое XML',
    'Привод:', 'Параметры:', 'Теги:', 'Экраны:', 'Аварии:', 'Скрипты:', 'Соединения:',
)


def _localize_diff_text(text: str) -> str:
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


class VersionComparison(QDialog):
    """Read-only modal diff viewer comparing members of two saved RAW versions."""

    def __init__(
        self,
        workspace,
        tasks,
        before,
        after,
        after_complete,
        parent=None,
        *,
        before_profile=None,
        after_profile=None,
        precomputed_rows=None,
    ):
        """Build the comparison dialog from two RAW member lists.

        Parameters:
            workspace: Workspace root path passed to ``preview_raw``.
            tasks: Background task runner exposing ``start(work, done, failed)``.
            before: Sequence of member metadata dicts from the older version.
            after: Sequence of member metadata dicts from the newer version.
            after_complete: ``True`` when the newer version is a complete export
                (absent members are labeled ``ABSENT`` rather than ``MISSING_UNKNOWN``).
            parent: Optional parent widget.
        """
        super().__init__(parent)
        self.workspace = workspace
        self.tasks = tasks
        self._request = 0
        # A legacy catalog may still call a version complete. Prefer coverage
        # recorded in its SHA-256 verified STARTER summary.
        self._after_complete = after_complete and not any(
            (raw.get('metadata') or {}).get('starter_parse_completeness') in ('PARTIAL', 'FAILED', 'UNKNOWN')
            or (raw.get('metadata') or {}).get('winccflex_parse_completeness') in ('PARTIAL','FAILED','UNKNOWN')
            for raw in after
        )
        self.setWindowTitle('Сравнение сохранённых RAW-версий')
        self.resize(1120, 760)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(10)

        header = QFrame()
        header.setObjectName('kitCompareHeader')
        row_layout = QHBoxLayout(header)
        row_layout.setContentsMargins(12, 10, 12, 10)
        row_layout.setSpacing(12)
        row_layout.addWidget(KitIcon('compare'))
        labels = QVBoxLayout()
        labels.setSpacing(4)
        title = QLabel('Сравнение двух RAW-версий')
        title.setObjectName('kitCompareTitle')
        labels.addWidget(title)
        self.notice = QLabel(
            'Сопоставление сохранённых объектов по ключам и SHA-256. '
            'Отсутствие объекта в частичной выгрузке не доказывает его удаления.'
        )
        self.notice.setObjectName('kitCompareNotice')
        self.notice.setWordWrap(True)
        labels.addWidget(self.notice)
        row_layout.addLayout(labels, 1)
        layout.addWidget(header)

        rows = (
            list(precomputed_rows) if precomputed_rows is not None
            else compare_members(
                before, after, after_complete=self._after_complete,
                before_profile=before_profile, after_profile=after_profile,
            )
        )
        counts = Counter(row['state'] for row in rows)
        missing_count = counts['ABSENT'] + counts['MISSING_UNKNOWN']
        diff_count = counts['CHANGED'] + counts['ADDED'] + missing_count
        same_count = counts['SAME'] + counts['SAME_CONTENT']
        excluded_count = counts['EXCLUDED_BY_PROFILE']
        if before_profile or after_profile:
            p_old = 'Compact' if str(before_profile or '').upper() == 'COMPACT' else 'Full'
            p_new = 'Compact' if str(after_profile or '').upper() == 'COMPACT' else 'Full'
            notice_text = f'Сравнение профилей TIA Portal: {p_old} → {p_new}.'
            if excluded_count:
                notice_text += (
                    f' Исключено профилем Compact: {excluded_count} '
                    '(дубли тегов из TagTable, графика, циклы — не считаются удалением).'
                )
            else:
                notice_text += ' Отсутствие объекта в частичной выгрузке не доказывает его удаления.'
            self.notice.setText(tr(notice_text))

        summary = QHBoxLayout()
        summary.setSpacing(8)
        self.filter_cards: dict[str, _FilterMetricCard] = {}
        card_specs = (
            (
                FILTER_DIFF,
                'Только отличия',
                diff_count,
                'running',
                'Показать все изменённые, новые и отсутствующие объекты без совпадений SHA-256.',
            ),
            (
                FILTER_CHANGED,
                'Изменены',
                counts['CHANGED'],
                'partial',
                'Показать только объекты с различающимся SHA-256.',
            ),
            (
                FILTER_ADDED,
                'Новые',
                counts['ADDED'],
                'ready',
                'Показать только объекты, появившиеся в новой версии.',
            ),
            (
                FILTER_MISSING,
                'Нет в новой',
                missing_count,
                'error',
                'Отсутствуют в новой версии (при частичной выгрузке удаление не доказано).',
            ),
            (
                FILTER_SAME,
                'Совпадают',
                same_count,
                'neutral',
                'Показать объекты с идентичным SHA-256 или совпадающим содержимым XML.',
            ),
        )
        for key, card_title, value, tone, tip in card_specs:
            card = _FilterMetricCard(key, tr(card_title), str(value), tone, tr(tip), self)
            card.clicked.connect(self._on_filter_card_clicked)
            self.filter_cards[key] = card
            summary.addWidget(card, 1)
        layout.addLayout(summary)

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('Поиск объекта по имени или состоянию…'))
        self.search.setClearButtonEnabled(True)
        filter_bar.addWidget(self.search, 1)

        self.show_all_button = QPushButton(f"{tr('Все')} ({len(rows)})")
        self.show_all_button.setObjectName('kitCompareAllBtn')
        self.show_all_button.setCheckable(True)
        self.show_all_button.setToolTip(tr('Показать все объекты обеих версий без фильтрации по состоянию.'))
        self.show_all_button.clicked.connect(lambda _checked=False: self.set_state_filter(FILTER_ALL))
        filter_bar.addWidget(self.show_all_button)

        self.filter_summary = QLabel()
        self.filter_summary.setObjectName('kitCompareCounter')
        filter_bar.addWidget(self.filter_summary)
        layout.addLayout(filter_bar)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setObjectName('kitCompareTree')
        self.tree.setHeaderLabels([tr('Объект'), tr('Различие')])
        self.tree.setRootIsDecorated(False)
        self.tree.setMinimumWidth(310)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._state_delegate = _CompareStateDelegate(self._theme_name, self.tree)
        self.tree.setItemDelegateForColumn(1, self._state_delegate)
        split.addWidget(self.tree)

        right = QWidget()
        view = QVBoxLayout(right)
        view.setContentsMargins(0, 0, 0, 0)
        view.setSpacing(9)
        self._selected_item = None
        state_row = QHBoxLayout()
        state_row.setSpacing(8)
        self.selection_state = QLabel('Выберите объект слева для просмотра различий или сохранённого исходника.')
        self.selection_state.setObjectName('kitCompareNotice')
        self.selection_state.setWordWrap(True)
        state_row.addWidget(self.selection_state, 1)
        self.raw_diff_toggle = QPushButton('Исходный diff')
        self.raw_diff_toggle.setObjectName('kitSecondaryButton')
        self.raw_diff_toggle.setCheckable(True)
        self.raw_diff_toggle.setToolTip(
            'Переключить между инженерным сравнением STARTER или WinCC flexible и построчным сравнением исходного файла.'
        )
        self.raw_diff_toggle.hide()
        self.raw_diff_toggle.toggled.connect(self._on_raw_diff_toggled)
        state_row.addWidget(self.raw_diff_toggle, 0, Qt.AlignmentFlag.AlignTop)
        view.addLayout(state_row)
        self.busy = LoadingIndicator()
        view.addWidget(self.busy)
        from .source_pager import SourcePager
        self.pager = SourcePager(self)
        self.pager.page_changed.connect(self.show_page)
        view.addWidget(self.pager)

        self.diff = QPlainTextEdit()
        self.diff.setObjectName('kitCompareDiff')
        self.diff.setProperty('mono', True)
        mono_font = QFont()
        mono_font.setFamilies(list(FONT_MONO_FAMILIES))
        mono_font.setPixelSize(12)
        self.diff.setFont(mono_font)
        self.diff.setReadOnly(True)
        self.diff.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.highlighter = _DiffHighlighter(self.diff.document())
        view.addWidget(self.diff, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 2)
        split.setSizes([390, 710])
        layout.addWidget(split, 1)

        for row in rows:
            state_label = tr(LABELS[row['state']])
            item = QTreeWidgetItem([row['name'], state_label])
            item.setData(0, Qt.ItemDataRole.UserRole, row)
            item.setToolTip(0, row['name'])
            item.setToolTip(1, state_label)
            self.tree.addTopLevelItem(item)

        self.tree.itemClicked.connect(self.select)
        self.search.textChanged.connect(self._filter)

        # Default to "Только отличия" when any difference exists so changes are
        # not buried under hundreds of identical SHA-256 rows; show all when 0 diffs.
        self._state_filter = FILTER_DIFF if diff_count > 0 else FILTER_ALL
        self._sync_filter_controls()
        self._apply_filters()
        self._refresh_theme_visuals()

        if not rows:
            self.diff.setPlainText(tr('Нет объектов для сравнения.'))
        else:
            self.diff.setPlainText(tr('Выберите объект слева. Сравнение откроет только сохранённые исходники RAW.'))

    def _theme_name(self) -> str:
        """Return active theme name (``'dark'`` or ``'light'``) for this dialog."""
        return resolve_widget_theme(self)

    def _refresh_theme_visuals(self) -> None:
        """Synchronize syntax highlighter, extra selections, and state colors to theme."""
        theme_name = self._theme_name()
        colors = palette(theme_name)
        if hasattr(self, 'highlighter'):
            self.highlighter.set_theme(theme_name == 'dark')
        if hasattr(self, 'diff'):
            self._apply_diff_extra_selections(theme_name)
        if hasattr(self, 'tree'):
            for index in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(index)
                row = item.data(0, Qt.ItemDataRole.UserRole)
                tone = STATE_TONES.get(row['state'], 'neutral') if isinstance(row, dict) else 'neutral'
                item.setForeground(1, QColor(status_pill_tokens(tone, colors)['fg']))
            self.tree.viewport().update()

    def _apply_diff_extra_selections(self, theme_name: str | None = None) -> None:
        """Apply soft background highlights to ``+`` / ``-`` lines in ``self.diff``."""
        resolved = theme_name or self._theme_name()
        selections = build_diff_extra_selections(self.diff.document(), resolved)
        self.diff.setExtraSelections(selections)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
            QEvent.Type.ApplicationPaletteChange,
        ) and hasattr(self, 'highlighter'):
            self._refresh_theme_visuals()

    def active_state_filter(self) -> str:
        """Return the active state filter key (``ALL``, ``DIFF``, ``CHANGED``, ``ADDED``, ``MISSING``, ``SAME``)."""
        return self._state_filter

    def set_state_filter(self, filter_key: str) -> None:
        """Set the active KPI state filter and update tree visibility.

        Parameters:
            filter_key: One of ``ALL``, ``DIFF``, ``CHANGED``, ``ADDED``,
                ``MISSING``, ``SAME`` (or legacy aliases ``ABSENT`` / ``MISSING_UNKNOWN``).
        """
        normalized = _FILTER_ALIASES.get(str(filter_key or '').strip().upper(), FILTER_ALL)
        self._state_filter = normalized
        self._sync_filter_controls()
        self._apply_filters()

    def _on_filter_card_clicked(self, filter_key: str) -> None:
        """Toggle KPI card filter; clicking the already active card returns to ``ALL``."""
        if self._state_filter == filter_key:
            self.set_state_filter(FILTER_ALL)
        else:
            self.set_state_filter(filter_key)

    def _sync_filter_controls(self) -> None:
        for key, card in self.filter_cards.items():
            card.set_active(self._state_filter == key)
        self.show_all_button.blockSignals(True)
        self.show_all_button.setChecked(self._state_filter == FILTER_ALL)
        self.show_all_button.blockSignals(False)

    def _apply_filters(self) -> None:
        query = self.search.text().strip().casefold()
        allowed_states = _FILTER_STATES.get(self._state_filter)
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

    def _filter(self, _text: str) -> None:
        self._apply_filters()

    def _on_raw_diff_toggled(self, _checked: bool) -> None:
        """Reload the currently selected STARTER member in semantic or raw text diff mode."""
        if self._selected_item is not None:
            self.select(self._selected_item)

    def select(self, item, column=0) -> None:
        """Load unified diff or saved source text for the clicked comparison row."""
        self._selected_item = item
        row = item.data(0, Qt.ItemDataRole.UserRole)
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
        self.selection_state.setText(selection_text)
        available = [raw for raw in (row.get('before'), row.get('after')) if raw is not None]
        if not available:
            self.pager.load(tr('Для этого объекта сохранённый первоисточник отсутствует.'))
            return
        self.pager.load(tr('Чтение выбранного сохранённого исходника…'))
        self.busy.start(tr('Чтение исходных файлов'), str(row['name']))

        def read():
            from factory_desktop.services.text_pages import text_pages
            if (state == 'CHANGED' or (state == 'SAME_CONTENT' and use_raw_diff)) and len(available) == 2:
                values = [
                    preview_raw(raw, MAX_SELECTED_BYTES, workspace=self.workspace, expanded=True)
                    for raw in (row['before'], row['after'])
                ]
                for value in values:
                    if value.get('error') or value.get('binary') or value.get('truncated'):
                        raise ValueError(value.get('error') or 'Файл недоступен для полного текстового сравнения.')
                if starter_diff and not use_raw_diff:
                    semantic = winccflex_semantic_diff if flex_member else starter_semantic_diff
                    result = semantic(
                        flex_member or starter_member, values[0]['text'], values[1]['text'], after_complete=self._after_complete,
                    )
                elif tia_xml_diff and not use_raw_diff:
                    result = tia_xml_semantic_diff(values[0]['text'], values[1]['text'])
                else:
                    result = text_diff(values[0]['text'], values[1]['text']) or 'Текст совпадает; различаются байты или кодировка.'
                return result, text_pages(result)
            # Same SHA or only one available version: show real saved source,
            # not a placeholder. Prefer the newer version where present.
            raw = row.get('after') or row.get('before')
            value = preview_raw(raw, MAX_SELECTED_BYTES, workspace=self.workspace, expanded=True)
            if value.get('error') or value.get('binary'):
                raise ValueError(value.get('error') or 'Для этого объекта нет текстового представления.')
            text = value.get('text') or 'Файл пуст.'
            if value.get('truncated'):
                text = '// Показана только часть исходного файла: достигнут предел чтения.\n' + text
            return text, text_pages(text)

        def ready(value):
            if request != self._request:
                return
            self.busy.finish()
            self.pager.load(*value)

        def failed(error):
            if request != self._request:
                return
            self.busy.finish()
            self.pager.load('Не удалось открыть исходник: ' + str(error).strip().splitlines()[-1])

        self.tasks.start(read, ready, failed)

    def show_page(self, text: str, line: int, first: int, last: int) -> None:
        """Render the selected text page and refresh ``+``/``-`` line highlights."""
        text = _localize_diff_text(text)
        self.diff.setPlainText(text)
        self._apply_diff_extra_selections()
        if first >= 0:
            cursor = self.diff.textCursor()
            cursor.setPosition(len(text[:first].encode('utf-16-le')) // 2)
            cursor.setPosition(len(text[:last].encode('utf-16-le')) // 2, QTextCursor.MoveMode.KeepAnchor)
            self.diff.setTextCursor(cursor)
            self.diff.ensureCursorVisible()
