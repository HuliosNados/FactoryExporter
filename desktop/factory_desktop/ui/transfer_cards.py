"""Card presentation of the existing transfer selection and conflict model."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from factory_desktop.i18n import tr

# Unified semantic conflict presentation mapped onto theme.py WCAG AA pill tones:
# (Russian pill caption, canonical theme tone, summary group key).
CONFLICT_PRESENTATION = {
    'NEW_PROJECT': ('Новый проект', 'ready', 'new'),
    'SAME_PROJECT': ('Совпадение · тот же проект', 'running', 'match'),
    'KNOWN_DATA': ('Совпадение · дубликат', 'neutral', 'match'),
    'NAME_ONLY': ('Совпало имя', 'partial', 'conflict'),
    'IDENTITY_CONFLICT': ('Конфликт ID', 'error', 'conflict'),
    'SYSTEM': ('System Pack', 'neutral', 'system'),
}


def conflict_presentation(category):
    """Return ``(caption, tone, group)`` for an import review category."""
    return CONFLICT_PRESENTATION.get(category, (None, 'neutral', 'other'))


def make_conflict_tag(category, *, caption=None, parent=None):
    """Create a color-coded status pill label for a transfer conflict category."""
    default_caption, tone, _ = conflict_presentation(category)
    text = caption if caption is not None else default_caption
    if not text:
        return None
    tag = QLabel(tr(text), parent)
    tag.setTextFormat(Qt.TextFormat.PlainText)
    tag.setObjectName('transferConflictTag')
    tag.setProperty('tone', tone)
    tag.setProperty('pill', True)
    tag.setProperty('category', category or '')
    tag.setProperty('warning', category in ('NAME_ONLY', 'IDENTITY_CONFLICT'))
    tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tag.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return tag


class _TransferCard(QFrame):
    """Card container that updates the backing tree selection on click."""

    def __init__(self, on_select=None, parent=None):
        super().__init__(parent)
        self._on_select = on_select

    def mousePressEvent(self, event):
        if self._on_select is not None:
            self._on_select()
        super().mousePressEvent(event)


class TransferCards(QScrollArea):
    def __init__(self, parent=None, *, empty_text='В текущей библиотеке пока нет проектов или систем.'):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setObjectName('catalogueScroll')
        self._empty_text = empty_text
        self.cards = []
        self._sync_handlers = []
        self._policy_handlers = []
        self._titles = []

    def _clear_handlers(self):
        for previous, handler in self._sync_handlers:
            try:
                previous.itemChanged.disconnect(handler)
            except (RuntimeError, TypeError):
                pass
        self._sync_handlers = []
        for combo, handler in self._policy_handlers:
            try:
                combo.activated.disconnect(handler)
            except (RuntimeError, TypeError):
                pass
        self._policy_handlers = []

    def rebuild(self, tree, policies=None):
        self._clear_handlers()
        self.cards = []
        self._titles = []
        is_import = policies is not None
        body = QWidget()
        body.setObjectName('transparentContainer')
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 0, 4, 0)
        rows.setSpacing(7)
        for n in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(n)
            key = item.data(0, Qt.ItemDataRole.UserRole)
            category = key[1] if is_import and key and len(key) > 1 else None
            caption, tone, _ = conflict_presentation(category) if is_import else (None, 'neutral', None)
            card = _TransferCard(on_select=(lambda node=item: tree.setCurrentItem(node)) if is_import else None)
            card.setObjectName('transferCard')
            if is_import:
                card.setProperty('conflictTone', tone)
                card.setProperty('conflictCategory', category or '')
            layout = QVBoxLayout(card)
            layout.setContentsMargins(12, 9, 12, 9)
            layout.setSpacing(6)
            top = QHBoxLayout()
            top.setContentsMargins(0, 0, 0, 0)
            top.setSpacing(8)
            if item.data(0, Qt.ItemDataRole.CheckStateRole) is not None:
                check = QCheckBox()
                check.setChecked(item.checkState(0) == Qt.CheckState.Checked)
                check.toggled.connect(
                    lambda value, node=item: node.setCheckState(
                        0, Qt.CheckState.Checked if value else Qt.CheckState.Unchecked
                    )
                )
                top.addWidget(check)
                card.setProperty('selected', check.isChecked())

                def restyle(value, frame=card):
                    frame.setProperty('selected', value)
                    frame.style().unpolish(frame)
                    frame.style().polish(frame)

                check.toggled.connect(restyle)
                handler = lambda node, col, c=check, i=item: c.setChecked(
                    i.checkState(0) == Qt.CheckState.Checked
                ) if node is i else None
                tree.itemChanged.connect(handler)
                self._sync_handlers.append((tree, handler))

            title = QLabel(item.text(0))
            title.setTextFormat(Qt.TextFormat.PlainText)
            title.setWordWrap(True)
            title.setObjectName('childTitle')
            top.addWidget(title, 1)

            if is_import and caption:
                tag = make_conflict_tag(category, caption=caption)
                if tag is not None:
                    top.addWidget(tag, 0, Qt.AlignmentFlag.AlignVCenter)
            elif not is_import:
                if key and key[0] == 'system':
                    sys_tag = make_conflict_tag('SYSTEM', caption='System Pack')
                    if sys_tag is not None:
                        top.addWidget(sys_tag, 0, Qt.AlignmentFlag.AlignVCenter)
                meta = QLabel(tr(item.text(1)))
                meta.setTextFormat(Qt.TextFormat.PlainText)
                meta.setObjectName('transferCardStatus')
                meta.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                top.addWidget(meta, 0, Qt.AlignmentFlag.AlignVCenter)
            layout.addLayout(top)

            if is_import:
                detail = QHBoxLayout()
                detail.setContentsMargins(0, 0, 0, 0)
                detail.setSpacing(12)
                status = QLabel(tr(item.text(1)))
                status.setTextFormat(Qt.TextFormat.PlainText)
                status.setWordWrap(True)
                status.setObjectName('transferCardStatus')
                detail.addWidget(status, 1, Qt.AlignmentFlag.AlignVCenter)
                policy = (policies or {}).get(key[0]) if key else None
                if policy:
                    card.setProperty('interactive', True)
                    policy.setObjectName('transferPolicy')
                    policy.setParent(card)
                    policy.setMinimumWidth(240)
                    policy.setMaximumWidth(320)
                    policy.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
                    policy.setToolTip(tr('Действие при импорте'))
                    policy.setAccessibleName(f"{tr('Действие при импорте')}: {item.text(0)}")
                    detail.addWidget(policy, 0, Qt.AlignmentFlag.AlignVCenter)
                    slot = lambda _, node=item: tree.setCurrentItem(node)
                    policy.activated.connect(slot)
                    self._policy_handlers.append((policy, slot))
                elif item.text(2):
                    action_note = QLabel(tr(item.text(2)))
                    action_note.setTextFormat(Qt.TextFormat.PlainText)
                    action_note.setObjectName('transferActionLabel')
                    detail.addWidget(action_note, 0, Qt.AlignmentFlag.AlignVCenter)
                layout.addLayout(detail)
            elif item.text(2):
                warning = QLabel(tr(item.text(2)))
                warning.setTextFormat(Qt.TextFormat.PlainText)
                warning.setWordWrap(True)
                warning.setObjectName('transferCardWarning')
                layout.addWidget(warning)

            rows.addWidget(card)
            self.cards.append(card)
            self._titles.append(item.text(0))

        if not self.cards:
            empty_msg = (
                tr('Откройте архив ZIP для проверки состава, контрольных сумм и выбора действий.')
                if is_import
                else tr(self._empty_text)
            )
            empty = QLabel(empty_msg)
            empty.setObjectName('transferEmptyState')
            empty.setWordWrap(True)
            rows.addWidget(empty)
        rows.addStretch()
        old = self.takeWidget()
        self.setWidget(body)
        if old:
            old.deleteLater()

    def filter_titles(self, text):
        query = text.strip().casefold()
        for card, title in zip(self.cards, self._titles):
            card.setVisible(query in title.casefold())
