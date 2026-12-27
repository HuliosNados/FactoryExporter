"""Page/search controls for full selected AWL/XML/text, no file operations."""
import bisect,re
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QWidget
from factory_desktop.i18n import tr
from factory_desktop.services.text_pages import text_pages

class SourcePager(QWidget):
    """Search, copy and navigate the complete selected text from one toolbar."""

    page_changed=Signal(str,int,int,int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('sourcePager')
        self.text = ''
        self.spans = [(0, 0, 1)]
        self._match_end = 0
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.search = QLineEdit()
        self.search.setPlaceholderText('Поиск по исходнику…')
        self.search.setMinimumWidth(32)
        self.search.returnPressed.connect(self.find_next)
        self.search.textChanged.connect(lambda _: setattr(self, '_match_end', 0))
        layout.addWidget(self.search, 1)
        find = QPushButton('Найти')
        find.setMinimumWidth(50)
        find.setToolTip('Найти далее')
        find.clicked.connect(self.find_next)
        layout.addWidget(find)

        self.copy_button = QPushButton('Копировать')
        self.copy_button.setMinimumWidth(82)
        self.copy_button.setToolTip('Копировать весь исходник')
        self.copy_button.clicked.connect(lambda: QApplication.clipboard().setText(self.text))
        layout.addWidget(self.copy_button)
        self.count = QLabel()
        self.count.setObjectName('muted')
        self.count.setMinimumWidth(90)
        layout.addWidget(self.count)

        self.previous = QPushButton('‹')
        self.previous.clicked.connect(lambda: self.page.setValue(self.page.value() - 1))
        self.page = QSpinBox()
        self.page.setRange(1, 1)
        self.page.setFixedWidth(54)
        self.page.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.page.setAccessibleName('Номер страницы')
        self.page.valueChanged.connect(self.show_page)
        self.next = QPushButton('›')
        self.next.clicked.connect(lambda: self.page.setValue(self.page.value() + 1))
        for button, caption in ((self.previous, 'Предыдущая страница'), (self.next, 'Следующая страница')):
            button.setObjectName('sourcePageArrow')
            button.setFixedWidth(28)
            button.setToolTip(caption)
            button.setAccessibleName(caption)
        layout.addWidget(self.previous)
        layout.addWidget(self.page)
        layout.addWidget(self.next)

    def load(self,text,spans=None):
        self.text=text;self.spans=spans or text_pages(text);self._match_end=0;self.search.clear()
        self.page.blockSignals(True);self.page.setRange(1,len(self.spans));self.page.setValue(1);self.page.blockSignals(False);self.show_page()
    def clear(self):self.load('',[(0,0,1)])
    def show_page(self,*args,match=None):
        start,end,line=self.spans[self.page.value()-1]
        self.count.setText(tr(f'Стр. {self.page.value()} / {len(self.spans)} · стр. {line}'))
        self.previous.setEnabled(self.page.value()>1);self.next.setEnabled(self.page.value()<len(self.spans))
        first,last=(-1,-1) if match is None else (match[0]-start,min(match[1],end)-start)
        self.page_changed.emit(self.text[start:end],line,first,last)
    def find_next(self):
        query=self.search.text()
        if not query:return False
        pattern=re.compile(re.escape(query),re.I);match=pattern.search(self.text,self._match_end) or pattern.search(self.text,0,self._match_end)
        if match is None:self.count.setText(tr('Совпадений нет'));return False
        self._match_end=match.end();index=bisect.bisect_right([s[0] for s in self.spans],match.start())-1
        self.page.blockSignals(True);self.page.setValue(index+1);self.page.blockSignals(False);self.show_page(match=match.span())
        return True

    def find_first(self, query: str) -> bool:
        self.search.blockSignals(True)
        self.search.setText(str(query or ''))
        self.search.blockSignals(False)
        self._match_end = 0
        return bool(self.find_next())

    def goto_line(self, line_no: int) -> int:
        """Jump to the page containing 1-based ``line_no`` and return its 0-based local block index."""
        target = max(1, int(line_no or 1))
        page_idx = max(0, bisect.bisect_right([s[2] for s in self.spans], target) - 1)
        self.page.blockSignals(True)
        self.page.setValue(page_idx + 1)
        self.page.blockSignals(False)
        self.show_page()
        start_line = self.spans[page_idx][2]
        return max(0, target - start_line)
