"""Operator queue and history UI matching the approved Jobs v0.1 workflow."""
import os
import re
from PySide6.QtCore import (Qt, Signal, QMimeData, QTimer, QRect, QRectF, QPoint, QPointF,
                              QVariantAnimation, QEasingCurve, QModelIndex)
from PySide6.QtGui import QDrag, QColor, QPen, QBrush, QPainter, QPixmap, QFontMetrics
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QFrame,QLabel,QLineEdit,
    QTableView,QHeaderView,QAbstractItemView,QStyledItemDelegate,QStyle,QTabBar,QCheckBox,QMenu,QMessageBox,QSplitter,QSizePolicy)
from factory_desktop.i18n import tr
from factory_desktop.ui.tables import RecordModel,FilterProxy,RECORD_ROLE
from factory_desktop.ui.motion import MotionButton, MotionToolButton
from coordinator.contracts import ACTIVE,TERMINAL
from .job_details import JobDetailsDialog, JobDetailsPanel, RESULT_CAPTIONS, STATUS_TONES
from .jobs_progress import CompactLabel,JobsProgressBar,JobsActivityDot,queue_outcome
from .theme import palette
from .ui_kit import paint_status_pill

LOW_MEMORY_WARN_BYTES = 1024 ** 3           # 1 GiB free RAM warning threshold
CLASSIC_LOW_MEMORY_BYTES = 1536 * 1024 ** 2  # 1.5 GiB recommended for STEP 7 Classic


def _read_system_ram() -> tuple[int, int] | None:
    """Return `(available_bytes, total_bytes)` physical RAM via Win32 API (or psutil fallback)."""
    if os.name == 'nt':
        try:
            import ctypes
            from ctypes import wintypes
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [('dwLength', wintypes.DWORD), ('dwMemoryLoad', wintypes.DWORD)] + [
                    (n, ctypes.c_uint64) for n in (
                        'ullTotalPhys', 'ullAvailPhys', 'ullTotalPageFile',
                        'ullAvailPageFile', 'ullTotalVirtual', 'ullAvailVirtual', 'ullAvailExtendedVirtual',
                    )
                ]
            data = _MemoryStatusEx()
            data.dwLength = ctypes.sizeof(data)
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MemoryStatusEx)]
            kernel.GlobalMemoryStatusEx.restype = wintypes.BOOL
            if kernel.GlobalMemoryStatusEx(ctypes.byref(data)):
                return int(data.ullAvailPhys), int(data.ullTotalPhys)
        except Exception:  # noqa: BLE001
            pass
    try:
        import psutil
        vm = psutil.virtual_memory()
        return int(vm.available), int(vm.total)
    except Exception:  # noqa: BLE001
        return None

COLUMNS=[('№','position'),('Проект','name'),('Состояние','status'),('Этап','queue_stage'),
         ('Всего','queue_total'),('Успешно','queue_success'),('Ошибки','queue_errors'),
         ('Пропущ.','queue_skipped'),('Осталось','queue_remaining')]
TIPS={'position':'Порядок выполнения. Переносите только ожидающие проекты при сортировке № по возрастанию.',
      'name':'Название проекта и машина, если она подтверждена в исходных данных. Наведите для полного пути.',
      'status':'Текущее состояние задания или итог завершённой попытки.',
      'queue_stage':'Фактический шаг движка. Выбор строки не переключает текущую выгрузку.',
      'queue_total':'Classic: блоки без известных Know-how защищённых. TIA: уникальные объекты предпринятого XML-экспорта, только после завершения с полным проверенным журналом; иначе —.',
      'queue_success':'Classic: блоки с AWL. TIA: подтверждённые объекты экспорта. Это разные единицы.',
      'queue_errors':'Только подтверждённый счётчик ошибок объектов, если движок его сообщил. Ошибка задания не равна одному блоку.',
      'queue_skipped':'Обнаруженные объекты с известным ограничением. Для TIA не предпринятый XML-экспорт не входит во «Всего». Известные Know-how защищённые блоки исключены из всех счётчиков.',
      'queue_remaining':'Объекты без итогового результата по имеющейся инвентаризации. Тире означает, что объём неизвестен.'}

def environment(row):
    if row.get('execution_kind')=='SIMULATED':return 'Имитация'
    if row.get('execution_kind')=='OFFLINE':return 'Без запуска Siemens'
    if row.get('source_format')=='STEP7_CLASSIC':
        return 'NativeReader' if row.get('classic_engine') == 'native_reader' else 'Simatic Manager'
    if row.get('source_format')=='STARTER':return 'Siemens STARTER'
    if row.get('source_format')=='WINCC_FLEXIBLE':return 'WinCC flexible 2008'
    return 'TIA Portal'+(' V'+str(row['exact_version']) if row.get('exact_version') else '')


def human_object(value):
    """Never promote an internal traversal route to a Siemens object name."""
    value=str(value or '')
    if not value:return 'Объект ещё не указан'
    if ('/Project' in value or re.search(r'(?:Items|Devices|Blocks|Tags|Folders)\[\d+\]',value)):
        return 'Объект проекта'
    return value


def display_row(row, mode='idle', current=None, pause_message=''):
    from factory_desktop.services.job_metrics import counts_from_status
    from coordinator.progress import PHASES
    from factory_desktop.services.job_diagnostics import explain_job
    state=row['state'];pending=row.get('pending_resume')
    secondary=environment(row)
    if pending:status='Приостановлен'
    elif state in ACTIVE:status='Выполняется'
    elif row.get('job_id')==current and mode=='pausing':status='Приостанавливается'
    elif state=='QUEUED':status='Ожидает'
    else:
        status='Обработан'
        secondary=RESULT_CAPTIONS[queue_outcome(row)]
    if row.get('job_id')==current and mode=='pausing':status='Приостанавливается'
    details=row.get('details',{})
    stage=PHASES.get(details.get('phase') or state,'Выгрузка')
    worker_stage=row.get('worker_status')
    if state in ACTIVE and worker_stage and human_object(worker_stage)==worker_stage:stage=worker_stage
    if state=='QUEUED':stage='Ожидание запуска' if mode!='running' else 'В очереди'
    if pause_message and row.get('job_id')==current and mode in ('running','pausing'):stage=pause_message
    if pending:stage='Продолжится после запуска очереди'
    elif state in TERMINAL and state not in ('SUCCEEDED','PARTIAL'):stage='См. результат'
    counts=row.get('counts') or counts_from_status(row)
    tips=dict(TIPS)
    reason,action=explain_job(row)
    tips['name']=row.get('name','')+'\n'+row.get('source_path','')
    tips['status']=status+' · '+secondary+'\n'+reason+'\n'+action
    for key in ('total','success','errors','skipped','remaining'):
        value=counts[key]
        tips['queue_'+key]=('Счётчик неизвестен.' if value is None else f'{value} {counts["unit"]}.')+'\n'+tips['queue_'+key]
    skip_tip=row.get('skipped_block_tooltip','')
    if skip_tip:
        # Keep technical protected counts solely in diagnostics.
        lines=[s for s in skip_tip.splitlines() if 'защищ' not in s.casefold() and 'protected' not in s.casefold()]
        tips['queue_skipped']+='\n'+'\n'.join(lines)
    raw_object=details.get('current_object_path') or details.get('current_object') or ''
    name=details.get('current_object_name') or details.get('current_object')
    if not name and state in ACTIVE:
        classic_loc=' · '.join(p for p in (row.get('worker_program') or '',row.get('worker_block') or '') if p)
        if classic_loc:
            name=classic_loc
            raw_object=raw_object or classic_loc
    stage_detail=human_object(name) if state in ACTIVE else ('Результат сохранён' if state in ('SUCCEEDED','PARTIAL') else '')
    tips['queue_stage']=stage+('\n'+str(raw_object) if raw_object else '')
    return {**row,'status':status,'status_secondary':secondary,'queue_stage':stage,'stage_detail':stage_detail,
            **{'queue_'+key:counts[key] for key in ('total','success','errors','skipped','remaining')},
            '_tooltips':tips}


