"""Native, file-independent rendering of the approved v0.4 sidebar identity."""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget
from .theme import palette


class SidebarBrand(QWidget):
    """Compact approved mark and two-line name, with an optional small subtitle."""
    def __init__(self, parent=None, theme='dark', subtitle=''):
        super().__init__(parent)
        self._theme = theme
        self._subtitle = subtitle
        self.setObjectName('sidebarBrand')
        self.setAccessibleName('Factory Exporter')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(100 if not subtitle else 113)

    def sizeHint(self):
        return QSize(222, 100 if not self._subtitle else 113)

    def set_theme(self, theme):
        self._theme = theme
        self.update()

    def paintEvent(self, event):
        p = palette(self._theme)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(p['side']))
        painter.setPen(QColor(p['soft']))
        painter.drawLine(0, self.height()-1, self.width(), self.height()-1)
        left = 23 if self.width() >= 210 else 12
        mark = QRectF(left, 28, 43, 43)
        painter.save()
        painter.translate(mark.topLeft())
        painter.scale(mark.width()/48, mark.height()/48)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#172342'))
        painter.drawRoundedRect(QRectF(0, 0, 48, 48), 9, 9)
        pen = QPen(QColor('#9FE8DF'), 3.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap)
        painter.setPen(pen)
        for y, end in ((12,29), (19,25), (26,22)):
            painter.drawLine(QPointF(12,y), QPointF(end,y))
        painter.setPen(QPen(QColor('#00E6DC'), 3.5, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.FlatCap, Qt.PenJoinStyle.MiterJoin))
        painter.drawLine(QPointF(12,36), QPointF(37,36))
        path = QPainterPath(QPointF(30,29))
        path.lineTo(37,36)
        path.lineTo(30,43)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.restore()
        if self.width() >= 150:
            font = QFont('Arial')
            font.setPixelSize(17)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(QColor(p['fg']))
            painter.drawText(QRectF(left+55,28,self.width()-left-58,22), Qt.AlignmentFlag.AlignLeft, 'Factory')
            font.setWeight(QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(QColor(p['secondary']))
            painter.drawText(QRectF(left+55,48,self.width()-left-58,24), Qt.AlignmentFlag.AlignLeft, 'Exporter')
            if self._subtitle:
                font.setPixelSize(10)
                painter.setFont(font)
                painter.setPen(QColor(p['muted']))
                painter.drawText(QRectF(left,82,self.width()-left-10,17), Qt.AlignmentFlag.AlignLeft,
                                 painter.fontMetrics().elidedText(self._subtitle, Qt.TextElideMode.ElideRight, self.width()-left-10))
        painter.end()


class SidebarGeometry(QWidget):
    """Static clipped polygons for the free sidebar area; no animation or timers."""
    def __init__(self, parent=None, theme='dark'):
        super().__init__(parent)
        self._theme = theme
        self.setObjectName('sidebarGeometry')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(0)

    def sizeHint(self):
        return QSize(222, 300)

    def set_theme(self, theme):
        self._theme = theme
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(palette(self._theme)['side']))
        # Preserve the prototype's xMidYMax slice proportions, clipping at widget bounds.
        scale = max(self.width()/222, self.height()/390)
        painter.translate((self.width()-222*scale)/2, self.height()-390*scale)
        painter.scale(scale, scale)
        opacity = 1.0 if self._theme == 'dark' else .8
        polygons = (
            ([(-72,164),(59,302),(8,353),(-123,215)], True),
            ([(26,284),(94,215),(184,304),(116,374)], False),
            ([(164,220),(207,263),(105,366),(62,323)], True),
            ([(148,340),(211,278),(273,340),(210,402)], False),
        )
        painter.setPen(Qt.PenStyle.NoPen)
        for vertices, mint in polygons:
            poly = QPolygonF([QPointF(x,y) for x,y in vertices])
            bounds = poly.boundingRect()
            gradient = QLinearGradient(bounds.bottomLeft() if mint else bounds.topLeft(),
                                       bounds.topRight() if mint else bounds.bottomRight())
            first = QColor('#00FFB9' if mint else '#00E6DC')
            first.setAlphaF((.8 if mint else .63)*opacity)
            last = QColor('#00C1B6')
            last.setAlphaF((.37 if mint else .27)*opacity)
            gradient.setColorAt(0, first)
            gradient.setColorAt(1, last)
            painter.setBrush(gradient)
            painter.drawPolygon(poly)
        for a,b,color,alpha,width in (
                ((-80,170),(55,305),'#00FFB9',.78,1.4),
                ((167,221),(65,324),'#00FFB9',.78,1.4),
                ((27,285),(95,216),'#00E6DC',.55,1)):
            ink = QColor(color)
            ink.setAlphaF(alpha*opacity)
            painter.setPen(QPen(ink,width))
            painter.drawLine(QPointF(*a),QPointF(*b))
        painter.end()
