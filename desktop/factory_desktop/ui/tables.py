"""Qt model/view tables. Records are immutable across an atomic snapshot swap."""
import re
from PySide6.QtCore import QAbstractTableModel, QSortFilterProxyModel, QModelIndex, Qt
from PySide6.QtGui import QColor

from factory_desktop.i18n import tr

RECORD_ROLE = Qt.ItemDataRole.UserRole + 1
SORT_ROLE = Qt.ItemDataRole.UserRole + 2

def natural_key(value):
    return tuple((0, int(part)) if part.isdigit() else (1, part.casefold())
                 for part in re.split(r'(\d+)', str(value or '')) if part)

def display(value):
    if value is None or value == '': return '—'
    if isinstance(value, bool): return tr('Да') if value else tr('Нет')
    if isinstance(value, (dict,list,tuple)): return str(value)
    return str(value)

class RecordModel(QAbstractTableModel):
    def __init__(self, columns, rows=None, parent=None):
        super().__init__(parent); self.columns=columns; self.rows=rows or []; self.header_tips={}
    def rowCount(self, parent=QModelIndex()): return 0 if parent.isValid() else len(self.rows)
    def columnCount(self, parent=QModelIndex()): return len(self.columns)
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows): return None
        row=self.rows[index.row()]; key=self.columns[index.column()][1]; value=row.get(key,'')
        if role==RECORD_ROLE: return row
        if role==SORT_ROLE: return value
        if role==Qt.ItemDataRole.DisplayRole: return display(value)
        if role==Qt.ItemDataRole.ToolTipRole:
            tip = row.get('_tooltips', {}).get(key)
            return tr(tip) if isinstance(tip, str) else display(value)
        if role==Qt.ItemDataRole.ForegroundRole and key in ('status','trust','verification','identity_status'):
            text=str(value).lower()
            if any(s in text for s in ('corrupt','mismatch','error','failed','quarantine','blocked')): return QColor('#e69778')
            if text in ('verified_match','reviewed','verified'): return QColor('#42bfa8')
        return None
    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role==Qt.ItemDataRole.ToolTipRole and orientation==Qt.Orientation.Horizontal:
            tip = self.header_tips.get(self.columns[section][1])
            return tr(tip) if isinstance(tip, str) else tip
        if role==Qt.ItemDataRole.DisplayRole:
            return tr(self.columns[section][0]) if orientation==Qt.Orientation.Horizontal else section+1
        return None
    def replace(self, rows):
        self.beginResetModel(); self.rows=rows; self.endResetModel()

class FilterProxy(QSortFilterProxyModel):
    def __init__(self,parent=None):
        super().__init__(parent); self.query=''; self.filters={}; self.setDynamicSortFilter(True)
    def set_query(self,text):
        self.beginFilterChange(); self.query=text.casefold().strip(); self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
    def set_filters(self,filters):
        self.beginFilterChange(); self.filters=filters; self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
    def record(self,index):
        return self.sourceModel().data(self.mapToSource(index),RECORD_ROLE) if index.isValid() else {}
    def filterAcceptsRow(self,row,parent):
        record=self.sourceModel().data(self.sourceModel().index(row,0,parent),RECORD_ROLE)
        if self.query and self.query not in ' '.join(str(v) for k,v in record.items() if k not in ('metadata','evidence','_search')).casefold(): return False
        for key,value in self.filters.items():
            if not value or value in ('Все','Все проекты','Все версии','Все форматы','Все состояния','Все машины'): continue
            if key=='has_raw':
                present=bool(record.get('raw_count',0))
                if present != (value=='Есть'): return False
            elif str(record.get(key,'')) != str(value): return False
        return True
    def lessThan(self,left,right):
        a=self.sourceModel().data(left,SORT_ROLE); b=self.sourceModel().data(right,SORT_ROLE)
        if isinstance(a,(int,float)) and isinstance(b,(int,float)): return a<b
        return natural_key(a)<natural_key(b)

