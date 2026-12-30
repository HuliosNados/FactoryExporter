"""Compact Jobs labels and truthful thin progress tracks."""
import time
from PySide6.QtCore import Qt,QRectF,QSize,QEasingCurve
from PySide6.QtGui import QColor,QPainter
from PySide6.QtWidgets import QLabel,QProgressBar,QSizePolicy,QWidget
from coordinator.contracts import ACTIVE, TERMINAL
from .theme import palette
from .frame_motion import FrameTicker,FrameAnimation


OUTCOME_COLORS = {
    'success': 'ready', 'partial': 'partial', 'error': 'blocked',
    'skipped': 'muted', 'cancelled': 'secondary',
}


def queue_outcome(row):
    """Resolve the public result of a terminal attempt, including legacy skips."""
    state = row.get('state')
    details = row.get('details') or {}
    outcome = row.get('queue_result')
    if not outcome:
        if 'SKIPPED' in (details.get('outcome'), details.get('operator_outcome')):
            return 'skipped'
        outcome = {'SUCCEEDED': 'success', 'PARTIAL': 'partial'}.get(state, 'error')
    if state in ('CANCELLED', 'INTERRUPTED') and outcome != 'skipped':
        return 'cancelled'
    return outcome if outcome in OUTCOME_COLORS else 'error'


class CompactLabel(QLabel):
    """One elided visual line while retaining complete accessible plain text."""
    def __init__(self,text='',parent=None):
        super().__init__(text,parent);self.display_text=None
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0);self.setFixedHeight(20)
    def sizeHint(self):return QSize(200,20)
    def minimumSizeHint(self):return QSize(0,20)
    def set_display_text(self,text):self.display_text=text;self.update()
    def paintEvent(self,event):
        painter=QPainter(self);painter.setPen(self.palette().windowText().color())
        text=self.display_text if self.display_text is not None else self.text().replace('\n',' · ')
        text=painter.fontMetrics().elidedText(text,Qt.TextElideMode.ElideRight,max(0,self.width()-2))
        painter.drawText(self.rect(),self.alignment()|Qt.AlignmentFlag.AlignVCenter,text)


class JobsActivityDot(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent);self.setFixedSize(7,7);self.live=False
    def set_live(self,live):self.live=bool(live);self.update()
    def paintEvent(self,event):
        colors=palette(getattr(self.window(),'theme','dark'))
        painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen);painter.setBrush(QColor(colors['accent'] if self.live else colors['muted']))
        painter.drawEllipse(QRectF(0,0,7,7))


