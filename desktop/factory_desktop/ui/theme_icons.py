"""Draw vector theme icons at the scale of the destination screen."""
import math
from PySide6.QtCore import Qt, QPoint, QPointF, QRect
from PySide6.QtGui import QIcon, QIconEngine, QPixmap, QPainter, QPen, QColor, QPainterPath
from .theme import hud_theme, palette


def _round_pen(color, width):
    return QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)


def _draw_sun(painter, color, center, scale=1.0):
    painter.setPen(_round_pen(color, 1.6 * scale))
    painter.drawEllipse(center, 3.2 * scale, 3.2 * scale)
    for ray in range(8):
        angle = ray * math.pi / 4
        direction = QPointF(math.cos(angle), math.sin(angle))
        painter.drawLine(center + direction * (5.7 * scale), center + direction * (8 * scale))


def _draw_moon(painter, color, center, scale=1.0):
    outer = QPainterPath()
    outer.addEllipse(center, 7.5 * scale, 7.5 * scale)
    cut = QPainterPath()
    cut.addEllipse(center + QPointF(5, -3.5) * scale, 7 * scale, 7 * scale)
    painter.fillPath(outer.subtracted(cut), color)


def _draw_hybrid(painter, color):
    # Leave space along the separator so the two silhouettes remain legible at 20 px.
    sun_half = QPainterPath(QPointF(0, 0))
    sun_half.lineTo(18.9, 0)
    sun_half.lineTo(0, 18.9)
    sun_half.closeSubpath()
    moon_half = QPainterPath(QPointF(20, 20))
    moon_half.lineTo(1.1, 20)
    moon_half.lineTo(20, 1.1)
    moon_half.closeSubpath()

    painter.save()
    painter.setClipPath(sun_half, Qt.ClipOperation.IntersectClip)
    _draw_sun(painter, color, QPointF(6.2, 6.2), .58)
    painter.restore()
    painter.save()
    painter.setClipPath(moon_half, Qt.ClipOperation.IntersectClip)
    _draw_moon(painter, color, QPointF(13.6, 13.6), .64)
    painter.restore()

    painter.setPen(_round_pen(color, 1.4))
    painter.drawLine(QPointF(2, 18), QPointF(18, 2))


class _ThemeIconEngine(QIconEngine):
    def __init__(self, target, color):
        super().__init__()
        self.target = target
        self.color = color

    def clone(self):
        return _ThemeIconEngine(self.target, self.color)

    def paint(self, painter, rect, mode, state):
        side = min(rect.width(), rect.height())
        painter.save()
        painter.translate(rect.x() + (rect.width() - side) / 2,
                          rect.y() + (rect.height() - side) / 2)
        painter.scale(side / 20, side / 20)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if mode == QIcon.Mode.Disabled:
            painter.setOpacity(painter.opacity() * .45)
        if self.target == 'light':
            _draw_sun(painter, self.color, QPointF(10, 10))
        elif self.target == 'hybrid':
            _draw_hybrid(painter, self.color)
        else:
            _draw_moon(painter, self.color, QPointF(10, 10))
        painter.restore()

    def scaledPixmap(self, size, mode, state, scale):
        pixmap = QPixmap(size * scale)
        if pixmap.isNull():
            return pixmap
        pixmap.setDevicePixelRatio(scale)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        self.paint(painter, QRect(QPoint(), size), mode, state)
        painter.end()
        return pixmap


def theme_icon(target, current, dpr=1.0):
    """Return a vector symbol tinted for the sidebar of the current theme.

    Keep the optional ``dpr`` argument for callers that supply a fixed scale.
    Qt provides the actual scale for each paint request.
    """
    color = QColor(palette(hud_theme(current))['fg'])
    return QIcon(_ThemeIconEngine(target, color))
