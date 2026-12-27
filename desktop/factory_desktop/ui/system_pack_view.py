"""System overview owns direct document links independently of member projects."""
from PySide6.QtCore import Signal,Qt
from PySide6.QtWidgets import QWidget,QFrame,QVBoxLayout,QHBoxLayout,QLabel,QScrollArea
from .library_widgets import PackSymbol,Segments
from .motion import MotionButton
from .pack_catalogue_view import ProjectLink,natural_key

class SystemPackView(QWidget):
    open_project=Signal(str)
    raw_requested=Signal()
    tab_requested=Signal(int)
    def __init__(self,parent=None):
        super().__init__(parent);self.setObjectName('transparentContainer')
        self.header=QWidget();self.header.setObjectName('transparentContainer');h=QVBoxLayout(self.header);h.setContentsMargins(0,0,0,0);h.setSpacing(14)
        row=QHBoxLayout();row.setSpacing(12);row.addWidget(PackSymbol());labels=QVBoxLayout();self.title=QLabel();self.title.setTextFormat(Qt.TextFormat.PlainText);self.title.setObjectName('projectPackTitle');labels.addWidget(self.title);self.meta=QLabel();self.meta.setObjectName('projectPackMeta');labels.addWidget(self.meta);row.addLayout(labels,1);h.addLayout(row)
        self.open_raw_button = MotionButton('Открыть систему в RAW')
        self.open_raw_button.setObjectName('primaryButton')
        self.open_raw_button.clicked.connect(self.raw_requested)
        row.addWidget(self.open_raw_button)
        self.tabs=Segments(('Проекты','Документация','Сквозная навигация'));self.tabs.setObjectName('projectTabs');self.tabs.layout().setContentsMargins(0,0,0,0)
        for button in self.tabs.buttons:button.setObjectName('projectTab')
        self.tabs.currentIndexChanged.connect(self.tab_requested.emit);h.addWidget(self.tabs)
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);self.scroll=QScrollArea();self.scroll.setFrameShape(QFrame.Shape.NoFrame);self.scroll.setWidgetResizable(True);self.scroll.setObjectName('transparentContainer');layout.addWidget(self.scroll)
    def set_system(self,system,projects):
        self.title.setText(system['display_name']);members=system.get('member_project_pack_ids',[]);self.meta.setText(f'System Pack · проектов: {len(members)} · собственная документация системы')
        self.open_raw_button.setEnabled(any(projects.get(pid, {}).get('versions') for pid in members))
        old=self.scroll.takeWidget()
        if old:old.deleteLater()
        body=QWidget();body.setObjectName('transparentContainer');rows=QVBoxLayout(body);rows.setContentsMargins(0,0,0,0);rows.setSpacing(8)
        for pid in sorted(members,key=lambda value:natural_key(projects.get(value,{}).get('display_name',''))):
            link=ProjectLink(projects.get(pid,dict(display_name='Проект недоступен')));link.activated.connect(lambda identifier=pid:self.open_project.emit(identifier));rows.addWidget(link)
        if not members:rows.addWidget(QLabel('В системе пока нет проектов. Документацию можно добавить независимо от состава.'))
        rows.addStretch();self.scroll.setWidget(body);self.tabs.blockSignals(True);self.tabs.setCurrentIndex(0);self.tabs.blockSignals(False)

    def content_height(self):
        return self.scroll.widget().layout().minimumSize().height() if self.scroll.widget() else 40
