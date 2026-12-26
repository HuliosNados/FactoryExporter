"""Reusable job result content for a queue inspector and a nonmodal window."""
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from coordinator.contracts import TERMINAL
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
        self._recommendation = self._label('')
        self._problem_heading = self._label('')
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
        review_body.setSpacing(8)
        review_body.addWidget(self.diagnostic_panel)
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
        for label in (self._title, self._state, self._result, self._elapsed, self._counts, self._times, self.protected_note):
            layout.addWidget(label)
        problem_content = QWidget()
        body = QVBoxLayout(problem_content)
        body.setContentsMargins(0, 0, 5, 0)
        body.addWidget(self.diagnostic_panel)
        body.addWidget(self._problem_heading)
        body.addLayout(self._problem_layout)
        body.addStretch()
        self.problems_scroll.setWidget(problem_content)
        layout.addWidget(self.problems_scroll, 1)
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

    def _open_output(self):
        # Launch occurs only on the user's explicit button click.
        path = (self.detail or {}).get('output_directory')
        if path and Path(path).is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))


class JobDetailsDialog(QDialog):
    """Keep the original nonmodal result window and its public controls."""

    technical_requested = Signal(str)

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
        self.protected_note = self.panel.protected_note
        self.problems_scroll = self.panel.problems_scroll
        self.problem_labels = self.panel.problem_labels
        self.show_all_button = self.panel.show_all_button
        self.output_button = self.panel.output_button
        self.technical_button = self.panel.technical_button
        close = QPushButton('Закрыть')
        close.clicked.connect(self.close)
        self.panel._actions.addWidget(close)
