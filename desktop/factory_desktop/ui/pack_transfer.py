"""Reviewable offline pack transfer with independent queue and byte progress."""
import copy,threading
from pathlib import Path
from coordinator.files import canonical
from PySide6.QtCore import Qt,Signal,QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QLabel,QTreeWidget,QTreeWidgetItem,QComboBox,QCheckBox,QProgressBar,QFileDialog,QDialog,QDialogButtonBox,QFrame,QStackedWidget,QScrollArea,QLineEdit,QSizePolicy
from factory_desktop.i18n import tr
from .motion import MotionButton
from .tables import natural_key
from .index_selection import IndexSelection
from .library_widgets import LibraryDialog

POLICIES=[('Пропустить','skip'),('Сохранить историю, заменить основную','replace_primary'),('Отдельный проект','separate'),('Добавить в историю','history')]

class ClickChoice(QComboBox):
    """The scroll wheel belongs to the enclosing list, never changes a policy."""
    def wheelEvent(self,event):event.ignore()

class PackTransfer(QWidget):
    progress=Signal(dict)
    completed=Signal()
    busy_changed=Signal(bool)
    def __init__(self,tasks,catalog,prepare_catalog,resolver,parent=None,*,selection_metadata=None,system_selection_metadata=None):
        super().__init__(parent);self.tasks=tasks;self.catalog=catalog;self.prepare_catalog=prepare_catalog;self.resolver=resolver
        self.selection_metadata=selection_metadata
        self.system_selection_metadata=system_selection_metadata
        self._cancel=threading.Event();self._request=0;self._archive=None;self._inspection=None;self._policies={};self._categories={};self._root_id=None;self._running=False
        from .library_widgets import Segments
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(8)
        top=QHBoxLayout();top.setContentsMargins(0,0,0,0);top.setSpacing(8)
        self.operation_tabs=Segments(('Экспорт','Импорт'));top.addWidget(self.operation_tabs);top.addStretch()
        self.inspect=MotionButton('Открыть архив…');self.inspect.setObjectName('primaryButton');self.inspect.clicked.connect(self.inspect_selected);top.addWidget(self.inspect);layout.addLayout(top)
        self.wizard=QFrame();self.wizard.setObjectName('workflowPanel');wizard=QVBoxLayout(self.wizard);wizard.setContentsMargins(12,10,12,10);wizard.setSpacing(7);layout.addWidget(self.wizard,1)
        # Keep wizard_title and stage attributes for callers/tests, without stacking duplicate headers
        # below the unified shell title and segment tabs.
        self.wizard_title=QLabel('Экспорт инженерных пакетов',self);self.wizard_title.setObjectName('dialogTitle');self.wizard_title.hide()
        self.stage=QLabel('Экспорт · 1. Выберите содержимое → 2. Сохраните архив',self);self.stage.setObjectName('transferStageTitle');self.stage.setWordWrap(True);self.stage.hide()
        self.steps_panel=QFrame();self.steps_panel.setObjectName('transparentContainer');steps=QHBoxLayout(self.steps_panel);steps.setContentsMargins(0,0,0,0);steps.setSpacing(8);self.step_labels=[]
        for number,title in enumerate(('Выбор и проверка','Настройка импорта','Импорт и результат'),1):
            label=QLabel(f'{number}. {tr(title)}');label.setObjectName('transferStep');label.setAlignment(Qt.AlignmentFlag.AlignCenter);label.setMinimumHeight(30);steps.addWidget(label,1);self.step_labels.append(label)
        wizard.addWidget(self.steps_panel)
        self.archive_card=QFrame();self.archive_card.setObjectName('archiveReview');archive_layout=QVBoxLayout(self.archive_card);archive_layout.setContentsMargins(12,8,12,8);archive_layout.setSpacing(5)
        archive_head=QHBoxLayout();archive_head.setContentsMargins(0,0,0,0);archive_head.setSpacing(8)
        self.archive_title=QLabel('Выберите архив ZIP');self.archive_title.setObjectName('childTitle');self.archive_title.setTextFormat(Qt.TextFormat.PlainText);archive_head.addWidget(self.archive_title,1)
        self.archive_verification=QLabel('Архив ещё не проверен');self.archive_verification.setTextFormat(Qt.TextFormat.PlainText);self.archive_verification.setObjectName('archiveVerification');self.archive_verification.setProperty('tone','neutral');self.archive_verification.setAlignment(Qt.AlignmentFlag.AlignCenter);self.archive_verification.setSizePolicy(QSizePolicy.Policy.Fixed,QSizePolicy.Policy.Fixed);archive_head.addWidget(self.archive_verification,0,Qt.AlignmentFlag.AlignVCenter)
        archive_layout.addLayout(archive_head)
        self.archive_composition=QLabel('Project Pack / System Pack · RAW и документация');self.archive_composition.setWordWrap(True);self.archive_composition.setObjectName('muted');archive_layout.addWidget(self.archive_composition)
        self.conflict_summary=QWidget();self.conflict_summary.setObjectName('transparentContainer');self._conflict_summary_layout=QHBoxLayout(self.conflict_summary);self._conflict_summary_layout.setContentsMargins(0,2,0,0);self._conflict_summary_layout.setSpacing(6);self._conflict_summary_layout.addStretch();self.conflict_summary.hide();archive_layout.addWidget(self.conflict_summary)
        self.archive_card.hide();wizard.addWidget(self.archive_card)
        self.export_options=QFrame();self.export_options.setObjectName('transferStrip');controls=QHBoxLayout(self.export_options);controls.setContentsMargins(10,7,10,7);controls.setSpacing(10)
        controls.addWidget(QLabel('Версии для переноса'))
        self.mode=ClickChoice()
        for label,key in (('Основные версии','primary'),('Вся история','all'),('Выбрать версии…','manual')):self.mode.addItem(label,key)
        controls.addWidget(self.mode);self.include_raw=QCheckBox('RAW');self.include_raw.setChecked(True);controls.addWidget(self.include_raw)
        self.include_documents=QCheckBox('Документация PDF');self.include_documents.setChecked(True);controls.addWidget(self.include_documents);controls.addStretch();wizard.addWidget(self.export_options)
        self.export_filter=QWidget();self.export_filter.setObjectName('transparentContainer');filters=QHBoxLayout(self.export_filter);filters.setContentsMargins(0,0,0,0);filters.setSpacing(8)
        self.export_search=QLineEdit();self.export_search.setPlaceholderText('Поиск по проектам и системам…');self.export_search.setClearButtonEnabled(True);filters.addWidget(self.export_search,1)
        self.select_all=MotionButton('Отметить все');self.select_all.clicked.connect(lambda:self._mark_exports(True));filters.addWidget(self.select_all)
        self.clear_all=MotionButton('Снять все');self.clear_all.clicked.connect(lambda:self._mark_exports(False));filters.addWidget(self.clear_all);wizard.addWidget(self.export_filter)
        self.notice=QLabel('Исходные RAW и PDF остаются без изменений.');self.notice.setObjectName('transferGuidance');self.notice.setWordWrap(True);wizard.addWidget(self.notice)
        self.tables=QStackedWidget();wizard.addWidget(self.tables,1)
        self.export_tree=QTreeWidget();self.import_tree=QTreeWidget()
        for tree in (self.export_tree,self.import_tree):
            tree.setObjectName('transferTree');tree.setHeaderLabels(['Система / проект','Состояние / версии','Решение при импорте']);tree.setColumnWidth(0,370);tree.setColumnWidth(1,230);tree.setAlternatingRowColors(False);tree.setUniformRowHeights(True);self.tables.addWidget(tree)
        from .transfer_cards import TransferCards
        self.export_cards=TransferCards(empty_text='В текущей библиотеке пока нет проектов или систем для экспорта.')
        self.import_cards=TransferCards(empty_text='Откройте архив ZIP для проверки состава, контрольных сумм и выбора действий.')
        for tree,cards in ((self.export_tree,self.export_cards),(self.import_tree,self.import_cards)):
            self.tables.removeWidget(tree);tree.setParent(self);tree.hide();self.tables.addWidget(cards)
        self.tree=self.export_tree
        self.export_search.textChanged.connect(self.export_cards.filter_titles)
        self.export_tree.itemChanged.connect(self._sync_export_selection)
        self.include_raw.toggled.connect(self._sync_export_selection);self.include_documents.toggled.connect(self._sync_export_selection)
        footer=QFrame();footer.setObjectName('transferFooter');actions=QHBoxLayout(footer);actions.setContentsMargins(10,8,10,8);actions.setSpacing(8)
        self.apply_similar=MotionButton('Для аналогичных конфликтов');self.apply_similar.clicked.connect(self.apply_to_similar);self.apply_similar.setEnabled(False);actions.addWidget(self.apply_similar);actions.addStretch()
        self.export_summary=QLabel('Выберите хотя бы один проект или систему');self.export_summary.setObjectName('selectionSummary');self.export_summary.setWordWrap(True);actions.insertWidget(0,self.export_summary,1)
        self.export=MotionButton('Сохранить выбранные в архив…');self.export.setObjectName('primaryButton');self.export.clicked.connect(self.export_selected);actions.addWidget(self.export)
        self.apply=MotionButton('Далее · проверить план');self.apply.setObjectName('primaryButton');self.apply.clicked.connect(self.import_reviewed);self.apply.setEnabled(False);actions.addWidget(self.apply)
        self.cancel=MotionButton('Отменить операцию');self.cancel.clicked.connect(lambda:self._cancel.set());self.cancel.setEnabled(False);actions.addWidget(self.cancel);wizard.addWidget(footer)
        self.progress_panel=QFrame();self.progress_panel.setObjectName('jobsProgressCard');progress_layout=QVBoxLayout(self.progress_panel);progress_layout.setContentsMargins(15,12,15,12);progress_layout.setSpacing(7)
        self.progress_status=QLabel('Подготовка операции…');self.progress_status.setTextFormat(Qt.TextFormat.PlainText);self.progress_status.setObjectName('jobsStrong');self.progress_status.setWordWrap(True);progress_layout.addWidget(self.progress_status)
        self.overall=QProgressBar();self.overall.setRange(0,100);self.overall.setObjectName('jobsOverallTrack');self.overall.setTextVisible(False)
        self.current=QProgressBar();self.current.setRange(0,100);self.current.setObjectName('jobsOverallTrack');self.current.setTextVisible(False)
        for label,track in (('Общий прогресс',self.overall),('Текущий пакет',self.current)):
            line=QHBoxLayout();line.addWidget(QLabel(label),1);pct=QLabel('0%');pct.setObjectName('jobsStrong');line.addWidget(pct);track.valueChanged.connect(lambda n,out=pct:out.setText(f'{n}%'));progress_layout.addLayout(line);progress_layout.addWidget(track)
        wizard.insertWidget(wizard.indexOf(footer),self.progress_panel);self.progress_panel.hide()
        self.result_panel=QFrame();self.result_panel.setObjectName('workflowPanel');result_box=QVBoxLayout(self.result_panel);result_box.setContentsMargins(12,8,12,8);result_box.setSpacing(5)
        result_head=QHBoxLayout();self.result_title=QLabel('Результат операции');self.result_title.setObjectName('childTitle');result_head.addWidget(self.result_title,1)
        self.open_folder=MotionButton('Открыть папку');self.open_folder.clicked.connect(self._open_result_folder);result_head.addWidget(self.open_folder)
        self.details_button=MotionButton('Подробности');self.details_button.clicked.connect(self._result_details);result_head.addWidget(self.details_button)
        self.dismiss_result=MotionButton('Закрыть');self.dismiss_result.clicked.connect(self._dismiss_result);result_head.addWidget(self.dismiss_result);result_box.addLayout(result_head)
        self.result_summary=QLabel();self.result_summary.setTextFormat(Qt.TextFormat.PlainText);self.result_summary.setObjectName('selectionSummary');self.result_summary.setWordWrap(True);result_box.addWidget(self.result_summary)
        self._result_text='';self._result_path=None;self._result_tab=None;wizard.insertWidget(wizard.indexOf(footer),self.result_panel);self.result_panel.hide()
        self.tables.setMinimumHeight(175);self.tables.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
        self.operation_tabs.currentIndexChanged.connect(self._switch_operation);self._switch_operation(0)
        self.progress.connect(self.show_progress);self._sync_export_selection()
    def _set_inspect_primary(self,is_primary):
        target='primaryButton' if is_primary else ''
        if self.inspect.objectName()!=target:
            self.inspect.setObjectName(target);self.inspect.style().unpolish(self.inspect);self.inspect.style().polish(self.inspect)
    def _set_notice(self,text,*,visible=True):
        self.notice.setText(tr(text));self.notice.setVisible(visible)
    def _set_verification(self,text,tone='neutral'):
        self.archive_verification.setText(tr(text));self.archive_verification.setProperty('tone',tone)
        self.archive_verification.style().unpolish(self.archive_verification);self.archive_verification.style().polish(self.archive_verification)
    def _update_conflict_summary(self,categories=()):
        while self._conflict_summary_layout.count():
            item=self._conflict_summary_layout.takeAt(0)
            widget=item.widget()
            if widget is not None:widget.deleteLater()
        if not categories:
            self._conflict_summary_layout.addStretch();self.conflict_summary.hide();return
        from .transfer_cards import make_conflict_tag
        counts={}
        for cat in categories:counts[cat]=counts.get(cat,0)+1
        order=(
            ('NEW_PROJECT','Новых'),
            ('SAME_PROJECT','Тот же проект'),
            ('KNOWN_DATA','Дубликатов'),
            ('NAME_ONLY','Совпало имя'),
            ('IDENTITY_CONFLICT','Конфликт ID'),
            ('SYSTEM','System Pack'),
        )
        added=False
        for key,label in order:
            total=counts.get(key,0)
            if not total:continue
            pill=make_conflict_tag(key,caption=f'{tr(label)}: {total}',parent=self.conflict_summary)
            if pill is not None:self._conflict_summary_layout.addWidget(pill);added=True
        self._conflict_summary_layout.addStretch()
        self.conflict_summary.setVisible(added)
    def _set_step(self,number):
        for index,label in enumerate(self.step_labels,1):
            label.setProperty('state','done' if index<number else 'active' if index==number else 'pending');label.style().unpolish(label);label.style().polish(label)
    def _switch_operation(self,index):
        self.wizard_title.setText(tr('Импорт инженерных пакетов' if index else 'Экспорт инженерных пакетов'))
        self.archive_card.setVisible(index==1 and (self._inspection is not None or self._archive is not None or self._running))
        self.steps_panel.setVisible(index==1);self._set_step(2 if self._inspection else 1);self._set_inspect_primary(self._inspection is None)
        self.tables.setCurrentIndex(index);self.tree=self.import_tree if index else self.export_tree
        self.export_options.setVisible(index==0);self.export_filter.setVisible(index==0);self.export_summary.setVisible(index==0);self.inspect.setVisible(index==1);self.export.setVisible(index==0);self.apply.setVisible(index==1);self.apply_similar.setVisible(index==1)
        self.stage.setText(tr(('Шаг 2 из 3 · Укажите действия для найденных проектов' if self._inspection else 'Шаг 1 из 3 · Выберите ZIP — программа проверит состав и контрольные суммы') if index else 'Выберите пакеты и версии RAW/PDF, затем сохраните переносимый ZIP.'))
        if index:
            self._set_notice(tr('Выберите действие для каждой записи. Запись начнётся только после подтверждения плана.' if self._inspection else 'Откройте архив для проверки.'),visible=False)
        else:
            self._set_notice(tr('Исходные RAW и PDF остаются без изменений.'),visible=True)
        if hasattr(self,'result_panel'):self.result_panel.setVisible(self._result_tab==index and bool(self._result_text))
        self._sync_export_selection()

    def _mark_exports(self,value):
        if self._running:return
        # Apply to the whole list; search only changes visibility.
        for n in range(self.export_tree.topLevelItemCount()):
            self.export_tree.topLevelItem(n).setCheckState(0,Qt.CheckState.Checked if value else Qt.CheckState.Unchecked)
        self._sync_export_selection()

    def _sync_export_selection(self,*args):
        if not hasattr(self,'export'):return
        selected=[self.export_tree.topLevelItem(n).data(0,Qt.ItemDataRole.UserRole) for n in range(self.export_tree.topLevelItemCount()) if self.export_tree.topLevelItem(n).checkState(0)==Qt.CheckState.Checked]
        projects=sum(1 for kind,_ in selected if kind=='project');systems=len(selected)-projects
        valid=bool(selected) and (self.include_raw.isChecked() or self.include_documents.isChecked())
        self.export.setEnabled(valid and not self._running)
        message=f'Выбрано: {projects} проектов отдельно · {systems} систем' if selected else 'Выберите хотя бы один проект или систему'
        if selected and not valid:message='Выберите содержимое архива: RAW или PDF'
        self.export_summary.setText(tr(message));self.export.setToolTip(tr(message) if not valid else tr('Сохранить выбранное содержимое в ZIP'))

    def _dismiss_result(self):
        self.result_panel.hide();self._result_text='';self._result_path=None;self._result_tab=None

    def _show_result(self,title,text,archive=None,summary=None):
        self._result_text=text;self._result_path=archive;self._result_tab=self.operation_tabs.currentIndex();self.result_title.setText(title)
        self.result_summary.setText(summary or (Path(archive).name if archive else text.split('. ')[0])[:220]);self.result_summary.setToolTip(text);self.open_folder.setVisible(bool(archive));self.result_panel.show()

    def _result_details(self):
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.information(self,'Результат переноса',self._result_text)

    def _open_result_folder(self):
        if self._result_path:QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self._result_path).parent)))

    def invalidate(self):
        self._request+=1;self._cancel.set();self._archive=None;self._inspection=None;self._policies={};self._categories={};self._root_id=None;self.apply.setEnabled(False);self.apply_similar.setEnabled(False);self._set_inspect_primary(True);self.export_tree.clear();self.import_tree.clear();self.export_cards.rebuild(self.export_tree);self.import_cards.rebuild(self.import_tree,{});self._dismiss_result();self.archive_title.setText('Выберите архив ZIP');self.archive_composition.setText('Project Pack / System Pack · RAW и документация');self._set_verification('Архив ещё не проверен','neutral');self._update_conflict_summary();self.archive_card.hide();self._sync_export_selection()
    def refresh(self,projects,systems):
        if self._running:return
        self.operation_tabs.setCurrentIndex(0);self.tree=self.export_tree;self.invalidate();self._cancel.clear()
        self.tree.setHeaderLabels(['Выбрать систему / проект','Версии',''])
        issues={p['project_pack_id']:sum(v.get('raw_marker',{}).get('state') in ('FAILED','MISSING') for v in p.get('versions',[])) for p in projects}
        for kind,rows in (('system',systems),('project',projects)):
            for row in sorted(rows,key=lambda r:natural_key(r['display_name'])):
                identifier=row['system_id'] if kind=='system' else row['project_pack_id']
                item=QTreeWidgetItem([row['display_name'],f'{len(row["member_project_pack_ids"])} проектов' if kind=='system' else f"RAW-версий: {row.get('version_count',0)}",''])
                bad=sum(issues.get(pid,0) for pid in row['member_project_pack_ids']) if kind=='system' else issues.get(identifier,0)
                if bad:item.setText(2,f'Версий с ошибкой маркера: {bad}. Для RAW выберите исправные версии вручную.')
                item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable);item.setCheckState(0,Qt.CheckState.Unchecked);item.setData(0,Qt.ItemDataRole.UserRole,(kind,identifier));self.tree.addTopLevelItem(item)
        self.export_cards.rebuild(self.export_tree);self.export_cards.filter_titles(self.export_search.text());self._sync_export_selection()
    def show_progress(self,value):
        if value.get('_request',self._request)!=self._request:return
        total=value.get('overall_total',0);done=value.get('overall_done',0);size=value.get('current_total_bytes',0);current=value.get('current_bytes',0)
        ceiling=100 if value.get('stage')=='COMPLETE' else 99
        self.overall.setRange(0,100);self.overall.setValue(min(ceiling,int(100*done/total)) if total else 0)
        self.current.setRange(0,100);self.current.setValue(min(ceiling,int(100*current/size)) if size else 0)
        stage={'COPY':'Копирование','VERIFY':'Проверка архива','EXPORT':'Подготовка архива','IMPORT':'Регистрация',
               'REGISTERED':'Проект зарегистрирован','DOCUMENTS_REGISTERED':'Документация зарегистрирована','COMPLETE':'Завершено'}.get(value.get('stage'),'Перенос')
        self.progress_status.setText(tr(f'{stage} · проектов: {done} / {total} · текущий: {current:,} / {size:,} байт'))
    def _progress(self,**values):self.progress.emit(values)
    def busy(self,value):
        self.progress_panel.setVisible(value)
        self.export_cards.setEnabled(not value);self.import_cards.setEnabled(not value);self.operation_tabs.setEnabled(not value);self._running=value;self._sync_export_selection();self.export_filter.setEnabled(not value);self.inspect.setEnabled(not value);self.apply.setEnabled(not value and self._inspection is not None)
        for control in (self.tree,self.mode,self.include_raw,self.include_documents):control.setEnabled(not value)
        self.cancel.setEnabled(value);self.apply_similar.setEnabled(not value and self._inspection is not None);self.busy_changed.emit(value)
    def _begin(self):
        self._request+=1;request=self._request;self._cancel=threading.Event();cancel=self._cancel;self.busy(True)
        self._result_text='';self.result_panel.hide();self.overall.setValue(0);self.current.setValue(0);self.progress_status.setText('Подготовка операции…');self.progress_panel.show()
        return request,cancel,lambda **values:self._progress(_request=request,**values)
    def _failed(self,request,error):
        if request==self._request:self.failed(error)
    def failed(self,error):
        self.busy(False);lines=str(error).strip().splitlines();message=lines[-1] if lines else 'Не удалось прочитать данные.'
        if 'TRANSFER_CANCELLED' in message:message='Перенос отменён.'
        elif 'TRANSFER_ARCHIVE_CHANGED_SINCE_REVIEW' in message:message='Архив изменился после проверки. Откройте его заново и проверьте новый план; импорт не запускался.'
        elif 'TRANSFER_PROJECT_UUID_IDENTITY_CONFLICT' in message:message='Идентификатор уже относится к другому проекту. Выберите «Отдельный проект».'
        if 'TRANSFER_SELECTED_PROJECT_HAS_NO_CONTENT' in message:message='Нет выбранных материалов. Отметьте RAW, редакцию PDF или документ системы; пустые пакеты не переносятся.'
        if self.operation_tabs.currentIndex()==1:self._set_verification('Ошибка проверки','error')
        self._set_notice('Перенос не завершён. См. результат операции ниже.',visible=True);self._show_result('Операция не завершена',message+' Уже принятые проекты сохраняются.');self.progress_status.setText('Операция не завершена: '+message)
    @staticmethod
    def _warning_text(warning):
        value=str(warning)
        if value=='COPILOT_INDEX_NOT_INCLUDED':return 'Индексы Copilot в архив не включены.'
        if value.startswith('PDF_WITHOUT_SELECTED_PRIMARY:'):return 'У документа не назначена основная редакция PDF. Назначьте её или выберите редакции вручную, чтобы перенести этот документ.'
        return value
    def export_selected(self):
        if self._running:return
        chosen=[self.tree.topLevelItem(n).data(0,Qt.ItemDataRole.UserRole) for n in range(self.tree.topLevelItemCount()) if self.tree.topLevelItem(n).checkState(0)==Qt.CheckState.Checked]
        if not chosen:self._set_notice('Выберите хотя бы один проект или систему.',visible=True);self._sync_export_selection();return
        include_raw=self.include_raw.isChecked();include_documents=self.include_documents.isChecked();mode=self.mode.currentData()
        if not include_raw and not include_documents:self._set_notice('Выберите содержимое архива: RAW или документацию PDF.',visible=True);return
        generation=self._request
        try:
            current=self.catalog();root_id=current.library_id
            selected=[i for kind,i in chosen if kind=='project'];explicit_projects=list(selected);systems=[i for kind,i in chosen if kind=='system']
            for sid in systems:selected.extend(current.get_system(sid)['member_project_pack_ids'])
            selected=sorted(set(selected));choices=None
            if mode=='manual':
                if self.selection_metadata is None:raise ValueError('Выбор отдельных редакций недоступен. Обновите каталог библиотеки.')
                metadata=copy.deepcopy(self.system_selection_metadata(selected,systems) if systems and self.system_selection_metadata else self.selection_metadata(selected))
                for project in metadata:
                    if not include_raw:project['versions']=[]
                    if not include_documents:project['documents']=[]
                dialog=IndexSelection(metadata,self,page_ranges=False,title='Выбор содержимого архива',required_project_ids=explicit_projects if systems else selected)
                if dialog.exec()!=QDialog.DialogCode.Accepted:return
                choices=copy.deepcopy(dialog.choices())
        except (ValueError,OSError,KeyError) as error:self.failed(error);return
        archive,_=QFileDialog.getSaveFileName(self,tr('Экспорт инженерного пакета'),'','ZIP (*.zip)')
        if not archive:return
        if generation!=self._request or self.catalog().root!=current.root:
            self._set_notice('Папка библиотеки изменилась во время выбора. Выберите содержимое заново.',visible=True);return
        request,cancel,progress=self._begin()
        def work():
            from coordinator.pack_transfer import export_packs
            catalog=self.prepare_catalog(selected)
            if catalog.library_id!=root_id or catalog.root!=current.root:raise ValueError('Выбрана другая библиотека. Повторите выбор содержимого архива.')
            version_ids='all' if mode=='all' else None;documents=None;system_documents=None
            if choices is not None:
                version_ids=[];documents={pid:[] for pid in selected} if include_documents else None;system_documents={sid:[] for sid in systems} if include_documents else None
                for choice in choices:
                    if choice.get('system_id'):
                        if choice['system_id'] not in systems or not include_documents:raise ValueError('Выбран документ другой системы.')
                        system_documents[choice['system_id']].append(choice['revision_id']);continue
                    pid=choice['project_pack_id']
                    if pid not in selected:raise ValueError('Выбран источник другого проекта.')
                    if choice.get('receipt_sha256'):
                        if not include_raw:raise ValueError('RAW исключён из архива.')
                        matches=[v for v in catalog.list_versions(pid) if v['receipt_sha256']==choice['receipt_sha256']]
                        if len(matches)!=1:raise ValueError('Выбранная версия RAW отсутствует в библиотеке. Обновите каталог и повторите выбор.')
                        version_ids.append(matches[0]['version_id'])
                    else:
                        if not include_documents:raise ValueError('PDF исключён из архива.')
                        documents[pid].append(choice['revision_id'])
            return export_packs(catalog,archive,selected,version_ids=version_ids,system_ids=systems,
                include_raw=include_raw,include_documents=include_documents,document_selections=documents,system_document_selections=system_documents,
                resolver=lambda v:list(self.resolver(catalog,v)),cancel=cancel.is_set,progress=progress)
        def ready(report):
            if request==self._request:
                warnings=' '.join(self._warning_text(w) for w in report.get('warnings',[]))
                summary=Path(archive).name
                if 'project_count' in report:summary+=f' · проектов: {report["project_count"]} · RAW-версий: {report.get("version_count",0)}'
                try:summary+=f' · {Path(archive).stat().st_size/1024/1024:.2f} МБ'
                except OSError:pass
                self.finished('Архив проверен и сохранён: '+archive+'. '+warnings,archive=archive,summary=summary)
        self.tasks.start(work,ready,lambda error:self._failed(request,error))
    def finished(self,text,*,complete=True,archive=None,summary=None):
        self.busy(False)
        if self.operation_tabs.currentIndex()==1:self._set_step(4 if complete else 3);self.stage.setText('Шаг 3 из 3 · Результат импорта')
        if complete:self.overall.setValue(100);self.current.setValue(100)
        else:self.overall.setValue(min(99,max(0,self.overall.value())));self.current.setValue(min(99,max(0,self.current.value())))
        self.progress_panel.hide();self.progress_status.setText(text);self._set_notice('Выберите следующий комплект для экспорта.' if archive else text,visible=bool(archive));self._show_result('Экспорт завершён' if archive else 'Импорт завершён' if complete else 'Импорт завершён с замечаниями',text,archive,summary);self.completed.emit()
    def inspect_selected(self):
        if self._running:return
        archive,_=QFileDialog.getOpenFileName(self,tr('Открыть инженерный пакет'),'','ZIP (*.zip)')
        if not archive:return
        self.operation_tabs.setCurrentIndex(1)
        self._archive=None;self._inspection=None;self._policies={};self._categories={};self._root_id=None;self.import_tree.clear();self.import_cards.rebuild(self.import_tree,{});self.apply_similar.setEnabled(False);self._update_conflict_summary()
        self.archive_title.setText(Path(archive).name);self.archive_title.setToolTip(str(archive));self.archive_composition.setText('Чтение состава архива…');self._set_verification('Проверка контрольных сумм…','running');self.archive_card.show()
        request,cancel,progress=self._begin();self._set_step(1);self.stage.setText('Шаг 1 из 3 · Проверка архива');self.apply.setEnabled(False);self._set_notice('Проверка структуры и контрольных сумм архива…',visible=False)
        def work():
            from coordinator.pack_transfer import inspect_archive
            inspection=inspect_archive(archive,cancel=cancel.is_set,progress=progress)
            catalog=self.catalog();existing=catalog.list_projects()
            for project in existing:project['_known_receipts']=[v['receipt_sha256'] for v in catalog.list_versions(project['project_pack_id'])]
            return inspection,existing,catalog.library_id
        def ready(value):
            if request!=self._request:return
            if cancel.is_set():self.busy(False);self._set_verification('Проверка отменена','neutral');self._set_notice('Проверка отменена. Импорт не запускался.',visible=True);return
            inspection,existing,library_id=value;self._archive=archive;self._inspection=inspection;self._root_id=library_id;self._policies={};self._categories={};known={p['project_pack_id']:p for p in existing}
            self.tree.clear();self.tree.setHeaderLabels(['Проект в архиве','Конфликт / версии','Решение при импорте'])
            from factory_desktop.services.transfer_review import classify
            pdf_projects={link['project_pack_id'] for doc in inspection['manifest'].get('documents',[]) for link in doc['links']}
            summary_categories=[]
            for project in inspection['manifest']['projects']:
                pid=project['project_pack_id'];same=known.get(pid)
                category,label,default=classify(project,existing,(same or {}).get('_known_receipts',()),pid in pdf_projects)
                self._categories[pid]=category;summary_categories.append(category)
                item=QTreeWidgetItem([project['display_name'],label+f' · RAW версий: {len(project["versions"])}']);self.tree.addTopLevelItem(item)
                item.setData(0,Qt.ItemDataRole.UserRole,(pid,category));item.setToolTip(1,item.text(1))
                policy=ClickChoice()
                for label,key in POLICIES:
                    if category in ('NAME_ONLY','IDENTITY_CONFLICT') and key not in ('skip','separate'):continue
                    policy.addItem(tr('Импортировать') if category=='NEW_PROJECT' and key=='history' else tr(label),key)
                policy.setCurrentIndex(policy.findData(default));self._policies[pid]=policy
            for system in inspection['manifest'].get('systems',[]):
                summary_categories.append('SYSTEM')
                count=sum(1 for document in inspection['manifest'].get('documents',[]) if any(link['system_id']==system['system_id'] for link in document.get('system_links',[])))
                item=QTreeWidgetItem([system['display_name'],f'System Pack · документов: {count}','Сохранить состав и связи']);item.setData(0,Qt.ItemDataRole.UserRole,(system['system_id'],'SYSTEM'));self.tree.addTopLevelItem(item)
            self.import_cards.rebuild(self.import_tree,self._policies)
            self.busy(False);self.apply.setEnabled(True);self._set_inspect_primary(False)
            self._set_step(2)
            self.stage.setText('Шаг 2 из 3 · Укажите, как поступить с найденными проектами')
            self.overall.setValue(0);self.current.setValue(0);self.progress_panel.hide()
            size=sum(ref['bytes'] for p in inspection['manifest']['projects'] for v in p['versions'] for ref in v['files'])
            size+=sum(r['bytes'] for d in inspection['manifest'].get('documents',[]) for r in d['revisions'])
            try:zip_size=Path(archive).stat().st_size
            except OSError:zip_size=None
            def human_bytes(value):
                return f"{value/1024/1024:.2f} {tr('МБ')}" if value>=1024*1024 else f"{value/1024:.1f} {tr('КБ')}" if value>=1024 else f"{value} {tr('Б')}"
            versions=sum(len(project['versions']) for project in inspection['manifest']['projects'])
            self.archive_composition.setText(tr(f"Проектов: {len(inspection['manifest']['projects'])} · систем: {len(inspection['manifest'].get('systems',[]))} · RAW-версий: {versions} · PDF: {len(inspection['manifest'].get('documents',[]))} · ZIP {human_bytes(zip_size) if zip_size is not None else '—'} (содержимое {human_bytes(size)})"))
            self._set_verification('Проверен · SHA-256 совпали','ready')
            self._update_conflict_summary(summary_categories)
            self.archive_card.show()
            self._set_notice(f'Проектов в архиве: {len(inspection["manifest"]["projects"])}. Выберите действие в каждой карточке, затем проверьте план импорта.',visible=False)
        self.tasks.start(work,ready,lambda error:self._failed(request,error))
    def apply_to_similar(self):
        item=self.tree.currentItem()
        if self._running or item is None or not self._inspection:return
        pid,category=item.data(0,Qt.ItemDataRole.UserRole)
        if pid not in self._policies:return
        decision=self._policies[pid].currentData();count=0
        for index in range(self.tree.topLevelItemCount()):
            other=self.tree.topLevelItem(index);other_pid,other_category=other.data(0,Qt.ItemDataRole.UserRole)
            if other_category==category and other_pid in self._policies:
                combo=self._policies[other_pid];choice=combo.findData(decision)
                if choice>=0:combo.setCurrentIndex(choice);count+=1
        self._set_notice(f'Решение применено к {count} проектам того же класса совпадения. Импорт ещё не запускался.',visible=True)
    def _confirm_plan(self,policies):
        from .transfer_cards import conflict_presentation,make_conflict_tag
        dialog=LibraryDialog(self);dialog.setWindowTitle('План импорта');dialog.resize(820,520);layout=QVBoxLayout(dialog);layout.setSpacing(10)
        hint=QLabel('Проверьте последствия. Существующие RAW/PDF и действующий индекс сохраняются. Для начала записи нажмите «Импортировать».');hint.setObjectName('transferGuidance');hint.setWordWrap(True);layout.addWidget(hint)
        plan_rows=[]
        outcomes={'skip':'Без изменений','history':'Добавить версии; основную не менять','replace_primary':'Назначить новую основную RAW; старую сохранить','separate':'Создать отдельный Project Pack с новым ID'}
        for project in self._inspection['manifest']['projects']:
            pid=project['project_pack_id'];action=policies[pid];combo=self._policies[pid]
            outcome=tr('Создать проект с выбранными версиями') if self._categories.get(pid)=='NEW_PROJECT' and action=='history' else tr(outcomes[action])
            plan_rows.append((project['display_name'],self._categories.get(pid),combo.currentText(),outcome))
        for system in self._inspection['manifest'].get('systems',[]):plan_rows.append((system['display_name'],'SYSTEM','System Pack',tr('Восстановить состав и привязки документов')))
        scroll=QScrollArea(dialog);scroll.setWidgetResizable(True);scroll.setFrameShape(QFrame.Shape.NoFrame)
        body=QWidget();body.setObjectName('transparentContainer');rows=QVBoxLayout(body);rows.setContentsMargins(0,0,4,0);rows.setSpacing(8)
        for name,category,action,outcome in plan_rows:
            _,tone,_=conflict_presentation(category)
            card=QFrame(body);card.setObjectName('transferCard');card.setProperty('conflictTone',tone);column=QVBoxLayout(card);column.setContentsMargins(12,10,12,10);column.setSpacing(5)
            head=QHBoxLayout();head.setContentsMargins(0,0,0,0);head.setSpacing(8)
            title=QLabel(name,card);title.setObjectName('childTitle');title.setTextFormat(Qt.TextFormat.PlainText);title.setWordWrap(True);head.addWidget(title,1)
            tag=make_conflict_tag(category,parent=card)
            if tag is not None:head.addWidget(tag,0,Qt.AlignmentFlag.AlignVCenter)
            column.addLayout(head)
            detail=QLabel(f'{action} · {outcome}',card);detail.setObjectName('transferCardStatus');detail.setTextFormat(Qt.TextFormat.PlainText);detail.setWordWrap(True);column.addWidget(detail)
            rows.addWidget(card)
        rows.addStretch();scroll.setWidget(body);layout.addWidget(scroll,1)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        ok_btn=buttons.button(QDialogButtonBox.StandardButton.Ok);ok_btn.setText('Импортировать');ok_btn.setObjectName('primaryButton')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Вернуться')
        buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
        return dialog.exec()==QDialog.DialogCode.Accepted
    def import_reviewed(self):
        if self._running:return
        if not self._inspection or not self._archive:return
        policies={pid:combo.currentData() for pid,combo in self._policies.items()};archive=self._archive;root_id=self._root_id
        archive_pin=self._inspection.get('archive_sha256')
        if not archive_pin:self.failed('Не сохранена контрольная сумма проверенного архива. Откройте его заново.');return
        request,cancel,progress=self._begin()
        catalog=self.catalog();reviewed_root=catalog.root
        if not self._confirm_plan(policies):self.busy(False);return
        self._set_step(3);self.stage.setText('Шаг 3 из 3 · Импорт в библиотеку — исходный ZIP сохраняется')
        if request!=self._request or self.catalog().root!=reviewed_root or self.catalog().library_id!=root_id:
            self.busy(False);self._set_notice('Библиотека или план изменились во время подтверждения. Проверьте архив и решения заново; импорт не запускался.',visible=True);return
        def work():
            from coordinator.pack_transfer import import_packs
            if catalog.library_id!=root_id:raise ValueError('Выбрана другая библиотека. Откройте архив заново.')
            return import_packs(catalog,archive,policies,cancel=cancel.is_set,progress=progress,expected_archive_sha256=archive_pin)
        def ready(report):
            if request!=self._request:return
            text=f'Принято проектов: {report["imported_projects"]}; добавлено версий RAW: {report["added_versions"]}; редакций PDF: {report.get("added_document_revisions",0)}; пропущено: {report["skipped_projects"]}; ошибок: {len(report["errors"])}.'
            if report.get('imported_systems'):text+=f' Систем: {report["imported_systems"]}.'
            if report.get('cancelled'):text+=' Перенос отменён; принятые проекты сохранены.'
            for warning in report.get('warnings',[])[:3]:text+=' '+self._warning_text(warning)
            if report['errors']:text+=' '+str(report['errors'][0])
            self.finished(text,complete=not report.get('cancelled') and not report['errors'])
        self.tasks.start(work,ready,lambda error:self._failed(request,error))
