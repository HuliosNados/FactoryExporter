"""Read-only network diagram from recorded RAW relationships.

An edge in the saved inventory can mean ownership or membership. Neither
relationship alone proves a physical cable, address, or live connection.
"""

from collections import defaultdict
import re
from html import escape

from PySide6.QtCore import QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPalette, QPen
from PySide6.QtWidgets import QGraphicsRectItem


def network_facts(topology):
    """Count only existing, resolvable objects and edges in the saved topology."""
    groups = topology.get('groups', [topology])
    result = {'groups': len(groups), 'objects': 0, 'relations': 0,
              'ownership': 0, 'membership': 0, 'unlinked': 0}
    for group in groups:
        nodes = {node['id']: node for node in group.get('nodes', ())}
        result['objects'] += len(nodes)
        linked = set()
        kinds = group.get('edge_kinds', ())
        for index, pair in enumerate(group.get('edges', ())):
            if len(pair) != 2:
                continue
            source, target = pair
            if source == target or source not in nodes or target not in nodes:
                continue
            result['relations'] += 1
            relation = kinds[index] if index < len(kinds) else 'membership'
            if relation == 'owns':
                result['ownership'] += 1
            else:
                result['membership'] += 1
            linked.update((source, target))
        result['unlinked'] += len(nodes) - len(linked)
    return result


class _NetworkTile(QGraphicsRectItem):
    """Clickable drive tile linked to a confirmed STARTER tree node."""

    def __init__(self, rect, target, activate):
        super().__init__(rect)
        self._target = target
        self._activate = activate
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.contains(event.pos()):
            target, activate = self._target, self._activate
            QTimer.singleShot(0, lambda: activate(target))
            event.accept()


def draw_network(view, topology, activate=None):
    """Draw recorded master/bus relationships and arrange slaves in a compact grid."""
    scene = view.scene()
    scene.clear()
    colors = view.palette()
    foreground = colors.color(QPalette.ColorRole.Text)
    dark = colors.color(QPalette.ColorRole.Base).lightness() < 128
    accent = QColor('#00C1B6' if dark else '#00766F')
    secondary = QColor('#A1B6C8' if dark else '#506C80')
    border = QColor('#406174' if dark else '#AABFCD')
    panel = QColor('#14283B' if dark else '#F0F5F9')
    font = view.font()
    small = QFont(font)
    small.setPointSize(max(8, font.pointSize() - 1))
    bold = QFont(font)
    bold.setBold(True)
    metrics = QFontMetrics(font)
    available = max(410, view.viewport().width() - 26)
    cols = 4 if available >= 780 else 3
    gap, height = 8, 48
    width = (available - gap * (cols - 1)) // cols
    y = 8

    def caption(label, x, top, caption_font=bold, color=foreground):
        item = scene.addSimpleText(label, caption_font)
        item.setBrush(color)
        item.setPos(x, top)
        return item

    def tile(node, x, top):
        label = node.get('label', '')
        role = node.get('role') or node.get('kind') or ''
        target = node.get('passport_target')
        drive = target or node.get('device_kind') == 'drive' or (
            role in ('device', 'slave') and re.search(r'SINAMICS|\b[SG]120', label, re.I))
        detail = ('Паспорт →' if target else 'Привод' if drive else 'Станция I/O'
                  if re.search(r'ET[ -]?200|I/O', label, re.I)
                  else {'controller': 'Контроллер', 'master': 'Мастер', 'station': 'Станция',
                        'module': 'Модуль'}.get(role, node.get('protocol', '')))
        detail = ' · '.join(filter(None, (detail, node.get('address'))))
        rect = QRectF(x, top, width, height)
        if activate and target:
            frame = _NetworkTile(rect, target, activate)
            frame.setPen(QPen(accent))
            frame.setBrush(panel)
            scene.addItem(frame)
        else:
            frame = scene.addRect(rect, QPen(accent if drive else border), panel)
        frame.setToolTip('<qt>' + escape(label) + '</qt>')
        name = caption(metrics.elidedText(label, Qt.TextElideMode.ElideRight, width - 18), x + 8, top + 5)
        name.setToolTip(frame.toolTip())
        name.setParentItem(frame)
        name.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        if detail:
            secondary_text = QFontMetrics(small).elidedText(detail, Qt.TextElideMode.ElideRight, width - 18)
            tag = caption(secondary_text, x + 8, top + 25, small, accent if drive else secondary)
            tag.setParentItem(frame)
            tag.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def grid(nodes):
        nonlocal y
        for index, node in enumerate(nodes):
            tile(node, (index % cols) * (width + gap), y + (index // cols) * (height + gap))
        y += ((len(nodes) + cols - 1) // cols) * (height + gap)

    for group in topology.get('groups', [topology]):
        nodes = {node['id']: node for node in group.get('nodes', ())}
        if 'groups' in topology and group.get('title'):
            caption(group['title'], 0, y)
            y += 24
        kinds = group.get('edge_kinds', ())
        members, owners = defaultdict(list), defaultdict(list)
        for index, pair in enumerate(group.get('edges', ())):
            if len(pair) != 2 or pair[0] not in nodes or pair[1] not in nodes or pair[0] == pair[1]:
                continue
            source, target = pair
            if index < len(kinds) and kinds[index] == 'owns':
                owners[target].append(source)
            else:
                members[source].append(target)
        shown = set()
        for bus_id in dict.fromkeys((*owners, *members, *(key for key, node in nodes.items()
                                                        if node.get('role') == 'system'))):
            bus = nodes[bus_id]
            masters, slaves = owners[bus_id], members[bus_id]
            master_top = y
            grid([nodes[key] for key in masters])
            label = ' · '.join(filter(None, (bus['label'], bus.get('protocol'))))
            caption(label, 0, y).setToolTip('<qt>' + escape(bus['label']) + '</qt>')
            y += 24
            scene.addRect(QRectF(0, y - 1, available, 2), QPen(Qt.PenStyle.NoPen), accent)
            # The vertical strokes mark ownership and membership in the inventory.
            for index in range(len(masters)):
                x = (index % cols) * (width + gap) + width / 2
                top = master_top + (index // cols) * (height + gap) + height
                if index + cols >= len(masters):
                    scene.addLine(x, top, x, y, QPen(border))
            for index in range(min(cols, len(slaves))):
                x = index * (width + gap) + width / 2
                scene.addLine(x, y, x, y + gap, QPen(border))
            y += gap
            grid([nodes[key] for key in slaves])
            shown.update((bus_id, *masters, *slaves))
            y += 12
        if extras := [node for key, node in nodes.items() if key not in shown]:
            caption('Объекты без указанных связей', 0, y)
            y += 25
            grid(extras)
        if not nodes:
            caption('Шины и участники в описи отсутствуют.', 0, y, font, secondary)
            y += 27
    scene.setSceneRect(scene.itemsBoundingRect().adjusted(-6, -6, 8, 8))
    facts = network_facts(topology)
    return (f"Опись RAW: объектов — {facts['objects']}; отношений — {facts['relations']}. "
            'Физические соединения и состояние сети не определяются.')
