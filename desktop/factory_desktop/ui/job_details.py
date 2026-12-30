"""Reusable job result content for a queue inspector and a nonmodal window."""
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
                               QVBoxLayout, QWidget)

from coordinator.contracts import TERMINAL
from factory_desktop.i18n import tr
from .details import JobDiagnosticPanel
from .jobs_progress import CompactLabel, queue_outcome


RESULT_CAPTIONS = {
    'success': 'Успешно', 'partial': 'Частично', 'error': 'Ошибка',
    'skipped': 'Пропущен', 'cancelled': 'Остановлен',
}
STATUS_TONES = {
    'Выполняется': 'running', 'Приостанавливается': 'running',
    'Подготовка': 'running', 'Проверяется': 'running',
    'Успешно': 'ready', 'Завершено': 'ready',
    'Приостановлен': 'partial', 'Частично': 'partial', 'Частично выгружено': 'partial',
    'Ошибка': 'error', 'Требуется действие': 'error',
}


def _time(value):
    if not value:
        return 'Нет данных'
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.tzinfo:
            stamp = stamp.astimezone()
        return stamp.strftime('%d.%m.%Y %H:%M:%S')
    except (ValueError, TypeError, AttributeError):
        return 'Нет данных'


def _duration(value):
    if type(value) is not int or value < 0:
        return 'Нет данных'
    hours, rest = divmod(value, 3600)
    minutes, seconds = divmod(rest, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02}'


