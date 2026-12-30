"""Reusable, theme-aware presentation components. No library or Siemens operations."""
import math
import time
from PySide6.QtCore import Qt, QRectF, QTimer
from PySide6.QtGui import QPainter, QColor, QPen, QPainterPath, QFont, QFontMetricsF
from PySide6.QtWidgets import QWidget, QLabel, QFrame, QVBoxLayout, QHBoxLayout, QSizePolicy
from factory_desktop.i18n import tr
from .theme import (
    FONT_UI_FAMILIES,
    RADIUS_CARD,
    RADIUS_CONTROL,
    RADIUS_PILL,
    palette,
    status_pill_tokens,
)


def paint_status_pill(
    painter,
    rect,
    text,
    tone='neutral',
    colors=None,
    *,
    radius=RADIUS_PILL,
    font_size=11,
    padding_x=8,
    height=20,
    align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
    show_dot=False,
    max_width=None,
):
    """Draw a theme-aware rounded status pill using ``QPainter`` for item delegates.

    Intended for ``QStyledItemDelegate.paint()`` implementations in ``QTableView``
    and ``QTreeView`` (UX 07.6–07.8) so readiness, queue, and catalogue badges
    share identical typography, 9px pill radius, and WCAG AA contrast in dark
    and light themes.

    Parameters:
        painter: Active ``QPainter`` instance. Painter state (pen, brush, font,
            render hints) is preserved via ``save()``/``restore()``.
        rect: ``QRect`` or ``QRectF`` defining the available bounding box in
            painter coordinates (logical pixels).
        text: Caption displayed inside the pill; leading/trailing whitespace is
            stripped. Empty captions draw nothing and return an empty ``QRectF``.
        tone: Semantic status tone (``'ready'``, ``'partial'``, ``'error'``,
            ``'running'``, ``'neutral'``) or legacy alias (e.g. ``'primary'``,
            ``'blocked'``, ``'unknown'``). Unknown values fall back to ``'neutral'``.
        colors: Palette dictionary from ``theme.palette()``, a theme name
            (``'dark'``/``'light'``), or ``None`` (defaults to ``'dark'``).
        radius: Corner radius in pixels (default ``RADIUS_PILL`` = 9). Clamped
            automatically to half the pill height/width for compact cells.
        font_size: Caption font pixel size (default 11 px, DemiBold ``Segoe UI``
            with ``Arial`` fallback).
        padding_x: Horizontal inner padding per side in pixels (default 8 px).
        height: Target pill height in pixels (default 20 px), clamped to
            ``rect.height()`` so the pill never overflows vertically.
        align: ``Qt.AlignmentFlag`` controlling placement inside ``rect``
            (default left + vertically centered).
        show_dot: When ``True``, draws a 6 px status dot ahead of the text when
            available width permits.
        max_width: Optional upper width limit in pixels in addition to
            ``rect.width()``. Overlong captions are elided with ``ElideRight``.

    Returns:
        ``QRectF`` of the rendered pill in painter coordinates (useful for
        positioning adjacent metadata), or an empty ``QRectF()`` if skipped.

    Dependencies & Side Effects:
        Reads color tokens via ``theme.status_pill_tokens()``. Paints only
        within ``rect`` and leaves ``painter`` state unchanged on exit.
    """
    label = tr(str(text or '').strip())
    if not label:
        return QRectF()
    avail = QRectF(rect)
    if avail.width() <= 1.0 or avail.height() <= 1.0:
        return QRectF()
    limit = avail.width() if max_width is None else min(avail.width(), float(max_width))
    if limit <= 1.0:
        return QRectF()

    pill_height = min(max(1.0, float(height)), avail.height())
    pad_x = max(0.0, float(padding_x))
    dot_diameter = 6.0
    dot_gap = 5.0
    effective_dot = bool(show_dot) and (limit >= 2.0 * pad_x + dot_diameter + dot_gap + 8.0)
    dot_space = (dot_diameter + dot_gap) if effective_dot else 0.0
    inner_pad = min(pad_x, max(0.0, (limit - dot_space) / 4.0))

    font = QFont()
    font.setFamilies(list(FONT_UI_FAMILIES))
    font.setPixelSize(max(1, int(font_size)))
    font.setWeight(QFont.Weight.DemiBold)
    metrics = QFontMetricsF(font)

    natural_text_w = math.ceil(metrics.horizontalAdvance(label))
    natural_w = natural_text_w + 2.0 * inner_pad + dot_space
    pill_width = min(max(natural_w, pill_height if limit >= pill_height else limit), limit)
    text_budget = max(0.0, pill_width - 2.0 * inner_pad - dot_space)
    drawn_text = metrics.elidedText(label, Qt.TextElideMode.ElideRight, text_budget) if text_budget > 0.0 else ''

    if align & Qt.AlignmentFlag.AlignRight:
        x = avail.right() - pill_width
    elif align & Qt.AlignmentFlag.AlignHCenter:
        x = avail.left() + (avail.width() - pill_width) / 2.0
    else:
        x = avail.left()

    if align & Qt.AlignmentFlag.AlignTop:
        y = avail.top()
    elif align & Qt.AlignmentFlag.AlignBottom:
        y = avail.bottom() - pill_height
    else:
        y = avail.top() + (avail.height() - pill_height) / 2.0

    pill_rect = QRectF(x, y, pill_width, pill_height)
    # Inset by 0.5px so the 1px outline aligns cleanly to device pixels without clipping.
    stroke_rect = pill_rect.adjusted(0.5, 0.5, -0.5, -0.5) if (pill_width >= 2.0 and pill_height >= 2.0) else pill_rect
    corner = min(max(0.0, float(radius)), stroke_rect.height() / 2.0, stroke_rect.width() / 2.0)
    tokens = status_pill_tokens(tone, colors)

    painter.save()
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setBrush(QColor(tokens['bg']))
        painter.setPen(QPen(QColor(tokens['border']), 1.0))
        painter.drawRoundedRect(stroke_rect, corner, corner)
        if effective_dot:
            dot_x = pill_rect.left() + inner_pad
            dot_y = pill_rect.center().y() - dot_diameter / 2.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(tokens['fg']))
            painter.drawEllipse(QRectF(dot_x, dot_y, dot_diameter, dot_diameter))
        if drawn_text and text_budget > 0.0:
            painter.setFont(font)
            painter.setPen(QColor(tokens['fg']))
            text_rect = QRectF(
                pill_rect.left() + inner_pad + dot_space,
                pill_rect.top(),
                text_budget,
                pill_rect.height(),
            )
            text_align = (
                Qt.AlignmentFlag.AlignLeft if effective_dot else Qt.AlignmentFlag.AlignHCenter
            ) | Qt.AlignmentFlag.AlignVCenter
            painter.drawText(text_rect, text_align, drawn_text)
    finally:
        painter.restore()
    return pill_rect


