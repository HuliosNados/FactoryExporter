"""Read-only, source-preserving comparison of two explicitly chosen RAW versions.

Unified with ``BackupComparisonDialog`` via ``compare_widgets.RawComparisonPanel``:
- Compact horizontal KPI filter chips (defaults to ``Только отличия`` when differences
  exist, ``Все`` when identical).
- Non-truncated theme-aware status pills with full descriptive text preserved in tooltips.
- Unified + synchronized Side-by-Side («Было / Стало») code/diff viewer with line numbers,
  hunk jumps (↑/↓), inline find, copy, full-width expand toggle, keyboard tree navigation,
  and large-diff pagination via ``SourcePager``.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from factory_desktop.i18n import tr
from factory_desktop.services.preview import preview_raw
from .compare_widgets import (
    CompactFilterChip as _FilterMetricCard,
    CompactStatePillDelegate as _CompareStateDelegate,
    DiffHighlighter as _DiffHighlighter,
    FILTER_ADDED,
    FILTER_ALIASES as _FILTER_ALIASES,
    FILTER_ALL,
    FILTER_CHANGED,
    FILTER_DIFF,
    FILTER_LABELS,
    FILTER_MISSING,
    FILTER_SAME,
    FILTER_STATES as _FILTER_STATES,
    LABELS,
    RawComparisonPanel,
    STATE_TONES,
    build_diff_extra_selections,
    diff_line_background,
    enable_dialog_window_controls,
    localize_diff_text as _localize_diff_text,
    resolve_widget_theme,
)
from .motion import MotionButton
from .ui_kit import KitIcon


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
        old_label: str = '',
        new_label: str = '',
        auto_select: bool = False,
    ):
        super().__init__(parent)
        self.workspace = workspace
        self.tasks = tasks
        self.setObjectName('versionComparisonDialog')
        self.setWindowTitle(tr('Сравнение сохранённых RAW-версий'))
        self.setMinimumSize(920, 560)
        enable_dialog_window_controls(self, 1360, 840)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        # Compact single-row header matching BackupComparisonDialog
        header = QFrame()
        header.setObjectName('kitStorageBar')
        hrow = QHBoxLayout(header)
        hrow.setContentsMargins(10, 6, 10, 6)
        hrow.setSpacing(8)
        hrow.addWidget(KitIcon('compare'))
        title_txt = tr('Сравнение двух RAW-версий')
        if old_label and new_label:
            title_txt = f'{title_txt}  ·  {old_label} → {new_label}'
        title_lbl = QLabel(title_txt)
        title_lbl.setObjectName('backupInspectorTitle')
        hrow.addWidget(title_lbl, 1)

        self.notice_toggle_btn = QPushButton(tr('Сведения'))
        self.notice_toggle_btn.setObjectName('backupSegBtn')
        self.notice_toggle_btn.setCheckable(True)
        self.notice_toggle_btn.setToolTip(tr('Показать или скрыть подробности происхождения и базы сравнения'))
        hrow.addWidget(self.notice_toggle_btn)
        layout.addWidget(header)

        self.notice = QLabel(
            tr(
                'Сопоставление сохранённых объектов по ключам и SHA-256. '
                'Отсутствие объекта в частичной выгрузке не доказывает его удаления.'
            )
        )
        self.notice.setObjectName('notice')
        self.notice.setWordWrap(True)
        self.notice.setContentsMargins(10, 5, 10, 5)
        layout.addWidget(self.notice)

        # Unified engineering RAW comparison workspace (calls module-level preview_raw so test patches work)
        self.panel = RawComparisonPanel(
            workspace,
            tasks,
            theme_resolver=self._theme_name,
            preview_loader=lambda raw, max_bytes, **kw: preview_raw(raw, max_bytes, **kw),
            obj_prefix='kitCompare',
            parent=self,
        )
        if old_label or new_label:
            self.panel.set_side_headers(
                f"{tr('Было (база)')}: {old_label}" if old_label else tr('Было (база)'),
                f"{tr('Стало (новая)')}: {new_label}" if new_label else tr('Стало (новая)'),
            )
        layout.addWidget(self.panel, 1)

        # Slim bottom footer
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.addStretch()
        close_btn = MotionButton(tr('Закрыть'))
        close_btn.setObjectName('smallGhost')
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        layout.addLayout(footer)

        # Expose backward-compatible public attributes directly from the unified panel
        self.tree = self.panel.tree
        self.filter_cards = self.panel.filter_cards
        self.show_all_button = self.panel.show_all_button
        self.search = self.panel.search
        self.filter_summary = self.panel.filter_summary
        self.selection_state = self.panel.selection_state
        self.raw_diff_toggle = self.panel.raw_diff_toggle
        self.busy = self.panel.busy
        self.pager = self.panel.pager
        self.viewer = self.panel.viewer
        self.diff = self.panel.diff
        self.highlighter = self.panel.highlighter

        stats = self.panel.load_rows(
            before,
            after,
            after_complete,
            before_profile=before_profile,
            after_profile=after_profile,
            precomputed_rows=precomputed_rows,
            auto_select=auto_select,
        )
        self._after_complete = self.panel._after_complete

        has_profile_notice = False
        if before_profile or after_profile:
            has_profile_notice = True
            p_old = 'Compact' if str(before_profile or '').upper() == 'COMPACT' else 'Full'
            p_new = 'Compact' if str(after_profile or '').upper() == 'COMPACT' else 'Full'
            notice_text = f'Сравнение профилей TIA Portal: {p_old} → {p_new}.'
            if stats['excluded']:
                notice_text += (
                    f" Исключено профилем Compact: {stats['excluded']} "
                    '(дубли тегов из TagTable, графика, циклы — не считаются удалением).'
                )
            else:
                notice_text += ' Отсутствие объекта в частичной выгрузке не доказывает его удаления.'
            self.notice.setText(tr(notice_text))
        elif not self._after_complete:
            has_profile_notice = True

        self._notice_has_alert = has_profile_notice
        self.notice_toggle_btn.setToolTip(self.notice.text())
        self.notice_toggle_btn.toggled.connect(self._sync_notice_visibility)
        self._sync_notice_visibility()

    def _sync_notice_visibility(self) -> None:
        self.notice.setVisible(self._notice_has_alert or self.notice_toggle_btn.isChecked())

    def _theme_name(self) -> str:
        return resolve_widget_theme(self)

    def _refresh_theme_visuals(self) -> None:
        if hasattr(self, 'panel'):
            self.panel.refresh_theme_visuals()

    def _apply_diff_extra_selections(self, theme_name: str | None = None) -> None:
        resolved = theme_name or self._theme_name()
        selections = build_diff_extra_selections(self.diff.document(), resolved)
        self.diff.setExtraSelections(selections)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
            QEvent.Type.ApplicationPaletteChange,
        ) and hasattr(self, 'panel'):
            self._refresh_theme_visuals()

    def active_state_filter(self) -> str:
        return self.panel.active_state_filter()

    def set_state_filter(self, filter_key: str) -> None:
        self.panel.set_state_filter(filter_key)

    def select(self, item, column=0) -> None:
        self.panel.select(item, column)

    def show_page(self, text: str, line: int = 1, start: int = -1, end: int = -1) -> None:
        self.panel.show_page(text, line, start, end)
