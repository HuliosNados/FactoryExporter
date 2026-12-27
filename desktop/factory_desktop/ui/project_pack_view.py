"""Approved Project Pack summary and version cards over existing version records."""
from datetime import datetime
from PySide6.QtCore import Qt,Signal,QItemSelectionModel,QSignalBlocker
from PySide6.QtWidgets import QWidget,QFrame,QVBoxLayout,QHBoxLayout,QLabel,QTreeWidget,QTreeWidgetItem,QAbstractItemView,QScrollArea,QMenu,QApplication,QCheckBox,QSizePolicy
from factory_desktop.i18n import tr
from .motion import MotionButton
from .library_widgets import Segments,PackSymbol
from .pack_catalogue_view import _size
from .ui_kit import StatusLabel

ROLE=Qt.ItemDataRole.UserRole

def format_exported(value):
    try:return datetime.fromisoformat(str(value).replace('Z','+00:00')).strftime('%d.%m.%Y %H:%M')
    except ValueError:return str(value).replace('T',' ')[:19]

class VersionRow(QFrame):
    selected=Signal(bool)
    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:self.selected.emit(bool(event.modifiers()&Qt.KeyboardModifier.ControlModifier))
        super().mousePressEvent(event)

class ProjectPackView(QWidget):
    open_requested=Signal(dict)
    primary_requested=Signal(dict)
    compare_requested=Signal()
    tab_requested=Signal(int)
    edit_system_requested=Signal(str)
    trace_signals_requested=Signal()
    merge_project_requested=Signal()
    delete_project_requested=Signal()
    delete_version_requested=Signal(dict)
    def __init__(self,parent=None):
        super().__init__(parent);self.setObjectName('transparentContainer');self.version_cards=[];self.compare_checks=[]
        # The owning browser places this shared header above RAW/PDF catalogue pages.
        self.header=QFrame();self.header.setObjectName('projectPackPanel');h=QVBoxLayout(self.header);h.setContentsMargins(19,19,19,16);h.setSpacing(14)
        summary=QHBoxLayout();summary.setSpacing(12);summary.addWidget(PackSymbol())
        labels=QVBoxLayout();labels.setSpacing(6);self.title=QLabel();self.title.setTextFormat(Qt.TextFormat.PlainText);self.title.setObjectName('projectPackTitle');labels.addWidget(self.title);self.meta=QLabel();self.meta.setObjectName('projectPackMeta');labels.addWidget(self.meta);summary.addLayout(labels,1)
        self.fullness=QLabel();self.fullness.setObjectName('projectPackMeta');summary.addWidget(self.fullness)
        self.trace_button=MotionButton('Сигналы');self.trace_button.setObjectName('smallGhost');self.trace_button.setToolTip('Сквозная навигация по сигналам проекта');self.trace_button.clicked.connect(self.trace_signals_requested.emit);summary.addWidget(self.trace_button)
        self.merge_button=MotionButton('Объединить…');self.merge_button.setObjectName('smallGhost');self.merge_button.setToolTip('Объединить с другим Project Pack той же среды');self.merge_button.clicked.connect(self.merge_project_requested.emit);summary.addWidget(self.merge_button)
        self.delete_button=MotionButton('Удалить');self.delete_button.setObjectName('dangerButton');self.delete_button.setToolTip('Удалить Project Pack из библиотеки');self.delete_button.clicked.connect(self.delete_project_requested.emit);summary.addWidget(self.delete_button);h.addLayout(summary)
        divider=QFrame();divider.setObjectName('projectDivider');divider.setFixedHeight(1);h.addWidget(divider)
        self.tabs=Segments(('Версии RAW','Объекты','Документация','System Pack'));self.tabs.setObjectName('projectTabs')
        self.tabs.layout().setContentsMargins(0,0,0,0);self.tabs.layout().setSpacing(7)
        for tab in self.tabs.buttons:tab.setObjectName('projectTab')
        self.tabs.currentIndexChanged.connect(self.tab_requested.emit);h.addWidget(self.tabs)
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(10)
        section=QHBoxLayout();self.section=QLabel('История RAW');self.section.setObjectName('librarySection');section.addWidget(self.section,1)
        self.selection_hint=QLabel('Отметьте две версии для сравнения');self.selection_hint.setObjectName('muted');section.addWidget(self.selection_hint)
        self.compare=MotionButton('Сравнить две версии');self.compare.setObjectName('smallGhost');self.compare.clicked.connect(self.compare_requested.emit);section.addWidget(self.compare);layout.addLayout(section)
        self.scroll=QScrollArea();self.scroll.setObjectName('transparentContainer');self.scroll.viewport().setObjectName('transparentContainer');self.scroll.setWidgetResizable(True);self.scroll.setFrameShape(QFrame.Shape.NoFrame);layout.addWidget(self.scroll,1);self.body=QWidget();self.body.setObjectName('transparentContainer');self.rows=QVBoxLayout(self.body);self.rows.setContentsMargins(0,0,0,0);self.rows.setSpacing(8);self.scroll.setWidget(self.body)
        self.versions=QTreeWidget(self);self.versions.setHeaderLabels(['Дата','Основная','Полнота','Размер','Проверка']);self.versions.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection);self.versions.hide();self.versions.itemSelectionChanged.connect(self._sync_selection)

    def set_pack(self,pack):
        from factory_desktop.services.pack_sources import project_tia_profile_summary, version_tia_profile
        self.title.setText(pack['display_name']);environment={'TIA_PORTAL':'TIA Portal','STEP7_CLASSIC':'STEP 7 Classic','STARTER':'STARTER','WINCC_FLEXIBLE':'WinCC flexible 2008'}.get(pack.get('environment'),pack.get('environment','—'))
        _, tia_summary = project_tia_profile_summary(pack)
        env_display = f'{environment} · {tia_summary}' if tia_summary else environment
        ver_count = len(pack.get('versions', []))
        self.meta.setText(f"{env_display} · {_size(pack.get('size_bytes'))} · {tr(f'{ver_count} RAW-версии')}")
        self.fullness.setText(tr({'COMPLETE':'Полная','PARTIAL':'Частичная','UNKNOWN':'Неизвестна'}.get(pack.get('completeness'),'Неизвестна')))
        previous={item.data(0,ROLE).get('receipt_sha256') for item in self.versions.selectedItems()};current=self.versions.currentItem();current_pin=current.data(0,ROLE).get('receipt_sha256') if current else None;self._clear_rows();self.versions.clear();self.section.setText(tr('История RAW'));self.compare.show();self.selection_hint.show()
        for version in sorted(pack.get('versions',[]),key=lambda row:row['exported_at'],reverse=True):
            item=QTreeWidgetItem([version['exported_at'].replace('T',' ')[:19],tr('Да') if version.get('is_primary') else '',version.get('completeness','UNKNOWN'),_size(version.get('size_bytes')),version.get('integrity','UNKNOWN')]);item.setData(0,ROLE,version);self.versions.addTopLevelItem(item)
            row=VersionRow();row.setObjectName('versionRow');bar=QHBoxLayout(row);bar.setContentsMargins(13,13,13,13);bar.setSpacing(12)
            tia_prof = version_tia_profile(version, pack.get('environment'))
            prof_label = ('Compact' if tia_prof == 'COMPACT' else 'Full') if tia_prof else ''
            tooltip_lines = [
                tr('Полнота') + ': ' + tr({'COMPLETE':'Полная','PARTIAL':'Частичная','UNKNOWN':'Не определена'}.get(version.get('completeness'),'Не определена')),
                tr({'VERIFIED':'Квитанция проверена','FAILED':'Ошибка проверки','MISSING':'Квитанция недоступна'}.get(version.get('integrity'),'Не проверена')),
                tr('Размер') + ': ' + _size(version.get('size_bytes')),
            ]
            if prof_label:
                tooltip_lines.insert(0, tr('Профиль TIA') + ': ' + prof_label)
            row.setToolTip('\n'.join(tooltip_lines))
            title=QVBoxLayout();title.setSpacing(4);date=QLabel(format_exported(version['exported_at']));date.setObjectName('childTitle');title.addWidget(date);meta=QHBoxLayout();meta.setSpacing(9);sub=StatusLabel('Основная версия','primary') if version.get('is_primary') else QLabel(tr('Сохранённая версия'));
            if not version.get('is_primary'):sub.setObjectName('childDescription')
            meta.addWidget(sub)
            if prof_label:
                meta.addWidget(StatusLabel(prof_label, 'running' if tia_prof == 'COMPACT' else 'neutral'))
            env=QLabel(environment);env.setObjectName('childDescription');meta.addWidget(env);meta.addStretch();title.addLayout(meta);bar.addLayout(title,1)
            marker=version.get('raw_marker') or {}
            if marker.get('state') in ('FAILED','MISSING'):
                warning=QLabel(tr('RAW: нарушена проверка маркера'));warning.setObjectName('rawIntegrityWarning');warning.setWordWrap(True);warning.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);warning.setToolTip(tr(marker['reason']));title.addWidget(warning);row.setToolTip(row.toolTip()+'\n'+tr(marker['reason']))
            check=QCheckBox(tr('Сравнить'));check.setToolTip(tr('Отметьте две версии для сравнения'));check.toggled.connect(lambda value,i=item:i.setSelected(value));bar.addWidget(check);self.compare_checks.append((item,check))
            opened=MotionButton(tr('Открыть'));opened.setObjectName('smallGhost');opened.clicked.connect(lambda checked=False,v=version:self.open_requested.emit(v));bar.addWidget(opened)
            if marker.get('state') in ('FAILED','MISSING'):
                opened.setEnabled(False);opened.setToolTip(tr(marker.get('reason','RAW недоступен')))
            more=MotionButton(tr('Действия'));more.setObjectName('smallGhost');more.clicked.connect(lambda checked=False,v=version,button=more:self._menu(v,button));bar.addWidget(more)
            row.selected.connect(lambda multi,i=item:self._select(i,multi));self.rows.addWidget(row);self.version_cards.append((item,row))
            if version.get('receipt_sha256') in previous:item.setSelected(True)
            if version.get('receipt_sha256')==current_pin:self.versions.setCurrentItem(item,0,QItemSelectionModel.SelectionFlag.NoUpdate)
        if self.versions.topLevelItemCount() and self.versions.currentItem() is None:
            selected=self.versions.selectedItems();self.versions.setCurrentItem(selected[0] if selected else self.versions.topLevelItem(0),0,QItemSelectionModel.SelectionFlag.NoUpdate if selected else QItemSelectionModel.SelectionFlag.ClearAndSelect)
        if not self.version_cards:self.rows.addWidget(QLabel('Сохранённых версий RAW пока нет. Документация и состав системы доступны во вкладках.'))
        self.rows.addStretch();self._sync_selection()

    def _clear_rows(self):
        self.version_cards=[];self.compare_checks=[]
        while self.rows.count():
            item=self.rows.takeAt(0)
            if item.widget():item.widget().deleteLater()

    def content_height(self):
        section=max(self.section.sizeHint().height(),self.compare.sizeHint().height() if not self.compare.isHidden() else 0)
        return section+self.layout().spacing()+self.rows.minimumSize().height()

    def _select(self,item,multiple):
        if multiple:item.setSelected(not item.isSelected())
        else:self.versions.setCurrentItem(item,0,QItemSelectionModel.SelectionFlag.ClearAndSelect)
        self._sync_selection()

    def _sync_selection(self):
        for item,row in self.version_cards:
            row.setProperty('selected',item.isSelected());row.style().unpolish(row);row.style().polish(row)
        count=len(self.versions.selectedItems());self.compare.setEnabled(count==2);self.selection_hint.setText(tr(f'Для сравнения: {count} из 2'))
        for item,check in self.compare_checks:
            with QSignalBlocker(check):check.setChecked(item.isSelected())

    def _build_version_menu(self,version):
        menu=QMenu(self)
        action=menu.addAction('Сделать основной')
        action.triggered.connect(lambda:self.primary_requested.emit(version))
        menu.addAction('Сравнить выбранные версии',self.compare_requested.emit)
        menu.addSeparator()
        delete_action=menu.addAction('Удалить версию RAW…')
        delete_action.triggered.connect(lambda:self.delete_version_requested.emit(version))
        return menu

    def _menu(self,version,button):
        menu=self._build_version_menu(version)
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()));menu.deleteLater()

    def show_systems(self,systems,pid):
        self._clear_rows();self.section.setText('Членство в системах');self.compare.hide();self.selection_hint.hide()
        for system in systems:
            if pid not in system.get('member_project_pack_ids',[]):continue
            row=QFrame();row.setObjectName('systemCard');layout=QHBoxLayout(row);layout.setContentsMargins(13,13,13,13);layout.addWidget(PackSymbol());label=QLabel(system['display_name']);label.setObjectName('childTitle');layout.addWidget(label,1);edit=MotionButton('Изменить');edit.setObjectName('smallGhost');edit.clicked.connect(lambda checked=False,sid=system['system_id']:self.edit_system_requested.emit(sid));layout.addWidget(edit);self.rows.addWidget(row)
        if self.rows.count()==0:self.rows.addWidget(QLabel('Проект не добавлен в System Pack. Состав систем можно изменить в каталоге.'))
        self.rows.addStretch()
