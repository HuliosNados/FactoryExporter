"""Source-grounded TIA visual evidence for PLC networks and HMI screens.

Neither canvas represents live TIA/WinCC runtime. FlgNet endpoints are drawn
without inferred signal direction; HMI coordinates/labels come from exported XML.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QEvent, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QBrush, QPalette, QPainterPath, QTransform
from PySide6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QPushButton,
    QGraphicsScene, QGraphicsView, QGraphicsItem, QSizePolicy, QPlainTextEdit,
)

from factory_desktop.i18n import current_language, tr


def _tokens(widget):
    theme = getattr(widget.window(), 'theme', None)
    dark = (theme == 'dark') if theme in ('dark', 'light') else (
        widget.palette().color(QPalette.ColorRole.Base).lightness() < 128)
    if dark:
        return {'background': '#0B1624', 'card': '#14283B', 'border': '#335066',
                'text': '#DCE9F2', 'muted': '#A1B6C8', 'accent': '#00C1B6',
                'link': '#D9B477', 'subdued': '#3B5366'}
    return {'background': '#F3F7FB', 'card': '#FFFFFF', 'border': '#A8C3CE',
            'text': '#172C3C', 'muted': '#506C80', 'accent': '#00766F',
            'link': '#956420', 'subdued': '#CFDAE3'}


def _text(scene, text, x, y, color, size=10, bold=False):
    item = scene.addText(str(text), QFont('Arial', size, QFont.Weight.Bold if bold else QFont.Weight.Normal))
    item.setDefaultTextColor(QColor(color))
    # Text must be ABOVE selectable opaque cards (rect Z=1). Without this,
    # Qt paints labels behind the rectangle until a scene repaint/selection.
    item.setZValue(3)
    item.setPos(x, y)
    item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
    return item


class _Canvas(QGraphicsView):
    """Independently scrollable and zoomable diagram. Never chains wheel events.

    Ctrl+wheel zooms; ordinary wheel stays inside the canvas even when the
    internal scrollbar has reached an edge, rather than moving the whole page.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('tiaEvidenceCanvas')
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setMinimumHeight(305)
        self.setMaximumHeight(460)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setScene(QGraphicsScene(self))
        self.zoom_percent = 100
        self.zoom_changed = None

    def set_zoom(self, percent):
        percent = max(40, min(300, int(percent)))
        self.zoom_percent = percent
        self.setTransform(QTransform().scale(percent / 100, percent / 100))
        if self.zoom_changed is not None:
            self.zoom_changed(percent)

    def zoom_step(self, direction):
        self.set_zoom(self.zoom_percent + (25 if direction > 0 else -25))

    def fit_scene(self):
        bounds = self.scene().sceneRect()
        if bounds.isNull() or self.viewport().width() <= 0:
            return
        self.resetTransform()
        self.fitInView(bounds, Qt.AspectRatioMode.KeepAspectRatio)
        self.zoom_percent = max(1, round(self.transform().m11() * 100))
        if self.zoom_changed is not None:
            self.zoom_changed(self.zoom_percent)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                self.zoom_step(1 if delta > 0 else -1)
        else:
            super().wheelEvent(event)
        # Avoid Qt scroll propagation to the surrounding raw-preview pane.
        event.accept()


def _zoom_controls(layout, canvas):
    controls = QHBoxLayout()
    controls.setSpacing(6)
    label = QLabel('100%')
    label.setObjectName('muted')
    canvas.zoom_changed = lambda value: label.setText(f'{value}%')
    for caption, fn, tooltip in (
        ('−', lambda: canvas.zoom_step(-1), 'Уменьшить масштаб'),
        ('+', lambda: canvas.zoom_step(+1), 'Увеличить масштаб'),
        ('По ширине', canvas.fit_scene, 'Вписать схему в рабочую область'),
    ):
        button = QPushButton(caption)
        button.setObjectName('kitSecondaryButton')
        button.setToolTip(tooltip)
        button.clicked.connect(fn)
        controls.addWidget(button)
    controls.addWidget(label)
    layout.addLayout(controls)
    return label