class ProjectIcon(QWidget):
    """Neutral Project Pack icon; does not infer PLC/HMI type from names."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('kitProjectIcon');self.setFixedSize(40, 40)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    def paintEvent(self,event):
        p=palette(getattr(self.window(),'theme','dark'))
        painter=QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen);painter.setBrush(QColor(p['kit_icon_bg']))
        painter.drawRoundedRect(QRectF(0.5,0.5,39,39),RADIUS_CARD,RADIUS_CARD)
        painter.setBrush(Qt.BrushStyle.NoBrush);painter.setPen(QPen(QColor(p['kit_icon']),1.6))
        painter.drawRoundedRect(QRectF(12,10,16,21),2,2)
        for y in (16,20,24): painter.drawLine(16,y,24,y)

class StatusLabel(QLabel):
    """Inline plain-text status label with leading dot and semantic QSS tone."""
    def __init__(self, text, tone='neutral', parent=None):
        super().__init__('● '+tr(str(text)),parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setObjectName('kitStatus');self.setProperty('tone',tone)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

class MetricCard(QFrame):
    """Compact KPI metric card styled by ``QFrame#kitMetric`` tokens."""
    def __init__(self, caption, value='—', parent=None):
        super().__init__(parent);self.setObjectName('kitMetric')
        self.setMinimumHeight(88);self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Minimum)
        layout=QVBoxLayout(self);layout.setContentsMargins(13,12,13,12);layout.setSpacing(5)
        self.value=QLabel(value);self.value.setObjectName('kitMetricValue');layout.addWidget(self.value)
        self.caption=QLabel(caption);self.caption.setObjectName('kitMetricCaption');self.caption.setWordWrap(True);layout.addWidget(self.caption)