class JobsProgressBar(QProgressBar):
    """Thin project track or adaptive queue track with animated segment fills."""

    def __init__(self,height,parent=None):
        super().__init__(parent);self.setFixedHeight(height);self.setTextVisible(False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.segments=None;self._animated=False
        self._segment_outcomes = []
        self._animation=FrameTicker(self);self._animation.frame.connect(lambda _:self.update())
        self._visual=0.;self._value_target=0.;self._levels=[];self._level_targets=[];self._segment_ids=[]
        self.fill_animation=FrameAnimation(self);self.fill_animation.setDuration(260)
        self.fill_animation.setStartValue(0);self.fill_animation.setEndValue(1)
        self.fill_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.fill_animation.valueChanged.connect(self._blend_fill)
    def visual_fraction(self):return self._visual
    def segment_fraction(self,index):return self._levels[index]
    def _fraction(self):
        return max(0,min(1,(self.value()-self.minimum())/(self.maximum()-self.minimum()))) if self.maximum()>self.minimum() else 0.
    def setValue(self,value):
        super().setValue(value)
        if hasattr(self,'fill_animation'):
            self.fill_animation.stop();self._visual=self._value_target=self._fraction();self.update()
    def show_progress(self,value):
        super().setValue(value)
        target=self._fraction()
        if target==self._value_target:
            return
        self._value_target=target;self._animate_fill()
    def _animate_fill(self):
        from .motion import motion_enabled
        if self._visual==self._value_target and self._levels==self._level_targets:return
        self.fill_animation.stop()
        if motion_enabled() and self.isVisible() and self._value_target>=self._visual:
            self._fill_from=self._visual;self._levels_from=list(self._levels)
            self.fill_animation.start()
        else:self._visual=self._value_target;self._levels=list(self._level_targets);self.update()
    def _blend_fill(self,step):
        self._visual=self._fill_from+(self._value_target-self._fill_from)*step
        self._levels=[old+(target-old)*step for old,target in zip(self._levels_from,self._level_targets)]
        self.update()
    def show_busy(self):self.setRange(0,0)
    def set_segments(self,rows,current):
        """Set queue segments from job records and the currently claimed job ID."""
        self.segments = []
        self._segment_outcomes = []
        identifiers = []
        targets = []
        for row in rows:
            state = row.get('state')
            identifier = row.get('job_id')
            identifiers.append(identifier)
            outcome = None
            if row.get('pending_resume'):
                kind, fraction = 'waiting', 0.0
            elif state in TERMINAL:
                kind, fraction = 'done', 1.0
                outcome = queue_outcome(row)
            # A claimed QUEUED entry may be waiting on admission, without a worker.
            elif identifier == current and state in ACTIVE:
                kind = 'active'
                counts = row.get('counts') or {}
                details = row.get('details') or {}
                total, remaining = counts.get('total'), counts.get('remaining')
                if type(total) is int and total > 0 and type(remaining) is int:
                    fraction = max(0, min(total, total - remaining)) / total
                elif (row.get('source_format') != 'TIA_PORTAL'
                      and type(details.get('total')) is int and details['total'] > 0
                      and type(details.get('processed')) is int):
                    fraction = max(0, min(details['total'], details['processed'])) / details['total']
                else:
                    fraction = None
            else:
                kind, fraction = 'waiting', 0.0
            self.segments.append((kind, fraction))
            self._segment_outcomes.append(outcome)
            targets.append(fraction or 0.0)
        changed = (identifiers != self._segment_ids or targets != self._level_targets)
        if identifiers!=self._segment_ids:
            self.fill_animation.stop();self._segment_ids=identifiers;self._levels=list(targets)
        self._level_targets=targets
        if changed:
            self._animate_fill()
            self.update()
        self._animate_if_needed()
    def layout_mode(self):
        count=len(self.segments or ())
        return 'segmented' if count and (self.width()-3*(count-1))/count>=20 else 'continuous'
    def setRange(self,minimum,maximum):
        changed=(minimum,maximum)!=(self.minimum(),self.maximum())
        super().setRange(minimum,maximum)
        if changed and hasattr(self,'fill_animation'):
            self.fill_animation.stop();self._visual=self._value_target=self._fraction()
        if hasattr(self,'_animation'):self._animate_if_needed()
    def _animate_if_needed(self):
        from .motion import motion_enabled
        self._animated=(self.maximum()==0 or any(kind=='active' and fraction is None for kind,fraction in self.segments or ()))
        if self._animated and self.isVisible() and motion_enabled():self._animation.start()
        else:self._animation.stop()
    def showEvent(self,event):super().showEvent(event);self._animate_if_needed()
    def hideEvent(self,event):
        self._animation.stop();self.fill_animation.stop()
        self._visual=self._value_target;self._levels=list(self._level_targets);super().hideEvent(event)
    def paintEvent(self,event):
        from .motion import motion_enabled
        colors=palette(getattr(self.window(),'theme','dark'))
        painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        rect=QRectF(self.rect());painter.setBrush(QColor(colors['button']));painter.drawRoundedRect(rect,2,2)
        def fill(area,fraction,color):
            painter.setBrush(QColor(color));painter.drawRoundedRect(QRectF(area.x(),area.y(),area.width()*fraction,area.height()),1,1)
        def scan(area):
            phase=(time.monotonic()%1.6)/1.6 if motion_enabled() else .45
            painter.save();painter.setClipRect(area);painter.setBrush(QColor(colors['jobs_progress_scan']))
            painter.drawRect(QRectF(area.x()+area.width()*(phase*1.6-.3),area.y(),area.width()*.30,area.height()));painter.restore()
        if self.segments is not None:
            count=len(self.segments)
            if not count:return
            if self.layout_mode() == 'continuous':
                # Combine narrow segments by outcome so each result keeps a
                # visible share of the same left-to-right aggregate fill.
                levels = dict.fromkeys(OUTCOME_COLORS, 0.0)
                active_level = 0.0
                busy = False
                for (kind, fraction), outcome, level in zip(self.segments, self._segment_outcomes, self._levels):
                    if kind == 'done':
                        levels[outcome] += level
                    elif kind == 'active':
                        active_level = level
                        busy = fraction is None
                edge = 0.0
                for outcome, level in levels.items():
                    width = rect.width() * level / count
                    if width > 0:
                        fill(QRectF(edge, 0, width, rect.height()), 1, colors[OUTCOME_COLORS[outcome]])
                        edge += width
                if busy:
                    scan(QRectF(edge, 0, min(72, rect.width() - edge), rect.height()))
                elif active_level > 0:
                    width = rect.width() * active_level / count
                    fill(QRectF(edge, 0, width, rect.height()), 1, colors['jobs_progress_active'])
                return
            painter.fillRect(rect, QColor(colors['panel']))
            gap = 3
            width = (rect.width() - gap * (count - 1)) / count
            for index,(kind,fraction) in enumerate(self.segments):
                area=QRectF(index*(width+gap),0,width,self.height())
                fill(area, 1, colors['button'])
                if kind=='done':
                    fill(area, self.segment_fraction(index), colors[OUTCOME_COLORS[self._segment_outcomes[index]]])
                elif kind=='active':
                    if fraction is None:scan(area)
                    else:fill(area,self.segment_fraction(index),colors['jobs_progress_active'])
        elif self.maximum()==0:scan(rect)
        elif self.maximum()>self.minimum():
            fill(rect,self.visual_fraction(),colors['accent'])