class FlgNetEvidenceCard(QFrame):
    """Grouped operand/operation map with pin-level focus, not a ladder replica."""
    def __init__(self, networks, parent=None):
        super().__init__(parent)
        self.networks = networks
        self.setObjectName('kitTiaProperties')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 12, 13, 12)
        layout.setSpacing(8)
        heading = QLabel('Структура сети LAD/FBD')
        heading.setObjectName('kitTiaPropertiesTitle')
        layout.addWidget(heading)
        hint = QLabel('Операнды и операции сгруппированы по типам, без выдуманного порядка исполнения. '
                      'Выберите элемент — покажем только его связи, подтверждённые XML.')
        hint.setObjectName('muted')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        choice = QHBoxLayout()
        choice.addWidget(QLabel('Сеть:'))
        self.network_choice = QComboBox()
        for network in networks:
            self.network_choice.addItem(f"{network['number']}. {network['title']}")
        choice.addWidget(self.network_choice, 1)
        layout.addLayout(choice)
        # Render a linear LAD chain only when every relevant FlgNet pin has
        # been checked. This is a bounded preview, not a graphical TIA clone.
        self.linear_preview = QFrame(self)
        self.linear_preview.setObjectName('kitTiaProperties')
        linear_box = QVBoxLayout(self.linear_preview)
        linear_box.setContentsMargins(10, 9, 10, 9)
        linear_box.setSpacing(6)
        linear_title = QLabel('Подтверждённая последовательная цепь LAD')
        linear_title.setObjectName('kitTiaPropertiesTitle')
        linear_box.addWidget(linear_title)
        self.linear_text = QLabel()
        self.linear_text.setWordWrap(True)
        self.linear_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        linear_box.addWidget(self.linear_text)
        linear_hint = QLabel('Только простая цепь без ветвлений. Порядок восстановлен по выводам in/out и Powerrail.')
        linear_hint.setObjectName('muted')
        linear_hint.setWordWrap(True)
        linear_box.addWidget(linear_hint)
        self.linear_preview.setVisible(False)
        layout.addWidget(self.linear_preview)
        toolbar = QHBoxLayout()
        self.show_all_button = QPushButton('Показать все связи')
        self.show_all_button.setObjectName('kitSecondaryButton')
        self.show_all_button.setCheckable(True)
        self.show_all_button.setToolTip('Обзор всех XML-связей может быть плотным; по умолчанию показаны связи выбранного узла')
        self.show_all_button.toggled.connect(self._update_edges)
        toolbar.addWidget(self.show_all_button)
        toolbar.addStretch(1)
        self.canvas = _Canvas(self)
        _zoom_controls(toolbar, self.canvas)
        layout.addLayout(toolbar)
        layout.addWidget(self.canvas)
        self.status = QLabel()
        self.status.setObjectName('muted')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.selected_details = QLabel('Выберите операнд или операцию для просмотра сведений и подтверждённых соединений.')
        self.selected_details.setObjectName('muted')
        self.selected_details.setWordWrap(True)
        layout.addWidget(self.selected_details)
        self.structure_toggle = QPushButton('Текстовое представление сети')
        self.structure_toggle.setObjectName('kitSecondaryButton')
        self.structure_toggle.setCheckable(True)
        self.structure_toggle.setToolTip('Список сохранённых операций и связей, без выдуманного порядка исполнения')
        layout.addWidget(self.structure_toggle)
        self.structure_text = QPlainTextEdit()
        self.structure_text.setObjectName('tiaNetworkTextEvidence')
        self.structure_text.setReadOnly(True)
        self.structure_text.setFixedHeight(170)
        self.structure_text.setVisible(False)
        self.structure_toggle.toggled.connect(self.structure_text.setVisible)
        layout.addWidget(self.structure_text)
        self._node_items = {}
        self._edge_items = []
        self._model = None
        self._rendering = False
        self.canvas.scene().selectionChanged.connect(self._selection_changed)
        self.network_choice.currentIndexChanged.connect(self._render)
        self._render(0)

    def _render(self, number):
        if number < 0 or number >= len(self.networks):
            return
        self._rendering = True
        self._model = self.networks[number]
        from factory_desktop.services.tia_topology import analyze_lad_topology, topology_text
        topology = analyze_lad_topology(self._model)
        self.linear_preview.setVisible(topology['status'] == 'linear')
        if topology['status'] == 'linear':
            self.linear_text.setText(topology_text(self._model))
        else:
            self.linear_text.clear()
        scene = self.canvas.scene()
        scene.clear()
        self._node_items = {}
        self._edge_items = []
        self.selected_details.setText('Выберите элемент — его XML-связи будут выделены.')
        colors = _tokens(self)
        nodes = self._model['nodes']
        operands = [node for node in nodes if node['type'] == 'Access']
        operations = [node for node in nodes if node['type'] == 'Part']
        scene.setBackgroundBrush(QBrush(QColor(colors['background'])))
        scene.setSceneRect(0, 0, 590, max(305, 85 + max(len(operands), len(operations)) * 88))
        _text(scene, f'Операнды · {len(operands)}', 20, 15, colors['muted'], 11, True)
        _text(scene, f'Операции · {len(operations)}', 320, 15, colors['muted'], 11, True)
        pos = {}
        for column, group in ((20, operands), (320, operations)):
            for ix, node in enumerate(group):
                x, y = column, 58 + ix * 88
                pos[node['uid']] = (x, y)
        # Attach an Access name only to a Part's explicitly linked operand pin.
        # Other wires may express power or logic; don't infer assignment or order.
        bound_operand = {}
        node_by_uid = {node['uid']: node for node in nodes}
        for wire in self._model['links']:
            ends = wire['endpoints']
            for op_end in ends:
                op = node_by_uid.get(op_end['uid'])
                if (op is None or op['type'] != 'Part' or
                    op_end['pin'].casefold() not in ('operand',)):
                    continue
                values = [node_by_uid[end['uid']]['name'] for end in ends
                          if end['uid'] != op_end['uid'] and end['uid'] in node_by_uid
                          and node_by_uid[end['uid']]['type'] == 'Access']
                if len(values) == 1:
                    bound_operand[op_end['uid']] = values[0]
        text_lines = [f"Сеть {self._model['number']}: {self._model['title']}",
                      'Операции и операнды из сохранённого XML (порядок выполнения неизвестен):']
        for n in nodes:
            operand = bound_operand.get(n['uid'])
            if n['type'] == 'Part':
                text_lines.append(f"  {n['name']}({operand})  [UId {n['uid']}]" if operand
                                  else f"  {n['name']}  [UId {n['uid']}]")
            else:
                text_lines.append(f"  Операнд: {n['name']}  [UId {n['uid']}]")
        text_lines.append('Подтверждённые Wire (без предполагаемого направления):')
        for wire in self._model['links']:
            ends = [f"{end['uid']}:{end['pin']}" for end in wire['endpoints']]
            text_lines.append('  ' + ' — '.join(ends))
        self.structure_text.setPlainText('\n'.join(text_lines))
        for wire in self._model['links']:
            endpoints = [end for end in wire['endpoints'] if end['uid'] in pos]
            if len(endpoints) < 2:
                continue
            source = endpoints[0]
            for other in endpoints[1:]:
                ax, ay = pos[source['uid']]
                bx, by = pos[other['uid']]
                sx = ax + (238 if ax <= bx else 0)
                tx = bx + (0 if ax <= bx else 238)
                sy, ty = ay + 34, by + 34
                path = QPainterPath()
                path.moveTo(sx, sy)
                path.cubicTo(sx + (tx-sx)*0.4, sy, sx+(tx-sx)*0.6, ty, tx, ty)
                line = scene.addPath(path, QPen(QColor(colors['link']), 1.6, Qt.PenStyle.DashLine))
                line.setZValue(0)
                line.setToolTip(f"Wire UId={wire['wire_uid'] or '?'} · "
                                f"{source['uid']}:{source['pin']} — {other['uid']}:{other['pin']}")
                line.hide()
                self._edge_items.append((source['uid'], other['uid'], line))
        for node in nodes:
            x, y = pos[node['uid']]
            pen = QPen(QColor(colors['accent'] if node['type']=='Part' else colors['border']), 1.5)
            rect = scene.addRect(x, y, 238, 69, pen, QBrush(QColor(colors['card'])))
            rect.setZValue(1)
            rect.setToolTip(f"{node['name']} · {node['type']} · UId {node['uid']} · {node['detail']}")
            rect.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
            rect.setData(0, dict(node))
            self._node_items[node['uid']] = rect
            _text(scene, 'Операция' if node['type']=='Part' else 'Операнд', x + 11, y + 2, colors['muted'], 9)
            part_type = node['name'].casefold()
            symbol = {'contact': '—| |—', 'normallyclosedcontact': '—|/|—',
                      'coil': '—( )—', 'not': '¬', 'and': '∧', 'or': '∨',
                      'xor': '⊕'}.get(part_type, '') if node['type'] == 'Part' else ''
            name = (symbol + '  ' if symbol else '') + node['name']
            op_binding = bound_operand.get(node['uid'])
            if op_binding:
                name = name + ' · ' + op_binding
            _text(scene, name[:34] + ('…' if len(name) > 34 else ''), x + 11, y + 22,
                  colors['text'], 10, True)
            _text(scene, f"UId: {node['uid']}", x + 11, y + 46, colors['muted'], 8)
        self.status.setText(f"Элементов: {len(nodes)} · XML-связей: {len(self._edge_items)} "
                            f"· Wire в XML: {self._model['wire_count']}"
                            + (' · Показана только часть' if self._model['limited'] else ''))
        self._rendering = False
        self._update_edges()
        self.canvas.set_zoom(100)

    def _update_edges(self, checked=None):
        if self._rendering:
            return
        all_wires = self.show_all_button.isChecked()
        selected = self.canvas.scene().selectedItems()
        data = next((obj.data(0) for obj in selected if isinstance(obj.data(0), dict)), None)
        uid = data.get('uid') if data else None
        colors = _tokens(self)
        neighbors = set()
        count = 0
        for source, target, line in self._edge_items:
            visible = all_wires or (uid is not None and uid in (source, target))
            line.setVisible(visible)
            if visible:
                count += 1
                if uid is not None and uid in (source, target):
                    line.setPen(QPen(QColor(colors['accent']), 2.5, Qt.PenStyle.SolidLine))
                    neighbors.add(target if uid == source else source)
                else:
                    line.setPen(QPen(QColor(colors['subdued']), 1, Qt.PenStyle.DashLine))
        for node_uid, rect in self._node_items.items():
            rect.setOpacity(1.0 if not uid or node_uid == uid or node_uid in neighbors else 0.6)
        if uid is not None and data:
            self.selected_details.setText(
                f"{data['type']}: {data['name']} · UId {uid} · {data['detail']} · "
                f"Связанных элементов: {len(neighbors)} · Подсвеченных линий: {count if not all_wires else len(neighbors)}")
        else:
            self.selected_details.setText('Выберите элемент — покажем подтверждённые соединения и сведения из XML.')

    def _selection_changed(self):
        self._update_edges()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange) and hasattr(self,'network_choice'):
            self._render(self.network_choice.currentIndex())


