"""Сплошной просмотр сетей Classic (AWL / LAD / FBD) в стиле редактора STEP 7."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
import math
import re
from xml.etree import ElementTree as ET

from PySide6.QtCore import QByteArray, QEvent, QPointF, QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPalette, QTextCursor
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QScrollArea, QScrollBar, QSizePolicy, QTabBar, QVBoxLayout, QWidget,
)

from factory_desktop.i18n import tr, tr_plc_lang
from factory_desktop.services.awl import BlockModel, Network, Status
from .awl_fbd import render_fbd
from .awl_lad import render_lad

_SVG_SIZE = re.compile(r'<svg\b[^>]*\bwidth="(\d+)"[^>]*\bheight="(\d+)"')


def _svg_size(svg: str) -> tuple[int, int]:
    """Прочитать габариты собственного SVG без немедленного создания QSvgRenderer."""
    match = _SVG_SIZE.search(svg)
    if match:
        return max(1, int(match[1])), max(1, int(match[2]))
    return 120, 60


def _qt_svg(svg: str, dark: bool):
    """Задать атрибуты для QtSvg и вернуть байты SVG и карту хитбоксов операндов.

    На входе исключительно SVG собственного компоновщика. Надписи из AWL
    экранированы до разбора. Идентификатор хитбокса ставится строго на
    внутренний `<rect class="mark">`, чтобы подсветка не заходила на стрелку
    и внутреннюю подпись порта `IN`/`OUT`.
    """
    ink, wire, accent, data, paper = (
        ('#e1efff', '#b8ccdf', '#61e5d6', '#89caff', '#10233a') if dark else
        ('#162f48', '#25465c', '#006f66', '#125898', '#ffffff')
    )
    root = ET.fromstring(svg)
    root.attrib.update(fill='none', stroke=wire)
    root.set('stroke-width', '1.8')
    ports = {}
    for item in root.iter():
        tag = item.tag.rsplit('}', 1)[-1]
        style = item.get('class', '').split()
        if tag == 'text':
            align = 'start' if 'start' in style else 'end' if 'end' in style else 'middle'
            color = accent if 'op' in style else data if 'data-pin' in style or 'data-value' in style else ink
            size = '12' if 'pin' in style else '13' if 'data-pin' in style or 'enable' in style else '14'
            item.attrib.update({'text-anchor': align, 'fill': color, 'stroke': 'none',
                                'font-family': 'Consolas', 'font-size': size,
                                '{http://www.w3.org/XML/1998/namespace}space': 'preserve'})
            if 'op' in style or 'data-pin' in style or 'enable' in style:
                item.set('font-weight', 'bold')
        elif 'data-port' in style:
            value = item.get('data-value')
            mark = next((child for child in item if 'mark' in child.get('class', '').split()), None)
            if value and mark is not None:
                key = f'port{len(ports)}'
                mark.set('id', key)
                ports[key] = value
        elif 'mark' in style:
            item.set('stroke', 'none')
            item.set('fill', 'none')
        elif 'gate' in style:
            item.attrib.update(fill='#103e47' if dark else '#eaf7f5', stroke=accent)
        elif tag == 'rect':
            item.set('fill', paper)
        elif 'negated' in style or 'slash' in style:
            item.attrib.update(stroke='#ff9f70' if dark else '#af4821', fill=paper)
            item.set('stroke-width', '2.4')
        elif tag == 'circle':
            item.attrib.update(fill=wire, stroke='none')
        elif 'data-wire' in style:
            item.set('stroke', data)
        elif 'symbol' in style or 'rail' in style:
            item.set('stroke-width', '2.6')
        elif 'rule' in style:
            item.attrib.update(stroke='#506785' if dark else '#bccedb')
            item.set('stroke-width', '1')
    return ET.tostring(root, encoding='utf-8'), ports


def _details(network: Network) -> str:
    """Показать исходные присваивания CALL и известные поля DB обычным текстом."""
    lines = []
    for call in network.calls:
        label = ' · '.join(filter(None, (call.block_id, call.target, call.db_id, call.instance)))
        lines.append(f'{tr("Стр.")} {call.line}   {call.opcode}   {label}')
        if call.guard:
            lines.append('    ' + call.guard)
        for pin in call.pins:
            lines.append(f'    {pin.direction:<6} {pin.name} := {pin.value}')
    for name, description in network.symbols:
        lines.append(f'{name}   {description}')
    return '\n'.join(lines)


class _CodeBox(QPlainTextEdit):
    """Компактное поле исходного AWL (с подсветкой синтаксиса) или сведений сети."""

    def __init__(self, text: str, *, highlighter_cls=None, max_height: int = 240):
        super().__init__()
        self.setObjectName('awlNetworkCode')
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(' ') * 8)
        self._highlighter = highlighter_cls(self.document()) if highlighter_cls is not None else None
        self._dark: bool | None = None
        if self._highlighter is not None:
            self._apply_theme()
        self.setPlainText(text)
        lines = max(1, text.count('\n') + 1)
        line_height = max(18, self.fontMetrics().lineSpacing())
        self.setFixedHeight(min(max_height, lines * line_height + 16))

    def _apply_theme(self):
        if self._highlighter is None:
            return
        dark = self.palette().color(QPalette.ColorRole.Base).lightness() < 128
        if dark != self._dark:
            self._dark = dark
            self._highlighter.set_theme(dark)

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_theme()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._apply_theme()


class _ClickableHeader(QFrame):
    """Шапка сети, клик по свободной области или заголовку которой сворачивает секцию."""

    toggled = Signal()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.toggled.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _DiagramCanvas(QWidget):
    """Отрисовка одной векторной сети с ленивым QSvgRenderer, панорамированием и подсветкой.

    Холст занимает точную высоту своей цепи и выравнивается по левому краю,
    как в редакторе STEP 7. Подсветка включается только для числовых операндов,
    встречающихся в сети два и более раза, строго по прямоугольнику текста операнда.
    """

    def __init__(self, svg: str, scale: float, *, on_scroll_range=None, on_failed=None):
        super().__init__()
        self._svg = svg
        self._nat_w, self._nat_h = _svg_size(svg)
        self._scale = scale
        self._renderer: QSvgRenderer | None = None
        self._dark: bool | None = None
        self._ports: list[tuple[QRectF, str]] = []
        self._operand: str | None = None
        self._scroll_x = 0
        self._drag_origin: int | None = None
        self._drag_start = 0
        self._failed = False
        self._on_scroll_range = on_scroll_range
        self._on_failed = on_failed
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._update_metrics()

    @property
    def svg(self) -> str:
        """Вернуть исходный SVG текущей сети для проверок и диагностики."""
        return self._svg

    def _is_dark(self) -> bool:
        return self.palette().color(QPalette.ColorRole.Base).lightness() < 128

    def ensure_rendered(self) -> bool:
        """Создать или перекрасить QSvgRenderer только при первом показе либо смене темы."""
        if self._failed:
            return False
        dark = self._is_dark()
        if self._renderer is not None and self._dark == dark:
            return True
        try:
            data, ports = _qt_svg(self._svg, dark)
        except (ET.ParseError, ValueError):
            self._fail()
            return False
        renderer = QSvgRenderer(QByteArray(data), self)
        if not renderer.isValid():
            self._fail()
            return False
        self._renderer = renderer
        self._dark = dark
        # Сохраняем хитбоксы только для повторяющихся в сети операндов (2+ вхождения),
        # чтобы наведение на одиночную константу не создавало лишней подсветки.
        counts = Counter(ports.values())
        self._ports = [
            (renderer.transformForElement(key).mapRect(renderer.boundsOnElement(key)), value)
            for key, value in ports.items()
            if counts[value] >= 2
        ]
        return True

    def _fail(self):
        self._failed = True
        self._renderer = None
        self._ports.clear()
        if self._on_failed is not None:
            self._on_failed()

    def _painted_size(self) -> tuple[int, int]:
        return math.ceil(self._nat_w * self._scale), math.ceil(self._nat_h * self._scale)

    def _update_metrics(self):
        width, height = self._painted_size()
        self.setFixedHeight(max(24, height + 6))
        overflow = max(0, width + 8 - max(1, self.width()))
        self._scroll_x = min(self._scroll_x, overflow)
        if overflow > 0:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()
        if self._on_scroll_range is not None:
            self._on_scroll_range(overflow, self.width(), self._scroll_x)

    def set_scale(self, scale: float):
        """Изменить масштаб сети, сохраняя точную высоту без пересоздания виджета."""
        if abs(self._scale - scale) < 1e-6:
            return
        self._scale = scale
        self._update_metrics()
        self.update()

    def set_scroll_x(self, value: int):
        """Сдвинуть широкую схему по горизонтали без изменения вертикальной прокрутки."""
        width, _ = self._painted_size()
        clamped = max(0, min(value, max(0, width + 8 - max(1, self.width()))))
        if clamped != self._scroll_x:
            self._scroll_x = clamped
            self.update()

    def port_widget_center(self, index: int) -> QPointF | None:
        """Вернуть центр хитбокса повторяющегося операнда в координатах виджета."""
        if not self.ensure_rendered() or not 0 <= index < len(self._ports):
            return None
        center = self._ports[index][0].center()
        return QPointF(center.x() * self._scale - self._scroll_x + 4, center.y() * self._scale + 3)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_metrics()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and self._renderer is not None:
            self._renderer = None
            self._dark = None
            self.update()

    def paintEvent(self, event):
        if not self.ensure_rendered() or self._renderer is None:
            return
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        width, height = self._painted_size()
        origin_x = 4 - self._scroll_x
        origin_y = 3
        if self._operand is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 190, 18, 95 if not self._dark else 75))
            for rect, name in self._ports:
                if name == self._operand:
                    target = QRectF(
                        origin_x + rect.x() * self._scale,
                        origin_y + rect.y() * self._scale,
                        rect.width() * self._scale,
                        rect.height() * self._scale,
                    )
                    painter.drawRoundedRect(target, 3.0, 3.0)
        self._renderer.render(painter, QRectF(origin_x, origin_y, width, height))
        painter.end()

    def mousePressEvent(self, event):
        width, _ = self._painted_size()
        if event.button() == Qt.MouseButton.LeftButton and width + 8 > self.width():
            self._drag_origin = int(event.position().x())
            self._drag_start = self._scroll_x
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None:
            delta = int(event.position().x()) - self._drag_origin
            self.set_scroll_x(self._drag_start - delta)
            if self._on_scroll_range is not None:
                width, _ = self._painted_size()
                self._on_scroll_range(max(0, width + 8 - max(1, self.width())), self.width(), self._scroll_x)
            event.accept()
            return
        if self._ports:
            scene_x = (event.position().x() + self._scroll_x - 4) / self._scale
            scene_y = (event.position().y() - 3) / self._scale
            hit = next((name for rect, name in self._ports if rect.contains(QPointF(scene_x, scene_y))), None)
            if hit != self._operand:
                self._operand = hit
                self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._drag_origin is not None:
            self._drag_origin = None
            width, _ = self._painted_size()
            if width + 8 > self.width():
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        if self._operand is not None:
            self._operand = None
            self.update()
        super().leaveEvent(event)


class _DiagramHost(QWidget):
    """Обёртка схемы с горизонтальной полосой прокрутки только для широких цепей."""

    def __init__(self, svg: str, scale: float, *, on_failed=None):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self._hbar = QScrollBar(Qt.Orientation.Horizontal)
        self._hbar.hide()
        self.canvas = _DiagramCanvas(svg, scale, on_scroll_range=self._sync_bar, on_failed=on_failed)
        self._hbar.valueChanged.connect(self.canvas.set_scroll_x)
        layout.addWidget(self.canvas)
        layout.addWidget(self._hbar)

    def _sync_bar(self, maximum: int, page: int, value: int):
        with QSignalBlocker(self._hbar):
            self._hbar.setRange(0, maximum)
            self._hbar.setPageStep(max(1, page))
            self._hbar.setValue(value)
        self._hbar.setVisible(maximum > 0)

    def wheelEvent(self, event):
        if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) and self._hbar.isVisible():
            delta = event.angleDelta().y() or event.angleDelta().x()
            self._hbar.setValue(self._hbar.value() - delta)
            event.accept()
            return
        event.ignore()


class _NetworkSection(QFrame):
    """Один NETWORK в сплошной ленте: сворачиваемая шапка, схема или AWL и доп. сведения.

    Во время __init__ дочерние виджеты никогда не вызывают .show(), чтобы
    несозданный родительский контейнер не порождал всплывающих окон на Windows.
    """

    geometry_changed = Signal()

    def __init__(self, network: Network, mode: int, scale: float, *, highlighter_cls=None):
        super().__init__()
        self.network = network
        self._highlighter_cls = highlighter_cls
        self.setObjectName('awlNetworkSection')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.diagram_host: _DiagramHost | None = None
        self._awl_box: _CodeBox | None = None
        self._details_box: _CodeBox | None = None
        self._note: QLabel | None = None

        svg = ''
        failed_reason = ''
        if network.circuits:
            try:
                render = render_lad if mode == 1 else render_fbd
                svg = render(network.circuits, network.number)
            except (RecursionError, ET.ParseError, ValueError):
                failed_reason = 'Схема недоступна, показан AWL.'

        self._empty_divider = (not svg and not network.instructions and '//' not in network.awl)
        self._collapsed = self._empty_divider

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = _ClickableHeader()
        header.setObjectName('awlNetworkHeader')
        header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        header.setCursor(Qt.CursorShape.PointingHandCursor)
        header.toggled.connect(self.toggle_collapsed)
        head = QHBoxLayout(header)
        head.setContentsMargins(8, 5, 10, 5)
        head.setSpacing(6)

        self.toggle_button = QPushButton('▸' if self._collapsed else '▾')
        self.toggle_button.setObjectName('awlNetworkToggle')
        self.toggle_button.setToolTip(tr('Свернуть или развернуть сеть'))
        self.toggle_button.setAccessibleName(tr(f'Свернуть или развернуть сеть {network.number}'))
        self.toggle_button.clicked.connect(self.toggle_collapsed)
        head.addWidget(self.toggle_button, 0)

        tag = QLabel(f'NETWORK {network.number}')
        tag.setObjectName('awlNetworkTag')
        tag.setTextFormat(Qt.TextFormat.PlainText)
        tag.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        head.addWidget(tag, 0)
        if network.title:
            title = QLabel(network.title)
            title.setObjectName('awlNetworkTitle')
            title.setTextFormat(Qt.TextFormat.PlainText)
            title.setWordWrap(True)
            title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            head.addWidget(title, 1)
        else:
            head.addStretch(1)

        if not svg:
            badge_text = tr('Пустая сеть') if (network.status == Status.AMBIGUOUS and not network.instructions) else tr('Только AWL')
            badge = QLabel(badge_text)
            badge.setObjectName('awlNetworkBadge')
            badge.setTextFormat(Qt.TextFormat.PlainText)
            badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            head.addWidget(badge, 0)

        span = QLabel(tr(f'Стр. {network.start_line}–{network.end_line}'))
        span.setObjectName('awlNetworkMeta')
        span.setTextFormat(Qt.TextFormat.PlainText)
        span.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        head.addWidget(span, 0)

        details_text = _details(network)
        self.details_button: QPushButton | None = None
        if details_text:
            button = QPushButton(tr('Данные'))
            button.setCheckable(True)
            button.setToolTip(tr('Вызовы и комментарии DB этой сети'))
            button.toggled.connect(lambda checked, txt=details_text: self._toggle_details(checked, txt))
            head.addWidget(button, 0)
            self.details_button = button

        self.awl_button: QPushButton | None = None
        if svg or self._empty_divider:
            button = QPushButton(tr_plc_lang('AWL'))
            button.setCheckable(True)
            button.setToolTip(tr('Показать исходный AWL этой сети'))
            button.toggled.connect(self._toggle_awl)
            head.addWidget(button, 0)
            self.awl_button = button

        root.addWidget(header)

        body = QWidget()
        body.setObjectName('transparentContainer')
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._body_layout = QVBoxLayout(body)
        self._body_layout.setContentsMargins(10, 6, 10, 10)
        self._body_layout.setSpacing(6)
        self._body = body

        if svg:
            self.diagram_host = _DiagramHost(svg, scale, on_failed=self._fallback_to_awl)
            self._body_layout.addWidget(self.diagram_host)
            if network.diagnostics:
                self._add_note('  ·  '.join(network.diagnostics))
        elif self._empty_divider:
            body.hide()
        else:
            notes = list(network.diagnostics)
            if failed_reason:
                notes.insert(0, failed_reason)
            if notes:
                self._add_note('  ·  '.join(notes))
            self._awl_box = _CodeBox(self.network.awl.rstrip('\r\n'), highlighter_cls=self._highlighter_cls)
            self._body_layout.addWidget(self._awl_box)

        root.addWidget(body)

    @property
    def collapsed(self) -> bool:
        """Свёрнуто ли содержимое текущей сети."""
        return self._collapsed

    def set_collapsed(self, collapsed: bool, *, keep_empty_compact: bool = False, notify: bool = True):
        """Свернуть или развернуть сеть. При глобальном развороте пустые разделители компактны."""
        if not collapsed and self._empty_divider and keep_empty_compact:
            if not ((self.awl_button and self.awl_button.isChecked())
                    or (self.details_button and self.details_button.isChecked())):
                self._collapsed = True
                self.toggle_button.setText('▸')
                self._body.hide()
                if notify:
                    self._notify_geometry()
                return
        self._collapsed = collapsed
        self.toggle_button.setText('▸' if collapsed else '▾')
        if collapsed:
            self._body.hide()
            if notify:
                self._notify_geometry()
            return
        if self._empty_divider and self._awl_box is None and self._details_box is None:
            if self.awl_button is not None:
                with QSignalBlocker(self.awl_button):
                    self.awl_button.setChecked(True)
            self._ensure_awl_box()
        self._sync_body_visibility(notify=notify)

    def _notify_geometry(self):
        if self.layout() is not None:
            self.layout().invalidate()
            self.layout().activate()
        self.updateGeometry()
        self.geometry_changed.emit()

    def toggle_collapsed(self):
        """Переключить состояние сворачивания одной сети."""
        self.set_collapsed(not self._collapsed)

    def _add_note(self, text: str):
        label = QLabel(text if len(text) < 280 else text[:279] + '…')
        label.setObjectName('awlNetworkNote')
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        self._body_layout.addWidget(label)
        self._note = label

    def _ensure_awl_box(self):
        if self._awl_box is None:
            self._awl_box = _CodeBox(self.network.awl.rstrip('\r\n'), highlighter_cls=self._highlighter_cls)
            self._body_layout.addWidget(self._awl_box)
        self._awl_box.show()

    def _fallback_to_awl(self):
        if self.diagram_host is not None:
            self.diagram_host.hide()
        if self.awl_button is not None:
            self.awl_button.hide()
        if self._note is None:
            self._add_note(tr('Схема недоступна, показан AWL.'))
        self._ensure_awl_box()
        self._collapsed = False
        self.toggle_button.setText('▾')
        self._body.show()

    def _sync_body_visibility(self, *, notify: bool = True):
        if self._collapsed:
            self._body.hide()
        else:
            has_visible = any(
                widget is not None and not widget.isHidden()
                for widget in (self.diagram_host, self._note, self._awl_box, self._details_box)
            )
            self._body.setVisible(has_visible)
        if notify:
            self._notify_geometry()

    def _toggle_awl(self, checked: bool):
        if checked:
            self._ensure_awl_box()
            self._collapsed = False
            self.toggle_button.setText('▾')
        elif self._awl_box is not None:
            self._awl_box.hide()
            if self._empty_divider and not (self._details_box is not None and not self._details_box.isHidden()):
                self._collapsed = True
                self.toggle_button.setText('▸')
        self._sync_body_visibility()

    def _toggle_details(self, checked: bool, text: str):
        if checked:
            if self._details_box is None:
                self._details_box = _CodeBox(text, max_height=180)
                self._body_layout.addWidget(self._details_box)
            self._details_box.show()
            self._collapsed = False
            self.toggle_button.setText('▾')
        elif self._details_box is not None:
            self._details_box.hide()
            if self._empty_divider and not (self._awl_box is not None and not self._awl_box.isHidden()):
                self._collapsed = True
                self.toggle_button.setText('▸')
        self._sync_body_visibility()

    def set_scale(self, scale: float):
        """Масштабировать схему внутри секции, не затрагивая текстовые сети."""
        if self.diagram_host is not None:
            self.diagram_host.canvas.set_scale(scale)


class _NetworkStream(QScrollArea):
    """Вертикальная лента сетей с поддержкой Ctrl+колёсико для масштабирования."""

    def __init__(self, on_zoom):
        super().__init__()
        self._on_zoom = on_zoom
        self.setObjectName('awlNetworkStream')
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(120, 144)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._on_zoom(1.2 if event.angleDelta().y() > 0 else 1 / 1.2)
            event.accept()
            return
        super().wheelEvent(event)


class AwlView(QWidget):
    """Переключение AWL / LAD / FBD с непрерывной вертикальной лентой сетей STEP 7.

    Редактор и pager принадлежат RawPreview. В режиме LAD/FBD все сети блока
    отображаются единым потоком с сворачиваемыми разделителями NETWORK и
    кнопками «Развернуть все» / «Свернуть все», как в TIA Portal.
    """

    def __init__(self, editor, pager, *, highlighter_cls=None):
        super().__init__()
        self._editor = editor
        self._pager = pager
        self._highlighter_cls = highlighter_cls
        self._model: BlockModel | None = None
        self._starts: list[int] = []
        self._sections: list[_NetworkSection] = []
        self._section_by_number: dict[int, _NetworkSection] = {}
        self._built_key: tuple[int, int] | None = None
        self._current_network = 1
        self._scale = 1.0
        self._moving = False
        self.setObjectName('awlNavigator')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.tabs = QTabBar()
        self.tabs.setObjectName('rawContextTabs')
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(False)
        self.tabs.setDrawBase(False)
        for language in ('AWL', 'LAD', 'FBD'):
            self.tabs.addTab(tr_plc_lang(language))
        bar.addWidget(self.tabs)
        bar.addStretch(1)

        self.expand_all_button = self._button(tr('Развернуть все'), tr('Развернуть все сети'), self.expand_all)
        self.collapse_all_button = self._button(tr('Свернуть все'), tr('Свернуть все сети'), self.collapse_all)
        bar.addWidget(self.expand_all_button)
        bar.addWidget(self.collapse_all_button)

        self.filter = QComboBox()
        self.filter.setMaximumWidth(156)
        self.filter.setAccessibleName(tr('Показать сети'))
        self.filter.currentIndexChanged.connect(self._on_filter_changed)
        bar.addWidget(self.filter)

        self.zoom_buttons: list[QPushButton] = []
        for title, tip, factor in [('−', tr('Уменьшить'), 1 / 1.2), ('+', tr('Увеличить'), 1.2), ('1:1', tr('Исходный размер'), 1.0)]:
            button = self._button(title, tip, lambda checked=False, f=factor: self.zoom(f))
            bar.addWidget(button)
            self.zoom_buttons.append(button)
        layout.addLayout(bar)

        self.stream = _NetworkStream(self.zoom)
        self._content: QWidget | None = None
        layout.addWidget(self.stream, 1)

        self.tabs.currentChanged.connect(self._on_tab_changed)
        editor.cursorPositionChanged.connect(self._follow_editor)
        self.clear()

    @staticmethod
    def _button(title: str, tip: str, action=None) -> QPushButton:
        """Собрать компактную кнопку панели инструментов с доступным именем."""
        button = QPushButton(title)
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        if len(title) == 1:
            button.setObjectName('sourcePageArrow')
            button.setFixedWidth(28)
        if action is not None:
            button.clicked.connect(action)
        return button

    def is_diagram_active(self) -> bool:
        """Сообщить RawPreview, занимает ли сплошная лента LAD/FBD рабочую область."""
        return bool(self._model is not None and self.tabs.currentIndex() > 0)

    def sections(self) -> tuple[_NetworkSection, ...]:
        """Вернуть текущие видимые секции сетей в порядке потока."""
        return tuple(self._sections)

    def _refresh_stream_geometry(self):
        """Пересчитать высоту ленты после сворачивания/разворачивания сетей."""
        if self._content is not None and self._content.layout() is not None:
            self._content.layout().invalidate()
            self._content.layout().activate()
            self._content.updateGeometry()

    def expand_all(self):
        """Развернуть все содержательные сети в текущей ленте одним обновлением."""
        if not self._sections:
            return
        anchor = self._visible_network()
        self.stream.setUpdatesEnabled(False)
        try:
            for section in self._sections:
                section.set_collapsed(False, keep_empty_compact=True, notify=False)
            self._refresh_stream_geometry()
        finally:
            self.stream.setUpdatesEnabled(True)
        self._scroll_to_network(anchor)

    def collapse_all(self):
        """Свернуть все сети в текущей ленте одним обновлением."""
        if not self._sections:
            return
        anchor = self._visible_network()
        self.stream.setUpdatesEnabled(False)
        try:
            for section in self._sections:
                section.set_collapsed(True, notify=False)
            self._refresh_stream_geometry()
        finally:
            self.stream.setUpdatesEnabled(True)
        self._scroll_to_network(anchor)

    def _clear_stream(self):
        self._sections.clear()
        self._section_by_number.clear()
        self._built_key = None
        # Скрываем контейнер до takeWidget(), иначе Qt при откреплении видимого
        # виджета (setParent(None)) на мгновение создаёт отдельное окно Windows.
        if self._content is not None:
            self._content.hide()
            self._content.setUpdatesEnabled(False)
        old = self.stream.takeWidget()
        if old is not None:
            old.hide()
            old.deleteLater()
        self._content = None

    def clear(self):
        """Убрать прошлый блок и освободить построенные секции при смене выбора."""
        self._model = None
        self._starts = []
        self._current_network = 1
        self._scale = 1.0
        with QSignalBlocker(self.filter):
            self.filter.clear()
        self._clear_stream()
        self.stream.hide()
        self.filter.hide()
        self.expand_all_button.hide()
        self.collapse_all_button.hide()
        for button in self.zoom_buttons:
            button.hide()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.hide()

    def load(self, model: BlockModel):
        """Загрузить модель блока; при открытом LAD/FBD сразу построить ленту."""
        self.clear()
        self._starts = [n.start_line for n in model.networks]
        restored = sum(n.status == Status.RESTORED for n in model.networks)
        total = len(model.networks)
        with QSignalBlocker(self.filter):
            self.filter.addItems((tr(f'Все сети · {total}'), tr(f'Со схемой · {restored}'), tr(f'Только AWL · {total - restored}')))
            self.filter.setToolTip(tr(f'Схемы восстановлены для {restored} из {total} сетей'))
            self.filter.model().item(1).setEnabled(bool(restored))
            self.filter.model().item(2).setEnabled(restored < total)
            self.filter.setCurrentIndex(0)
        self._model = model
        self._current_network = 1
        self.show()
        self._apply_mode(jump_editor=False)

    def zoom(self, factor: float):
        """Масштабировать все схемы ленты. Единица возвращает исходный масштаб 1:1."""
        new_scale = 1.0 if factor == 1.0 else max(0.35, min(2.5, self._scale * factor))
        if abs(new_scale - self._scale) < 1e-6:
            return
        anchor = self._visible_network()
        self._scale = new_scale
        for section in self._sections:
            section.set_scale(self._scale)
        self._scroll_to_network(anchor)

    def _visible_network(self) -> int:
        """Определить верхнюю видимую сеть ленты, чтобы сохранить позицию при переключении."""
        if not self._sections or self.stream.isHidden():
            return self._current_network
        top = self.stream.verticalScrollBar().value()
        for section in self._sections:
            if section.y() + section.height() > top + 8:
                return section.network.number
        return self._sections[-1].network.number

    def _scroll_to_network(self, number: int):
        """Прокрутить сплошную ленту к указанной сети после обновления компоновки."""
        section = self._section_by_number.get(number)
        if section is None or self._content is None:
            return

        def apply_scroll():
            if section in self._sections and self._content is not None:
                self._content.layout().activate()
                self.stream.verticalScrollBar().setValue(section.y())

        apply_scroll()
        QTimer.singleShot(0, apply_scroll)

    def _rebuild_stream(self, mode: int, filter_mode: int):
        """Построить вертикальный поток сетей для выбранного языка и фильтра."""
        if self._model is None:
            return
        key = (mode, filter_mode)
        if self._built_key == key:
            return
        self._clear_stream()
        # Собираем контейнер вне дерева виджетов, чтобы Qt выполнил один
        # расчёт стилей и геометрии для всех сетей при передаче в QScrollArea.
        content = QWidget()
        content.setObjectName('awlStreamContent')
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        for net in self._model.networks:
            if filter_mode and bool(net.circuits) != (filter_mode == 1):
                continue
            section = _NetworkSection(net, mode, self._scale, highlighter_cls=self._highlighter_cls)
            section.geometry_changed.connect(self._refresh_stream_geometry)
            layout.addWidget(section)
            self._sections.append(section)
            self._section_by_number[net.number] = section
        layout.addStretch(1)
        self._content = content
        self.stream.setWidget(content)
        self._built_key = key

    def _on_tab_changed(self, _index: int):
        if self._model is None:
            return
        if not self.stream.isHidden():
            self._current_network = self._visible_network()
        self._apply_mode(jump_editor=True)

    def _on_filter_changed(self, _index: int):
        if self._model is None or self.tabs.currentIndex() == 0:
            return
        self._current_network = self._visible_network()
        self._apply_mode(jump_editor=False)

    def _apply_mode(self, *, jump_editor: bool):
        if self._model is None:
            return
        mode = self.tabs.currentIndex()
        graph = mode > 0
        self.filter.setVisible(graph)
        self.expand_all_button.setVisible(graph)
        self.collapse_all_button.setVisible(graph)
        for button in self.zoom_buttons:
            button.setVisible(graph)
        self._editor.setVisible(not graph)
        self._pager.setVisible(not graph)
        self.stream.setVisible(graph)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding if graph else QSizePolicy.Policy.Fixed)
        if graph:
            self._rebuild_stream(mode, self.filter.currentIndex())
            self._scroll_to_network(self._current_network)
        elif jump_editor and 1 <= self._current_network <= len(self._model.networks):
            self._go_to_line(self._model.networks[self._current_network - 1].start_line)

    def _follow_editor(self):
        """Запомнить номер сети по положению курсора в AWL для плавного перехода в LAD/FBD."""
        if self._moving or self._model is None or self._editor.isHidden():
            return
        line = self._editor.line_offset + self._editor.textCursor().blockNumber() + 1
        self._current_network = max(1, bisect_right(self._starts, line))

    def _go_to_line(self, line: int):
        """Поставить курсор на NETWORK с учётом границ страниц исходного текста."""
        spans = self._pager.spans
        if not spans:
            return
        self._moving = True
        try:
            page = max(1, bisect_right([span[2] for span in spans], line))
            self._pager.page.setValue(page)
            block = self._editor.document().findBlockByNumber(line - spans[page - 1][2])
            self._editor.setTextCursor(QTextCursor(block))
            self._editor.verticalScrollBar().setValue(block.blockNumber())
        finally:
            self._moving = False