class JobDetailsPanel(QWidget):
    """Present a prepared job description without reading it on the GUI thread."""

    technical_requested = Signal(str)
    quick_action_requested = Signal(str, dict)

    def __init__(self, parent=None, detail=None, *, compact=False):
        super().__init__(parent)
        self.detail = None
        self._compact = compact
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._placeholder = self._label('')
        layout.addWidget(self._placeholder)
        self._content = QWidget()
        if compact:
            self._content.setObjectName('jobsInspectorContent')
        layout.addWidget(self._content, 1)
        content_layout = QVBoxLayout(self._content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(5 if compact else 13)

        self._counts = self._label('')
        self.protected_note = self._label('')
        self.verification_note = self._label('')
        self.verification_note.setObjectName('jobsInspectorMeta')
        self.verification_note.hide()
        self._recommendation = self._label('')
        self._problem_heading = self._label('')
        self.quick_actions_widget = QWidget()
        self.quick_actions_layout = QHBoxLayout(self.quick_actions_widget)
        self.quick_actions_layout.setContentsMargins(0, 2, 0, 2)
        self.quick_actions_layout.setSpacing(6)
        self.quick_action_buttons = []
        self.quick_actions_widget.hide()
        self.problems_scroll = QScrollArea()
        self.problems_scroll.setWidgetResizable(True)
        self.problems_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._problem_layout = QVBoxLayout()
        self._problem_layout.setContentsMargins(0, 0, 0, 0)
        self._problem_layout.setSpacing(6 if compact else 14)
        self.diagnostic_panel = JobDiagnosticPanel(compact=compact, scroll=self.problems_scroll)
        self.problem_labels = []
        self.show_all_button = QPushButton()
        self.show_all_button.clicked.connect(self._show_all)

        self._actions = QHBoxLayout()
        self.output_button = QPushButton('Открыть папку' if compact else 'Открыть папку результата')
        self.output_button.clicked.connect(self._open_output)
        self._actions.addWidget(self.output_button)
        self.technical_button = QPushButton('Диагностика' if compact else 'Техническая диагностика')
        self.technical_button.clicked.connect(self._request_technical)
        self._actions.addWidget(self.technical_button)
        if compact:
            self._build_compact(content_layout)
        else:
            self._build_dialog(content_layout)
        self.set_detail(detail)

    def _build_compact(self, layout):
        """Pin the selected job and its actions above the scrollable review."""
        self._title = CompactLabel()
        self._title.setObjectName('jobsInspectorTitle')
        self._metadata = CompactLabel()
        self._metadata.setObjectName('jobsInspectorMeta')
        self._status_pill = self._label('')
        self._status_pill.setObjectName('statusPill')
        self._status_pill.setWordWrap(False)
        self._status_pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(self._title, 2)
        header.addWidget(self._status_pill)
        header.addWidget(self._metadata, 3)
        # Compact mode lifts the copy button into the fixed header above problems_scroll.
        self._actions.addWidget(self.diagnostic_panel.copy_button)
        header.addLayout(self._actions)
        layout.addLayout(header)

        body = QWidget()
        review_body = QVBoxLayout(body)
        review_body.setContentsMargins(0, 0, 4, 0)
        review_body.setSpacing(5)
        review_body.addWidget(self.diagnostic_panel)
        review_body.addWidget(self.quick_actions_widget)
        review_body.addWidget(self.verification_note)
        columns = QHBoxLayout()
        columns.setSpacing(8)
        problems = QVBoxLayout()
        problems.setSpacing(5)
        self._problem_heading.setObjectName('jobProblemHeading')
        problems.addWidget(self._problem_heading)
        problems.addLayout(self._problem_layout)
        problems.addWidget(self.show_all_button, alignment=Qt.AlignmentFlag.AlignLeft)
        problems.addStretch()
        columns.addLayout(problems, 3)

        recommendation = QFrame()
        recommendation.setObjectName('jobRecommendationCard')
        review = QVBoxLayout(recommendation)
        review.setContentsMargins(11, 9, 11, 9)
        review.setSpacing(4)
        self._recommendation_heading = self._label('Рекомендация оператору')
        self._recommendation_heading.setObjectName('jobsInspectorMeta')
        self._counts.setObjectName('jobsInspectorMeta')
        self.protected_note.setObjectName('jobsInspectorMeta')
        for widget in (self._recommendation_heading, self._recommendation, self._counts, self.protected_note):
            review.addWidget(widget)
        columns.addWidget(recommendation, 2, Qt.AlignmentFlag.AlignTop)
        review_body.addLayout(columns)
        review_body.addStretch()
        self.problems_scroll.setWidget(body)
        layout.addWidget(self.problems_scroll, 1)

    def _build_dialog(self, layout):
        """Lay out the full job description used in the separate result window."""
        self._title = self._label('')
        font = self._title.font()
        font.setPointSize(18)
        self._title.setFont(font)
        self._state = self._label('')
        self._result = self._label('')
        self._elapsed = self._label('')
        self._times = self._label('')
        for label in (self._title, self._state, self._result, self._elapsed, self._counts, self._times,
                      self.protected_note):
            layout.addWidget(label)
        problem_content = QWidget()
        body = QVBoxLayout(problem_content)
        body.setContentsMargins(0, 0, 5, 0)
        body.addWidget(self.diagnostic_panel)
        body.addWidget(self.verification_note)
        body.addWidget(self._problem_heading)
        body.addLayout(self._problem_layout)
        body.addStretch()
        self.problems_scroll.setWidget(problem_content)
        layout.addWidget(self.problems_scroll, 1)
        layout.addWidget(self.quick_actions_widget)
        layout.addWidget(self.show_all_button)
        layout.addWidget(self._recommendation)
        layout.addLayout(self._actions)

    def set_detail(self, detail, *, message='Загрузка сведений…'):
        """Display a job description, or show a message while its data is unavailable."""
        previous = self.detail or {}
        self.detail = detail
        self._content.setVisible(detail is not None)
        self._placeholder.setVisible(detail is None)
        if detail is None:
            self._placeholder.setText(message)
            return
        self._title.setText(detail['title'])
        elapsed = f"Длительность: {_duration(detail.get('duration'))}"
        started = f"Начало: {_time(detail.get('started'))}"
        finished = f"Завершение: {_time(detail.get('finished'))}"
        if self._compact:
            self._set_compact_heading(detail, f"{detail['environment']} · {elapsed} · {started}", finished)
        else:
            self._state.setText(f"{detail['environment']} · {detail['state']}")
            self._result.setText(detail['result'])
            self._elapsed.setText(elapsed)
            self._times.setText(f'{started} · {finished}')
        counts = detail.get('counts') or {}
        captions = (('total', 'Всего'), ('success', 'Успешно'), ('errors', 'Ошибки'),
                    ('skipped', 'Пропущено'), ('remaining', 'Осталось'))
        if 'panels' in counts:
            captions = (('panels','Панели'),('tags','Теги'),('alarms','Аварии'),('screens','Экраны'),('scripts','Скрипты'))
        self._counts.setText(' · '.join(
            f'{caption}: {counts[key] if counts.get(key) is not None else "—"}'
            for key, caption in captions
        ) + ('' if 'panels' in counts else '\nЕдиница: ' + str(counts.get('unit') or 'объектов')))
        protected = counts.get('protected_excluded')
        has_protected = type(protected) is int and protected > 0
        self.protected_note.setVisible(has_protected)
        if has_protected:
            self.protected_note.setText('Защищённые Know-how блоки исключены из счётчиков.')
            self.protected_note.setToolTip(f'Из инвентаризации исключено защищённых блоков: {protected}.')
        v_note = detail.get('verification_note') or ''
        self.verification_note.setText(tr(v_note) if v_note else '')
        self.verification_note.setVisible(bool(v_note))
        self._set_quick_actions(detail.get('quick_actions') or [])
        self._recommendation.setText(detail['recommendation'] if self._compact
                                     else 'Рекомендация\n' + detail['recommendation'])
        self.diagnostic_panel.set_detail(detail)
        has_diagnostic = not self.diagnostic_panel.isHidden()
        self._recommendation.setVisible(not has_diagnostic)
        if self._compact:
            self._recommendation_heading.setVisible(not has_diagnostic)
        else:
            self._result.setVisible(not has_diagnostic)
        problems = detail.get('problems') or []
        same_job = previous.get('job_id') == detail['job_id']
        placeholder = bool((detail.get('technical_status') or {}).get('problem_placeholder'))
        previous_placeholder = bool((previous.get('technical_status') or {}).get('problem_placeholder'))
        if not same_job or problems != (previous.get('problems') or []) or previous_placeholder != placeholder:
            self._set_problems(problems, placeholder and len(problems) == 1, has_diagnostic)
        if not same_job:
            self.problems_scroll.verticalScrollBar().setValue(0)
        self.output_button.setEnabled(bool(detail.get('output_directory')))

    def _set_compact_heading(self, detail, metadata, finished):
        """Use the verified attempt state for the pill and retain full text on hover."""
        self._title.setToolTip(escape(detail['title']))
        self._metadata.setText(metadata)
        self._metadata.setToolTip(escape(f'{metadata} · {finished}'))
        status = (detail.get('technical_status') or {}).get('status') or {}
        caption = detail['state']
        if status.get('state') in TERMINAL:
            caption = RESULT_CAPTIONS[queue_outcome(status)]
        pill = self._status_pill
        pill.setText(caption)
        pill.setToolTip(escape(detail['result']))
        tone = STATUS_TONES.get(caption, 'neutral')
        if tone != pill.property('tone'):
            pill.setProperty('tone', tone)
            pill.style().unpolish(pill)
            pill.style().polish(pill)

    def _set_problems(self, problems, has_placeholder, has_diagnostic):
        """Replace the problem preview and keep the first three entries expanded."""
        for _ in self.problem_labels:
            widget = self._problem_layout.takeAt(0).widget()
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        self.problem_labels.clear()
        for index, problem in enumerate(problems):
            if has_placeholder:
                problem = dict(object='Результат задания', reason='Нет проверенных сведений о проблемных объектах.',
                               action=('Проверьте этап и рекомендации в диагностике сбоя.' if has_diagnostic
                                       else 'Откройте техническую диагностику задания.'))
            if self._compact:
                widget, label = self._problem_card(problem)
            else:
                widget = label = self._label(f"{problem['object']}\n{problem['reason']}\nЧто сделать: {problem['action']}")
            label.setObjectName(f'jobProblem{index}')
            self._problem_layout.insertWidget(index, widget)
            widget.setVisible(index < 3)
            self.problem_labels.append(label)
        if has_placeholder:
            self._problem_heading.setText('Сведения об объектах')
        elif self._compact:
            self._problem_heading.setText(f'Зафиксированные проблемы ({len(problems)})')
        else:
            self._problem_heading.setText('Проблемы' if problems else 'Проблемы не зафиксированы')
        self.show_all_button.setText(f'Показать все проблемы ({len(problems)})')
        self.show_all_button.setVisible(len(problems) > 3)

    def _problem_card(self, problem):
        """Return the card and the selectable label that identifies its object."""
        card = QFrame()
        card.setObjectName('jobProblemCard')
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(2)
        title = self._label(problem['object'])
        title.setProperty('problemObject', True)
        title.setAccessibleDescription(f"{problem['reason']} · {problem['action']}")
        action = self._label(f"→ {problem['action']}")
        action.setObjectName('jobProblemAction')
        for label in (title, self._label(problem['reason']), action):
            layout.addWidget(label)
        return card, title

    @staticmethod
    def _label(text):
        label = QLabel(str(text))
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    def _show_all(self):
        for index in range(len(self.problem_labels)):
            self._problem_layout.itemAt(index).widget().show()
        self.show_all_button.hide()

    def _request_technical(self):
        if self.detail:
            self.technical_requested.emit(self.detail['job_id'])

    def _set_quick_actions(self, actions):
        while self.quick_actions_layout.count():
            item = self.quick_actions_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self.quick_action_buttons.clear()
        for action in actions:
            btn = QPushButton(tr(action['label']))
            btn.setObjectName('jobQuickAction_' + str(action['id']))
            if action.get('tooltip'):
                btn.setToolTip(tr(action['tooltip']))
            btn.clicked.connect(lambda checked=False, payload=dict(action): self._emit_quick_action(payload))
            self.quick_actions_layout.addWidget(btn)
            self.quick_action_buttons.append(btn)
        if actions:
            self.quick_actions_layout.addStretch()
        self.quick_actions_widget.setVisible(bool(actions))

    def _emit_quick_action(self, action):
        if self.detail:
            self.quick_action_requested.emit(self.detail['job_id'], action)

    def _open_output(self):
        # Launch occurs only on the user's explicit button click.
        path = (self.detail or {}).get('output_directory')
        if path and Path(path).is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))