def _normalize_caption(text):
    """Normalize line endings and trim trailing blanks while preserving column alignment."""
    lines = [line.rstrip() for line in str(text or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return '\n'.join(lines)


class HmiEvidenceCard(QFrame):
    """Bounded positional HMI preview with verified inline languages only."""
    def __init__(self, model, parent=None):
        super().__init__(parent)
        self._model = model
        self.setObjectName('kitTiaProperties')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 12, 13, 12)
        layout.setSpacing(8)
        heading = QLabel('Расположение элементов HMI')
        heading.setObjectName('kitTiaPropertiesTitle')
        layout.addWidget(heading)
        hint = QLabel('Статический предпросмотр координат из XML. Цвета, изображения, скрипты и Runtime не воспроизводятся.')
        hint.setObjectName('muted')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel('Язык подписей:'))
        self.language_choice = QComboBox()
        self.language_choice.addItem('Исходные надписи', '')
        for language in model.get('languages') or []:
            label = {
                'ru-RU': 'Русский', 'en-US': 'English', 'en-GB': 'English',
                'de-DE': 'Deutsch', 'zh-CN': '中文', 'es-ES': 'Español',
            }.get(language, language)
            self.language_choice.addItem(f'{label} ({language})', language)
        toolbar.addWidget(self.language_choice)
        toolbar.addStretch(1)
        self.canvas = _Canvas(self)
        self.canvas.setMinimumHeight(220)
        self.canvas.setMaximumHeight(440)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        _zoom_controls(toolbar, self.canvas)
        layout.addLayout(toolbar)
        if not model.get('languages'):
            absent = QLabel('Переводы подписей в XML этого экрана не найдены; другие языки могут храниться в отдельных объектах проекта.')
            absent.setObjectName('muted')
            absent.setWordWrap(True)
            layout.addWidget(absent)
        layout.addWidget(self.canvas, 1)
        self._summary = QLabel()
        self._summary.setObjectName('muted')
        self._summary.setWordWrap(True)
        layout.addWidget(self._summary)
        self.selected_details = QLabel('Выберите элемент для просмотра его типа и геометрии.')
        self.selected_details.setObjectName('muted')
        self.selected_details.setWordWrap(True)
        self.selected_details.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.selected_details)
        self.selected_caption = QLabel()
        self.selected_caption.setObjectName('hmiCaptionPreview')
        self.selected_caption.setProperty('mono', True)
        self.selected_caption.setTextFormat(Qt.TextFormat.PlainText)
        self.selected_caption.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.selected_caption.setWordWrap(True)
        self.selected_caption.hide()
        layout.addWidget(self.selected_caption)
        self.canvas.scene().selectionChanged.connect(self._selection_changed)
        self.language_choice.currentIndexChanged.connect(self._render)
        ui_lang = current_language()
        pref_order = (ui_lang, 'en') if ui_lang != 'ru' else ('ru',)
        preferred = 0
        for prefix in pref_order:
            match = next((i for i in range(self.language_choice.count())
                          if str(self.language_choice.itemData(i)).lower().startswith(prefix)), None)
            if match is not None:
                preferred = match
                break
        self.language_choice.setCurrentIndex(preferred)
        self._render()
        QTimer.singleShot(0, self.canvas.fit_scene)

    def _item_label(self, item):
        lang = self.language_choice.currentData() or ''
        localized = (item.get('translations') or {}).get(lang) if lang else ''
        literal = localized or item.get('text') or ''
        binding = item.get('tag_binding') or ''
        typ = item.get('type') or ''
        # A button/text label is a caption; an I/O field is primarily a tag
        # binding when explicitly saved in that *same* XML screen object.
        is_field = any(k in typ.casefold() for k in ('iofield', 'inputfield', 'outputfield'))
        if is_field and binding:
            return f'{binding} · {literal}' if literal else binding, bool(localized)
        if literal:
            return literal, bool(localized)
        return item.get('name') or 'Элемент', False

    def _render(self, *_):
        colors = _tokens(self)
        scene = self.canvas.scene()
        scene.clear()
        scene.setBackgroundBrush(QBrush(QColor(colors['background'])))
        model = self._model
        raw_w = model.get('screen_width')
        raw_h = model.get('screen_height')
        items = model['items']
        extent_x = max(item['left'] + item['width'] for item in items)
        extent_y = max(item['top'] + item['height'] for item in items)
        w = max(320, raw_w or 0, extent_x + 24)
        h = max(220, raw_h or 0, extent_y + 24)
        scene.setSceneRect(0, 0, w+20, h+20)
        scene.addRect(8, 8, w, h, QPen(QColor(colors['border']), 1.4), QBrush(QColor(colors['card'])))
        localized_count = 0
        for item in items:
            x = 8 + item['left']
            y = 8 + item['top']
            width = item['width']
            height = item['height']
            rect = scene.addRect(x, y, width, height, QPen(QColor(colors['accent']), 1.2),
                                 QBrush(QColor(colors['background'])))
            label, localized = self._item_label(item)
            localized_count += bool(localized)
            rect.setToolTip(f"{item['name']} · {item['type']} · Left={item['left']} Top={item['top']} "
                            f"Width={width} Height={height} · подпись: {label}" +
                            (f" · привязка: {item['tag_binding']}" if item.get('tag_binding') else ''))
            rect.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
            rect.setFlag(QGraphicsItem.GraphicsItemFlag.ItemClipsChildrenToShape, True)
            rect.setData(0, dict(item))
            if width >= 35 and height >= 18:
                # Keep single- and multi-line labels neatly clipped inside visible objects;
                # full text and tag bindings remain available in tooltip/details below.
                clean_lines = [ln for ln in _normalize_caption(label).split('\n') if ln.strip()]
                if not clean_lines:
                    clean_lines = [str(label).strip()]
                fm = QFontMetrics(QFont('Arial', 9))
                avail_w = max(12, int(width - 8))
                line_h = max(12, fm.lineSpacing())
                max_lines = max(1, int((height - 4) // line_h))
                shown = []
                for idx, raw_line in enumerate(clean_lines[:max_lines]):
                    compact = ' '.join(raw_line.split())
                    if idx == max_lines - 1 and len(clean_lines) > max_lines:
                        compact = compact + '…'
                    shown.append(fm.elidedText(compact, Qt.TextElideMode.ElideRight, avail_w))
                block_h = len(shown) * line_h
                top_y = y + max(1.0, (height - block_h) / 2.0 - 2.0)
                text = _text(scene, '\n'.join(shown), x + 4, top_y, colors['text'], 9)
                text.setParentItem(rect)
                text.setToolTip(rect.toolTip())
        missing = model.get('missing_geometry') or 0
        active_language = self.language_choice.currentData() or ''
        self._summary.setText(
            f"Размещено объектов: {len(items)}"
            + (f' · Переводы {active_language}: {localized_count}/{len(items)}' if active_language else '')
            + (f' · Без полной геометрии: {missing}' if missing else '')
            + (' · Отображена только часть элементов' if model.get('limited') else '')
            + (' · Габариты экрана из XML' if raw_w and raw_h else ' · Габариты не указаны; показана область объектов'))
        self.selected_details.setText('Выберите элемент для просмотра его типа и геометрии.')
        self.selected_caption.clear()
        self.selected_caption.hide()

    def _selection_changed(self):
        selected = self.canvas.scene().selectedItems()
        if selected:
            obj = selected[0].data(0)
            if isinstance(obj, dict):
                label, localized = self._item_label(obj)
                clean = _normalize_caption(label)
                language = self.language_choice.currentData() or ''
                origin = f'перевод {language}' if localized else 'оригинальная подпись / имя'
                meta = (f"{obj['name']} · {obj['type']} · x={obj['left']:g}, y={obj['top']:g} · "
                        f"{obj['width']:g} × {obj['height']:g}")
                tag_part = f" · тег: {obj['tag_binding']}" if obj.get('tag_binding') else ''
                if '\n' in clean or '  ' in clean:
                    self.selected_details.setText(f"{meta} · {origin}{tag_part}")
                    self.selected_caption.setText(clean)
                    self.selected_caption.show()
                else:
                    self.selected_details.setText(f"{meta} · {origin}: {clean}{tag_part}")
                    self.selected_caption.clear()
                    self.selected_caption.hide()
                return
        self.selected_details.setText('Выберите элемент для просмотра его типа и геометрии.')
        self.selected_caption.clear()
        self.selected_caption.hide()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange) and hasattr(self, '_model') and hasattr(self,'language_choice'):
            self._render()