def _paint_drag_grip(painter, cx, cy, color, *, radius=1.55, dx=4.8, dy=5.0):
    """Draw a high-contrast 2x3 dot grip handle readable on dark and light themes."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(color)))
    half_x = dx / 2.0
    for row in (-1, 0, 1):
        py = cy + row * dy
        painter.drawEllipse(QPointF(cx - half_x, py), radius, radius)
        painter.drawEllipse(QPointF(cx + half_x, py), radius, radius)
    painter.restore()


class JobDelegate(QStyledItemDelegate):
    """Paint the public status, stage and available queue drag affordance."""

    def focus_border(self,painter,option,row):
        if getattr(self.parent(),'focus_job_id',None)==row.get('job_id'):
            painter.save();color=QColor('#00C1B6');color.setAlphaF(getattr(self.parent(),'focus_strength',1.0));painter.setPen(QPen(color,1.5))
            painter.drawLine(option.rect.topLeft(),option.rect.topRight())
            painter.drawLine(option.rect.bottomLeft(),option.rect.bottomRight());painter.restore()
    def paint(self,painter,option,index):
        """Paint one cell with the current theme and the table's interaction state."""
        view = self.parent()
        row=index.data(RECORD_ROLE) or {}
        painter.save()
        painter.setClipRect(option.rect, Qt.ClipOperation.IntersectClip)
        colors=palette(getattr(view.window(),'theme','dark'))
        selected=bool(option.state & QStyle.StateFlag.State_Selected);active=bool(row.get('claimed'))
        hovered=getattr(view,'_hover_row',-1)==index.row()
        dragging_self=bool(row.get('job_id') and getattr(view,'_dragging_job_id',None)==row.get('job_id'))
        style=option.widget.style() if option.widget else None
        if style:style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem,option,painter,option.widget)
        strength=view.active_strength(row.get('job_id'),active)
        if selected:painter.fillRect(option.rect,QColor(colors.get('jobs_selected',colors['hover'])))
        elif hovered and view.order_editable() and view.waiting(row):
            tint=QColor(colors['hover']);tint.setAlphaF(0.65)
            painter.fillRect(option.rect,tint)
        if strength>0:
            color=QColor(colors.get('jobs_active',colors['selected']));color.setAlphaF(strength)
            painter.fillRect(option.rect,color)
        painter.setPen(QColor(colors['soft']));painter.drawLine(option.rect.bottomLeft(),option.rect.bottomRight())
        rect=option.rect.adjusted(10,4,-10,-4);column=index.column()
        font=painter.font();font.setPixelSize(12);painter.setFont(font);painter.setPen(QColor(colors['fg']))
        if column in (1,2,3):
            primary=index.data() or ''
            primary_rect = QRect(rect.x(), rect.y(), rect.width(), 20)
            if column == 2:
                caption = row['status_secondary'] if primary == 'Обработан' else primary
                paint_status_pill(painter, primary_rect, f'• {tr(caption)}', STATUS_TONES.get(caption, 'neutral'),
                                  colors, padding_x=6)
            else:
                display_primary = primary if column == 1 else tr(primary)
                secondary = tr(environment(row)) if column == 1 else tr(row.get('stage_detail', ''))
                painter.drawText(primary_rect, Qt.AlignmentFlag.AlignVCenter,
                                 painter.fontMetrics().elidedText(display_primary, Qt.TextElideMode.ElideRight, rect.width()))
                font.setPixelSize(10);painter.setFont(font);painter.setPen(QColor(colors['muted']))
                painter.drawText(QRect(rect.x(),rect.y()+22,rect.width(),16),Qt.AlignmentFlag.AlignVCenter,
                                 painter.fontMetrics().elidedText(secondary,Qt.TextElideMode.ElideRight,rect.width()))
        else:
            if column == 0 and view.order_editable() and view.waiting(row):
                handle = QRect(option.rect.x() + 4, option.rect.y() + 8, 18, option.rect.height() - 16)
                emphasized = hovered or selected or dragging_self
                if emphasized:
                    painter.save()
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    badge = QColor(colors['accent'])
                    badge.setAlphaF(0.22 if dragging_self else 0.14)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(badge)
                    painter.drawRoundedRect(QRectF(handle), 4.0, 4.0)
                    painter.restore()
                grip_color = colors['accent'] if emphasized else colors['secondary']
                _paint_drag_grip(painter, handle.center().x(), handle.center().y(), grip_color)
                painter.setPen(QColor(colors['fg']))
                rect.setLeft(handle.right() + 2)
            number = painter.fontMetrics().elidedText(index.data() or '', Qt.TextElideMode.ElideLeft, rect.width())
            painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, number)
        if dragging_self:
            veil = QColor(colors['bg']); veil.setAlphaF(0.45)
            painter.fillRect(option.rect, veil)
            pen = QPen(QColor(colors['accent']), 1.0, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(option.rect.topLeft(), option.rect.topRight())
            painter.drawLine(option.rect.bottomLeft(), option.rect.bottomRight())
        elif selected:
            painter.setPen(QColor(colors.get('jobs_selected_border',colors['line'])))
            painter.drawLine(option.rect.topLeft(),option.rect.topRight());painter.drawLine(option.rect.bottomLeft(),option.rect.bottomRight())
        if active and column==0:painter.fillRect(QRect(option.rect.x(),option.rect.y(),3,option.rect.height()),QColor(colors['accent']))
        painter.restore()
        self.focus_border(painter,option,row)


class JobsModel(RecordModel):
    def headerData(self,section,orientation,role=Qt.ItemDataRole.DisplayRole):
        if role==Qt.ItemDataRole.TextAlignmentRole and orientation==Qt.Orientation.Horizontal and section>=4:
            return Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter
        return super().headerData(section,orientation,role)

    def replace_or_update(self, rows):
        """Update rows in place via dataChanged when row identities match to avoid table layout resets."""
        if len(rows) == len(self.rows) and [r.get('entry_id') or r.get('job_id') for r in rows] == [r.get('entry_id') or r.get('job_id') for r in self.rows]:
            old_rows = self.rows
            self.rows = rows
            last_col = max(0, len(self.columns) - 1)
            for idx, (old, new) in enumerate(zip(old_rows, rows)):
                if old != new:
                    self.dataChanged.emit(self.index(idx, 0), self.index(idx, last_col))
            return True
        self.replace(rows)
        return False

    def flags(self,index):
        base=super().flags(index)
        if not index.isValid():
            return base|Qt.ItemFlag.ItemIsDropEnabled
        if 0<=index.row()<len(self.rows):
            row=self.rows[index.row()]
            if row.get('state')=='QUEUED' and not row.get('pending_resume') and not row.get('claimed'):
                return base|Qt.ItemFlag.ItemIsDragEnabled|Qt.ItemFlag.ItemIsDropEnabled
        return base


class JobView(QTableView):
    reorder_requested=Signal(list)
    focus_job_id=None
    def __init__(self):
        super().__init__();self.setDragEnabled(True);self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDropIndicatorShown(False);self.setDragDropOverwriteMode(False)
        self.setMouseTracking(True);self.viewport().setMouseTracking(True)
        self._hover_row=-1;self._dragging_job_id=None
        self._drop_indicator_y=None;self._drop_indicator_changed=False
        self._active_initialized=False;self._active_id=None;self._active_weights={}
        self.active_animation=QVariantAnimation(self);self.active_animation.setDuration(250)
        self.active_animation.setStartValue(0.0);self.active_animation.setEndValue(1.0)
        self.active_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.active_animation.valueChanged.connect(self._animate_active)
        self.focus_strength=1.0
        self.focus_animation=QVariantAnimation(self);self.focus_animation.setDuration(350)
        self.focus_animation.setStartValue(1.0);self.focus_animation.setEndValue(0.0)
        self.focus_animation.valueChanged.connect(self._animate_focus)
        self.focus_animation.finished.connect(self.clear_focus_highlight)
        self.focus_timer=QTimer(self);self.focus_timer.setSingleShot(True);self.focus_timer.setInterval(350)
        self.focus_timer.timeout.connect(self.clear_focus_highlight)
    def active_strength(self,identifier,claimed):
        return self._active_weights.get(identifier,1.0 if claimed else 0.0)
    def transition_active(self,identifier):
        from .motion import motion_enabled
        if self._active_initialized and identifier==self._active_id:return
        self.active_animation.stop()
        self._active_from=dict(self._active_weights);self._active_id=identifier
        if self._active_initialized and self.isVisible() and motion_enabled():self.active_animation.start()
        else:self.finish_active_transition()
        self._active_initialized=True
    def _animate_active(self,value):
        ids=set(self._active_from)|{self._active_id}
        self._active_weights={key:start+(float(key==self._active_id)-start)*float(value)
                              for key in ids if key for start in [self._active_from.get(key,0.0)]}
        self.viewport().update()
    def finish_active_transition(self):
        self.active_animation.stop();self._active_weights={self._active_id:1.0} if self._active_id else {}
        self.viewport().update()
    def _animate_focus(self,value):self.focus_strength=float(value);self.viewport().update()
    def highlight_current(self,identifier):
        from .motion import motion_enabled
        self.focus_animation.stop();self.focus_timer.stop();self.focus_job_id=identifier;self.focus_strength=1.0
        if motion_enabled():self.focus_animation.start()
        else:self.focus_timer.start()
        self.viewport().update()
    def clear_focus_highlight(self):self.focus_job_id=None;self.viewport().update()
    def order_editable(self):
        header=self.horizontalHeader()
        return (header.sortIndicatorSection()==0 and header.sortIndicatorOrder()==Qt.SortOrder.AscendingOrder
                and not self.model().query and not getattr(self,'history',False))
    def waiting(self,row):
        return row.get('state')=='QUEUED' and not row.get('pending_resume') and not row.get('claimed')
    def _waiting_ids(self):
        return [r['job_id'] for r in sorted(self.model().sourceModel().rows,key=lambda r:r.get('position') or 0) if self.waiting(r)]
    def _drop_target(self,pos,identifier=None):
        """Return ``(new_waiting_ids, indicator_y, order_changed)`` for a viewport point."""
        model=self.model()
        if model is None:return None
        waiting_rows=[r for r in range(model.rowCount()) if self.waiting(model.record(model.index(r,0)))]
        if not waiting_rows:return None
        idx=self.indexAt(pos)
        if idx.isValid():
            r=idx.row()
            if r<waiting_rows[0]:
                first_idx=model.index(waiting_rows[0],0)
                target_id=model.record(first_idx)['job_id'];after=False;y=self.visualRect(first_idx).top()
            elif r>waiting_rows[-1]:
                last_idx=model.index(waiting_rows[-1],0)
                target_id=model.record(last_idx)['job_id'];after=True;y=self.visualRect(last_idx).bottom()+1
            else:
                rec=model.record(idx)
                if self.waiting(rec):
                    vrect=self.visualRect(idx)
                    after=pos.y()>vrect.center().y()
                    target_id=rec['job_id']
                    y=(vrect.bottom()+1) if after else vrect.top()
                else:
                    nearest=min(waiting_rows,key=lambda wr:abs(wr-r))
                    n_idx=model.index(nearest,0)
                    target_id=model.record(n_idx)['job_id']
                    after=r>nearest
                    vrect=self.visualRect(n_idx)
                    y=(vrect.bottom()+1) if after else vrect.top()
        else:
            last_idx=model.index(waiting_rows[-1],0)
            target_id=model.record(last_idx)['job_id'];after=True;y=self.visualRect(last_idx).bottom()+1
        y=max(3,min(max(3,self.viewport().height()-4),int(y)))
        before=self._waiting_ids()
        if not identifier or identifier not in before:
            return before,y,False
        if target_id==identifier:
            return list(before),y,False
        ids=list(before);ids.remove(identifier)
        if target_id in ids:
            position=ids.index(target_id)+(1 if after else 0)
        else:
            position=len(ids)
        ids.insert(position,identifier)
        return ids,y,ids!=before
    def _can_drop_at(self,event):
        if event.source() is not self or not self.order_editable():return False
        if not event.mimeData().hasFormat('application/x-factory-job'):return False
        return self._drop_target(event.position().toPoint()) is not None
    def _drag_pixmap(self,row):
        colors=palette(getattr(self.window(),'theme','dark'))
        font=self.font();font.setPixelSize(12);metrics=QFontMetrics(font)
        label=f"#{row.get('position','')}  {row.get('name','')}".strip()
        text_w=min(300,metrics.horizontalAdvance(label))
        width=max(140,text_w+44);height=34
        pix=QPixmap(width,height);pix.fill(Qt.GlobalColor.transparent)
        painter=QPainter(pix);painter.setRenderHint(QPainter.RenderHint.Antialiasing,True)
        bg=QColor(colors['panel']);bg.setAlphaF(0.95)
        painter.setBrush(bg);painter.setPen(QPen(QColor(colors['accent']),1.5))
        painter.drawRoundedRect(QRectF(1,1,width-2,height-2),7.0,7.0)
        _paint_drag_grip(painter,14,height/2.0,colors['accent'],radius=1.4,dx=4.4,dy=4.4)
        painter.setFont(font);painter.setPen(QColor(colors['fg']))
        painter.drawText(QRect(26,0,width-34,height),Qt.AlignmentFlag.AlignVCenter,
                         metrics.elidedText(label,Qt.TextElideMode.ElideRight,width-34))
        painter.end()
        return pix
    def _clear_drag_visuals(self):
        if self._dragging_job_id is not None or self._drop_indicator_y is not None:
            self._dragging_job_id=None;self._drop_indicator_y=None;self._drop_indicator_changed=False
            self.viewport().update()
    def _update_hover_rect(self, row):
        if row >= 0:
            vp = self.viewport()
            vp.update(0, self.rowViewportPosition(row), vp.width(), self.rowHeight(row))

    def mouseMoveEvent(self,event):
        pos=event.position().toPoint()
        idx=self.indexAt(pos)
        hover=idx.row() if idx.isValid() else -1
        if hover!=self._hover_row:
            prev=self._hover_row;self._hover_row=hover
            self._update_hover_rect(prev);self._update_hover_rect(hover)
        if idx.isValid() and idx.column()==0 and self.order_editable() and self.waiting(self.model().record(idx)):
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.viewport().unsetCursor()
        super().mouseMoveEvent(event)
    def leaveEvent(self,event):
        if self._hover_row!=-1:
            prev=self._hover_row;self._hover_row=-1;self._update_hover_rect(prev)
        self.viewport().unsetCursor()
        super().leaveEvent(event)
    def startDrag(self,actions):
        index=self.currentIndex()
        if not index.isValid() and self.selectionModel():
            selected=self.selectionModel().selectedRows()
            index=selected[0] if selected else QModelIndex()
        row=self.model().record(index)
        if not self.order_editable() or not self.waiting(row):return
        mime=QMimeData();mime.setData('application/x-factory-job',row['job_id'].encode())
        drag=QDrag(self);drag.setMimeData(mime)
        pix=self._drag_pixmap(row);drag.setPixmap(pix);drag.setHotSpot(QPoint(18,pix.height()//2))
        self._dragging_job_id=row['job_id'];self.viewport().update()
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self._clear_drag_visuals()
    def dragEnterEvent(self,event):
        if not self._can_drop_at(event):
            self._drop_indicator_y=None;self.viewport().update();event.ignore();return
        identifier=bytes(event.mimeData().data('application/x-factory-job')).decode()
        target=self._drop_target(event.position().toPoint(),identifier)
        if target is None:
            self._drop_indicator_y=None;self.viewport().update();event.ignore();return
        _,self._drop_indicator_y,self._drop_indicator_changed=target
        self.viewport().update()
        event.setDropAction(Qt.DropAction.MoveAction);event.accept()
    def dragMoveEvent(self,event):self.dragEnterEvent(event)
    def dragLeaveEvent(self,event):
        self._drop_indicator_y=None;self._drop_indicator_changed=False;self.viewport().update()
        super().dragLeaveEvent(event)
    def dropEvent(self,event):
        if not self._can_drop_at(event):
            self._clear_drag_visuals();event.ignore();return
        identifier=bytes(event.mimeData().data('application/x-factory-job')).decode()
        target=self._drop_target(event.position().toPoint(),identifier)
        self._clear_drag_visuals()
        if target is None:event.ignore();return
        ids,_,changed=target
        if changed:self.reorder_requested.emit(ids)
        event.setDropAction(Qt.DropAction.MoveAction);event.accept()
    def paintEvent(self,event):
        super().paintEvent(event)
        if self._drop_indicator_y is None:
            return
        colors=palette(getattr(self.window(),'theme','dark'))
        y=float(self._drop_indicator_y)
        w=float(self.viewport().width())
        color=QColor(colors['accent'] if self._drop_indicator_changed else colors['secondary'])
        painter=QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing,True)
        glow=QColor(color);glow.setAlphaF(0.22 if self._drop_indicator_changed else 0.12)
        painter.fillRect(QRectF(8.0,y-3.5,max(0.0,w-16.0),7.0),glow)
        painter.setPen(QPen(color,2.5,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(10.0,y),QPointF(max(10.0,w-10.0),y))
        painter.setPen(Qt.PenStyle.NoPen);painter.setBrush(QBrush(color))
        painter.drawEllipse(QPointF(9.0,y),4.0,4.0)
        painter.drawEllipse(QPointF(max(9.0,w-9.0),y),3.0,3.0)
        painter.end()
    def can_move_selected(self,delta):
        if not self.order_editable():return False
        row=self.model().record(self.currentIndex())
        if not self.waiting(row):return False
        ids=self._waiting_ids()
        if row['job_id'] not in ids:return False
        idx=ids.index(row['job_id'])
        return 0<=idx+delta<len(ids)
    def move_selected(self,delta):
        if not self.can_move_selected(delta):return False
        row=self.model().record(self.currentIndex())
        ids=self._waiting_ids();idx=ids.index(row['job_id'])
        ids[idx],ids[idx+delta]=ids[idx+delta],ids[idx]
        self.reorder_requested.emit(ids)
        return True
    def keyPressEvent(self,event):
        if event.modifiers()&Qt.KeyboardModifier.AltModifier:
            if event.key()==Qt.Key.Key_Up and self.move_selected(-1):event.accept();return
            if event.key()==Qt.Key.Key_Down and self.move_selected(1):event.accept();return
        super().keyPressEvent(event)


class JobsMixin:
    def build_operator_jobs(self):
        def button(text,callback):
            result=MotionButton(text);result.clicked.connect(callback);return result
        layout=self.page();layout.setSpacing(8);layout.setContentsMargins(0,12,0,0);layout.parentWidget().setObjectName('jobsPage')
        top=QHBoxLayout();top.setSpacing(14)
        self.job_tabs=QTabBar();self.job_tabs.setObjectName('jobsTabs');self.job_tabs.addTab('Очередь');self.job_tabs.addTab('История')
        self.job_tabs.setDrawBase(False)
        self.job_tabs.currentChanged.connect(self.change_jobs_tab);top.addWidget(self.job_tabs)
        top.addStretch()
        self.job_search=QLineEdit();self.job_search.setMaximumWidth(400);self.job_search.setPlaceholderText('Поиск проекта или машины');self.job_search.setClearButtonEnabled(True);self.job_search.setAccessibleName('Поиск заданий');top.addWidget(self.job_search,1)
        layout.addLayout(top)
        self.queue_submission_status=QLabel();self.queue_submission_status.setObjectName('queueSubmissionStatus');self.queue_submission_status.setWordWrap(True);self.queue_submission_status.hide();layout.addWidget(self.queue_submission_status)
        self.queue_summary=QLabel();self.queue_summary.setObjectName('notice');self.queue_summary.setWordWrap(True);self.queue_summary.hide();layout.addWidget(self.queue_summary)
        self.queue_cards=QFrame();self.queue_cards.setObjectName('jobsProgressPanel')
        cards=QVBoxLayout(self.queue_cards);cards.setContentsMargins(12,7,12,8);cards.setSpacing(5)
        overall=QFrame();overall.setObjectName('jobsProgressCard');self.overall_progress_card=overall
        box=QVBoxLayout(overall);box.setContentsMargins(0,0,0,0);box.setSpacing(4)
        head=QHBoxLayout();head.setSpacing(10)
        self.overall_progress_title=QLabel('Прогресс очереди');self.overall_progress_title.setObjectName('jobsMuted');head.addWidget(self.overall_progress_title)
        self.overall_progress_summary=QLabel('Обработано 0 / 0 проектов · 0%');self.overall_progress_summary.setObjectName('jobsStrong');head.addWidget(self.overall_progress_summary)
        # A zero-weight stretch takes over when the summary details are hidden.
        head.addStretch()
        self.overall_progress_details=CompactLabel('Нет обработанных проектов');self.overall_progress_details.setObjectName('jobsTiny');self.overall_progress_details.setAlignment(Qt.AlignmentFlag.AlignRight);head.addWidget(self.overall_progress_details,1)
        self.jobs_ram_badge = QLabel()
        self.jobs_ram_badge.setObjectName('statusPill')
        self.jobs_ram_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.jobs_ram_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.jobs_ram_badge.setMaximumWidth(140)
        head.addWidget(self.jobs_ram_badge)
        self._refresh_jobs_ram()
        self.jobs_ram_timer = QTimer(self.queue_cards)
        self.jobs_ram_timer.setInterval(5000)
        self.jobs_ram_timer.timeout.connect(self._poll_jobs_ram)
        self.jobs_ram_timer.start()
        box.addLayout(head)
        self.overall_progress_bar=JobsProgressBar(9);self.overall_progress_bar.setObjectName('jobsOverallTrack');self.overall_progress_bar.setRange(0,100);self.overall_progress_bar.setValue(0);box.addWidget(self.overall_progress_bar)
        self.queue_completion_panel=QWidget();self.queue_completion_panel.setObjectName('jobsCompletion')
        completed=QHBoxLayout(self.queue_completion_panel);completed.setContentsMargins(0,2,0,0);completed.setSpacing(18)
        self.queue_result_labels={}
        for key in ('success','partial','error','skipped','cancelled'):
            label=QLabel();label.setObjectName('jobsTiny');completed.addWidget(label);self.queue_result_labels[key]=label
        completed.addStretch();self.queue_completion_panel.hide();box.addWidget(self.queue_completion_panel)
        cards.addWidget(overall)
        project=QFrame();project.setObjectName('jobsProgressCard');self.current_progress_card=project
        box=QVBoxLayout(project);box.setContentsMargins(0,0,0,0);box.setSpacing(3)
        head=QHBoxLayout();head.setSpacing(10)
        self.current_dot=JobsActivityDot();head.addWidget(self.current_dot)
        self.progress_title=CompactLabel('Текущий проект · ожидание');self.progress_title.setObjectName('jobsStrong');head.addWidget(self.progress_title,3)
        self.current_elapsed=QLabel('Прошло: —');self.current_elapsed.setObjectName('jobsTiny');head.addWidget(self.current_elapsed)
        self.current_stage=CompactLabel('Выгрузка не выполняется');self.current_stage.setObjectName('jobsMuted');self.current_stage.setAlignment(Qt.AlignmentFlag.AlignRight);head.addWidget(self.current_stage,2);box.addLayout(head)
        line=QHBoxLayout();line.setSpacing(10)
        self.current_object=CompactLabel('Нет выполняемого проекта');self.current_object.setObjectName('jobsMuted');line.addWidget(self.current_object,2)
        self.progress_details=CompactLabel('Выгрузка не выполняется');self.progress_details.setObjectName('jobsTiny');self.progress_details.setAlignment(Qt.AlignmentFlag.AlignRight);line.addWidget(self.progress_details,3);box.addLayout(line)
        self.progress_bar=JobsProgressBar(4);self.progress_bar.setObjectName('jobsProjectTrack');self.progress_bar.setRange(0,100);self.progress_bar.setValue(0);box.addWidget(self.progress_bar);cards.addWidget(project)
        self.current_object.hide()
        self.progress_details.hide()
        self.progress_bar.hide()
        layout.addWidget(self.queue_cards)
        tools=QHBoxLayout();self.jobs_count_label=QLabel('Заданий · 0');self.jobs_count_label.setObjectName('jobsTiny');tools.addWidget(self.jobs_count_label);tools.addStretch()
        hint=QLabel('Перетаскивайте ожидающие задания (или Alt+↑/↓) при сортировке № ↑');hint.setObjectName('jobsTiny');tools.addWidget(hint);layout.addLayout(tools)
        self.job_table=JobView();self.job_table.setObjectName('jobsTable');self.job_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);self.job_model=JobsModel(COLUMNS);self.job_model.header_tips=TIPS
        self.job_proxy=FilterProxy(self);self.job_proxy.setSourceModel(self.job_model);self.job_table.setModel(self.job_proxy)
        self.job_table.setSortingEnabled(True);self.job_table.sortByColumn(0,Qt.SortOrder.AscendingOrder)
        self.job_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows);self.job_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.job_table.setShowGrid(False);self.job_table.setWordWrap(False);self.job_table.verticalHeader().hide();self.job_table.verticalHeader().setDefaultSectionSize(46)
        self.job_table.setItemDelegate(JobDelegate(self.job_table));header=self.job_table.horizontalHeader();header.setStretchLastSection(False);header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        # Include the sort indicator in the numeric headers at the minimum window width.
        for i,width in enumerate((58,240,143,205,60,78,74,76,80)):self.job_table.setColumnWidth(i,width)
        header.setSectionResizeMode(1,QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3,QHeaderView.ResizeMode.Stretch)
        self.job_table.doubleClicked.connect(self.open_operator_details);self.job_table.reorder_requested.connect(self.reorder_operator_queue)
        self.job_table.selectionModel().selectionChanged.connect(self.update_operator_actions)
        self.job_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu);self.job_table.customContextMenuRequested.connect(self.operator_context_menu)
        self.job_search.textChanged.connect(self.job_proxy.set_query)
        self.job_search.textChanged.connect(lambda _: self.job_table.viewport().update())
        self._build_job_inspector(layout)
        self.jobs_action_strip=QFrame();self.jobs_action_strip.setObjectName('jobsActionStrip')
        footer=QHBoxLayout(self.jobs_action_strip);footer.setContentsMargins(9,7,9,7);footer.setSpacing(6)
        self.queue_start_button=button('Запустить очередь',self.start_operator_queue);self.queue_start_button.setObjectName('primaryButton');footer.addWidget(self.queue_start_button)
        self.queue_pause_button=button('Приостановить очередь',self.pause_operator_queue);self.queue_pause_button.setObjectName('primaryButton');footer.addWidget(self.queue_pause_button)
        self.queue_skip_button=button('Пропустить',self.skip_operator_project);footer.addWidget(self.queue_skip_button)
        self.queue_skip_button.setToolTip('Пропустить текущий проект')
        self.job_diagnostic_button=button('Диагностика',self.open_operator_diagnostic);footer.addWidget(self.job_diagnostic_button);footer.addStretch()
        self.queue_clear_button=button('Очистить обработанные',self.clear_operator_processed);self.queue_clear_button.setObjectName('jobsClearButton');footer.addWidget(self.queue_clear_button)
        layout.addWidget(self.jobs_action_strip)
        # Row actions remain available by double click/context menu and through
        # their compatibility buttons without crowding the queue action strip.
        self.job_result_button=button('Результат',self.open_operator_details)
        self.job_repeat_button=button('Повторить',self.repeat_operator_job)
        self.job_remove_button=button('Удалить',self.remove_operator_job)
        self.job_remove_button.setToolTip('Удалить выбранное задание из очереди')
        self.job_result_button.setParent(self.jobs_action_strip);self.job_result_button.hide()
        footer.insertWidget(4,self.job_repeat_button);footer.insertWidget(5,self.job_remove_button)
        # Compatibility fields for the legacy batch presenter and diagnostics.
        self.queue_history=QCheckBox();self.queue_history.hide();self.queue_history.toggled.connect(lambda checked:self.job_tabs.setCurrentIndex(int(checked)))
        self.resume_button=self.queue_start_button
        self.classic_cleanup_button=button('Проверить завершение STEP 7',self.queue_classic_cleanup);self.classic_cleanup_button.hide()
        self._compat_menu=QMenu(self);self.stop_batch_action=self._compat_menu.addAction('Остановить весь пакет',self.queue_stop_batch)
        self._operator_snapshot=None;self._operator_history=[];self._detail_dialogs=[]
        self.update_operator_actions()

    def _poll_jobs_ram(self):
        """Sample memory only while the queue progress card is displayed."""
        if self.queue_cards.isVisible():
            self._refresh_jobs_ram()

    def _refresh_jobs_ram(self):
        """Refresh the visible free-RAM badge from one physical memory sample."""
        reading = _read_system_ram()
        if reading is None:
            text, tip, tone = 'ОЗУ · —', 'Данные о свободной оперативной памяти недоступны.', 'neutral'
        else:
            available, total = reading
            text = 'ОЗУ · ' + f'{available / 1024 ** 3:.1f}'.replace('.', ',') + ' ГБ'
            tip = f'Свободно {available // 1024 ** 2} из {total // 1024 ** 2} МБ оперативной памяти.'
            if available < LOW_MEMORY_WARN_BYTES:
                tone = 'error'
                tip += '\nСвободно меньше 1024 МБ.'
            elif available < CLASSIC_LOW_MEMORY_BYTES:
                tone = 'partial'
                tip += '\nДля STEP 7 Classic рекомендуется не менее 1536 МБ.'
            else:
                tone = 'ready'
        badge = self.jobs_ram_badge
        badge.setText(text)
        badge.setToolTip(tip)
        if badge.property('tone') != tone:
            badge.setProperty('tone', tone)
            badge.style().unpolish(badge)
            badge.style().polish(badge)

    def _build_job_inspector(self, layout):
        """Place the result panel below the table with a resizable, collapsible body."""
        self.jobs_splitter = QSplitter(Qt.Orientation.Vertical)
        self.jobs_splitter.setObjectName('jobsSplitter')
        self.jobs_splitter.setChildrenCollapsible(False)
        self.jobs_splitter.setHandleWidth(6)
        self.jobs_splitter.addWidget(self.job_table)

        self._job_inspector_frame = QFrame()
        self._job_inspector_frame.setObjectName('jobsInspector')
        inspector = QVBoxLayout(self._job_inspector_frame)
        inspector.setContentsMargins(10, 3, 10, 7)
        inspector.setSpacing(3)
        self.job_inspector_toggle = MotionToolButton()
        self.job_inspector_toggle.setObjectName('jobsInspectorToggle')
        self.job_inspector_toggle.setText('Сведения о задании')
        self.job_inspector_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.job_inspector_toggle.setArrowType(Qt.ArrowType.DownArrow)
        self.job_inspector_toggle.setToolTip('Свернуть сведения')
        self.job_inspector_toggle.setCheckable(True)
        self.job_inspector_toggle.setChecked(True)
        self.job_inspector_toggle.toggled.connect(self._resize_job_inspector)
        inspector.addWidget(self.job_inspector_toggle, alignment=Qt.AlignmentFlag.AlignLeft)
        self.job_inspector = JobDetailsPanel(compact=True)
        self.job_inspector.technical_requested.connect(self.operator_technical_details)
        self.job_inspector.quick_action_requested.connect(self.handle_job_quick_action)
        inspector.addWidget(self.job_inspector, 1)

        self.jobs_splitter.addWidget(self._job_inspector_frame)
        self.jobs_splitter.setStretchFactor(0, 1)
        self.jobs_splitter.setStretchFactor(1, 1)
        self._job_inspector_frame.hide()
        layout.addWidget(self.jobs_splitter, 1)

        self._job_inspector_height = 0
        self._job_inspector_reading = False
        self._job_inspector_revision = None
        self._job_inspector_selection = None
        self._job_inspector_timer = QTimer(self.jobs_splitter)
        self._job_inspector_timer.setSingleShot(True)
        self._job_inspector_timer.timeout.connect(self._update_job_inspector)
        self.job_table.selectionModel().selectionChanged.connect(self._schedule_job_inspector)
        self.job_proxy.modelReset.connect(self._schedule_job_inspector)
        self.job_proxy.dataChanged.connect(self._schedule_job_inspector)

    def _resize_job_inspector(self, expanded):
        """Give collapsed space back to the table and restore the last open size."""
        self.job_inspector_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.job_inspector_toggle.setToolTip('Свернуть сведения' if expanded else 'Развернуть сведения')
        inspector_height = self.jobs_splitter.sizes()[1]
        if not expanded and inspector_height > 0:
            self._job_inspector_height = inspector_height
        self.job_inspector.setVisible(expanded)
        self.jobs_splitter.setStretchFactor(1, int(expanded))
        total = max(0, self.jobs_splitter.height() - self.jobs_splitter.handleWidth())
        diagnostic_visible = (
            self.job_inspector.diagnostic_panel.isVisible()
            or self.job_inspector.quick_actions_widget.isVisible()
            or self.job_inspector.verification_note.isVisible()
        )
        preferred = self._job_inspector_height or (236 if diagnostic_visible else max(164, min(225, total // 2)))
        # Reserve a full table row and its header even at the smallest window size.
        table_min = (self.job_table.horizontalHeader().height()
                     + self.job_table.verticalHeader().defaultSectionSize()
                     + self.job_table.horizontalScrollBar().sizeHint().height()
                     + 2 * self.job_table.frameWidth())
        target = min(preferred, max(0, total - table_min)) if expanded else 0
        self.jobs_splitter.setSizes([total - target, target])
        if expanded:
            rows = self.job_table.selectionModel().selectedRows()
            if rows:
                self.job_table.scrollTo(rows[0], QAbstractItemView.ScrollHint.EnsureVisible)

    def _schedule_job_inspector(self, *_):
        """Coalesce selection signals from resetting and restoring a queue snapshot."""
        self._job_inspector_timer.start()

    def _inspected_job(self):
        """Read the actual selected row even when Qt retains an unselected current cell."""
        rows = self.job_table.selectionModel().selectedRows()
        return self.job_proxy.record(rows[0]) if rows else {}

    def _update_job_inspector(self):
        """Read one selected attempt at a time and discard results for old selections."""
        row = self._inspected_job()
        identifier = row.get('job_id')
        if identifier != self._job_inspector_selection:
            self._job_inspector_selection = identifier
            self._job_inspector_revision = None
            self.job_inspector.set_detail(None)
        if not identifier:
            self._job_inspector_frame.hide()
            return
        if self._job_inspector_frame.isHidden():
            self._job_inspector_frame.show()
            self._resize_job_inspector(self.job_inspector_toggle.isChecked())
        revision = (identifier, row.get('seq'), row.get('state'), row.get('pending_resume'), row.get('counts'))
        if self._job_inspector_reading or revision == self._job_inspector_revision or self.tasks.closing:
            return
        self._job_inspector_reading = True
        self._job_inspector_revision = revision

        def finish(detail, error=None):
            self._job_inspector_reading = False
            if self._inspected_job().get('job_id') == identifier:
                was_expanded_extra = (
                    self.job_inspector.diagnostic_panel.isVisible()
                    or self.job_inspector.quick_actions_widget.isVisible()
                )
                self.job_inspector.set_detail(detail, message='Не удалось прочитать сведения о задании.')
                has_expanded_extra = (
                    self.job_inspector.diagnostic_panel.isVisible()
                    or self.job_inspector.quick_actions_widget.isVisible()
                )
                if has_expanded_extra and not was_expanded_extra:
                    self._resize_job_inspector(True)
                if error:
                    self.log(error)
            self._schedule_job_inspector()

        self._read_operator_details(row, finish, lambda error: finish(None, error))

    def change_jobs_tab(self,index):
        if not hasattr(self,'job_model'):return
        self.queue_history.blockSignals(True);self.queue_history.setChecked(bool(index));self.queue_history.blockSignals(False)
        self.job_table.history=bool(index);self.job_search.setPlaceholderText('Поиск в истории выгрузок' if index else 'Поиск проекта или машины в очереди')
        self.job_search.clear()
        self.queue_cards.show()
        self.update_operator_table()
        self.refresh_progress()

    def operator_command(self,work,message=None):
        if getattr(self,'_operator_command_pending',False):return
        self._operator_command_pending=True
        if message:self.statusBar().showMessage(message)
        def done(result):
            self._operator_command_pending=False
            if isinstance(result,list) and not result:
                self.queue_submission_status.setText('Этот проект уже ожидает или выполняется в очереди.');self.queue_submission_status.show()
            self.refresh_progress()
        def failed(error):
            self._operator_command_pending=False
            translations={'QUEUE_STILL_PAUSING':'Остановка текущего проекта ещё не завершена. Дождитесь безопасной паузы.',
              'NATIVE_CLEANUP_REVIEW_REQUIRED':'Не подтверждено завершение предыдущего процесса Siemens. Откройте диагностику задания.',
              'REORDER_WAITING_ONLY':'Состояние очереди изменилось. Переносить можно только ожидающие задания.',
              'CANNOT_REMOVE_EXECUTING_PROJECT':'Выполняемый проект удалять нельзя. Сначала дождитесь безопасной паузы.',
              'COORDINATOR_BUSY':'Координатор ещё завершает текущую операцию. Дождитесь паузы.'}
            text=next((v for k,v in translations.items() if k in error),str(error).splitlines()[-1])
            self.queue_submission_status.setText(text);self.queue_submission_status.show();self.log(error);self.refresh_progress()
        self.tasks.start(work,done,failed)

    def _apply_low_memory_policy(self, policy: str) -> None:
        """Persist low-RAM policy and sync the Settings selector when present."""
        from coordinator.settings import set_low_memory_policy
        try:
            set_low_memory_policy(self.workspace, policy)
        except (OSError, ValueError) as exc:
            self.log(f'Не удалось сохранить правило low_memory_policy: {exc}')
            return
        sync = getattr(self, '_sync_low_memory_policy_ui', None)
        if callable(sync):
            sync(policy)

    def _ask_low_memory_dialog(self, title: str, text: str, continue_label: str, cancel_label: str) -> bool | None:
        """Show a low-RAM warning dialog with a 'remember' checkbox; returns True/False/None."""
        self._last_low_memory_remember = False
        if os.environ.get('QT_QPA_PLATFORM') == 'offscreen':
            return None
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr(title))
        box.setText(tr(text))
        remember = QCheckBox(tr('Запомнить и больше не спрашивать'))
        box.setCheckBox(remember)
        continue_btn = box.addButton(tr(continue_label), QMessageBox.ButtonRole.AcceptRole)
        cancel_btn = box.addButton(tr(cancel_label), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (continue_btn, cancel_btn):
            return False
        self._last_low_memory_remember = remember.isChecked()
        return clicked is continue_btn

    def _confirm_low_memory_for_start(self, *, has_classic: bool = False) -> bool:
        """Warn when free RAM is below 1 GiB (or 1.5 GiB for Classic on >10 GiB hosts) before starting export."""
        from coordinator.settings import load_settings, set_allow_low_memory
        try:
            ws_settings = load_settings(self.workspace)
            policy = ws_settings.low_memory_policy
        except (OSError, ValueError):
            ws_settings = None
            policy = 'ask'
        if policy == 'continue':
            try:
                set_allow_low_memory(self.workspace, True)
            except (OSError, ValueError):
                pass
            self._low_memory_warned_live = True
            return True
        mem = _read_system_ram()
        if mem is None:
            return True
        avail, total = mem
        small_ram = 0 < total <= 10 * 1024 ** 3
        threshold = LOW_MEMORY_WARN_BYTES if (small_ram or not has_classic) else CLASSIC_LOW_MEMORY_BYTES
        if avail >= threshold:
            try:
                if ws_settings is not None and ws_settings.allow_low_memory:
                    set_allow_low_memory(self.workspace, False)
            except (OSError, ValueError):
                pass
            return True
        avail_mb = avail // (1024 ** 2)
        total_gb = total / (1024 ** 3)
        if policy == 'pause':
            if hasattr(self, 'queue_submission_status'):
                self.queue_submission_status.setText(
                    f'Запуск отменён по правилу при нехватке ОЗУ ({avail_mb} МБ из {total_gb:.1f} ГБ). '
                    'Поведение можно изменить в «Настройки и среда».'
                )
                self.queue_submission_status.show()
            return False
        if avail < LOW_MEMORY_WARN_BYTES:
            title = 'Недостаточно оперативной памяти'
            text = (
                f'Свободной оперативной памяти меньше 1 ГБ ({avail_mb} МБ из {total_gb:.1f} ГБ).\n\n'
                'Рекомендуется закрыть лишние приложения и освободить память перед запуском. '
                'Вы можете продолжить сейчас, однако выгрузка и работа системы могут существенно замедлиться.'
            )
        else:
            title = 'Недостаточно оперативной памяти для STEP 7 Classic'
            text = (
                f'Свободно {avail_mb} МБ ОЗУ из {total_gb:.1f} ГБ (для STEP 7 Classic рекомендуется не менее 1536 МБ).\n\n'
                'Рекомендуется закрыть лишние приложения и освободить память. '
                'Вы можете продолжить сейчас, однако выгрузка и работа системы могут замедлиться.'
            )
        choice = self._ask_low_memory_dialog(
            title, text,
            'Продолжить всё равно',
            'Отмена',
        )
        if choice is None:
            return True
        if getattr(self, '_last_low_memory_remember', False):
            self._apply_low_memory_policy('continue' if choice else 'pause')
        if choice:
            try:
                set_allow_low_memory(self.workspace, True)
            except (OSError, ValueError) as exc:
                self.log(f'Не удалось сохранить флаг allow_low_memory: {exc}')
            self._low_memory_warned_live = True
            return True
        if hasattr(self, 'queue_submission_status'):
            self.queue_submission_status.setText('Запуск отменён: освободите оперативную память и запустите очередь снова.')
            self.queue_submission_status.show()
        return False

    def _check_live_low_memory(self, live: bool) -> None:
        """Warn once during an active export if free physical RAM drops below 1 GiB."""
        if not live:
            self._low_memory_warned_live = False
            return
        if getattr(self, '_low_memory_warned_live', False):
            return
        mem = _read_system_ram()
        if mem is None or mem[0] >= LOW_MEMORY_WARN_BYTES:
            return
        self._low_memory_warned_live = True
        from coordinator.settings import load_settings, set_allow_low_memory
        try:
            policy = load_settings(self.workspace).low_memory_policy
        except (OSError, ValueError):
            policy = 'ask'
        avail_mb = mem[0] // (1024 ** 2)
        total_gb = mem[1] / (1024 ** 3)
        if policy == 'continue':
            try:
                set_allow_low_memory(self.workspace, True)
            except (OSError, ValueError):
                pass
            self.log(f'ОЗУ ниже 1 ГБ ({avail_mb} МБ из {total_gb:.1f} ГБ): продолжение без предупреждения по настройке.')
            return
        if policy == 'pause':
            self.log(f'ОЗУ ниже 1 ГБ ({avail_mb} МБ из {total_gb:.1f} ГБ): очередь приостановлена по настройке.')
            if self._progress_snapshot and self._progress_snapshot.get('managed'):
                self.pause_operator_queue()
            else:
                self.stop_live_export()
            return
        cont = self._ask_low_memory_dialog(
            'Низкий уровень оперативной памяти',
            f'Во время выгрузки объём свободной оперативной памяти снизился ниже 1 ГБ ({avail_mb} МБ из {total_gb:.1f} ГБ).\n\n'
            'Рекомендуется закрыть лишние приложения или приостановить очередь. '
            'Продолжение работы при нехватке памяти может привести к заметному замедлению системы.',
            'Продолжить всё равно',
            'Приостановить очередь',
        )
        if cont is None:
            return
        if getattr(self, '_last_low_memory_remember', False):
            self._apply_low_memory_policy('continue' if cont else 'pause')
        if cont:
            try:
                set_allow_low_memory(self.workspace, True)
            except (OSError, ValueError):
                pass
        else:
            if self._progress_snapshot and self._progress_snapshot.get('managed'):
                self.pause_operator_queue()
            else:
                self.stop_live_export()

    def start_operator_queue(self):
        rows = (self._operator_snapshot or {}).get('rows', ())
        pending_rows = [r for r in rows if r.get('state') not in TERMINAL or r.get('pending_resume')]
        real_pending = [r for r in pending_rows if r.get('execution_kind') not in ('SIMULATED', 'OFFLINE')
                        and r.get('classic_engine') != 'native_reader']
        if not pending_rows or real_pending:
            has_classic = any(r.get('source_format') == 'STEP7_CLASSIC' for r in real_pending)
            if not self._confirm_low_memory_for_start(has_classic=has_classic):
                return
        from factory_desktop.services.operator_jobs import start
        self.operator_command(lambda:start(self.workspace),'Запуск очереди…')
    def pause_operator_queue(self):
        from coordinator.managed_queue import pause
        self.operator_command(lambda:pause(self.workspace),'Остановка на безопасной границе…')
    def skip_operator_project(self):
        from coordinator.managed_queue import skip_current
        self.operator_command(lambda:skip_current(self.workspace),'Пропуск текущего проекта…')
    def repeat_operator_job(self):
        from coordinator.managed_queue import repeat
        row=self.job_proxy.record(self.job_table.currentIndex())
        if row.get('job_id'):self.operator_command(lambda:repeat(self.workspace,row['job_id']),'Добавление новой попытки…')
    def remove_operator_job(self):
        from coordinator.managed_queue import remove
        row=self.job_proxy.record(self.job_table.currentIndex())
        if row.get('job_id'):self.operator_command(lambda:remove(self.workspace,row['job_id']))
    def clear_operator_processed(self):
        from coordinator.managed_queue import clear_processed
        answer=QMessageBox.question(self,'Очистить обработанные','Убрать обработанные задания из очереди? История, выгрузки и диагностика сохранятся.',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,QMessageBox.StandardButton.Cancel)
        if answer==QMessageBox.StandardButton.Yes:self.operator_command(lambda:clear_processed(self.workspace))
    def reorder_operator_queue(self,identifiers):
        from coordinator.managed_queue import reorder
        self.operator_command(lambda:reorder(self.workspace,identifiers))
    def operator_context_menu(self,point):
        index=self.job_table.indexAt(point)
        if not index.isValid():return
        self.job_table.setCurrentIndex(index);self.update_operator_actions()
        menu=QMenu(self.job_table);menu.addAction('Результат',self.open_operator_details)
        if self.job_table.can_move_selected(-1):menu.addAction('Переместить выше (Alt+↑)',lambda:self.job_table.move_selected(-1))
        if self.job_table.can_move_selected(1):menu.addAction('Переместить ниже (Alt+↓)',lambda:self.job_table.move_selected(1))
        if self.job_repeat_button.isEnabled():menu.addAction('Повторить',self.repeat_operator_job)
        if self.job_remove_button.isEnabled() and not self.job_tabs.currentIndex():menu.addAction('Удалить из очереди',self.remove_operator_job)
        menu.addSeparator();menu.addAction('Техническая диагностика',self.queue_diagnostics);menu.exec(self.job_table.viewport().mapToGlobal(point))
    def update_operator_actions(self,*args):
        if not hasattr(self,'job_proxy'):return
        row=self.job_proxy.record(self.job_table.currentIndex())
        processed=row.get('state') in TERMINAL and not row.get('pending_resume') and not row.get('claimed')
        self.job_repeat_button.setVisible(processed);self.job_repeat_button.setEnabled(processed)
        in_queue=any(item['job_id']==row.get('job_id') for item in (self._operator_snapshot or {}).get('rows',()))
        control=(self._operator_snapshot or {}).get('control',{})
        mode=control.get('mode');current_id=control.get('current_job_id')
        paused_removable=(bool(row.get('pending_resume')) and mode=='paused' and not current_id
                          and (row.get('execution_kind')!='NATIVE' or bool(row.get('cleanup_proven'))))
        removable=(bool(row) and in_queue and not row.get('claimed')
                   and row.get('state') not in ACTIVE and row.get('job_id')!=current_id
                   and (not row.get('pending_resume') or paused_removable))
        self.job_remove_button.setVisible(removable);self.job_remove_button.setEnabled(removable)
        self.job_result_button.setEnabled(bool(row))
        self.job_result_button.setText('Результат' if processed else 'Сведения')
        self.job_diagnostic_button.setEnabled(bool(row) or bool((self._operator_snapshot or {}).get('control',{}).get('current_job_id')))

    def open_operator_diagnostic(self):
        row=self.job_proxy.record(self.job_table.currentIndex())
        identifier=row.get('job_id') or (self._operator_snapshot or {}).get('control',{}).get('current_job_id')
        if identifier:self.operator_technical_details(identifier)

    def open_operator_details(self,*args):
        """Open an independent result window for the activated row."""
        index = args[0] if args and isinstance(args[0], QModelIndex) else self.job_table.currentIndex()
        row = self.job_proxy.record(index)
        if not row.get('job_id'):return
        def ready(detail):
            dialog=JobDetailsDialog(self,detail);dialog.technical_requested.connect(self.operator_technical_details)
            dialog.quick_action_requested.connect(self.handle_job_quick_action)
            self._detail_dialogs.append(dialog)
            dialog.finished.connect(lambda _:self._detail_dialogs.remove(dialog) if dialog in self._detail_dialogs else None)
            dialog.show()
        self._read_operator_details(row, ready, self.log)

    def handle_job_quick_action(self, job_id, action):
        """Execute a contextual reliability quick-fix action from the job inspector or result window."""
        from PySide6.QtWidgets import QFileDialog
        from coordinator import managed_queue
        from coordinator.delivery import verify_job_delivery
        from .job_details import ProjectReliabilityDialog

        action_id = str((action or {}).get('id') or '')
        params = dict((action or {}).get('params') or {})
        detail = self.job_inspector.detail if (self.job_inspector.detail or {}).get('job_id') == job_id else None
        if detail is None:
            for dlg in self._detail_dialogs:
                if (dlg.detail or {}).get('job_id') == job_id:
                    detail = dlg.detail
                    break

        if action_id == 'verify_delivery_now':
            def _verify():
                verify_job_delivery(self.workspace, job_id)
                self._job_inspector_revision = None
                return 'SHA_VERIFIED'
            self.operator_command(_verify, tr('Проверка контрольных сумм SHA-256…'))
            return

        if action_id == 'check_environment':
            env_key = params.get('env')
            dispatch = {
                'classic': getattr(self, 'classic_readiness', None),
                'tia': getattr(self, 'tia_readiness', None),
                'starter': getattr(self, 'starter_readiness', None),
                'winccflex': getattr(self, 'winccflex_readiness', None),
            }.get(env_key)
            if callable(dispatch):
                dispatch()
            return

        if action_id == 'choose_scratch_retry':
            chosen = QFileDialog.getExistingDirectory(self, tr('Выберите временную папку'), str(self.workspace))
            if not chosen:
                return
            overrides = dict(params, scratch_directory=chosen)
            self.operator_command(lambda: managed_queue.repeat(self.workspace, job_id, overrides=overrides),
                                  tr('Сохранение временной папки и повтор задания…'))
            if hasattr(self, '_refresh_reliability_settings_ui'):
                self._refresh_reliability_settings_ui()
            return

        if action_id == 'project_settings':
            src_path = (detail or {}).get('source_path') or ''
            if not src_path:
                return
            dialog = ProjectReliabilityDialog(
                self, self.workspace,
                source_path=src_path,
                title=(detail or {}).get('title', ''),
                source_format=(detail or {}).get('source_format', ''),
                can_retry=bool(params.get('can_retry')),
            )
            if dialog.exec() == dialog.DialogCode.Accepted:
                self._job_inspector_revision = None
                if hasattr(self, '_refresh_reliability_settings_ui'):
                    self._refresh_reliability_settings_ui()
                if dialog.result_action == 'save_and_retry':
                    self.operator_command(lambda: managed_queue.repeat(self.workspace, job_id),
                                          tr('Настройки сохранены · добавление новой попытки…'))
                else:
                    self._schedule_job_inspector()
            return

        if action_id in ('increase_timeout_retry', 'retry_stage_recovery', 'switch_classic_com_retry',
                         'switch_tia_compact_retry', 'allow_low_ram_retry', 'refresh_source_retry'):
            def _do_retry():
                result = managed_queue.repeat(self.workspace, job_id, overrides=params)
                self._job_inspector_revision = None
                return result
            self.operator_command(_do_retry, tr('Применение параметров и добавление новой попытки…'))
            if hasattr(self, '_refresh_reliability_settings_ui'):
                self._refresh_reliability_settings_ui()
            return

    def _read_operator_details(self, row, ready, failed):
        """Read and verify a job description in the background for either presenter."""
        from factory_desktop.services.job_details import describe_job

        identifier = row['job_id']
        counts = row.get('counts')
        self.tasks.start(lambda: describe_job(self.workspace, identifier, counts=counts), ready, failed)

    def operator_technical_details(self,identifier):
        """Open the diagnostic dialog for ``identifier`` with on-demand ZIP export.

        Reads the job description in a background worker first; building the
        diagnostic ZIP runs only when the operator clicks the archive button and
        guards against duplicate clicks or updates after the dialog closes.
        """
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        from factory_desktop.ui.details import show_job_diagnostic
        from coordinator.diagnostics import build_diagnostic
        from coordinator.files import within

        def ready(detail):
            dialog, archive = show_job_diagnostic(self, detail)
            closed = []
            dialog.finished.connect(closed.append)
            archive_path = None

            def archived(path):
                nonlocal archive_path
                if not closed:
                    archive_path = path
                    archive.setText('Открыть диагностический архив ZIP')
                    archive.setEnabled(True)

            def failed(error):
                self.log(error)
                if not closed:
                    archive.setText('Архив не создан. Повторить')
                    archive.setEnabled(True)

            def create():
                output = within(self.workspace, f'logs/jobs/diagnostic_{identifier}.zip')
                return build_diagnostic(identifier, self.workspace, output)

            def archive_clicked():
                if archive_path is not None:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(str(archive_path)))
                    return
                archive.setText('Подготовка диагностического архива…')
                archive.setEnabled(False)
                self.tasks.start(create, archived, failed)

            archive.clicked.connect(archive_clicked)

        self._read_operator_details({'job_id': identifier}, ready, self.log)

    def _refresh_operator_progress(self):
        """Refresh history on entry or when a managed attempt first reaches a terminal state."""
        from factory_desktop.services.operator_jobs import read

        previous = self._operator_snapshot
        read_history = self.job_tabs.currentIndex() == 1 or previous is None
        finished = {row['job_id'] for row in (previous or {}).get('rows', ()) if row['state'] in TERMINAL}
        workspace = self.workspace

        def observe():
            snapshot, progress, history = read(workspace, include_history=read_history)
            if read_history:
                return snapshot, progress, history
            if any(row['state'] in TERMINAL and row['job_id'] not in finished for row in snapshot['rows']):
                return read(workspace, include_history=True)
            # A queue-only read keeps the last history rows and their tab count.
            return snapshot, progress, None

        self.progress_loading = True
        self.tasks.start(observe, self.apply_operator_progress, self.progress_failed)

    def apply_operator_progress(self,result):
        snapshot,progress,history=result;self.progress_loading=False
        self._operator_snapshot=snapshot
        if history is not None:
            self._operator_history=history
        self._progress_snapshot=progress;self._progress_observed=__import__('time').monotonic()
        self.live_jobs=snapshot['rows'];self.local_jobs=[]
        self.update_operator_table()
        self.watch_worker_attempt(progress.get('current'))
        self.render_progress(progress)
        self.render_operator_controls(progress)
        if self._observe_raw_history(snapshot['rows']) and self.automatic_reads and not self.loading:
            self.refresh(only_sources=[])

    def render_operator_progress(self,progress):
        from coordinator.progress import clock
        from factory_desktop.services.job_metrics import counts_from_status
        import time
        snap=progress['operator'];control=snap['control'];mode=control['mode']
        rows=snap['rows'];done=progress['done'];total=len(rows)
        self.overall_progress_title.setText('Прогресс очереди')
        self.overall_progress_bar.setRange(0,100);self.overall_progress_bar.show_progress(int(progress['percent']))
        self.overall_progress_bar.setFormat(f'Обработано {done} / {total} проектов · %p%' if total else 'Очередь пуста')
        self.overall_progress_summary.setText(f'{done} из {total} обработано · {int(progress["percent"])}%')
        self.overall_progress_bar.set_segments(rows,control.get('current_job_id'))
        results=[queue_outcome(row) for row in rows if not row.get('pending_resume') and row['state'] in TERMINAL]
        summary = (f'Успешно: {results.count("success")} · частично: {results.count("partial")} · '
                   f'ошибок: {results.count("error")} · пропущено: {results.count("skipped")} · '
                   f'остановлено: {results.count("cancelled")}')
        self.overall_progress_details.setText(summary)
        self.overall_progress_details.setToolTip(summary)
        self.overall_progress_bar.setToolTip(summary)
        current=progress.get('current')
        identifier=control.get('current_job_id')
        row=next((r for r in rows if r['job_id']==identifier),None)
        live=bool(mode in ('running','pausing') and row and current and current['job_id']==identifier)
        self._export_running=live
        self._check_live_low_memory(live and row.get('classic_engine') != 'native_reader')
        self.current_dot.set_live(live)
        show_current_details = live or mode == 'paused'
        self.current_object.setVisible(show_current_details)
        self.progress_details.setVisible(show_current_details)
        self.progress_bar.setVisible(show_current_details)
        if not live:
            self._export_stage=''
            self._export_object=''
            self._export_volume=''
            self.progress_title.setText('Текущий проект · '+('пауза' if mode=='paused' else 'ожидание'))
            self.progress_bar.setRange(0,100);self.progress_bar.show_progress(0)
            self.progress_bar.setFormat('Очередь приостановлена' if mode=='paused' else 'Нет выполняемого проекта')
            self.progress_details.setText('Незавершённый шаг продолжится после запуска очереди.' if mode=='paused' else 'Выбор строки открывает сведения; текущий прогресс от него не зависит.')
            self.progress_details.set_display_text('Нет текущих счётчиков')
            self.current_elapsed.setText('Прошло: —');self.current_stage.setText('Очередь приостановлена' if mode=='paused' else 'Выгрузка не выполняется')
            self.current_object.setText('Незавершённый шаг продолжится после запуска очереди.' if mode=='paused' else 'Нет выполняемого проекта')
            self._export_status='Очередь приостановлена' if mode=='paused' else 'Выгрузка не выполняется'
            self._render_bottom_status();return
        pause=progress.get('queue_pause_message')
        raw_stage=pause or current.get('worker_status') or current['phase_label']
        stage=raw_stage if human_object(raw_stage)==raw_stage else current['phase_label']
        if human_object(stage)!=stage:stage='Работа с объектами проекта'
        self._export_stage=stage
        executing=row['state'] in ACTIVE and not pause
        self.current_dot.set_live(executing)
        object_name=(row.get('details') or {}).get('current_object_name') or current.get('worker_block') or current.get('current_object')
        program=current.get('worker_program') or current.get('current_program')
        raw_location=' · '.join(str(v) for v in (program,(row.get('details') or {}).get('current_object_path') or object_name) if v)
        clean_program = program if program and human_object(program) == program else ''
        clean_object = human_object(object_name) if object_name else ''
        location=' · '.join(str(v) for v in (clean_program, clean_object) if v) or 'Объект ещё не указан'
        self.progress_title.setText(row['name']+' · '+environment(row))
        counts=counts_from_status(row,current.get('worker_block_summary'))
        fmt=lambda n:'—' if n is None else str(n)
        unit = counts.get('unit') or current.get('unit') or 'объектов'
        is_tia = row.get('source_format') == 'TIA_PORTAL' or bool((row.get('details') or {}).get('tia_native_run'))
        if counts['total'] and counts['remaining'] is not None:
            processed=max(0,min(counts['total'],counts['total']-counts['remaining']));maximum=counts['total']
        elif not is_tia and current.get('total') and current.get('processed') is not None:
            processed=max(0,min(current['total'],current['processed']));maximum=current['total']
        else:
            processed=maximum=None
        observed_done = counts['success'] if counts.get('success') is not None else current.get('processed')
        pct = int(round(100 * processed / maximum)) if maximum else None
        if total and maximum and executing:
            weighted_pct = int(round(100 * (done + processed / maximum) / total))
            self.overall_progress_bar.show_progress(weighted_pct)
            self.overall_progress_summary.setText(f'{done} из {total} обработано · {weighted_pct}%')
        target_max = (maximum or 0) if executing else (maximum or 100)
        if self.progress_bar.minimum() != 0 or self.progress_bar.maximum() != target_max:
            self.progress_bar.setRange(0, target_max)
        if not executing and not maximum:
            self.progress_bar.show_progress(0)
        if maximum:
            self.progress_bar.show_progress(processed)
        self.progress_bar.setFormat(f'{processed} / {maximum} {unit} · {pct}%' if maximum else 'Объём этапа неизвестен')
        elapsed=current.get('elapsed_seconds')
        if elapsed is not None and not current['finished']:elapsed+=int(time.monotonic()-self._progress_observed)
        self.current_elapsed.setText('Прошло: '+clock(elapsed));self.current_stage.setText(stage)
        self.current_stage.setToolTip(raw_stage)
        current_label = f'Сейчас: {location}' if clean_program or clean_object else location
        self.current_object.setText(current_label);self.current_object.setToolTip(raw_location or location)
        if maximum:
            volume_short = f'{processed} / {maximum} {unit} ({pct}%)'
            counter_line = (
                f'Выгружено {processed} из {maximum} {unit} ({pct}%) · '
                f'успешно: {fmt(counts["success"])} · ошибок: {fmt(counts["errors"])} · '
                f'осталось: {fmt(counts["remaining"])}'
            )
        elif observed_done is not None:
            volume_short = f'выгружено {observed_done} {unit}'
            counter_line = (
                f'Выгружено: {observed_done} {unit} (общий объём уточняется) · '
                f'ошибок: {fmt(counts["errors"])} · пропущено: {fmt(counts["skipped"])}'
            )
        else:
            volume_short = ''
            counter_line = (
                f'Всего: {fmt(counts["total"])} · успешно: {fmt(counts["success"])} · '
                f'ошибок: {fmt(counts["errors"])} · пропущено: {fmt(counts["skipped"])} · '
                f'осталось: {fmt(counts["remaining"])}'
            )
        lines=[stage,location,f'Прошло: {clock(elapsed)}',counter_line]
        eta=(current.get('worker_block_summary') or {}).get('eta_seconds')
        lines[-1]+=' · до конца AWL ≈ '+clock(eta) if eta is not None else ''
        if pause:lines.insert(0,pause)
        self.progress_details.setText('\n'.join(lines))
        self.progress_details.set_display_text(lines[-1])
        self.progress_details.setToolTip('\n'.join(lines)+'\n'+raw_location)
        self.progress_bar.setToolTip(TIPS['queue_total'])
        self._export_object = location if (clean_program or clean_object) and location != 'Объект проекта' else ''
        self._export_volume = volume_short
        self._export_status=row['name']+' | '+(pause or stage)+' · '+location+'\n'+lines[-1]
        self._render_bottom_status()

    def update_operator_table(self):
        from PySide6.QtCore import QItemSelectionModel
        snap=self._operator_snapshot
        if not snap:return
        self.job_tabs.setTabText(0, f"Очередь ({len(snap['rows'])})")
        self.job_tabs.setTabText(1, f'История ({len(self._operator_history)})')
        control=snap['control'];history=bool(self.job_tabs.currentIndex())
        self.job_table.transition_active(control.get('current_job_id'))
        source=self._operator_history if history else snap['rows']
        pause=(self._progress_snapshot or {}).get('queue_pause_message','')
        rows=[display_row(dict(row,claimed=row['job_id']==control['current_job_id']),control['mode'],control['current_job_id'],pause) for row in source]
        if rows!=self.job_model.rows:
            if not self.job_model.replace_or_update(rows):
                selected=self.job_proxy.record(self.job_table.currentIndex());identifier=selected.get('entry_id') or selected.get('job_id')
                vertical=self.job_table.verticalScrollBar();horizontal=self.job_table.horizontalScrollBar();v,h=vertical.value(),horizontal.value()
                for n,row in enumerate(rows):
                    if identifier and (row.get('entry_id') or row['job_id'])==identifier:
                        index=self.job_proxy.mapFromSource(self.job_model.index(n,0));self.job_table.setCurrentIndex(index)
                        self.job_table.selectionModel().select(index,QItemSelectionModel.SelectionFlag.ClearAndSelect|QItemSelectionModel.SelectionFlag.Rows);break
                self.job_table.doItemsLayout();vertical.setValue(v);horizontal.setValue(h)
        self.jobs_count_label.setText(('История' if history else 'Заданий')+' · '+str(len(rows)))
        self.update_operator_actions()

    def render_operator_controls(self,progress):
        from coordinator.progress import clock
        control=self._operator_snapshot['control'];mode=control['mode'];rows=self._operator_snapshot['rows'];history=bool(self.job_tabs.currentIndex())
        running=mode in ('running','pausing');pending=any(r['state']=='QUEUED' or r['pending_resume'] for r in rows)
        self.queue_start_button.setVisible(not running);self.queue_start_button.setEnabled(pending)
        self.queue_start_button.setText('Продолжить очередь' if mode=='paused' else 'Запустить очередь')
        self.queue_pause_button.setVisible(running);self.queue_pause_button.setEnabled(mode=='running')
        self.queue_pause_button.setText('Приостанавливается…' if mode=='pausing' else 'Приостановить очередь')
        self.queue_skip_button.setVisible(bool(control['current_job_id']) and mode=='running')
        self.queue_clear_button.setVisible(not history)
        self.queue_clear_button.setEnabled(any(r['state'] in TERMINAL and not r['pending_resume'] and r['job_id']!=control['current_job_id'] for r in rows))
        self.stop_live_button.setText('Приостановить очередь');self.stop_live_button.setVisible(running and self.pages.currentIndex()!=3);self.stop_live_button.setEnabled(mode=='running')
        self.live_job_link.hide()
        self.queue_summary.setVisible(not history and not running and bool(rows))
        if mode=='paused':
            text='Очередь приостановлена. Нажмите «Продолжить очередь», чтобы возобновить работу.'
            if control.get('error')=='NATIVE_CLEANUP_REVIEW_REQUIRED':text+=' Необходимо подтвердить завершение предыдущего процесса Siemens в диагностике.'
        elif control.get('finished_utc') and not pending:
            from datetime import datetime
            try:duration=clock((datetime.fromisoformat(control['finished_utc'])-datetime.fromisoformat(control['started_utc'])).total_seconds())
            except (TypeError,ValueError):duration='—'
            counts={key:sum(display_row(r)['status_secondary']==label for r in rows) for key,label in [('success','Успешно'),('partial','Частично'),('error','Ошибка'),('skipped','Пропущен'),('cancelled','Остановлен')]}
            text=f'Очередь обработана. Успешно: {counts["success"]} · частично: {counts["partial"]} · ошибок: {counts["error"]} · пропущено: {counts["skipped"]} · остановлено: {counts["cancelled"]} · время: {duration}'
        else:text='Проекты добавлены. Нажмите «Запустить очередь».'
        self.queue_summary.setText(text)
        complete=bool(rows) and bool(control.get('finished_utc')) and not pending and mode=='idle'
        self.queue_completion_panel.setVisible(complete)
        if complete:
            self.queue_summary.hide()
            self._queue_result_counts=counts
            self.overall_progress_title.setText('Очередь обработана')
            self.overall_progress_summary.setText(f'{sum(counts.values())} из {len(rows)} проектов · {duration}')
            for key,label in self.queue_result_labels.items():
                caption={'success':'Успешно','partial':'Частично','error':'Ошибка','skipped':'Пропущено','cancelled':'Остановлено'}[key]
                label.setText(f'{caption} — {counts[key]}');label.setVisible(key in ('success','partial','error') or counts[key]>0)
            self.overall_progress_details.hide()
        else:self.overall_progress_details.show()
        if not running:
            self._export_status='Очередь приостановлена' if mode=='paused' else 'Выгрузка не выполняется'
            self._export_running=False;self._render_bottom_status()
        elif mode=='pausing':
            self._export_status+=' · Запрошена безопасная пауза';self._render_bottom_status()

    def jump_to_current_job(self):
        self.show_page(3);self.job_tabs.setCurrentIndex(0)
        self.update_operator_table()
        current=(self._operator_snapshot or {}).get('control',{}).get('current_job_id')
        if not current:return
        for n,row in enumerate(self.job_model.rows):
            if row['job_id']==current:
                index=self.job_proxy.mapFromSource(self.job_model.index(n,0))
                if not index.isValid():self.job_search.clear();index=self.job_proxy.mapFromSource(self.job_model.index(n,0))
                self.job_table.scrollTo(index,QAbstractItemView.ScrollHint.PositionAtCenter)
                self.job_table.setFocus()
                self.job_table.highlight_current(current)
                break
    def clear_job_focus(self):
        self.job_table.clear_focus_highlight()