class KitIcon(QWidget):
    """Small decorative outline glyph. Theme follows the owner, not a fixed RGB."""
    def __init__(self, kind, parent=None):
        super().__init__(parent); self.kind=kind
        self.setObjectName('kitIcon'); self.setFixedSize(32,32)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self,event):
        owner=self
        while owner is not None and not hasattr(owner,'theme'): owner=owner.parentWidget()
        p=palette(getattr(owner,'theme','dark'))
        painter=QPainter(self); painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen);painter.setBrush(QColor(p['kit_icon_bg']))
        painter.drawRoundedRect(QRectF(0.5,0.5,31,31),RADIUS_CONTROL,RADIUS_CONTROL)
        painter.setBrush(Qt.BrushStyle.NoBrush);painter.setPen(QPen(QColor(p['kit_icon']),1.5))
        if self.kind=='database':
            painter.drawEllipse(QRectF(8,7,16,7));painter.drawLine(8,10,8,23);painter.drawLine(24,10,24,23)
            for y in (13,19):painter.drawArc(QRectF(8,y,16,7),180*16,180*16)
        elif self.kind=='folder':
            path=QPainterPath()
            path.moveTo(7,11)
            path.lineTo(7,22.5)
            path.quadTo(7,24,8.5,24)
            path.lineTo(23.5,24)
            path.quadTo(25,24,25,22.5)
            path.lineTo(25,13)
            path.quadTo(25,11.5,23.5,11.5)
            path.lineTo(15.5,11.5)
            path.lineTo(13.5,9)
            path.lineTo(8.5,9)
            path.quadTo(7,9,7,11)
            painter.drawPath(path)
        elif self.kind=='list':
            for y in (10,16,22):
                painter.drawLine(8,y,10,y+2);painter.drawLine(10,y+2,13,y-2);painter.drawLine(16,y,24,y)
        elif self.kind=='cpu':
            painter.drawRoundedRect(QRectF(9,9,14,14),2,2);painter.drawRect(QRectF(13,13,6,6))
            for v in (11,16,21):
                painter.drawLine(v,5,v,9);painter.drawLine(v,23,v,27);painter.drawLine(5,v,9,v);painter.drawLine(23,v,27,v)
        elif self.kind=='build':
            painter.drawLine(9,22,9,16);painter.drawLine(16,22,16,10);painter.drawLine(23,22,23,7);painter.drawLine(7,25,25,25)
        elif self.kind=='network':
            for x,y in ((8,10),(23,10),(16,23)):
                painter.drawRoundedRect(QRectF(x-3,y-3,6,6),1,1)
            painter.drawLine(11,10,20,10);painter.drawLine(10,13,14,20);painter.drawLine(21,13,18,20)
        elif self.kind=='table':
            painter.drawRoundedRect(QRectF(7,8,18,16),2,2)
            painter.drawLine(7,13,25,13);painter.drawLine(13,8,13,24)
            painter.drawLine(7,18,25,18)
        elif self.kind=='program':
            painter.drawRoundedRect(QRectF(8,6,16,20),2,2)
            painter.drawLine(11,12,15,12);painter.drawLine(11,17,15,17)
            painter.drawLine(18,15,21,18);painter.drawLine(21,18,18,21)
        elif self.kind=='compare':
            painter.drawRoundedRect(QRectF(6,8,8,16),2,2)
            painter.drawRoundedRect(QRectF(18,8,8,16),2,2)
            painter.drawLine(9,13,12,13);painter.drawLine(21,13,24,13)
        else:
            painter.drawRoundedRect(QRectF(8,7,16,18),2,2)
            for y in (12,16,20):painter.drawLine(12,y,20,y)
        painter.end()