class JobDetailsDialog(QDialog):
    """Keep the original nonmodal result window and its public controls."""

    technical_requested = Signal(str)
    quick_action_requested = Signal(str, dict)

    def __init__(self, parent, detail):
        super().__init__(parent)
        self.detail = detail
        self.setWindowTitle('Результат задания')
        self.setModal(False)
        self.resize(760, 640)
        self.setMinimumSize(560, 400)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        self.panel = JobDetailsPanel(self, detail)
        layout.addWidget(self.panel)
        self.panel.technical_requested.connect(self.technical_requested.emit)
        self.panel.quick_action_requested.connect(self.quick_action_requested.emit)
        self.protected_note = self.panel.protected_note
        self.verification_note = self.panel.verification_note
        self.quick_action_buttons = self.panel.quick_action_buttons
        self.problems_scroll = self.panel.problems_scroll
        self.problem_labels = self.panel.problem_labels
        self.show_all_button = self.panel.show_all_button
        self.output_button = self.panel.output_button
        self.technical_button = self.panel.technical_button
        close = QPushButton('Закрыть')
        close.clicked.connect(self.close)
        self.panel._actions.addWidget(close)


_POLICY_COMPLETENESS_ITEMS = (
    ('strict', 'Сразу после выгрузки'),
    ('deferred', 'Отложить (сохранить доступное)'),
)
_POLICY_SHA_ITEMS = (
    ('immediate', 'Сразу после копирования'),
    ('deferred', 'Отложить (проверить позже)'),
)
_POLICY_FRESHNESS_ITEMS = (
    ('strict', 'Проверять перед запуском'),
    ('skip', 'Не проверять заранее'),
)


