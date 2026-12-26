"""Read-only project cards and bounded RAW viewer."""
import json
from PySide6.QtWidgets import (QApplication, QDialog, QVBoxLayout, QLabel, QTabWidget, QPlainTextEdit,
                               QTreeView, QPushButton, QHBoxLayout, QScrollArea, QToolButton, QWidget)
from PySide6.QtGui import QFontDatabase, QStandardItemModel,QStandardItem
from PySide6.QtCore import Qt, QTimer
from factory_desktop.services.job_diagnostics import FAILURE_STATES
from factory_desktop.workers.tasks import Tasks


def json_text(value): return json.dumps(value,ensure_ascii=False,indent=2,default=str)

def show_text(parent,title,value):
    dialog=QDialog(parent); dialog.setWindowTitle(title); dialog.resize(1000,700)
    layout=QVBoxLayout(dialog); text=QPlainTextEdit(); text.setReadOnly(True)
    text.setPlainText(value if isinstance(value,str) else json_text(value)); layout.addWidget(text)
    close=QPushButton('Закрыть'); close.clicked.connect(dialog.close); layout.addWidget(close)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose); dialog.show(); return dialog

def _plain_label(text=''):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class JobDiagnosticPanel(QWidget):
    """Reusable operator failure diagnosis and clipboard view shared by all job screens.

    Args:
        parent: Optional parent widget.
        compact: When True (queue inspector), arranges summary/steps in two columns
            and leaves ``self.copy_button`` detached so the host panel can place it
            in a fixed header bar above the scroll area.
        scroll: Optional enclosing ``QScrollArea`` scrolled to the log viewer when
            the operator expands or collapses technical details.
    """

    def __init__(self, parent=None, *, compact=False, scroll=None):
        super().__init__(parent)
        self.detail = {}
        self._technical_text = ''
        self._scroll = scroll
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3 if compact else 5)
        heading = _plain_label('Диагностика сбоя')
        heading.setObjectName('jobProblemHeading')
        if compact:
            heading_row = QHBoxLayout()
            heading_row.addWidget(heading, 1)
            layout.addLayout(heading_row)
        else:
            layout.addWidget(heading)
        self.metadata = _plain_label()
        self.metadata.setObjectName('jobsInspectorMeta')
        layout.addWidget(self.metadata)
        if compact:
            columns = QHBoxLayout()
            columns.setSpacing(12)
            overview = QVBoxLayout()
            steps = QVBoxLayout()
            columns.addLayout(overview, 2)
            columns.addLayout(steps, 3)
            layout.addLayout(columns)
        else:
            overview = steps = layout
        self.summary = _plain_label()
        overview.addWidget(self.summary)
        self.copy_button = QPushButton('Копировать диагностику')
        self.copy_button.clicked.connect(self._copy)
        if compact:
            overview.addStretch()
        else:
            overview.addWidget(self.copy_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.checklist = _plain_label()
        steps.addWidget(self.checklist)
        self.log_toggle = QToolButton()
        self.log_toggle.setCheckable(True)
        self.log_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.log_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.log_toggle.toggled.connect(self._toggle_log)
        self.log_toggle.clicked.connect(self._scroll_to_log)
        if compact:
            heading_row.addWidget(self.log_toggle)
        else:
            steps.addWidget(self.log_toggle, alignment=Qt.AlignmentFlag.AlignLeft)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.log_view.setAccessibleName('Фрагмент журнала / техническая причина')
        self.log_view.setMaximumHeight(145)
        self.log_view.hide()
        layout.addWidget(self.log_view)

    def set_detail(self, detail):
        """Render job-level ``detail['diagnostic']`` for failure states and hide otherwise.

        Args:
            detail: Output dict from ``describe_job()`` containing ``job_id``,
                ``technical_status``, and ``diagnostic``.
        """
        status = (detail.get('technical_status') or {}).get('status') or {}
        diagnostic = detail.get('diagnostic') or {}
        visible = bool(diagnostic) and status.get('state') in FAILURE_STATES
        self.setVisible(visible)
        self.copy_button.setVisible(visible)
        if not visible:
            return
        if self.detail.get('job_id') != detail['job_id']:
            self.log_toggle.setChecked(False)
        self.detail = detail
        stage = diagnostic['stage']
        code = diagnostic['error_code'] or 'Не указан'
        self.metadata.setText(f'Этап: {stage} · Код: {code}')
        self.summary.setText(diagnostic['summary'])
        self.checklist.setText('\n'.join(diagnostic['checklist']))
        raw, excerpt = diagnostic['raw_error'], diagnostic['log_excerpt']
        self._technical_text = '\n\n'.join(part for part in (
            'Техническая причина\n' + raw if raw else '',
            'Фрагмент журнала\n' + excerpt if excerpt else '',
        ) if part)
        self.log_toggle.setText('Фрагмент журнала' if excerpt else 'Техническая причина')
        self.log_toggle.setVisible(bool(self._technical_text))
        if self._technical_text != self.log_view.toPlainText():
            self.log_view.setPlainText(self._technical_text)
        self._toggle_log(self.log_toggle.isChecked())

    def _toggle_log(self, expanded):
        self.log_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.log_view.setVisible(expanded and bool(self._technical_text))

    def _scroll_to_log(self):
        if self._scroll is not None:
            # Wait for the editor to show or hide before scrolling to the active control.
            QTimer.singleShot(0, self, self._scroll_to_log_control)

    def _scroll_to_log_control(self):
        target = self.log_view if self.log_toggle.isChecked() else self.log_toggle
        if target.isVisible():
            self._scroll.ensureWidgetVisible(target, 0, 4)

    def _copy(self):
        """Copy a plain-text operator summary, steps, and technical excerpt to clipboard."""
        detail = self.detail
        diagnostic = detail['diagnostic']
        title = detail['title']
        identifier = detail['job_id']
        if title != identifier:
            title += f' ({identifier})'
        sections = [
            f"Задание: {title}\nСреда: {detail['environment']}\nСостояние: {detail['state']}",
            f"Этап: {diagnostic['stage']}\nКод: {diagnostic['error_code'] or 'Не указан'}",
            'Причина: ' + diagnostic['summary'],
            self.checklist.text(),
        ]
        if self._technical_text:
            sections.append(self._technical_text)
        QApplication.clipboard().setText('\n\n'.join(sections))


def show_job_diagnostic(parent, detail):
    """Show the nonmodal technical diagnostic dialog for one described job.

    Args:
        parent: Parent window for dialog ownership and positioning.
        detail: Job description dictionary produced by ``describe_job()``.

    Returns:
        Tuple ``(dialog, archive_button)`` where ``archive_button`` stays visible
        for on-demand ZIP creation (the caller wires its click handler so no
        archive is generated automatically on open).
    """
    dialog = QDialog(parent)
    dialog.setWindowTitle('Диагностика задания')
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.resize(640, 450)
    dialog.setMinimumSize(420, 300)
    layout = QVBoxLayout(dialog)
    layout.addWidget(_plain_label(detail['title']))
    layout.addWidget(_plain_label(f"{detail['environment']} · {detail['state']}"))
    scroll = QScrollArea()
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    content = QWidget()
    body = QVBoxLayout(content)
    body.setContentsMargins(0, 0, 4, 0)
    diagnostic = JobDiagnosticPanel(scroll=scroll)
    body.addWidget(diagnostic)
    diagnostic.set_detail(detail)
    if diagnostic.isHidden():
        body.addWidget(_plain_label(detail['result']))
        body.addWidget(_plain_label(detail['recommendation']))
    body.addStretch()
    scroll.setWidget(content)
    layout.addWidget(scroll, 1)

    actions = QHBoxLayout()
    # Keep on-demand ZIP export available for any job (including classified failures)
    # so operators can always hand a bundle to engineering if a known failure repeats.
    archive = QPushButton('Создать диагностический архив ZIP')
    actions.addWidget(archive)
    actions.addStretch()
    close = QPushButton('Закрыть')
    close.clicked.connect(dialog.close)
    actions.addWidget(close)
    layout.addLayout(actions)
    dialog.show()
    return dialog, archive

def resolve_raw(obj,raws):
    """Resolve a unique existing provenance context; absent identifiers never match."""
    oid=obj.get('id') or obj.get('object_id'); source_id=obj.get('raw_id'); owner=obj.get('owner')
    if not owner or not (oid or source_id):return None
    matches=[]
    for raw in raws:
        meta=raw.get('metadata',{})
        id_match=bool((oid and meta.get('object_id') and meta['object_id']==oid) or
                      (source_id and ((meta.get('source_key') and meta['source_key']==source_id) or raw.get('id')==source_id)))
        if not id_match or raw.get('owner')!=owner:continue
        software=obj.get('software_id') or obj.get('software') or obj.get('native_software_id')
        raw_software=raw.get('software_id') or meta.get('native_software_id') or meta.get('program_instance_id')
        occurrence=obj.get('occurrence_id') or obj.get('occurrence')
        if software and software!=raw_software:continue
        if occurrence and occurrence!=raw.get('occurrence_id'):continue
        if obj.get('project_id') and obj['project_id']!=raw.get('project_id'):continue
        matches.append(raw)
    return matches[0] if len(matches)==1 else None

class ProjectDialog(QDialog):
    def __init__(self,parent,project,raws,workspace):
        super().__init__(parent); self.project=project; self.workspace=workspace; self.tasks=Tasks(self); self.offset=0; self.page_size=1000; self._close_pending=False; self.tasks.idle.connect(self._finish_close)
        self.setWindowTitle('Карточка проекта · '+str(project.get('name',''))); self.resize(1080,760)
        layout=QVBoxLayout(self); heading=QLabel(str(project.get('name','UNKNOWN'))); heading.setObjectName('pageTitle'); layout.addWidget(heading)
        tabs=QTabWidget(); layout.addWidget(tabs)
        summary=QPlainTextEdit(); summary.setReadOnly(True)
        labels={'name':'Имя','format':'Формат','version':'Версия среды','path':'Исходный путь','source_hash':'Source SHA256','source_manifest':'Source manifest','id':'Project occurrence ID','asset_uuid':'Reviewed asset UUID','identity_status':'Физическая идентичность','plc':'PLC','hmi':'HMI','owners':'Native owners','object_count':'Инженерные объекты','raw_count':'RAW references','status':'Состояние','coverage':'Покрытие','export_date':'Последняя выгрузка','last_check':'Последняя проверка'}
        summary.setPlainText('\n\n'.join(f'{label}\n{project.get(key) or "UNKNOWN"}' for key,label in labels.items()))
        tabs.addTab(summary,'Сведения')
        engineering=QDialog(); tree_layout=QVBoxLayout(engineering)
        self.tree_status=QLabel('Загрузка Engineering Objects…'); tree_layout.addWidget(self.tree_status)
        paging=QHBoxLayout(); self.prev_page=QPushButton('‹ Предыдущие 1000'); self.next_page=QPushButton('Следующие 1000 ›')
        self.prev_page.clicked.connect(lambda:self.change_page(-1)); self.next_page.clicked.connect(lambda:self.change_page(1)); paging.addWidget(self.prev_page); paging.addWidget(self.next_page); paging.addStretch(); tree_layout.addLayout(paging)
        self.tree=QTreeView(); self.tree.setUniformRowHeights(True); tree_layout.addWidget(self.tree)
        self.tree_model=QStandardItemModel(); self.tree_model.setHorizontalHeaderLabels(['Engineering Objects','Тип / ID'])
        self.tree.setModel(self.tree_model); tabs.addTab(engineering,'Engineering Objects')
        evidence=QPlainTextEdit(); evidence.setReadOnly(True); evidence.setPlainText(json_text(project)); tabs.addTab(evidence,'Evidence / metadata')
        self.raws=raws; self.tree.doubleClicked.connect(self.open_node)
        close=QPushButton('Закрыть'); close.clicked.connect(self.close); layout.addWidget(close)
        self.tasks.start(self.load_objects,self.fill_tree,lambda e:self.tree_status.setText(e))
    def load_objects(self):
        from factory_desktop.adapters.factory import load_project_objects
        return load_project_objects(self.project['id'],self.workspace,limit=self.page_size,offset=self.offset)
    def change_page(self,delta):
        self.offset=max(0,self.offset+delta*self.page_size); self.prev_page.setEnabled(False); self.next_page.setEnabled(False)
        self.tasks.start(self.load_objects,self.fill_tree,lambda e:self.tree_status.setText(e))
    def fill_tree(self,objects):
        if isinstance(objects,dict): objects=objects.get('objects',[])
        self.tree_model.removeRows(0,self.tree_model.rowCount())
        self.prev_page.setEnabled(self.offset>0); self.next_page.setEnabled(len(objects)==self.page_size)
        machine=QStandardItem(str(self.project.get('machine') or 'UNKNOWN')); project=QStandardItem(str(self.project.get('name','')))
        machine.appendRow(project); self.tree_model.appendRow(machine)
        groups={}; items=[]
        # Model insertion is chunked so large projects remain responsive.
        for obj in objects:
            owner=str(obj.get('owner') or obj.get('native_owner_id') or 'UNKNOWN owner')
            software=str(obj.get('software') or obj.get('software_id') or obj.get('native_software_id') or 'UNKNOWN software')
            kind=str(obj.get('type') or obj.get('kind') or 'Engineering object')
            key=(owner,software,kind)
            if key not in groups:
                if (owner,) not in groups:
                    groups[(owner,)]=QStandardItem(owner); project.appendRow(groups[(owner,)])
                if (owner,software) not in groups:
                    groups[(owner,software)]=QStandardItem(software); groups[(owner,)].appendRow(groups[(owner,software)])
                groups[key]=QStandardItem(kind); groups[(owner,software)].appendRow(groups[key])
            items.append((groups[key],obj))
        from PySide6.QtCore import QTimer
        self.pending_items=items; self.item_cursor=0
        def insert_chunk():
            end=min(self.item_cursor+150,len(self.pending_items))
            for group,obj in self.pending_items[self.item_cursor:end]:
                item=QStandardItem(str(obj.get('name') or obj.get('id') or obj.get('object_id')))
                item.setEditable(False); item.setData(obj,Qt.ItemDataRole.UserRole)
                group.appendRow([item,QStandardItem(str(obj.get('id') or obj.get('object_id') or ''))])
                raw=resolve_raw(obj,self.raws)
                if raw:
                    leaf=QStandardItem('RAW · '+str(raw.get('name',''))); leaf.setData({'_raw_record':raw},Qt.ItemDataRole.UserRole); item.appendRow(leaf)
            self.item_cursor=end
            self.tree_status.setText(f'Страница {self.offset//self.page_size+1} · объекты {self.offset+1 if objects else 0}–{self.offset+end} · всего в принятом индексе: {self.project.get("metadata",{}).get("object_count","UNKNOWN")}. HMI → PLC не предполагается.')
            if end<len(self.pending_items): QTimer.singleShot(0,insert_chunk)
            else:
                self.tree.expandToDepth(1); self.tree.resizeColumnToContents(0)
        insert_chunk()
    def open_node(self,index):
        obj=self.tree_model.itemFromIndex(index.siblingAtColumn(0)).data(Qt.ItemDataRole.UserRole)
        if not obj:return
        if obj.get('_raw_record'):
            self.parent().preview_record(obj['_raw_record']); return
        raw=resolve_raw(obj,self.raws)
        if raw:self.parent().preview_record(raw)
        else:show_text(self,'Объект · evidence',obj)
    def _finish_close(self):
        if self._close_pending:self.close()
    def closeEvent(self,event):
        if self.tasks.active:
            self._close_pending=True; self.tasks.shutdown(); event.ignore(); return
        self.tasks.shutdown(); super().closeEvent(event)
