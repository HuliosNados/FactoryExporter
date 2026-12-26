"""Small native Qt building blocks matching the approved HTML geometry."""
from PySide6.QtCore import Qt,QRect,QSize,Signal,QPointF,QPropertyAnimation
from PySide6.QtGui import QPainter,QColor,QPolygonF
from PySide6.QtWidgets import QWidget,QHBoxLayout,QLayout,QSizePolicy,QButtonGroup,QDialog
from .motion import MotionButton,motion_enabled
from .theme import palette


class Segments(QWidget):
    currentIndexChanged=Signal(int)
    def __init__(self,labels,parent=None):
        super().__init__(parent);self.setObjectName('librarySegments');self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground,True);self.labels=tuple(labels);self.buttons=[];self._index=0
        layout=QHBoxLayout(self);layout.setContentsMargins(4,4,4,4);layout.setSpacing(3);self.group=QButtonGroup(self);self.group.setExclusive(True)
        for index,label in enumerate(labels):
            button=MotionButton(label);button.setCheckable(True);button.setObjectName('librarySegment');button.clicked.connect(lambda checked=False,i=index:self.setCurrentIndex(i))
            self.group.addButton(button,index);self.buttons.append(button);layout.addWidget(button)
        self.buttons[0].setChecked(True);self.setSizePolicy(QSizePolicy.Policy.Fixed,QSizePolicy.Policy.Fixed)
    def currentIndex(self):return self._index
    def currentText(self):return self.labels[self._index]
    def setCurrentText(self,text):self.setCurrentIndex(self.labels.index(text))
    def setCurrentIndex(self,index):
        if not 0<=index<len(self.buttons):return
        self.buttons[index].setChecked(True)
        if index!=self._index:self._index=index;self.currentIndexChanged.emit(index)


class FlowLayout(QLayout):
    """Wrap toolbar controls like CSS flex-wrap, preserving widget state."""
    def __init__(self,parent=None,gap=12):super().__init__(parent);self.items=[];self.gap=gap;self.setContentsMargins(0,0,0,0)
    def addItem(self,item):self.items.append(item)
    def count(self):return len(self.items)
    def itemAt(self,index):return self.items[index] if 0<=index<len(self.items) else None
    def takeAt(self,index):return self.items.pop(index) if 0<=index<len(self.items) else None
    def hasHeightForWidth(self):return True
    def expandingDirections(self):return Qt.Orientation.Horizontal
    def heightForWidth(self,width):return self._layout(QRect(0,0,width,0),True)
    def minimumSize(self):
        size=QSize()
        for item in self.items:size=size.expandedTo(item.minimumSize())
        return size
    def sizeHint(self):return self.minimumSize()
    def setGeometry(self,rect):super().setGeometry(rect);self._layout(rect,False)
    def _layout(self,rect,test):
        rows=[];row=[];used=0
        for item in self.items:
            width=min(item.sizeHint().width(),rect.width());width=max(min(item.minimumSize().width(),rect.width()),width)
            if row and used+self.gap+width>rect.width():rows.append(row);row=[];used=0
            row.append((item,width));used+=width+(self.gap if len(row)>1 else 0)
        if row:rows.append(row)
        y=rect.y()
        for row in rows:
            height=max(item.sizeHint().height() for item,_ in row);extra=max(0,rect.width()-sum(w for _,w in row)-self.gap*(len(row)-1));x=rect.x();allocated=[]
            grow=[item for item,_ in row if item.expandingDirections()&Qt.Orientation.Horizontal]
            for item,width in row:
                if item in grow:
                    addition=min(extra//max(1,len(grow)),max(0,item.maximumSize().width()-width));width+=addition;extra-=addition;grow.remove(item)
                allocated.append((item,width))
            # CSS justify-content:space-between after capped flex growth.
            gap=self.gap+extra/max(1,len(row)-1) if len(row)>1 else self.gap
            for item,width in allocated:
                if not test:item.setGeometry(QRect(round(x),y,width,height))
                x+=width+gap
            y+=height+self.gap
        return max(0,y-rect.y()-self.gap)


class PackSymbol(QWidget):
    def __init__(self,kind='system',parent=None):super().__init__(parent);self.kind=kind;self.setFixedSize(34 if kind=='system' else 18,34 if kind=='system' else 18)
    def paintEvent(self,event):
        painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing);p=palette(getattr(self.window(),'theme','dark'));painter.setPen(QColor(p['accent_alt']))
        if self.kind=='system':
            painter.setBrush(QColor(p['selected']));painter.drawRoundedRect(self.rect().adjusted(0,0,-1,-1),8,8);painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolygon(QPolygonF([QPointF(17,9),QPointF(24,13),QPointF(24,21),QPointF(17,25),QPointF(10,21),QPointF(10,13)]))
        else:
            painter.drawRect(4,4,10,10)
            for y in (7,10,12):painter.drawLine(6,y,12,y)


class _ModalShade(QWidget):
    clicked=Signal()
    def mousePressEvent(self,event):self.clicked.emit()
    def paintEvent(self,event):
        painter=QPainter(self);painter.fillRect(self.rect(),QColor(0,6,14,165))


class LibraryDialog(QDialog):
    """Owned native modal with HTML-sized surface and reversible fade."""
    def __init__(self,parent=None):
        super().__init__(parent);self.setWindowFlags(Qt.WindowType.Dialog|Qt.WindowType.FramelessWindowHint);self.setObjectName('libraryDialog');self._shade=None;self._closing=False
        self.fade=QPropertyAnimation(self,b'windowOpacity',self);self.fade.setDuration(130)
    def showEvent(self,event):
        self._closing=False
        if self.parentWidget():
            owner=self.parentWidget().window();surface=owner.centralWidget() if hasattr(owner,'centralWidget') else owner
            self._shade=_ModalShade(surface);self._shade.setGeometry(surface.rect());self._shade.clicked.connect(self.reject);self._shade.show();self._shade.raise_()
            self.move(owner.frameGeometry().center()-self.rect().center())
        super().showEvent(event)
        if motion_enabled():self.setWindowOpacity(0);self.fade.setStartValue(0.0);self.fade.setEndValue(1.0);self.fade.start()
    def hideEvent(self,event):
        if self._shade:self._shade.hide();self._shade.deleteLater();self._shade=None
        super().hideEvent(event)
    def done(self,result):
        if self.isVisible() and motion_enabled() and not self._closing:
            self._closing=True;self.fade.stop();self.fade.setStartValue(self.windowOpacity());self.fade.setEndValue(0.0)
            def finish():
                self.fade.finished.disconnect(finish);super(LibraryDialog,self).done(result)
            self.fade.finished.connect(finish);self.fade.start()
        elif not self._closing:super().done(result)