class ProjectReliabilityDialog(QDialog):
    """Per-project reliability settings: timeout, scratch folder, and verification policies."""

    def __init__(self, parent, workspace, *, source_path, title='', source_format='', can_retry=False):
        super().__init__(parent)
        self.workspace = Path(workspace)
        self.source_path = str(source_path)
        self.source_format = str(source_format or '')
        self.result_action = None
        self.setWindowTitle(tr('Настройки надёжности проекта'))
        self.setMinimumWidth(520)
        from coordinator.settings import (
            DEFAULT_TIMEOUT_LIMITS,
            effective_settings_for_source,
            get_project_override,
        )
        eff = effective_settings_for_source(self.workspace, self.source_path)
        override = get_project_override(self.workspace, self.source_path)
        self._timeout_key = {
            'TIA_PORTAL': 'tia_total_timeout_seconds',
            'STARTER': 'starter_timeout_seconds',
            'WINCC_FLEXIBLE': 'winccflex_timeout_seconds',
            'STEP7_CLASSIC': 'classic_timeout_seconds',
        }.get(self.source_format, 'classic_timeout_seconds')
        default_timeout = DEFAULT_TIMEOUT_LIMITS[self._timeout_key]
        current_timeout = int(eff.resource_limits.get(self._timeout_key, default_timeout))

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        head = QLabel(title or Path(self.source_path).name)
        head.setObjectName('settingsCardTitle')
        head.setWordWrap(True)
        layout.addWidget(head)
        path_lbl = QLabel(self.source_path)
        path_lbl.setObjectName('muted')
        path_lbl.setTextFormat(Qt.TextFormat.PlainText)
        path_lbl.setWordWrap(True)
        layout.addWidget(path_lbl)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        grid.addWidget(QLabel(tr('Таймаут выгрузки (сек.)')), 0, 0)
        timeout_row = QHBoxLayout()
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(60, 86400)
        self.timeout_spin.setSingleStep(300)
        self.timeout_spin.setValue(current_timeout)
        timeout_row.addWidget(self.timeout_spin, 1)
        boost_btn = QPushButton('×2')
        boost_btn.setToolTip(tr('Увеличить текущий лимит времени вдвое'))
        boost_btn.clicked.connect(lambda: self.timeout_spin.setValue(min(86400, self.timeout_spin.value() * 2)))
        timeout_row.addWidget(boost_btn)
        grid.addLayout(timeout_row, 0, 1)

        grid.addWidget(QLabel(tr('Временная папка')), 1, 0)
        scratch_row = QHBoxLayout()
        self.scratch_edit = QLineEdit(str(override.get('scratch_directory') or (eff.scratch_root or '')))
        self.scratch_edit.setPlaceholderText(tr('По умолчанию (внутри рабочей области)'))
        scratch_row.addWidget(self.scratch_edit, 1)
        browse_btn = QPushButton(tr('Выбрать…'))
        browse_btn.clicked.connect(self._choose_scratch)
        scratch_row.addWidget(browse_btn)
        clear_scratch_btn = QPushButton(tr('Сбросить'))
        clear_scratch_btn.clicked.connect(self.scratch_edit.clear)
        scratch_row.addWidget(clear_scratch_btn)
        grid.addLayout(scratch_row, 1, 1)

        policy = eff.verification_policy
        grid.addWidget(QLabel(tr('Проверка полноты')), 2, 0)
        self.completeness_combo = self._make_policy_combo(_POLICY_COMPLETENESS_ITEMS, policy.get('completeness_check', 'strict'))
        grid.addWidget(self.completeness_combo, 2, 1)

        grid.addWidget(QLabel(tr('Повторная сверка SHA-256')), 3, 0)
        self.sha_combo = self._make_policy_combo(_POLICY_SHA_ITEMS, policy.get('delivery_sha_recheck', 'immediate'))
        grid.addWidget(self.sha_combo, 3, 1)

        grid.addWidget(QLabel(tr('Актуальность исходника')), 4, 0)
        self.freshness_combo = self._make_policy_combo(_POLICY_FRESHNESS_ITEMS, policy.get('source_freshness_check', 'strict'))
        grid.addWidget(self.freshness_combo, 4, 1)
        layout.addLayout(grid)

        shield = QLabel(tr('Защита оригинального проекта (read-only) сохраняется во всех режимах.'))
        shield.setObjectName('muted')
        shield.setWordWrap(True)
        layout.addWidget(shield)

        buttons = QHBoxLayout()
        self.reset_btn = QPushButton(tr('Сбросить настройки проекта'))
        self.reset_btn.setEnabled(bool(override))
        self.reset_btn.clicked.connect(self._reset_override)
        buttons.addWidget(self.reset_btn)
        buttons.addStretch()
        cancel_btn = QPushButton(tr('Отмена'))
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        self.save_btn = QPushButton(tr('Сохранить для проекта'))
        self.save_btn.setObjectName('primaryButton')
        self.save_btn.clicked.connect(lambda: self._save(retry=False))
        buttons.addWidget(self.save_btn)
        if can_retry:
            self.save_retry_btn = QPushButton(tr('Сохранить и повторить'))
            self.save_retry_btn.clicked.connect(lambda: self._save(retry=True))
            buttons.addWidget(self.save_retry_btn)
        layout.addLayout(buttons)

    @staticmethod
    def _make_policy_combo(items, selected):
        box = QComboBox()
        for key, label in items:
            box.addItem(tr(label), key)
        idx = box.findData(selected)
        if idx >= 0:
            box.setCurrentIndex(idx)
        return box

    def _choose_scratch(self):
        chosen = QFileDialog.getExistingDirectory(self, tr('Выберите временную папку'), self.scratch_edit.text() or str(self.workspace))
        if chosen:
            self.scratch_edit.setText(chosen)

    def _save(self, *, retry=False):
        from coordinator.settings import save_project_override
        save_project_override(
            self.workspace,
            self.source_path,
            display_name=Path(self.source_path).stem,
            resource_limits={self._timeout_key: int(self.timeout_spin.value())},
            scratch_directory=self.scratch_edit.text().strip() or None,
            verification_policy={
                'completeness_check': self.completeness_combo.currentData(),
                'delivery_sha_recheck': self.sha_combo.currentData(),
                'source_freshness_check': self.freshness_combo.currentData(),
            },
        )
        self.result_action = 'save_and_retry' if retry else 'save'
        self.accept()

    def _reset_override(self):
        from coordinator.settings import clear_project_override
        clear_project_override(self.workspace, self.source_path)
        self.result_action = 'reset'
        self.accept()