class BusyIcon(QWidget):
    """Animated activity glyph driven by FrameTicker for smooth motion."""
    def __init__(self, parent=None, *, size=40):
        super().__init__(parent);self.setObjectName('kitIcon');self.setFixedSize(size,size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        from .frame_motion import FrameTicker
        self._angle=0.0;self._started=time.monotonic()
        self._ticker=FrameTicker(self);self._ticker.frame.connect(self._advance)
    def _advance(self, now=None):
        stamp=time.monotonic() if now is None else now
        self._angle=((stamp - self._started)*300.0)%360.0;self.update()
    def showEvent(self,event):
        super().showEvent(event)
        from .motion import motion_enabled
        if motion_enabled():
            self._started=time.monotonic();self._ticker.start()
    def hideEvent(self,event):
        self._ticker.stop();super().hideEvent(event)
    def paintEvent(self,event):
        c=palette(getattr(self.window(),'theme','dark'));p=QPainter(self);p.setRenderHint(QPainter.RenderHint.Antialiasing);p.scale(self.width()/40,self.height()/40)
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor(c['kit_icon_bg']));p.drawRoundedRect(QRectF(0,0,40,40),RADIUS_CARD,RADIUS_CARD)
        p.setBrush(Qt.BrushStyle.NoBrush);p.setPen(QPen(QColor(c['kit_track']),2.4));p.drawEllipse(QRectF(9,9,22,22))
        pen=QPen(QColor(c['kit_icon']),2.5);pen.setCapStyle(Qt.PenCapStyle.RoundCap);p.setPen(pen);p.drawArc(QRectF(9,9,22,22),int(-self._angle*16),250*16)

class LoadingIndicator(QFrame):
    """Reusable pending-operation notice. The caller owns the worker lifecycle."""
    def __init__(self,parent=None,*,workspace=False):
        super().__init__(parent);self.setObjectName('kitLoadingWorkspace' if workspace else 'kitLoadingPanel');self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding if workspace else QSizePolicy.Policy.Maximum)
        self.icon=BusyIcon(size=72 if workspace else 40)
        self.title=QLabel();self.title.setObjectName('kitLoadingTitle');self.detail=QLabel();self.detail.setObjectName('kitLoadingDetail');self.elapsed=QLabel('00:00');self.elapsed.setObjectName('kitLoadingDetail')
        for label in (self.title,self.detail):
            label.setTextFormat(Qt.TextFormat.PlainText);label.setWordWrap(True)
        if workspace:
            layout=QVBoxLayout(self);layout.setContentsMargins(24,24,24,24);layout.setSpacing(12);layout.addStretch();layout.addWidget(self.icon,0,Qt.AlignmentFlag.AlignHCenter)
            for label in (self.title,self.detail,self.elapsed):
                label.setAlignment(Qt.AlignmentFlag.AlignCenter);layout.addWidget(label)
            layout.addStretch()
        else:
            row=QHBoxLayout(self);row.setContentsMargins(12,10,12,10);row.setSpacing(12);row.addWidget(self.icon)
            column=QVBoxLayout();column.setSpacing(4);column.addWidget(self.title);column.addWidget(self.detail);row.addLayout(column,1);row.addWidget(self.elapsed)
        self._started=None;self._clock=QTimer(self);self._clock.setInterval(250)
        # The elapsed label floors monotonic seconds. An early coarse tick can
        # leave 00:00 displayed until the following tick after the first second.
        self._clock.setTimerType(Qt.TimerType.PreciseTimer)
        self._clock.timeout.connect(self._tick);self.hide()
    def start(self,title,detail=''):
        self.title.setText(title);self.detail.setText(detail);self.detail.setVisible(bool(detail));self._started=time.monotonic();self.elapsed.setText('00:00');self.show();self._clock.start()
    def _tick(self):
        if self._started is not None:
            seconds=int(time.monotonic()-self._started);self.elapsed.setText(f'{seconds//60:02d}:{seconds%60:02d}')
    def finish(self):
        self._started=None;self._clock.stop();self.hide()
