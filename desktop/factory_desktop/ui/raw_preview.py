"""Read-only engineering cards, tables, and bounded Classic source previews."""
from __future__ import annotations

import csv
import io
import json
import re
from html import escape
from itertools import accumulate
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QPointF, QRect, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush, QShortcut, QKeySequence, QColor, QFont, QFontDatabase, QFontMetrics, QPainter, QPalette, QPen,
    QSyntaxHighlighter, QTextCharFormat, QTextCursor, QTextFormat,
)
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QHBoxLayout, QHeaderView, QLineEdit, QMenu, QPushButton, QAbstractItemView, QFormLayout, QFrame, QGraphicsScene, QGraphicsView, QLabel,
    QGridLayout, QPlainTextEdit, QScrollArea, QSizePolicy, QStackedLayout, QTabBar, QTableView, QTextEdit, QVBoxLayout, QWidget, QLayout,
)

from factory_desktop.i18n import tr
from factory_desktop.services.preview import preview_raw,MAX_SELECTED_BYTES
from factory_desktop.services.raw_artifacts import block_title
from .motion import MotionButton
from .raw_network import draw_network, network_facts
from .tables import natural_key
from .table_query import row_matches_query
from .theme import palette as _theme_palette
from .ui_kit import KitIcon

_MAX_TABLE_COLUMNS = 64
_MAX_SOURCE_LINES = 5000
_WIDE_TABLE_COLUMNS = {
    'comment', 'комментарий', 'description', 'описание', 'sourceline', 'строка awl',
    'текст аварии', 'текст', 'тексты', 'подписи', 'события', 'привязанные теги', 'сообщение',
}
_KIND_LABELS = {
    'controller': 'Контроллер', 'drive': 'Привод', 'network': 'Промышленная сеть',
    'program': 'Программа PLC', 'table': 'Инженерная таблица',
    'block': 'Блок PLC', 'block_unavailable': 'Блок PLC',
    'project': 'Проект', 'machine': 'Машина', 'station': 'Станция',
    'hardware': 'Оборудование', 'networks': 'Промышленные сети', 'programs': 'Программы PLC',
    'tia_section': 'Раздел TIA', 'tia_group': 'Группа TIA',
}
_TECHNICAL_FIELDS = {'Файл выгрузки', 'Путь', 'Путь в проекте', 'ID объекта', 'Домен',
                     'Источник', 'Формат', 'SHA-256'}
_MEDIA_FORMATS = {'application/json': 'JSON', 'text/csv': 'CSV', 'text/tab-separated-values': 'TSV'}
_TIA_INVENTORY = {
    'VERIFIED': ('Подтверждена', 'В проверенной описи TIA Portal для объекта не указан файл выгрузки.'),
    'UNAVAILABLE': ('Отсутствует', 'В выгрузке отсутствует опись TIA Portal для сопоставления объекта с файлом.'),
    'UNSUPPORTED': ('Формат не поддерживается', 'Формат описи TIA Portal не позволяет сопоставить объект с файлом.'),
}


def _read_table(text, delimiter, truncated):
    if truncated and not text.endswith(('\n', '\r')):
        text = text[:max(text.rfind('\n'), text.rfind('\r')) + 1]
    if not delimiter:
        first_line = text.partition('\n')[0].partition('\r')[0]
        candidates = (',', ';', '\t')
        delimiter = max(candidates, key=lambda choice: len(next(csv.reader([first_line], delimiter=choice))))
    reader = csv.reader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True)
    columns = next(reader, [])
    rows = []
    width = len(columns)
    limited = False
    try:
        for row in reader:
            if row:
                rows.append(row[:_MAX_TABLE_COLUMNS])
                width = max(width, len(row))
    except csv.Error:
        # The byte cap may split a quoted field spanning multiple physical lines.
        if not truncated:
            raise
    limited |= width > _MAX_TABLE_COLUMNS
    width = min(width, _MAX_TABLE_COLUMNS)
    columns = (columns + [''] * width)[:width]
    columns = [label or str(index) for index, label in enumerate(columns, 1)]
    return columns, rows, limited


def prepare_artifact(raw, *, workspace=None, siblings=()):
    """Read and format a selected RAW member on the caller's worker thread."""
    result = preview_raw(raw, limit=MAX_SELECTED_BYTES, workspace=workspace, expanded=True)
    file_format = Path(result['path']).suffix.lstrip('.').upper()
    result['format'] = file_format
    if result.get('error') or result['binary']:
        return result
    if not file_format:
        metadata = raw.get('metadata') if isinstance(raw.get('metadata'), dict) else {}
        reference = metadata.get('raw_reference') if isinstance(metadata.get('raw_reference'), dict) else {}
        media = str(raw.get('media_type') or metadata.get('media_type') or reference.get('media_type') or '')
        file_format = _MEDIA_FORMATS.get(media.split(';', 1)[0].strip().lower(), '')
        result['format'] = file_format
    if file_format in {'CSV', 'TSV'}:
        try:
            columns, rows, limited = _read_table(result['text'], '\t' if file_format == 'TSV' else None,
                                                 result['truncated'])
        except csv.Error as exc:
            result['error'] = f'Не удалось прочитать таблицу · {exc}'
        else:
            metadata = raw.get('metadata') if isinstance(raw.get('metadata'), dict) else {}
            if metadata.get('winccflex_member'):
                from factory_desktop.services.winccflex_raw import format_winccflex_csv
                columns, rows, hidden = format_winccflex_csv(metadata['winccflex_member'], columns, rows)
                if hidden:
                    result['hidden_columns'] = hidden
            result.update(columns=columns, rows=rows, display_limited=limited)
        result['text'] = ''
    elif file_format in {'AWL', 'STL'}:
        from factory_desktop.services.awl.preview import prepare_diagrams
        prepare_diagrams(result, raw, siblings, workspace)
    elif file_format=='JSON' and (raw.get('metadata') or {}).get('index_library_root'):
        try:
            if result['truncated']:raise ValueError('Для структурированного просмотра нужен целый файл до 64 МиБ.')
            document=json.loads(result['text']);pending=[('',document)];rows=[]
            while pending and len(rows)<50000:
                path,value=pending.pop()
                if isinstance(value,dict) and value:
                    pending.extend((path+'/'+str(key),child) for key,child in reversed(list(value.items())))
                elif isinstance(value,list) and value:
                    pending.extend((path+f' / {index+1}',child) for index,child in reversed(list(enumerate(value))))
                else:rows.append([path or 'Значение','Нет' if value is None else 'Да' if value is True else 'Нет' if value is False else str(value)])
            result.update(format='Инженерные данные',columns=['Параметр / раздел','Значение'],rows=rows,display_limited=bool(pending),text='')
        except (ValueError,TypeError) as error:result.update(error='Не удалось построить карточку данных: '+str(error),text='')
    if file_format == 'JSON' and result.get('text') and not result.get('columns'):
        metadata=raw.get('metadata') or {}
        if metadata.get('winccflex_member') and not result.get('truncated'):
            from factory_desktop.services.winccflex_raw import parse_winccflex_json
            result['smart'] = parse_winccflex_json(result['text'], metadata['winccflex_member'], metadata)
            try:
                if len(result['text']) <= 2 * 1024 * 1024:
                    result['text'] = json.dumps(json.loads(result['text'].lstrip('\ufeff')),
                                                ensure_ascii=False, indent=2, sort_keys=True)
            except (ValueError, TypeError):
                pass
        elif metadata.get('tia_inventory_status') in ('VERIFIED','UNAVAILABLE','UNSUPPORTED') and not result.get('truncated'):
            from factory_desktop.services.tia_smart import parse_json_document
            result['smart']=parse_json_document(result['text'],metadata.get('tia_native_type',''))
    if file_format in {'XML','AML'} and result.get('text'):
        metadata=raw.get('metadata') or {}
        if metadata.get('tia_inventory_status') in ('VERIFIED','UNAVAILABLE','UNSUPPORTED') and not result.get('truncated'):
            from factory_desktop.services.tia_smart import parse_document
            result['smart']=parse_document(result['text'],metadata.get('tia_native_type',''))
        elif metadata.get('tia_inventory_status') in ('VERIFIED','UNAVAILABLE','UNSUPPORTED') and result.get('truncated'):
            result['smart']={'fields':[],'children':[],'message':'XML слишком велик для структурированного просмотра; исходный текст остаётся доступен.'}
    if result.get('text'):
        from factory_desktop.services.text_pages import text_pages
        result['source_pages']=text_pages(result['text'])
    return result


def check_artifact_hash(project, raw, *, workspace):
    """Return pill tone, caption and details from the existing RAW verifiers.

    Run on a worker. Receipt-backed files use the digest authenticated by
    their own reader, including binary artifacts that cannot be previewed.
    """
    from factory_desktop.services.verification import stream_sha256, verify

    metadata = raw.get('metadata') or {}
    if metadata.get('index_library_root'):
        from factory_desktop.services.index_sources import verify_source_record
        member = verify_source_record(raw, workspace)
    elif metadata.get('legacy_library_root'):
        from factory_desktop.services.pack_workspace import verify_legacy_member
        member = verify_legacy_member(raw, workspace)
    elif metadata.get('pack_library_root'):
        from factory_desktop.services.pack_payloads import verify_portable_member
        member = verify_portable_member(raw)
    elif metadata.get('classic_receipt_job_id'):
        from factory_desktop.services.classic_history import verify_preview_member
        member = verify_preview_member(workspace, raw)
    elif metadata.get('tia_job_id'):
        from factory_desktop.services.tia_raw import verify_preview_member
        member = verify_preview_member(workspace, raw)
    else:
        result = verify(project, raw, hash_raw=True)
        digest_check = next((check for check in result['checks'] if check['name'] == 'raw_sha256'), {})
        if result['facts'].get('raw_sha256_checked'):
            if digest_check.get('status') == 'PASS':
                return 'ready', 'SHA-256 OK', result
            if digest_check.get('actual'):
                return 'error', 'SHA-256 не совпал', result
            if digest_check and not digest_check.get('expected'):
                return 'partial', 'Нет SHA-256', result
        return 'error', 'Ошибка SHA-256', result

    path, expected, size = member
    if Path(path).stat().st_size != size or stream_sha256(path) != expected:
        return 'error', 'SHA-256 не совпал', 'Размер или SHA-256 файла отличается от сохранённой описи.'
    return 'ready', 'SHA-256 OK', 'SHA-256 совпадает с сохранённой описью.'


class _MovableTableHeader(QHeaderView):
    """Horizontal header with readable drag grips and a live column drop-target bar."""

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self._hover_logical = -1
        self._press_pos = None
        self._press_logical = -1
        self._dragging = False
        self._drag_insert_x = None
        self._drag_changed = False
        self.setToolTip('Перетащите заголовок для изменения порядка столбцов · ПКМ — настройка столбцов')

    def _colors(self):
        return _theme_palette(getattr(self.window(), 'theme', 'dark'))

    def _near_resize_edge(self, x):
        for visual in range(self.count()):
            logical = self.logicalIndex(visual)
            if logical < 0 or self.isSectionHidden(logical):
                continue
            left = self.sectionViewportPosition(logical)
            right = left + self.sectionSize(logical)
            if abs(x - right) <= 5 or (visual > 0 and abs(x - left) <= 5):
                return True
        return False

    def _compute_drop_slot(self, x):
        visible = [
            self.logicalIndex(v) for v in range(self.count())
            if self.logicalIndex(v) >= 0 and not self.isSectionHidden(self.logicalIndex(v))
        ]
        if not visible or self._press_logical not in visible:
            return None, False
        src_pos = visible.index(self._press_logical)
        slot_idx = len(visible)
        insert_x = self.sectionViewportPosition(visible[-1]) + self.sectionSize(visible[-1])
        for pos_idx, logical in enumerate(visible):
            left = self.sectionViewportPosition(logical)
            width = self.sectionSize(logical)
            if x < left + width / 2.0:
                slot_idx = pos_idx
                insert_x = left
                break
        changed = slot_idx not in (src_pos, src_pos + 1)
        clamped_x = max(2, min(max(2, self.viewport().width() - 3), int(insert_x)))
        return clamped_x, changed

    def _notify_table(self):
        parent = self.parentWidget()
        if isinstance(parent, QTableView) and parent.viewport() is not None:
            parent.viewport().update()

    def _clear_drag(self):
        had = self._dragging or self._drag_insert_x is not None or self._press_logical >= 0
        self._press_pos = None
        self._press_logical = -1
        self._dragging = False
        self._drag_insert_x = None
        self._drag_changed = False
        if had:
            self.viewport().update()
            self._notify_table()

    def paintSection(self, painter, rect, logicalIndex):
        super().paintSection(painter, rect, logicalIndex)
        if not self.sectionsMovable() or self.count() <= 1 or rect.width() < 26:
            return
        colors = self._colors()
        dragging_self = self._dragging and self._press_logical == logicalIndex
        hovered = self._hover_logical == logicalIndex
        emphasized = dragging_self or hovered
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if dragging_self:
            tint = QColor(colors['accent'])
            tint.setAlphaF(0.16)
            painter.fillRect(rect, tint)
        grip_box = QRectF(rect.x() + 5.0, rect.center().y() - 8.5, 13.0, 17.0)
        if emphasized:
            badge = QColor(colors['accent'])
            badge.setAlphaF(0.22 if dragging_self else 0.14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(badge)
            painter.drawRoundedRect(grip_box, 3.0, 3.0)
        dot_color = QColor(colors['accent'] if emphasized else colors['secondary'])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(dot_color))
        cx = grip_box.center().x()
        cy = grip_box.center().y()
        for row in (-1, 0, 1):
            py = cy + row * 4.2
            painter.drawEllipse(QPointF(cx - 2.0, py), 1.2, 1.2)
            painter.drawEllipse(QPointF(cx + 2.0, py), 1.2, 1.2)
        painter.restore()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._drag_insert_x is None:
            return
        colors = self._colors()
        x = float(self._drag_insert_x)
        h = float(self.viewport().height())
        color = QColor(colors['accent'] if self._drag_changed else colors['secondary'])
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        glow = QColor(color)
        glow.setAlphaF(0.24 if self._drag_changed else 0.12)
        painter.fillRect(QRectF(x - 3.5, 0.0, 7.0, h), glow)
        painter.setPen(QPen(color, 2.5))
        painter.drawLine(QPointF(x, 4.0), QPointF(x, h))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawEllipse(QPointF(x, 5.0), 3.8, 3.8)
        painter.end()

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton and self.sectionsMovable()
                and self.count() > 1):
            pos = event.position().toPoint()
            if not self._near_resize_edge(pos.x()):
                logical = self.logicalIndexAt(pos.x())
                if logical >= 0:
                    self._press_pos = pos
                    self._press_logical = logical
                    self._dragging = False
                    self._drag_insert_x = None
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if (event.buttons() & Qt.MouseButton.LeftButton) and self._press_logical >= 0 and self._press_pos is not None:
            super().mouseMoveEvent(event)
            if not self._dragging and (pos - self._press_pos).manhattanLength() >= QApplication.startDragDistance():
                self._dragging = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._dragging:
                self._drag_insert_x, self._drag_changed = self._compute_drop_slot(pos.x())
                self.viewport().update()
                self._notify_table()
            return
        super().mouseMoveEvent(event)
        logical = self.logicalIndexAt(pos.x())
        if logical != self._hover_logical:
            self._hover_logical = logical
            self.viewport().update()
        if self.sectionsMovable() and self.count() > 1 and logical >= 0 and not self._near_resize_edge(pos.x()):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif not self._near_resize_edge(pos.x()):
            self.unsetCursor()

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self._clear_drag()
        pos = event.position().toPoint()
        if (self.sectionsMovable() and self.count() > 1 and self.logicalIndexAt(pos.x()) >= 0
                and not self._near_resize_edge(pos.x())):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif not self._near_resize_edge(pos.x()):
            self.unsetCursor()

    def leaveEvent(self, event):
        if self._hover_logical != -1:
            self._hover_logical = -1
            self.viewport().update()
        if not self._dragging:
            self.unsetCursor()
        super().leaveEvent(event)


class _EngineeringTableView(QTableView):
    """Table view that extends the column-drag drop indicator through the viewport."""

    def paintEvent(self, event):
        super().paintEvent(event)
        header = self.horizontalHeader()
        if not isinstance(header, _MovableTableHeader) or header._drag_insert_x is None:
            return
        colors = header._colors()
        h = float(self.viewport().height())
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if header._press_logical >= 0 and not header.isSectionHidden(header._press_logical):
            src_x = float(header.sectionViewportPosition(header._press_logical))
            src_w = float(header.sectionSize(header._press_logical))
            veil = QColor(colors['accent'])
            veil.setAlphaF(0.08)
            painter.fillRect(QRectF(src_x, 0.0, src_w, h), veil)
        x = float(header._drag_insert_x)
        color = QColor(colors['accent'] if header._drag_changed else colors['secondary'])
        glow = QColor(color)
        glow.setAlphaF(0.18 if header._drag_changed else 0.10)
        painter.fillRect(QRectF(x - 3.0, 0.0, 6.0, h), glow)
        painter.setPen(QPen(color, 2.2))
        painter.drawLine(QPointF(x, 0.0), QPointF(x, h))
        painter.end()


class _EngineeringTable(QAbstractTableModel):
    def __init__(self, columns, rows, parent):
        super().__init__(parent)
        self.columns = columns
        self.rows = rows
        self.page_size=500;self.page=0;self.query='';self.sort_column=-1;self.sort_order=Qt.SortOrder.AscendingOrder
        self.available=list(range(len(rows)));self.filtered=list(self.available)

    def apply_query(self,text):
        self.query=text.strip().casefold();self.page=0;self._rebuild()
    def _rebuild(self):
        self.beginResetModel()
        self.filtered=[n for n in self.available if row_matches_query(self.rows[n], self.query)]
        if self.sort_column>=0:
            column=self.sort_column
            self.filtered.sort(key=lambda n:natural_key(self.rows[n][column] if column<len(self.rows[n]) else ''),reverse=self.sort_order==Qt.SortOrder.DescendingOrder)
        self.endResetModel()
    def sort(self,column,order=Qt.SortOrder.AscendingOrder):
        self.sort_column=column;self.sort_order=order;self.page=0;self._rebuild()
    def set_page(self,page):
        self.beginResetModel();self.page=max(0,min(page,max(0,(len(self.filtered)-1)//self.page_size)));self.endResetModel()
    def set_page_size(self,size):
        self.page_size=int(size);self.set_page(0)
    def source_row(self,row):return self.filtered[self.page*self.page_size+row]

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else min(self.page_size,max(0,len(self.filtered)-self.page*self.page_size))

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        row = self.rows[self.source_row(index.row())]
        text = str(row[index.column()]) if index.column() < len(row) else ''
        if role == Qt.ItemDataRole.ToolTipRole and text:
            return '<qt>' + escape(text).replace('\n', '<br>') + '</qt>'
        return text

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole:
            return tr(self.columns[section]) if orientation == Qt.Orientation.Horizontal else self.source_row(section) + 1
        return None


_NETWORK = re.compile(r'^\s*(NETWORK)\b', re.IGNORECASE)
_DIRECTIVE = re.compile(
    r'^\s*(?:FUNCTION(?:_BLOCK)?|DATA_BLOCK|ORGANIZATION_BLOCK|TYPE|END_\w+|BEGIN|'
    r'VAR(?:_\w+)?|STRUCT|TITLE|VERSION|AUTHOR|FAMILY|NAME)\b', re.IGNORECASE,
)
_INSTRUCTION = re.compile(
    r'^\s*(?:\w+\s*:\s*)?([A-Z][A-Z0-9_]*|[=+\-*/<>]+[A-Z0-9]*)(?=\s|[();]|$)', re.IGNORECASE,
)
_DATA_TYPES = (
    'BOOL|BYTE|WORD|DWORD|INT|DINT|REAL|TIME|S5TIME|DATE|TOD|CHAR|STRING|ANY|'
    'POINTER|TIMER|COUNTER|BLOCK_FB|BLOCK_FC|BLOCK_DB|S5T'
)
_JUMP_LABEL = re.compile(rf'^\s*([A-Z_]\w*\s*:)(?!\s*(?:{_DATA_TYPES}|ARRAY|STRUCT|UDT)\b)', re.I)
_TOKENS = re.compile(
    r'(?P<comment>//.*)|(?P<string>"(?:[^"\n]|"")*"|\'(?:[^\'\n]|\'\')*\')|'
    r'(?P<operand>#[\w.]+|\b(?:DBX|DBW|DBD|DIW|DIX|DID|OB|S?FB|S?FC|S?DB|[IMQEATCZ][BWD]?)'
    r'\s*\d+(?:\.\d+)?\b|(?<!\w)(?:\d+#\w+|\d+(?:\.\d+)?)(?!\w))|'
    rf'(?P<data_type>\b(?:{_DATA_TYPES})\b)', re.IGNORECASE,
)


def _code_format(foreground, *, bold=False, italic=False):
    style = QTextCharFormat()
    style.setForeground(QColor(foreground))
    if bold:
        style.setFontWeight(QFont.Weight.Bold)
    if italic:
        style.setFontItalic(True)
    return style


_VBS_TOKENS = re.compile(
    r"(?P<comment>'[^\n]*|\bRem\b(?=\s|$)[^\n]*)"
    r'|(?P<string>"(?:""|[^"\n])*")'
    r'|(?P<hmi_api>\b(?:SmartTags|HmiRuntime|ShowSystemAlarm|StopLogging|StartLogging|'
    r'CloseAllLogs|OpenAllLogs|ArchiveLogFile|CopyLog|ClearLog|ActivateScreen|'
    r'ActivateScreenByNumber|ActivatePreviousScreen|SetBit|ResetBit|InvertBit|'
    r'SetTag|IncreaseTag|DecreaseTag|LookupText|CreateObject|GetObject|FileSystem)\b)'
    r'|(?P<keyword>\b(?:Dim|ReDim|Preserve|Sub|Function|End|If|Then|Else|ElseIf|'
    r'For|To|Step|Next|Each|In|While|Wend|Do|Loop|Until|Select|Case|Call|Set|Let|'
    r'Const|On|Error|Resume|GoTo|Exit|ByVal|ByRef|Option|Explicit|Private|Public|'
    r'New|Not|And|Or|Xor|Eqv|Imp|Mod|Is|True|False|Nothing|Null|Empty|With|Class|'
    r'Property|Get|Erase)\b)'
    r'|(?P<builtin>\b(?:CInt|CLng|CSng|CDbl|CStr|CBool|CByte|CDate|CCur|Now|Date|'
    r'Time|Timer|Year|Month|Day|Hour|Minute|Second|DateAdd|DateDiff|FormatDateTime|'
    r'FormatNumber|Len|Left|Right|Mid|InStr|InStrRev|Replace|Split|Join|Trim|LTrim|'
    r'RTrim|UCase|LCase|StrComp|Space|String|Chr|Asc|Int|Fix|Abs|Round|Sqr|'
    r'IsNumeric|IsArray|IsObject|IsNull|IsEmpty|IsDate|TypeName|VarType|UBound|'
    r'LBound|Array|MsgBox|InputBox|Err|vbCrLf|vbCr|vbLf|vbTab|vbNewLine|vbNullString)\b)'
    r'|(?P<number>\b&[Hh][0-9A-Fa-f]+&?|\b\d+(?:\.\d+)?\b)',
    re.IGNORECASE,
)


class _VbsHighlighter(QSyntaxHighlighter):
    """Syntax highlighter for WinCC / TIA Portal VBScript sources."""

    def set_theme(self, dark):
        self.tokens = {
            'comment': _code_format('#86efac' if dark else '#15803d', italic=True),
            'string': _code_format('#fda4af' if dark else '#be123c'),
            'keyword': _code_format('#7dd3fc' if dark else '#1d4ed8', bold=True),
            'hmi_api': _code_format('#5eead4' if dark else '#0f766e', bold=True),
            'builtin': _code_format('#c4b5fd' if dark else '#6d28d9'),
            'number': _code_format('#fbbf24' if dark else '#b45309'),
        }
        self.rehighlight()

    def highlightBlock(self, text):
        offsets = None if text.isascii() else list(accumulate((1 + (ord(char) > 0xffff) for char in text), initial=0))
        for token in _VBS_TOKENS.finditer(text):
            start, end = token.span()
            if offsets:
                start, end = offsets[start], offsets[end]
            self.setFormat(start, end - start, self.tokens[token.lastgroup])


class _AwlHighlighter(QSyntaxHighlighter):
    def set_theme(self, dark):
        self.network = _code_format('#5eead4' if dark else '#005f56', bold=True)
        self.directive = _code_format('#7dd3fc' if dark else '#1d4ed8', bold=True)
        self.instruction = _code_format('#a5b4fc' if dark else '#4338ca', bold=True)
        self.label = _code_format('#f0abfc' if dark else '#7e22ce')
        self.tokens = {
            'comment': _code_format('#86efac' if dark else '#15803d'),
            'string': _code_format('#fda4af' if dark else '#be123c'),
            'operand': _code_format('#fbbf24' if dark else '#b45309'),
            'data_type': _code_format('#2dd4bf' if dark else '#0f766e'),
        }
        self.rehighlight()

    def highlightBlock(self, text):
        # Qt's format offsets count UTF-16 code units.
        offsets = None if text.isascii() else list(accumulate((1 + (ord(char) > 0xffff) for char in text), initial=0))

        def highlight(span, fmt):
            start, end = span
            if offsets:
                start, end = offsets[start], offsets[end]
            self.setFormat(start, end - start, fmt)

        network = _NETWORK.match(text)
        directive = None if network else _DIRECTIVE.match(text)
        if network:
            highlight(network.span(1), self.network)
        elif directive:
            highlight(directive.span(), self.directive)
        elif instruction := _INSTRUCTION.match(text):
            highlight(instruction.span(1), self.instruction)
        for token in _TOKENS.finditer(text):
            highlight(token.span(), self.tokens[token.lastgroup])
        # Header directives (AUTHOR :, VERSION :, FAMILY :, NAME :) also match the
        # "<identifier> :" jump-label pattern, so keep them formatted as directives.
        if not (network or directive):
            if label := _JUMP_LABEL.match(text):
                highlight(label.span(1), self.label)


class _LineNumbers(QWidget):
    def paintEvent(self, event):
        editor = self.parentWidget()
        painter = QPainter(self)
        painter.fillRect(event.rect(), editor.palette().color(QPalette.ColorRole.AlternateBase))
        painter.setFont(editor.font())
        painter.setPen(editor.palette().color(QPalette.ColorRole.Text))
        block = editor.firstVisibleBlock()
        top = editor.blockBoundingGeometry(block).translated(editor.contentOffset()).top()
        while block.isValid() and top <= event.rect().bottom():
            height = editor.blockBoundingRect(block).height()
            if block.isVisible() and top + height >= event.rect().top():
                painter.drawText(0, round(top), self.width() - 7, editor.fontMetrics().height(),
                                 Qt.AlignmentFlag.AlignRight, str(block.blockNumber() + 1 + editor.line_offset))
            top += height
            block = block.next()


class _AwlEditor(QPlainTextEdit):
    def __init__(self, parent, *, highlighter_cls=_AwlHighlighter, network_bands=True):
        super().__init__(parent)
        self.setObjectName('rawAwlSource')
        self.line_offset=0
        self._network_bands = network_bands
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        self.setFont(font)
        self.setStyleSheet('QPlainTextEdit#rawAwlSource {font-family: Consolas; font-size: 13px;}')
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(' ') * (8 if network_bands else 4))
        self._numbers = _LineNumbers(self)
        self.blockCountChanged.connect(self._place_gutter)
        self.updateRequest.connect(self._update_gutter)
        self._highlighter = highlighter_cls(self.document())
        self._search_match = None
        self._highlight_lines: list[int] = []
        self._apply_theme()
        self.document().contentsChange.connect(self._source_changed)
        self.textChanged.connect(self._refresh_extra_selections)
        self._place_gutter()

    def _apply_theme(self):
        self._dark = self.palette().color(QPalette.ColorRole.Base).lightness() < 128
        self._highlighter.set_theme(self._dark)
        self._refresh_extra_selections()

    def _source_changed(self, _position, removed, added):
        # Rehighlighting can emit textChanged without replacing any source text.
        if removed or added:
            self._search_match = None
            self._highlight_lines = []

    def set_search_match(self, cursor):
        self._search_match = cursor
        self._refresh_extra_selections()

    def set_highlight_lines(self, local_blocks):
        self._highlight_lines = [int(b) for b in (local_blocks or ()) if int(b) >= 0]
        self._refresh_extra_selections()

    def _refresh_extra_selections(self):
        """Publish target line bands, search hit and NETWORK bands in Qt's paint order."""
        selections = []
        if self._network_bands:
            network = QTextCharFormat()
            network.setBackground(QColor('#163a49' if self._dark else '#e0f2f1'))
            network.setProperty(QTextFormat.Property.FullWidthSelection, True)
            block = self.document().begin()
            while block.isValid():
                if _NETWORK.match(block.text()):
                    band = QTextEdit.ExtraSelection()
                    band.cursor = QTextCursor(block)
                    band.format = network
                    selections.append(band)
                block = block.next()
        if self._highlight_lines:
            line_fmt = QTextCharFormat()
            line_fmt.setBackground(QColor('#4a3915' if self._dark else '#fef3c7'))
            line_fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)
            for blk_no in self._highlight_lines:
                blk = self.document().findBlockByNumber(blk_no)
                if blk.isValid():
                    band = QTextEdit.ExtraSelection()
                    band.cursor = QTextCursor(blk)
                    band.format = line_fmt
                    selections.append(band)
        if self._search_match is not None:
            hit_format = QTextCharFormat()
            hit_format.setBackground(QColor('#684717' if self._dark else '#fde047'))
            hit_format.setForeground(QColor('#fff4ca' if self._dark else '#422006'))
            hit = QTextEdit.ExtraSelection()
            hit.cursor = self._search_match
            hit.format = hit_format
            selections.append(hit)
        self.setExtraSelections(selections)

    def _place_gutter(self):
        width = 15 + self.fontMetrics().horizontalAdvance('9' * len(str(self.blockCount()+self.line_offset)))
        self.setViewportMargins(width, 0, 0, 0)
        rect = self.contentsRect()
        self._numbers.setGeometry(rect.x(), rect.y(), width, rect.height())

    def _update_gutter(self, rect, dy):
        if dy:
            self._numbers.scroll(0, dy)
        else:
            self._numbers.update(0, rect.y(), self._numbers.width(), rect.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_gutter()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, '_highlighter'):
            self._apply_theme()


def _label(text='', object_name=''):
    label = QLabel(str(text))
    label.setObjectName(object_name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setWordWrap(True)
    return label


def _preview_title():
    label = _label()
    title_font = label.font()
    title_font.setBold(True)
    label.setFont(title_font)
    label.setStyleSheet('font-size: 20px; font-weight: 700;')
    return label


class _ElidedHeading(QLabel):
    """Keep long object names on one line with the full text in the tooltip."""

    def __init__(self, object_name='', *, compact=False, padding=6, min_compact=36):
        super().__init__()
        self._full_text = ''
        self._compact = compact
        self._padding = padding
        self._min_compact = min_compact
        self.setObjectName(object_name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        policy = QSizePolicy.Policy.Preferred if compact else QSizePolicy.Policy.Ignored
        self.setSizePolicy(policy, QSizePolicy.Policy.Fixed)

    def _preferred_width(self):
        margins = self.contentsMargins()
        text_width = self.fontMetrics().horizontalAdvance(self._full_text) if self._full_text else 0
        return text_width + self._padding + margins.left() + margins.right()

    def _sync_compact_bounds(self):
        if self._compact:
            self.setMaximumWidth(max(1, self._preferred_width()))

    def sizeHint(self):
        base = super().sizeHint()
        if not self._compact:
            return base
        return QSize(self._preferred_width(), base.height())

    def minimumSizeHint(self):
        base = super().minimumSizeHint()
        if not self._compact:
            return base
        return QSize(min(self._min_compact, self._preferred_width()), base.height())

    def set_full_text(self, text):
        raw = str(text)
        self._full_text = raw if (self.property('mono') is True or self.property('noTranslate') is True) else tr(raw)
        self.setToolTip(escape(self._full_text))
        self.setAccessibleName(self._full_text)
        self._sync_compact_bounds()
        self.updateGeometry()
        self._elide()

    def _elide(self):
        available = self.contentsRect().width()
        if available <= 0:
            self.setText(self._full_text)
            return
        self.setText(self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, available))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._sync_compact_bounds()
            self.updateGeometry()
            self._elide()


class _StationCard(QFrame):
    activated=Signal()
    def mouseReleaseEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.activated.emit();event.accept();return
        super().mouseReleaseEvent(event)


class _CardHost(QWidget):
    """Host a preview card panel and let the engineering page own overflow."""

    def __init__(self):
        super().__init__()
        self.setObjectName('transparentContainer')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        QVBoxLayout(self).setContentsMargins(0, 0, 0, 0)

    def widget(self):
        item = self.layout().itemAt(0)
        return item.widget() if item is not None else None

    def setWidget(self, panel):
        old = self.takeWidget()
        if old is not None:
            old.deleteLater()
        self.layout().addWidget(panel)

    def takeWidget(self):
        item = self.layout().takeAt(0)
        if item is None:
            return None
        panel = item.widget()
        panel.hide()
        return panel


class RawPreview(QWidget):
    """Display the selected node or a prepared artifact without file access."""
    node_activated=Signal(dict)
    context_requested = Signal(int)
    source_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('rawPreview')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground,True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._pages = QStackedLayout(self)
        self._pages.setContentsMargins(0, 0, 0, 0)
        self._content = QWidget()
        self._content.setObjectName('transparentContainer')
        self._pages.addWidget(self._content)
        self._empty = QWidget()
        self._empty.setObjectName('transparentContainer')
        self._pages.addWidget(self._empty)
        empty_layout = QVBoxLayout(self._empty)
        empty_layout.setContentsMargins(16, 0, 16, 0)
        empty_layout.setSpacing(6)
        empty_layout.addStretch()
        self._empty_title = _preview_title()
        self._empty_message = _label(object_name='muted')
        for label in (self._empty_title, self._empty_message):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_layout.addWidget(label)
        empty_layout.addStretch()

        layout = QVBoxLayout(self._content)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        self._build_heading(layout)
        self.context_tabs = QTabBar(self)
        self.context_tabs.setObjectName('rawContextTabs')
        self.context_tabs.setDocumentMode(True)
        self.context_tabs.setDrawBase(False)
        self.context_tabs.setExpanding(False)
        self.context_tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self.context_tabs.setUsesScrollButtons(True)
        self.context_tabs.currentChanged.connect(self._select_tia_context)
        self.context_tabs.currentChanged.connect(self.context_requested)
        self.context_tabs.tabBarClicked.connect(self._reopen_source_tab)
        layout.addWidget(self.context_tabs)
        self._passport_grid = None
        self._row_targets = ()
        self._raw_selection = None
        self._technical_fields = {}
        self.raw_selection_generation = 0
        self._raw_actions_active = True
        self.set_hash_status('neutral', 'Не проверен',
                             'SHA-256 не проверен. Сверка с SHA-256 из сохранённой описи или квитанции.')

        # The page owns scrolling for cards; tables and source editors keep
        # their native scrolling viewport when selected.
        self._body_scroll = QScrollArea()
        self._body_scroll.setObjectName('rawEngineeringScroll')
        self._body_scroll.setWidgetResizable(True)
        self._body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body_content = QWidget()
        self._body_content.setObjectName('transparentContainer')
        self._body_content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._body = QVBoxLayout(self._body_content)
        self._body.setContentsMargins(0, 4, 0, 0)
        self._body.setSpacing(9)
        self._body.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self._body_scroll.setWidget(self._body_content)
        layout.addWidget(self._body_scroll, 1)
        self._cards = _CardHost()
        self._body.addWidget(self._cards)
        self._tia_switch=QFrame();self._tia_switch.setObjectName('kitTiaSwitch')
        self._tia_switch.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tia_layout=QHBoxLayout(self._tia_switch);tia_layout.setContentsMargins(0,0,0,0);tia_layout.setSpacing(6)
        self._tia_engineering=QPushButton('Инженерный вид');self._tia_xml=QPushButton('Исходный XML')
        for button in (self._tia_engineering,self._tia_xml):
            button.setObjectName('kitTiaTab')
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            tia_layout.addWidget(button)
        # Qt's generic QPushButton size hints are insufficient for these
        # non-trivial Russian labels with the active-tab stylesheet padding.
        self._tia_engineering.setMinimumWidth(168)
        self._tia_xml.setMinimumWidth(144)
        self._tia_engineering.setMinimumHeight(30)
        self._tia_xml.setMinimumHeight(30)
        tia_layout.addStretch()
        self._tia_engineering.clicked.connect(lambda:self._show_tia_mode('engineering'))
        self._tia_xml.clicked.connect(lambda:self._show_tia_mode('xml'))
        # The toolbar comes before object details; keep original XML one click away.
        self._body.insertWidget(0,self._tia_switch)
        self._tia_payload=None
        self._tia_visual_panel=None
        self._tia_context_modes=()
        from .ui_kit import LoadingIndicator
        self.loading=LoadingIndicator(workspace=True);self._body.addWidget(self.loading,1)
        from .rack_diagram import RackDiagram
        self.rack_diagram=RackDiagram();self._body.addWidget(self.rack_diagram,1)

        self._diagram_label = _label(object_name='muted')
        self._diagram_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._body.addWidget(self._diagram_label)
        self._network_tools=QWidget();self._network_tools.setObjectName('kitNetworkToolbar')
        self._network_tools.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        network_tools=QHBoxLayout(self._network_tools);network_tools.setContentsMargins(7,5,7,5);network_tools.setSpacing(6)
        self.network_mode=QComboBox(self);self.network_mode.addItems(('Связи','Устройства','Схема','Подсети и NetPro'))
        # Retained as a hidden selection model for old callers and tests.
        self.network_mode.hide()
        self._network_tabs=QButtonGroup(self);self._network_tabs.setExclusive(True)
        self._network_tab_buttons = {}
        for number, title in ((2, 'Шинная схема'), (1, 'Участники'), (3, 'Подсети и NetPro')):
            button=QPushButton(title);button.setCheckable(True);button.setObjectName('kitNetworkTab')
            button.setProperty('networkIndex',number);self._network_tabs.addButton(button,number)
            button.clicked.connect(lambda checked=False,n=number:self.network_mode.setCurrentIndex(n))
            network_tools.addWidget(button);self._network_tab_buttons[number] = button
        network_tools.addStretch()
        info = _label('ⓘ', 'muted')
        info.setToolTip('Связи по сохранённой описи RAW. Физические соединения и состояние сети не определяются.')
        network_tools.addWidget(info)
        self.network_minus=QPushButton('−');self.network_plus=QPushButton('+')
        for control,factor in ((self.network_minus,.8),(self.network_plus,1.25)):
            control.setObjectName('kitNetworkZoom');control.setToolTip('Изменить масштаб схемы сети')
            control.clicked.connect(lambda checked=False,f=factor:self._zoom_network(f));network_tools.addWidget(control)
        self._body.addWidget(self._network_tools)
        self._network_stats = QLabel(self)
        self._network_stats.hide()
        self._network_topology=None;self.network_mode.currentIndexChanged.connect(self._network_view)
        self._diagram = QGraphicsView()
        self._diagram.setObjectName('rawNetworkDiagram')
        self._diagram.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._diagram.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._diagram.setMinimumHeight(124)
        self._diagram.setScene(QGraphicsScene(self._diagram))
        self._diagram.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self._diagram_data = None
        self._diagram.installEventFilter(self)
        self._body.addWidget(self._diagram, 1)

        self._table_tools=QWidget();self._table_tools.setObjectName('kitTablePanel')
        self._table_tools.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tools = QHBoxLayout(self._table_tools)
        tools.setContentsMargins(6, 4, 6, 4)
        tools.setSpacing(4)
        self.table_heading = QLabel(self)
        self.table_stats = QLabel(self)
        self.table_heading.hide()
        self.table_stats.hide()
        self.table_search = QLineEdit()
        self.table_search.setClearButtonEnabled(True)
        self.table_search.setMinimumWidth(65)
        tools.addWidget(self.table_search, 1)
        self.table_count = _ElidedHeading('muted')
        self.table_count.setMinimumWidth(140)
        tools.addWidget(self.table_count, 1)
        self.table_previous = QPushButton('Назад')
        self.table_next = QPushButton('Далее')
        self.table_page_size = QComboBox()
        self.table_page_size.addItems(('100', '500', '1000'))
        self.table_page_size.setCurrentText('500')
        self.table_page_size.setToolTip('Строк на странице')
        for control in (self.table_previous, self.table_next, self.table_page_size):
            tools.addWidget(control)
        self.table_columns = QPushButton('Столбцы')
        self.table_columns.setToolTip('Перетаскивайте заголовки столбцов или выберите видимые столбцы')
        self.table_columns.clicked.connect(lambda: self._open_columns_menu())
        tools.addWidget(self.table_columns)
        self.table_copy = QPushButton('Копировать')
        self.table_copy.setToolTip('Выбранные ячейки или текущую страницу в TSV')
        tools.addWidget(self.table_copy)
        self._body.addWidget(self._table_tools)
        self.table_search.textChanged.connect(lambda text:self._table.model().apply_query(text) if self._table.model() else None)
        self.table_previous.clicked.connect(lambda:self._table.model().set_page(self._table.model().page-1))
        self.table_next.clicked.connect(lambda:self._table.model().set_page(self._table.model().page+1))
        self.table_page_size.currentTextChanged.connect(lambda size:self._table.model().set_page_size(int(size)) if self._table.model() else None)
        self.table_copy.clicked.connect(self.copy_table)
        self._table = _EngineeringTableView()
        self._table.setHorizontalHeader(_MovableTableHeader(self._table))
        self._table_widths=[];self._table_widths_manual=False;self._fitting_table=False
        self._table_column_prefs={};self._table_columns_key=None;self._restoring_columns=False
        self._table.setObjectName('rawEngineeringTable')
        self._table.clicked.connect(self._activate_table_target)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.setShowGrid(False)
        table_header = self._table.horizontalHeader()
        table_header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        table_header.setSectionsMovable(True)
        table_header.setFirstSectionMovable(True)
        table_header.sectionMoved.connect(self._remember_column_layout)
        table_header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table_header.customContextMenuRequested.connect(self._open_columns_menu)
        self._table.setWordWrap(False)
        self._table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._table.viewport().installEventFilter(self)
        table_header.sectionResized.connect(self._remember_table_width)
        self._table.verticalHeader().setDefaultSectionSize(28)
        self._copy_shortcut=QShortcut(QKeySequence.StandardKey.Copy,self._table);self._copy_shortcut.activated.connect(self.copy_table)
        self._body.addWidget(self._table, 1)

        from .source_pager import SourcePager
        # Keep the former page-copy controls available to callers. SourcePager
        # provides the visible copy action for the whole loaded source.
        self._source_tools=QFrame();self._source_tools.setObjectName('kitSourceToolbar')
        self._source_tools.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        source_bar=QHBoxLayout(self._source_tools);source_bar.setContentsMargins(10,7,10,7);source_bar.setSpacing(12)
        source_bar.addWidget(KitIcon('program'))
        source_labels=QVBoxLayout();source_labels.setSpacing(3)
        self._source_title=_label('Исходный код из RAW','kitSourceTitle')
        self._source_stats=_label('Просмотр только для чтения','kitSourceStats')
        source_labels.addWidget(self._source_title);source_labels.addWidget(self._source_stats)
        source_bar.addLayout(source_labels,1)
        self._source_copy=QPushButton('Копировать страницу');self._source_copy.setObjectName('kitSecondaryButton')
        self._source_copy.setToolTip('Копирует текущую видимую страницу, не изменяя RAW')
        self._source_copy.clicked.connect(lambda:QApplication.clipboard().setText(self._source_editor.toPlainText()) if self._source_editor else None)
        source_bar.addWidget(self._source_copy)
        self._source_copy.hide()
        self._body.addWidget(self._source_tools)
        self._source_tools.hide()
        self.source_pager=SourcePager(self);self.source_pager.page_changed.connect(self._source_page)
        self.source_pager.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._body.addWidget(self.source_pager)
        self._source_editor=None
        self._pending_highlight = None
        self._logic_view = None
        self._awl = _AwlEditor(self)
        self._body.addWidget(self._awl, 1)
        self._vbs = _AwlEditor(self, highlighter_cls=_VbsHighlighter, network_bands=False)
        self._body.addWidget(self._vbs, 1)
        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        self._body.addWidget(self._text, 1)
        # Absorb excess viewport height beneath compact cards and short tables so
        # toolbars stay fixed-height and content stays top-aligned.
        self._body_spacer = QWidget()
        self._body_spacer.setObjectName('transparentContainer')
        self._body_spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._body.addWidget(self._body_spacer, 1)
        self.setMinimumWidth(270)
        self.show_empty('Просмотр RAW', 'Выберите инженерный объект в дереве.')

    def _build_heading(self, layout):
        """Build one fixed heading shared by Classic artifacts and TIA views."""
        heading = QWidget()
        heading.setObjectName('rawObjectHeading')
        heading_layout = QVBoxLayout(heading)
        heading_layout.setContentsMargins(0, 0, 0, 0)
        heading_layout.setSpacing(4)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.addWidget(KitIcon('program'))
        titles = QHBoxLayout()
        titles.setSpacing(8)
        self._title = _ElidedHeading('kitTiaHeaderTitle', compact=True, padding=6, min_compact=44)
        self._kind = _ElidedHeading('rawContextChip', compact=True, padding=6, min_compact=32)
        titles.addWidget(self._title, 0)
        titles.addWidget(self._kind, 0)
        self._chip_badges = tuple(_ElidedHeading('rawContextBadge', compact=True, padding=20, min_compact=36) for _ in range(3))
        for idx, badge in enumerate(self._chip_badges):
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if idx == 0:
                badge.setProperty('primary', True)
            else:
                badge.setProperty('mono', True)
            titles.addWidget(badge, 0)
        self._tia_header = QWidget()
        self._tia_header.setObjectName('transparentContainer')
        self._tia_header.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        tia_titles = QHBoxLayout(self._tia_header)
        tia_titles.setContentsMargins(0, 0, 0, 0)
        tia_titles.setSpacing(10)
        self._tia_header_title = _ElidedHeading('kitTiaHeaderTitle', compact=True, padding=6, min_compact=44)
        self._tia_header_meta = _ElidedHeading('kitTiaHeaderMeta', compact=True, padding=6, min_compact=36)
        tia_titles.addWidget(self._tia_header_title, 0)
        tia_titles.addWidget(self._tia_header_meta, 0)
        titles.addWidget(self._tia_header, 0)
        titles.addStretch(1)
        title_row.addLayout(titles, 1)
        heading_layout.addLayout(title_row)

        self._raw_actions = QWidget()
        self._raw_actions.setObjectName('transparentContainer')
        self._raw_actions.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        actions = QHBoxLayout(self._raw_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        self.receipt_badge = _label(object_name='statusPill')
        self.receipt_badge.setWordWrap(False)
        self.receipt_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.receipt_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        actions.addWidget(self.receipt_badge)
        self.raw_hash_button = MotionButton('Проверить SHA-256')
        self.raw_check_button = MotionButton('К проверке')
        for button, minimum in ((self.raw_hash_button, 118), (self.raw_check_button, 76)):
            button.setProperty('rawHeaderAction', True)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.setMinimumWidth(minimum)
            actions.addWidget(button)
        self._copy_object = MotionButton('Копировать')
        self._copy_object.setProperty('rawHeaderAction', True)
        self._copy_object.clicked.connect(self._copy_passport)
        title_row.addWidget(self._copy_object)
        self._source_action = MotionButton('</> XML')
        self._source_action.setProperty('rawHeaderAction', True)
        self._source_action.clicked.connect(self._toggle_source)
        title_row.addWidget(self._source_action)
        self._technical_toggle = MotionButton('ⓘ')
        self._technical_toggle.setProperty('rawHeaderAction', True)
        self._technical_toggle.setToolTip('Технические сведения / SHA-256')
        self._technical_toggle.setAccessibleName(self._technical_toggle.toolTip())
        self._technical_toggle.setCheckable(True)
        title_row.addWidget(self._technical_toggle)
        self._technical_text = _label(object_name='muted')
        self._technical_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._technical_toggle.toggled.connect(self._technical_text.setVisible)
        title_row.addWidget(self._raw_actions)
        self._message = _label(object_name='muted')
        heading_layout.addWidget(self._technical_text)
        heading_layout.addWidget(self._message)
        layout.addWidget(heading)

    def _set_raw_selection(self, raw):
        """Reset the receipt badge only when the selected artifact changes."""
        raw = raw if raw and raw.get('path') else None
        if raw is not self._raw_selection:
            self._raw_selection = raw
            self._technical_toggle.setChecked(False)
            self.raw_selection_generation += 1
            self.set_hash_status('neutral', 'Не проверен',
                                 'SHA-256 не проверен. Сверка с SHA-256 из сохранённой описи или квитанции.')

    def set_raw_actions_active(self, active):
        """Show artifact actions only while the RAW view is active."""
        self._raw_actions_active = active
        self._update_heading_actions()

    def _update_heading_actions(self):
        active = self._raw_actions_active and self._raw_selection is not None
        self._raw_actions.setVisible(active)
        self.raw_hash_button.setVisible(active)
        self.raw_check_button.setVisible(active)
        self.raw_check_button.setEnabled(active)
        self.raw_hash_button.setEnabled(active and self.receipt_badge.property('tone') != 'running')
        self._update_technical_details()

    def _update_technical_details(self):
        """Share one disclosure between node-specific provenance and receipt fields."""
        details = dict(self._technical_fields)
        raw = self._raw_selection
        if raw:
            metadata = raw.get('metadata') or {}
            path = Path(raw['path'])
            details.update((key, value) for key, value in (
                ('Файл выгрузки', path.name), ('Путь', raw['path']),
                ('Путь в проекте', metadata.get('tia_native_path')),
                ('ID объекта', raw.get('object_id') or metadata.get('object_id')),
                ('Домен', raw.get('domain') or metadata.get('domain')),
                ('Источник', raw.get('source') or metadata.get('source')),
                ('Формат', raw.get('format') or path.suffix.lstrip('.').upper()),
                ('SHA-256', raw.get('sha256')),
            ) if value)
        show = bool(details) and self._raw_actions_active
        self._technical_toggle.setVisible(show)
        self._technical_text.setVisible(show and self._technical_toggle.isChecked())
        if details:
            self._technical_text.setText(' · '.join(f'{tr(key)}: {value}' for key, value in details.items()))

    def _engineering_fields(self, fields):
        """Move provenance rows to the common disclosure and return visible engineering properties."""
        self._technical_fields.update((key, value) for key, value in fields
                                      if key in _TECHNICAL_FIELDS and value)
        self._update_technical_details()
        return [(key, value) for key, value in fields if key not in _TECHNICAL_FIELDS]

    def set_hash_status(self, tone, caption, detail=''):
        """Update the badge and repolish the shared statusPill stylesheet."""
        badge = self.receipt_badge
        badge.setProperty('tone', tone)
        badge.setText(tr(caption))
        badge.setToolTip(escape(tr(detail)))
        badge.style().unpolish(badge)
        badge.style().polish(badge)
        self._update_heading_actions()

    def _sync_body_spacer(self):
        """Show the bottom spacer only when no expanding viewport fills the page."""
        visual = getattr(self, '_tia_visual_panel', None)
        expanding = any(not widget.isHidden() for widget in (
            self.loading, self.rack_diagram, self._diagram, self._awl, self._vbs, self._text,
        ))
        if visual is not None and not visual.isHidden():
            expanding = True
        if (self._logic_view is not None and not self._logic_view.isHidden()
                and self._logic_view.is_diagram_active()):
            expanding = True
        if not self._table.isHidden() and self._table.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Expanding:
            expanding = True
        self._body_spacer.setVisible(not expanding)

    def _reset(self, title, kind='', message='', *, empty=False):
        self.loading.finish()
        self._technical_fields.clear()
        self._technical_toggle.setChecked(False)
        self._update_technical_details()
        self.context_tabs.hide()
        self._tia_context_modes = ()
        self._source_action.hide()
        self._active_context_source = False
        self._copy_object.hide()
        self._passport_grid = None
        self._passport_cards = ()
        self._row_targets = ()
        self.table_search.setPlaceholderText(tr('Поиск по всем столбцам…'))
        visual=getattr(self,'_tia_visual_panel',None)
        if visual is not None:
            self._body.removeWidget(visual)
            visual.hide()
            visual.deleteLater()
            self._tia_visual_panel=None
        previous_network_panel=getattr(self,'_tia_network_panel',None)
        if previous_network_panel is not None:
            self._body.removeWidget(previous_network_panel)
            previous_network_panel.hide()
            previous_network_panel.deleteLater()
            self._tia_network_panel=None
        self._title.show()
        for badge in self._chip_badges:
            badge.hide()
        # TIA may hide the redundant heading; other RAW previews restore it.
        self._table.setMinimumHeight(0)
        self._table.setMaximumHeight(16777215)
        self._table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._text.setMinimumHeight(0)
        self._awl.setMinimumHeight(0)
        self._vbs.setMinimumHeight(0)
        self._body_scroll.verticalScrollBar().setValue(0)
        for panel in (self._tia_header, self._tia_switch, self._cards, self.rack_diagram,self._diagram_label, self._network_tools,self._diagram, self._table_tools, self._table,self._source_tools,self.source_pager, self._awl, self._vbs, self._text):
            panel.hide()
        self._diagram.scene().clear()
        self._diagram_data = None
        self._network_topology=None;self._diagram.resetTransform()
        old_card = self._cards.takeWidget()
        if old_card:
            old_card.deleteLater()
        old_model = self._table.model()
        self._table_widths=[];self._table_widths_manual=False
        self._table.setModel(None)
        self.table_search.clear()
        if old_model:
            old_model.deleteLater()
        if self._logic_view is not None:
            self._logic_view.clear()
        self._awl.clear()
        self._vbs.clear()
        self._text.clear()
        self.source_pager.clear();self._source_editor=None
        self._title.set_full_text(tr(title))
        self._kind.set_full_text(tr(kind))
        self._kind.setVisible(bool(kind))
        self._message.setText(tr(message))
        self._message.setVisible(bool(message))
        self._sync_body_spacer()
        self._pages.setCurrentWidget(self._empty if empty else self._content)

    def _show_fields(self, fields, with_table):
        fields = self._engineering_fields(fields)
        if not fields:
            return
        panel = QWidget()
        panel.setObjectName('transparentContainer')
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName('card')
        form = QFormLayout(card)
        form.setContentsMargins(14, 12, 14, 12)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setVerticalSpacing(8)
        for label, value in fields:
            caption, detail = _label(tr(label), 'muted'), _label(tr(value) if isinstance(value, str) else value)
            for cell in (caption, detail):
                cell.setStyleSheet('background: transparent;')
            form.addRow(caption, detail)
        layout.addWidget(card)
        self._cards.setWidget(panel)
        self._cards.show()
        self._sync_body_spacer()

    def _show_tabs(self, tabs, active):
        """Show contextual views without emitting a new load during rendering."""
        with QSignalBlocker(self.context_tabs):
            translated_tabs = [tr(t) for t in tabs]
            current = [self.context_tabs.tabText(i) for i in range(self.context_tabs.count())]
            if current != translated_tabs:
                while self.context_tabs.count():
                    self.context_tabs.removeTab(0)
                for title in translated_tabs:
                    self.context_tabs.addTab(title)
            self.context_tabs.setCurrentIndex(active)
        self.context_tabs.setVisible(bool(tabs))

    def _show_passport(self, cards):
        """Render the 2x2 drive passport matching the clean engineering card layout."""
        self._passport_cards = cards
        panel = QWidget()
        panel.setObjectName('transparentContainer')
        self._passport_grid = QGridLayout(panel)
        self._passport_grid.setContentsMargins(0, 0, 0, 0)
        self._passport_grid.setSpacing(12)
        self._passport_widgets = []
        style_names = {
            'accent': 'rawPassportAccent',
            'strong': 'rawPassportStrong',
            'mono': 'rawPassportMono',
        }
        for card in cards:
            frame = QFrame()
            frame.setObjectName('rawPassportCard')
            frame.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            layout = QVBoxLayout(frame)
            layout.setContentsMargins(16, 14, 16, 14)
            layout.setSpacing(10)
            header_row = QHBoxLayout()
            header_row.setContentsMargins(0, 0, 0, 0)
            header_row.setSpacing(8)
            title_label = _label(tr(str(card['title'])).upper(), 'rawPassportTitle')
            title_label.setWordWrap(False)
            header_row.addWidget(title_label, 0)
            header_row.addStretch(1)
            if card.get('link'):
                index, title = card['link']
                button = QPushButton(tr(title))
                button.setObjectName('rawPassportLink')
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda checked=False, i=index: self.context_tabs.setCurrentIndex(i))
                header_row.addWidget(button, 0, Qt.AlignmentFlag.AlignRight)
            layout.addLayout(header_row)
            form = QGridLayout()
            form.setContentsMargins(0, 0, 0, 0)
            form.setHorizontalSpacing(14)
            form.setVerticalSpacing(6)
            form.setColumnStretch(0, 40)
            form.setColumnStretch(1, 60)
            styles = card.get('styles') or {}
            for row_idx, (title, value) in enumerate(card['fields']):
                detail_style = style_names.get(styles.get(title), 'rawPassportValue')
                display_val = value if detail_style == 'rawPassportMono' else (tr(value) if isinstance(value, str) else value)
                detail = _label(display_val, detail_style)
                detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                detail.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                caption = _label(tr(title), 'rawPassportKey')
                caption.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                form.addWidget(caption, row_idx, 0)
                form.addWidget(detail, row_idx, 1)
            if card['fields']:
                layout.addLayout(form)
            else:
                layout.addWidget(_label(tr('Сведения в RAW отсутствуют'), 'muted'))
            layout.addStretch(1)
            self._passport_widgets.append(frame)
        self._passport_columns = 0
        self._cards.setWidget(panel)
        self._reflow_passport()
        self._cards.show()
        self._copy_object.show()
        self._sync_body_spacer()

    def _reflow_passport(self):
        """Switch to one card per row below the design's window-width breakpoint."""
        if self._passport_grid is None:
            return
        columns = 2 if self.window().width() > 980 and self.width() >= 640 else 1
        if columns != self._passport_columns:
            self._passport_columns = columns
            for frame in self._passport_widgets:
                self._passport_grid.removeWidget(frame)
            for index, frame in enumerate(self._passport_widgets):
                self._passport_grid.addWidget(frame, index // columns, index % columns)
            self._passport_grid.setColumnStretch(0, 1)
            self._passport_grid.setColumnStretch(1, int(columns == 2))
        # Reset stale minimum heights before computing wrapped heights at the
        # current width so cards never stay permanently stretched after resize.
        viewport_w = self._body_scroll.viewport().width()
        total_w = viewport_w if viewport_w > 200 else max(300, self.width() - 28)
        width = max(240, (total_w - 12 * (columns - 1)) // columns)
        for frame in self._passport_widgets:
            frame.setMinimumHeight(0)
            frame.ensurePolished()
            natural = frame.heightForWidth(width) if frame.hasHeightForWidth() else 0
            frame.setMinimumHeight(max(frame.minimumSizeHint().height(), natural))
        panel = self._passport_grid.parentWidget()
        panel.setMinimumHeight(0)
        self._passport_grid.invalidate()
        self._passport_grid.activate()
        panel.setMinimumHeight(self._passport_grid.minimumSize().height())
        self._cards.layout().invalidate()
        self._body.invalidate()
        self._body.activate()
        self._sync_body_spacer()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow_passport()
        if not self._table.isHidden() and self._table.model() is not None:
            self._fit_table_height()

    def _copy_passport(self):
        """Copy the visible passport, omitting navigation controls."""
        lines = [self._title.toolTip()]
        for card in self._passport_cards:
            lines.extend(('', card['title']))
            lines.extend(f'{name}	{value}' for name, value in card['fields'])
        QApplication.clipboard().setText(chr(10).join(lines))

    def _activate_table_target(self, index):
        """Resolve a clicked summary row to its tree object after sorting/filtering."""
        if index.isValid() and self._row_targets:
            target = self._row_targets[self._table.model().source_row(index.row())]
            self.node_activated.emit(target)

    def _show_table(self, columns, rows):
        self._fitting_table=True;self._table_widths_manual=False;self._restoring_columns=True
        self._table_columns_key = tuple(columns)
        self._table.setSortingEnabled(False)
        model=_EngineeringTable(columns,rows,self._table)
        model.page_size=int(self.table_page_size.currentText())
        self._table.setModel(model)
        model.modelReset.connect(self._table_state)
        header = self._table.horizontalHeader()
        header.setSortIndicator(-1,Qt.SortOrder.AscendingOrder)
        header.setSectionsMovable(True)
        header.setFirstSectionMovable(True)
        self._table.setSortingEnabled(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive);header.setStretchLastSection(False)
        for logical in range(len(columns)):
            header.setSectionHidden(logical, False)
            cur_visual = header.visualIndex(logical)
            if cur_visual != logical:
                header.moveSection(cur_visual, logical)
        cell_font = self._table.fontMetrics()
        sample = rows[:100]
        padding = 26
        header_padding = 42
        for column, title in enumerate(columns):
            key = title.strip().casefold()
            if key in _WIDE_TABLE_COLUMNS:
                minimum, maximum = 320, 680
            elif key in {'символ', 'symbol'}:
                minimum, maximum = 110, 210
            elif key in {'адрес iec', 'локальный адрес', 'адрес', 'address',
                         'тип данных', 'data type'}:
                minimum, maximum = 84, 135
            else:
                minimum, maximum = 84, 300
            width = max(minimum, header.fontMetrics().horizontalAdvance(title) + header_padding)
            for row in sample:
                if width >= maximum:
                    break
                if column < len(row):
                    first_line = str(row[column])[:512].partition('\n')[0].partition('\r')[0]
                    width = max(width, cell_font.horizontalAdvance(first_line) + padding)
            header.resizeSection(column, min(width, maximum))
        self._table_widths=[header.sectionSize(column) for column in range(len(columns))]
        self._apply_saved_column_layout(columns)
        self._restoring_columns=False
        self._fitting_table=False
        self._fit_table_columns()
        self.table_columns.setVisible(len(columns) > 1)
        self._sync_columns_button_label()
        self.table_stats.setText(f'{len(rows):,} строк')
        self._table_tools.show();self._table.show()
        self._table_state()

    def _apply_saved_column_layout(self, columns):
        prefs = self._table_column_prefs.get(tuple(columns))
        if not prefs:
            return
        header = self._table.horizontalHeader()
        name_to_logical = {name: i for i, name in enumerate(columns)}
        visual_target = 0
        for name in prefs.get('order') or ():
            logical = name_to_logical.get(name)
            if logical is None:
                continue
            cur = header.visualIndex(logical)
            if cur != visual_target:
                header.moveSection(cur, visual_target)
            visual_target += 1
        hidden = set(prefs.get('hidden') or ())
        if len(hidden) < len(columns):
            for logical, name in enumerate(columns):
                header.setSectionHidden(logical, name in hidden)

    def _remember_column_layout(self, *_args):
        if self._restoring_columns or not self._table_columns_key:
            return
        model = self._table.model()
        if model is None:
            return
        header = self._table.horizontalHeader()
        cols = model.columns
        order = [cols[header.logicalIndex(v)] for v in range(len(cols)) if 0 <= header.logicalIndex(v) < len(cols)]
        hidden = [cols[i] for i in range(len(cols)) if header.isSectionHidden(i)]
        self._table_column_prefs[self._table_columns_key] = {'order': order, 'hidden': hidden}
        self._sync_columns_button_label()

    def _sync_columns_button_label(self):
        model = self._table.model()
        if model is None or len(model.columns) <= 1:
            self.table_columns.setText('Столбцы')
            return
        header = self._table.horizontalHeader()
        visible = sum(1 for i in range(len(model.columns)) if not header.isSectionHidden(i))
        self.table_columns.setText(
            f'Столбцы ({visible}/{len(model.columns)})' if visible < len(model.columns) else 'Столбцы'
        )

    def _toggle_table_column(self, logical, visible):
        model = self._table.model()
        if model is None:
            return
        header = self._table.horizontalHeader()
        if not visible:
            currently_visible = sum(1 for i in range(len(model.columns)) if not header.isSectionHidden(i))
            if currently_visible <= 1:
                return
        header.setSectionHidden(logical, not visible)
        self._remember_column_layout()
        self._fit_table_columns()

    def _show_all_table_columns(self):
        model = self._table.model()
        if model is None:
            return
        header = self._table.horizontalHeader()
        for logical in range(len(model.columns)):
            header.setSectionHidden(logical, False)
        self._remember_column_layout()
        self._fit_table_columns()

    def _reset_table_columns(self):
        model = self._table.model()
        if model is None:
            return
        if self._table_columns_key:
            self._table_column_prefs.pop(self._table_columns_key, None)
        header = self._table.horizontalHeader()
        self._restoring_columns = True
        for logical in range(len(model.columns)):
            header.setSectionHidden(logical, False)
            cur = header.visualIndex(logical)
            if cur != logical:
                header.moveSection(cur, logical)
        self._restoring_columns = False
        self._table_widths_manual = False
        self._fit_table_columns()
        self._sync_columns_button_label()

    def _open_columns_menu(self, point=None):
        model = self._table.model()
        if model is None or len(model.columns) <= 1:
            return
        header = self._table.horizontalHeader()
        menu = QMenu(self)
        visible_count = sum(1 for i in range(len(model.columns)) if not header.isSectionHidden(i))
        for visual in range(len(model.columns)):
            logical = header.logicalIndex(visual)
            if logical < 0 or logical >= len(model.columns):
                continue
            action = menu.addAction(model.columns[logical])
            action.setCheckable(True)
            is_visible = not header.isSectionHidden(logical)
            action.setChecked(is_visible)
            if is_visible and visible_count <= 1:
                action.setEnabled(False)
            action.toggled.connect(lambda checked, col=logical: self._toggle_table_column(col, checked))
        menu.addSeparator()
        show_all = menu.addAction('Показать все столбцы')
        show_all.setEnabled(visible_count < len(model.columns))
        show_all.triggered.connect(self._show_all_table_columns)
        reset = menu.addAction('Сбросить порядок и ширину')
        reset.triggered.connect(self._reset_table_columns)
        anchor = (header.mapToGlobal(point) if point is not None
                  else self.table_columns.mapToGlobal(self.table_columns.rect().bottomLeft()))
        menu.exec(anchor)

    def _fit_table_columns(self):
        widths=getattr(self,'_table_widths',[])
        if not widths or self._table_widths_manual:return
        header=self._table.horizontalHeader()
        visible=[col for col in range(len(widths)) if not header.isSectionHidden(col)]
        if not visible:return
        available=self._table.viewport().width();total=sum(widths[col] for col in visible);extra=max(0,available-total)
        self._fitting_table=True;header.setStretchLastSection(False)
        for column in visible:
            width=widths[column]
            header.resizeSection(column,width+int(extra*width/max(1,total)))
        self._fitting_table=False

    def _remember_table_width(self,*args):
        if not self._fitting_table:self._table_widths_manual=True

    def _source_page(self,text,line,first,last):
        editor=self._source_editor
        if editor is None:return
        is_code = editor in (self._awl, self._vbs)
        if is_code:editor.line_offset=line-1
        editor.setPlainText(text)
        if is_code:editor._place_gutter()
        if first>=0:
            def cursor_offset(index):
                # Qt stores UTF-16 positions and folds Windows line endings.
                return len(text[:index].replace('\r\n', '\n').encode('utf-16-le')) // 2

            cursor = editor.textCursor()
            cursor.setPosition(cursor_offset(first))
            cursor.setPosition(cursor_offset(last), QTextCursor.MoveMode.KeepAnchor)
            editor.setTextCursor(cursor)
            editor.ensureCursorVisible()
            if is_code:
                editor.set_search_match(cursor)

    def _table_state(self):
        model=self._table.model()
        if model is None:return
        count=len(model.filtered);start=model.page*model.page_size
        paged = count > model.page_size
        for control in (self.table_previous, self.table_next, self.table_page_size):
            control.setVisible(paged)
        caption = (f'{start+1}–{start+model.rowCount()} из {count}' if paged
                   else f'Строк: {count}' if count == len(model.rows)
                   else f'{count} из {len(model.rows)}')
        self.table_count.set_full_text(caption)
        self.table_previous.setEnabled(model.page>0);self.table_next.setEnabled(start+model.rowCount()<count)
        self.table_copy.setEnabled(count>0)
        self._fit_table_height()

    def _fit_table_height(self):
        """Fit short tables snugly to their rows and let long tables fill the viewport."""
        model = self._table.model()
        if model is None:
            self._sync_body_spacer()
            return
        visible_rows = model.rowCount()
        paged = len(model.filtered) > model.page_size
        header_height = max(28, self._table.horizontalHeader().sizeHint().height())
        row_height = max(26, self._table.verticalHeader().defaultSectionSize())
        hbar = (self._table.horizontalScrollBar().sizeHint().height() + 4
                if self._table.horizontalScrollBar().maximum() > 0 else 4)
        content_height = max(66, header_height + max(1, visible_rows) * row_height + hbar + 6)
        shared_panel = bool(
            (self._tia_visual_panel is not None and not self._tia_visual_panel.isHidden())
            or (getattr(self, '_tia_network_panel', None) is not None and not self._tia_network_panel.isHidden())
        )
        viewport_h = self._body_scroll.viewport().height()
        used_h = 16
        for sibling in (self._tia_switch, self._cards, self._network_tools, self._table_tools,
                        self._diagram_label, self._tia_visual_panel, getattr(self, '_tia_network_panel', None)):
            if sibling is not None and not sibling.isHidden():
                used_h += max(sibling.height(), sibling.sizeHint().height()) + 9
        available_h = viewport_h - used_h if viewport_h > 120 else 0
        if not paged and not shared_panel and visible_rows <= 25 and (available_h <= 0 or content_height <= available_h):
            self._table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self._table.setFixedHeight(content_height)
        elif shared_panel and visible_rows <= 12:
            self._table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self._table.setFixedHeight(content_height)
        else:
            self._table.setMinimumHeight(min(320, content_height))
            self._table.setMaximumHeight(16777215)
            self._table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._sync_body_spacer()

    _fit_tia_table_height = _fit_table_height
    def copy_table(self):
        model=self._table.model()
        if model is None:return
        header=self._table.horizontalHeader()
        visual_cols=[header.logicalIndex(v) for v in range(model.columnCount())
                     if 0<=header.logicalIndex(v)<model.columnCount() and not header.isSectionHidden(header.logicalIndex(v))]
        indexes=self._table.selectionModel().selectedIndexes()
        if indexes:
            selected={(index.row(),index.column()) for index in indexes}
            first,last=min(r for r,c in selected),max(r for r,c in selected)
            sel_visual=[header.visualIndex(c) for _,c in selected if not header.isSectionHidden(c)]
            if not sel_visual:return
            left_v,right_v=min(sel_visual),max(sel_visual)
            cols=[c for c in visual_cols if left_v<=header.visualIndex(c)<=right_v]
        else:
            selected=None;first=0;last=model.rowCount()-1;cols=visual_cols
        stream=io.StringIO(newline='');writer=csv.writer(stream,delimiter='\t',lineterminator='\n')
        for row in range(first,last+1):writer.writerow([model.index(row,column).data() if selected is None or (row,column) in selected else '' for column in cols])
        QApplication.clipboard().setText(stream.getvalue())

    def _show_diagram(self, topology, with_table):
        horizontal = self._diagram.horizontalScrollBar()
        vertical = self._diagram.verticalScrollBar()
        previous_scroll = (horizontal.value(), vertical.value()) if self._diagram_data else None
        draw_network(self._diagram, topology, self.node_activated.emit)
        self._diagram.setMaximumHeight(200 if with_table else 16777215)
        self._diagram.show()
        self._sync_body_spacer()
        x, y = previous_scroll or (horizontal.minimum(), vertical.minimum())
        horizontal.setValue(x)
        vertical.setValue(y)
        self._diagram_data = (topology, with_table)

    def _zoom_network(self,factor):
        scale=self._diagram.transform().m11()*factor
        if .15<=scale<=5:self._diagram.scale(factor,factor)

    def _network_view(self,*args):
        topology=self._network_topology
        if not topology:return
        self._table.hide();self._table_tools.hide();self._diagram.hide()
        mode = self.network_mode.currentText()
        for index, button in self._network_tab_buttons.items():
            button.setChecked(index == self.network_mode.currentIndex())
        facts = network_facts(topology)
        self._network_stats.setText(f"Объекты: {facts['objects']} · Связи по описи: {facts['relations']} · Без связей: {facts['unlinked']}")
        diagram = mode == 'Схема'
        for control in (self.network_minus, self.network_plus):
            control.setVisible(diagram)
            control.setEnabled(diagram)
        if diagram:
            self._show_diagram(topology, False)
            return
        old = self._table.model()
        self._table.setModel(None)
        self.table_search.clear()
        if old:
            old.deleteLater()
        if mode == 'Подсети и NetPro':
            groups = topology.get('groups', [topology])
            tables = [group.get('netpro') for group in groups if group.get('netpro')]
            self._show_table(tables[0]['columns'] if tables else ['Подсети и NetPro'],
                             [row for table in tables for row in table['rows']])
            return
        rows=[]
        for group in topology.get('groups',[topology]):
            nodes={n['id']:n for n in group.get('nodes',[])}
            if mode=='Устройства':
                labels={'controller':'Контроллер','station':'Станция','subnet':'Подсеть','network':'Сеть','system':'Система ввода-вывода','device':'Устройство','module':'Модуль','master':'Мастер','slave':'Ведомое устройство'}
                for node in nodes.values():
                    role = node.get('role') or node.get('kind') or ''
                    rows.append([group.get('title', ''), node.get('label', ''), node.get('protocol', ''),
                                 'Привод' if node.get('device_kind') == 'drive' else labels.get(role, role),
                                 node.get('address', ''), node.get('mlfb', '')])
            else:
                kinds=group.get('edge_kinds',[])
                for i,(source,target) in enumerate(group.get('edges',[])):
                    if source not in nodes or target not in nodes:continue
                    relation=kinds[i] if i<len(kinds) else 'membership'
                    rows.append([group.get('title',''),nodes[source].get('label',''),nodes[target].get('label',''),{'owns':'Владеет интерфейсом','membership':'Принадлежность сети'}.get(relation,relation)])
        if mode == 'Устройства':
            raw_columns = ['Проект', 'Устройство', 'Протокол', 'Тип', 'Адрес', 'MLFB']
            optional = {'Проект', 'Адрес', 'MLFB'}
            keep = [idx for idx, name in enumerate(raw_columns)
                    if name not in optional or any(str(row[idx]).strip() for row in rows)]
            columns = [raw_columns[idx] for idx in keep]
            rows = [[row[idx] for idx in keep] for row in rows]
        else:
            columns = ['Проект', 'Откуда', 'Куда', 'Подтверждённая связь']
        self._show_table(columns, rows)

    def eventFilter(self, watched, event):
        table=getattr(self,'_table',None)
        if table is not None and watched is table.viewport() and event.type()==QEvent.Type.Resize:self._fit_table_columns()
        if (watched is self._diagram and event.type() in (QEvent.Type.PaletteChange, QEvent.Type.Resize)
                and self._diagram_data and self._diagram.isVisible()):
            self._show_diagram(*self._diagram_data)
        return super().eventFilter(watched, event)

    def set_loading(self, title, *, raw=None):
        self._tia_payload = None
        self._set_raw_selection(raw)
        kind = (Path(raw['path']).suffix.lstrip('.').upper() or 'RAW') if raw else ''
        self._reset(title, kind)
        self.loading.start('Чтение инженерных данных',str(title))
        self._sync_body_spacer()

    def show_message(self, title, message, *, raw=None):
        self._tia_payload = None
        self._set_raw_selection(raw)
        self._reset(title, message=str(message))

    def show_empty(self, title, message):
        self._set_raw_selection(None)
        self._tia_payload=None
        self._empty_title.setText(title)
        self._empty_message.setText(message)
        self._reset('', empty=True)

    def show_file_summary(self, title, raw, *, prepared=None):
        """Explain a missing file reference or a binary preview using record facts."""
        self._set_raw_selection(raw)
        self._tia_payload = None
        prepared = prepared or {}
        metadata = raw.get('metadata') or {}
        inventory, message = _TIA_INVENTORY.get(metadata.get('tia_inventory_status'), ('', ''))
        binary = prepared.get('binary')
        if binary:
            message = 'Файл отмечен как бинарный. Его формат или кодировка не поддерживаются текстовым просмотром.'
        elif not message:
            message = 'В данных выгрузки для объекта отсутствует ссылка на сохранённый файл.'
        suffix = Path(prepared.get('path') or raw.get('path') or '').suffix
        file_format = prepared.get('format') or raw.get('format') or metadata.get('format') or suffix.lstrip('.').upper()
        size = prepared.get('size', raw.get('size', raw.get('size_bytes')))
        fields = [('Тип объекта TIA', metadata.get('tia_native_type')),
                  ('Опись TIA Portal', inventory), ('Формат', file_format),
                  ('Расширение', suffix)]
        if type(size) is int and size >= 0:
            fields.append(('Размер', f'{size:,}'.replace(',', '\u00a0') + ' байт'))
        context = ' · '.join(filter(None, ('Бинарный файл' if binary else '', file_format)))
        self._reset(title, context, message)
        if any(value for _, value in fields):
            self._show_fields([(label, value) for label, value in fields if value], False)

    def show_node(self, node):
        self._set_raw_selection(node.get('source_raw'))
        self._tia_payload=None
        preview = node.get('preview') or {}
        kind = _KIND_LABELS.get(node.get('kind'), '')
        title = preview.get('title') or node.get('name') or kind
        columns = preview.get('columns') or []
        rows = preview.get('rows') or []
        fields = preview.get('fields') or []
        topology = preview.get('topology') or {}
        chips = preview.get('chips') or []
        self._reset(title, kind, preview.get('message') or '')
        if chips:
            self._kind.hide()
            for badge, label in zip(self._chip_badges, chips):
                badge.set_full_text(label)
                badge.show()
        fields = self._engineering_fields(fields)
        tabs = node.get('tabs') or ()
        counts = node.get('tab_counts') or preview.get('tab_counts') or {}
        self._show_tabs([f'{label} ({counts[spec["kind"]]})' if spec['kind'] in counts else label
                         for label, spec in tabs], node.get('active_tab', 0))
        self._source_action.setText('</> XML')
        self._source_action.setVisible(bool(node.get('source_raw')))
        if node.get('loading'):
            self.loading.start('Чтение инженерных данных', title)
            self._sync_body_spacer()
            return
        if node.get('prepared_source'):
            self._active_context_source = True
            self._source_action.setText('К разделу')
            prepared = node['prepared_source']
            if prepared.get('error'):
                self._message.setText(prepared['error'])
                self._message.show()
            else:
                self._show_source(self._text, self._kind, 'XML', title,
                                  prepared.get('text') or '', prepared.get('source_pages'))
            return
        if preview.get('passport_cards'):
            self._show_passport(preview['passport_cards'])
            return
        search_context = node.get('search_context') or node.get('kind')
        placeholder = {
            'drive': 'Поиск параметра SINAMICS: p840, ramp, DI 0, 1.5 kW…',
            'plc': 'Поиск по символу, адресу IEC, типу, комментарию…',
            'hardware': 'Поиск устройства, MLFB, IP, адреса…',
            'network': 'Поиск устройства, MLFB, IP, адреса…',
            'networks': 'Поиск устройства, MLFB, IP, адреса…',
        }.get(search_context)
        if placeholder:
            self.table_search.setPlaceholderText(placeholder)
        self._row_targets = preview.get('row_targets') or ()
        if node.get('kind') in ('project', 'machine'):
            # This is the *project overview*, not the network inspector. A
            # project may contain network topology, but only the explicit
            # "Сети" branch shows its connections, devices and diagram.
            overview=list(fields)
            if topology:
                facts=network_facts(topology)
                overview.extend((('Сетевых объектов в RAW',str(facts['objects'])),
                                 ('Отношений в сетевой описи',str(facts['relations']))))
            self._message.setText(preview.get('message') or 'Паспорт сохранённого проекта. Выберите «Аппаратная конфигурация», «Сети», «Программы» или «Таблицы символов» в дереве слева для просмотра соответствующих данных.')
            self._message.show()
            if overview:self._show_fields(overview,bool(columns))
            if columns:self._show_table(columns,rows)
            return
        if preview.get('hardware_stations'):
            self._show_hardware_stations(preview['hardware_stations'],fields);return
        if preview.get('racks'):
            self.rack_diagram.set_racks(preview['racks']);self.rack_diagram.show();self._sync_body_spacer();return
        if topology:
            self._network_topology=topology;self._network_tools.show()
            self.network_mode.blockSignals(True);self.network_mode.setCurrentIndex(2 if any(group.get('nodes') for group in topology.get('groups', [topology])) else 3);self.network_mode.blockSignals(False);self._network_view()
        if fields and not topology and not (tabs and columns) and not self._row_targets:
            self._show_fields(fields, bool(columns))
        if columns and not topology:
            self._show_table(columns, rows)
        if not (fields or columns or topology or preview.get('message')):
            self._message.setText('Выберите вложенный объект.' if node.get('children') else
                                  'Сведения для предпросмотра отсутствуют.')
            self._message.show()
        self._apply_pending_highlight()

    def _show_hardware_stations(self, stations, fields):
        from .ui_kit import KitIcon
        from .motion import MotionButton
        panel=QWidget();panel.setObjectName('transparentContainer');column=QVBoxLayout(panel);column.setContentsMargins(2,2,2,2);column.setSpacing(12)
        header=QFrame();header.setObjectName('hardwareOverviewHeader');summary=QHBoxLayout(header);summary.setContentsMargins(14,12,14,12);summary.setSpacing(12)
        labels=QVBoxLayout();labels.setSpacing(5)
        title=_label('Обзор аппаратуры проекта','kitOverviewTitle');labels.addWidget(title)
        hint=_label(f'Найдено станций/контроллеров: {len(stations)} · Выберите оборудование для просмотра реек и модулей.','kitProjectMeta');hint.setWordWrap(True);labels.addWidget(hint)
        summary.addLayout(labels,1);column.addWidget(header)
        for station in stations:
            node=station['node'];card=_StationCard();card.setObjectName('hardwareStationCard');card.setCursor(Qt.CursorShape.PointingHandCursor);card.activated.connect(lambda n=node:self.node_activated.emit(n));row=QHBoxLayout(card);row.setContentsMargins(14,12,14,12);row.setSpacing(12);row.addWidget(KitIcon('cpu'))
            content=QVBoxLayout();content.setSpacing(5);name=_label(node.get('name','Станция'),'kitProjectTitle');name.setWordWrap(True);content.addWidget(name)
            models=' · '.join(station['models']) or 'Модель CPU не определена по RAW'
            detail=_label(models,'kitProjectMeta');detail.setWordWrap(True);content.addWidget(detail)
            meta=_label(f"Реек: {station['racks']} · Модулей: {station['modules']}",'kitProjectMeta');content.addWidget(meta);row.addLayout(content,1)
            for label in (name,detail,meta):label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            button=MotionButton('Открыть ›');button.setObjectName('kitSecondaryButton');button.clicked.connect(lambda checked=False,n=node:self.node_activated.emit(n));row.addWidget(button);column.addWidget(card)
        for caption,value in fields:
            source=_label(f'{caption}: {value}','muted');source.setWordWrap(True);column.addWidget(source)
        column.addStretch();self._cards.setWidget(panel);self._cards.setMaximumHeight(16777215);self._cards.show();self._sync_body_spacer()

    def show_artifact(self, raw, prepared):
        self._tia_payload = None
        self._set_raw_selection(raw)
        path = Path(prepared.get('path') or raw.get('path') or '')
        title = block_title(raw) or path.name or 'RAW'
        kind = prepared.get('format') or 'RAW'
        if prepared.get('error'):
            self._reset(title, kind, prepared['error'])
            return
        if prepared.get('binary'):
            self.show_file_summary(title, raw, prepared=prepared)
            return
        if kind == 'JSON' and prepared.get('smart') is None:
            self._reset(title, kind, 'Сведения об инженерных объектах доступны через карточки и таблицы дерева.')
            return

        if kind in {'XML','AML','JSON'} and prepared.get('smart') is not None:
            self._tia_payload=(raw,prepared)
            smart = prepared.get('smart') or {}
            initial_mode = 'diagram' if (smart.get('hmi_screen') and smart.get('hmi_canvas')) else 'engineering'
            if initial_mode == 'diagram' and self._pending_highlight and self._pending_highlight[0] and smart.get('rows'):
                initial_mode = 'engineering'
            self._show_tia_mode(initial_mode)
            self._apply_pending_highlight()
            return

        self._tia_payload=None
        columns = prepared.get('columns') or []
        rows = prepared.get('rows') or []
        text = prepared.get('text') or ''
        notes = []
        if columns:
            notes.append(f'Строк: {len(rows)}')
            if prepared.get('hidden_columns'):
                notes.append(f"Скрыто служебных/пустых столбцов: {prepared['hidden_columns']}")
        if prepared.get('truncated'):
            notes.append('Достигнут предел чтения выбранного файла 64 МиБ.')
        if prepared.get('diagram_note'):
            notes.append(prepared['diagram_note'])
        if prepared.get('display_limited'):
            notes.append('Показана часть содержимого.')
        if not (columns or text):
            notes.append('Нет данных для отображения.')
        self._reset(title, kind, '  '.join(notes))
        if columns:
            self._show_table(columns, rows)
        elif text:
            editor = self._awl if kind in {'AWL', 'STL'} else self._vbs if kind == 'VBS' else self._text
            self._show_source(editor, self._kind, kind, title, text, prepared.get('source_pages'))
            if editor is self._awl and prepared.get('awl_model'):
                if self._logic_view is None:
                    from .awl_view import AwlView
                    self._logic_view = AwlView(self._awl, self.source_pager, highlighter_cls=_AwlHighlighter)
                    self._body.insertWidget(self._body.indexOf(self.source_pager), self._logic_view)
                self._logic_view.load(prepared['awl_model'])
        self._apply_pending_highlight()

    def focus_highlight(self, needle: str = '', *, line_no: int = 0) -> None:
        """Highlight and scroll to an exact source line or matching table row (now or after async load)."""
        needle_str = str(needle or '').strip()
        line_int = int(line_no or 0)
        if not needle_str and line_int <= 0:
            self._pending_highlight = None
            return
        self._pending_highlight = (needle_str, line_int)
        self._apply_pending_highlight()

    def _apply_pending_highlight(self) -> bool:
        """Apply any queued line/token highlight once the target source or table is visible."""
        if self._pending_highlight is None or not self.loading.isHidden():
            return False
        needle, line_no = self._pending_highlight
        if (self._logic_view is not None and not self._logic_view.isHidden()
                and self._logic_view.is_diagram_active() and (line_no > 0 or needle)):
            self._logic_view.tabs.setCurrentIndex(0)
        editor = self._source_editor
        if editor is not None and not editor.isHidden():
            self._pending_highlight = None
            is_code = editor in (self._awl, self._vbs)
            if line_no > 0:
                local_blk = self.source_pager.goto_line(line_no)
                blk = editor.document().findBlockByNumber(local_blk)
                if blk.isValid():
                    cursor = QTextCursor(blk)
                    editor.setTextCursor(cursor)
                    editor.centerCursor()
                    if is_code:
                        editor.set_highlight_lines([local_blk])
                        if needle:
                            line_text = blk.text()
                            idx = line_text.casefold().find(needle.casefold())
                            if idx >= 0:
                                tok = QTextCursor(blk)
                                tok.setPosition(blk.position() + idx)
                                tok.setPosition(blk.position() + idx + len(needle), QTextCursor.MoveMode.KeepAnchor)
                                editor.set_search_match(tok)
                            self.source_pager.search.blockSignals(True)
                            self.source_pager.search.setText(needle)
                            self.source_pager.search.blockSignals(False)
                    else:
                        dark = editor.palette().color(QPalette.ColorRole.Base).lightness() < 128
                        fmt = QTextCharFormat()
                        fmt.setBackground(QColor('#4a3915' if dark else '#fef3c7'))
                        fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)
                        sel = QTextEdit.ExtraSelection()
                        sel.cursor = cursor
                        sel.format = fmt
                        editor.setExtraSelections([sel])
                return True
            if needle:
                found = self.source_pager.find_first(needle)
                if found:
                    cur = editor.textCursor()
                    editor.centerCursor()
                    if is_code:
                        editor.set_highlight_lines([cur.blockNumber()])
                return bool(found)
            return True

        model = self._table.model()
        if not self._table.isHidden() and model is not None:
            self._pending_highlight = None
            if needle:
                self.table_search.setText(needle)
                if model.rowCount() == 0 and '.' in needle:
                    # Retry with the most specific tail or base token if a qualified name didn't match as one cell.
                    for cand in (needle.rsplit('.', 1)[-1], needle.split('.', 1)[0]):
                        self.table_search.setText(cand)
                        if model.rowCount() > 0:
                            break
                if model.rowCount() == 0:
                    self.table_search.clear()
                if model.rowCount() > 0:
                    idx0 = model.index(0, 0)
                    self._table.selectRow(0)
                    self._table.scrollTo(idx0, QAbstractItemView.ScrollHint.PositionAtCenter)
            elif line_no >= 2 and model.rowCount() > 0:
                target_row = min(model.rowCount() - 1, max(0, line_no - 2))
                idx = model.index(target_row, 0)
                self._table.selectRow(target_row)
                self._table.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)
            return True

        return False

    def _show_source(self, editor, heading, kind, title, text, pages):
        """Publish the format and line count once and feed the read-only editor."""
        count = len(text.replace('\f', '').splitlines()) if editor is self._awl else len(text.splitlines())
        if 11 <= count % 100 <= 14:
            lines = 'строк'
        else:
            lines = {1: 'строка', 2: 'строки', 3: 'строки', 4: 'строки'}.get(count % 10, 'строк')
        meta = tr(f'{kind} · {count:,} {lines} · только чтение')
        if heading is not None:
            heading.set_full_text(meta)
        self._source_title.setText(f'{tr(kind)} · {title}')
        self._source_stats.setText(meta)
        self._source_editor = editor
        self.source_pager.load(text, pages)
        self.source_pager.show()
        editor.show()
        self._sync_body_spacer()

    def _show_tia_fields(self, fields, with_table):
        """Show selected TIA engineering properties with selectable values."""
        if not fields:
            return
        panel=QWidget()
        layout=QVBoxLayout(panel)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(8)
        card=QFrame()
        card.setObjectName('kitTiaProperties')
        column=QVBoxLayout(card)
        column.setContentsMargins(15,12,15,12)
        column.setSpacing(7)
        column.addWidget(_label('Основные свойства','kitTiaPropertiesTitle'))

        def field_rows(target, rows):
            for key,value in rows:
                item=QWidget()
                item.setObjectName('transparentContainer')
                cells=QHBoxLayout(item)
                cells.setContentsMargins(0,1,0,1)
                cells.setSpacing(12)
                caption=_label(key,'kitTiaPropertyLabel')
                caption.setMinimumWidth(105)
                caption.setMaximumWidth(185)
                caption.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Preferred)
                detail=_label(str(value),'kitTiaPropertyValue')
                detail.setToolTip(str(value))
                detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                cells.addWidget(caption,0)
                cells.addWidget(detail,1)
                target.addWidget(item)

        field_rows(column, fields)
        layout.addWidget(card)
        self._cards.setWidget(panel)
        self._cards.show()
        self._sync_body_spacer()

    def _show_tia_networks(self, smart):
        """Readable facts about XML networks, without imaginary LAD wiring."""
        rows=smart.get('network_rows') or []
        if not rows:
            return
        box=QFrame()
        box.setObjectName('kitTiaProperties')
        content=QVBoxLayout(box)
        content.setContentsMargins(13,10,13,10)
        content.setSpacing(7)
        content.addWidget(_label('Сети с сохранённой структурой','kitTiaPropertiesTitle'))
        content.addWidget(_label('Числа — из элементов FlgNet XML. Это не схема LAD/FBD.','muted'))
        for num,name,fmt,parts,wires in rows[:10]:
            content.addWidget(_label(f'{name} · {fmt} · операции/операнды: {parts}, соединения: {wires}', 'kitTiaPropertyValue'))
        if len(rows)>10:
            content.addWidget(_label(f'И ещё {len(rows)-10} сетей с сохранённой структурой. Оригинальный XML содержит полный список.','muted'))
        self._tia_network_panel=box
        self._body.insertWidget(self._body.indexOf(self._table_tools),box)
        box.show()

    def _show_tia_visual(self, kind, evidence):
        """Install the existing structured LAD/FBD or HMI visualization."""
        from .tia_visual import FlgNetEvidenceCard, HmiEvidenceCard
        widget = FlgNetEvidenceCard if kind == 'network_graphs' else HmiEvidenceCard
        panel = widget(evidence, self)
        self._tia_visual_panel = panel
        self._body.insertWidget(self._body.indexOf(self._table_tools), panel)
        panel.show()
        self._sync_body_spacer()

    def _tia_has_networks(self):
        """Return whether the selected TIA artifact has semantic network data."""
        if not self._tia_payload:
            return False
        smart = self._tia_payload[1].get('smart') or {}
        return bool((smart.get('logic') or {}).get('networks'))

    def _tia_is_hmi_screen(self):
        """Return whether the selected TIA artifact is a parsed HMI screen."""
        if not self._tia_payload:
            return False
        smart = self._tia_payload[1].get('smart') or {}
        return bool(smart.get('hmi_screen'))

    def _select_tia_context(self, index):
        """Route visible TIA tabs through the same artifact and sealed source."""
        if self._tia_context_modes and 0 <= index < len(self._tia_context_modes):
            self._show_tia_mode(self._tia_context_modes[index])

    def _reopen_source_tab(self, index):
        """Return to the active context when its tab is clicked from source mode."""
        if self._active_context_source and index == self.context_tabs.currentIndex():
            self.context_requested.emit(index)

    def _toggle_source(self):
        """Open the current TIA original or request a linked drive XML."""
        if self._tia_payload:
            smart = self._tia_payload[1].get('smart') or {}
            default_mode = 'diagram' if (smart.get('hmi_screen') and smart.get('hmi_canvas')) else 'engineering'
            self._show_tia_mode(default_mode if self._tia_xml.isChecked() else 'xml')
        elif self._active_context_source and self.context_tabs.count():
            self.context_requested.emit(self.context_tabs.currentIndex())
        else:
            self.source_requested.emit()

    def _show_tia_logic(self, logic):
        """Display parsed network text in order with saved titles and comments."""
        lines = []
        for network in logic['networks']:
            caption = ' · '.join(filter(None, (f"NW{network['number']:02d}", network['language'], network['title'])))
            lines.extend((caption, *([network['comment']] if network['comment'] else []),
                          *(network['statements'] or ['Нет представления операторов для этой сети.']), ''))
        self._show_source(self._awl, None, 'Логика', logic.get('name') or '', chr(10).join(lines), None)

    def _show_tia_mode(self,mode):
        """Switch the same verified XML between engineering and source views."""
        if not self._tia_payload:return
        raw,prepared=self._tia_payload
        title=raw.get('name') or Path(prepared.get('path') or '').name or 'Объект TIA'
        metadata = raw.get('metadata') or {}
        is_flex = bool(metadata.get('winccflex_member'))
        native = metadata.get('tia_native_type') or ('WinCC flexible JSON' if is_flex else 'TIA XML')
        smart = prepared.get('smart') or {}
        self._reset(title, native.rsplit('.', 1)[-1])
        self._title.hide()
        self._kind.hide()
        self._tia_header_title.set_full_text(title)
        label = ('WinCC flexible 2008' if is_flex else 'TIA Portal · ' + native.rsplit('.', 1)[-1])
        logic = smart.get('logic') or {}
        networks = logic.get('networks') or []
        is_hmi_screen = bool(smart.get('hmi_screen'))
        vbscript = smart.get('vbscript')
        fields = self._engineering_fields(smart.get('fields') or ())
        if networks:
            label = ' · '.join(filter(None, (logic.get('language'), f'Сетей: {len(networks)}')))
        elif vbscript is not None:
            script_lines = len((vbscript.get('code') or '').splitlines())
            label = ' · '.join(filter(None, (
                'VBScript',
                vbscript.get('type') or '',
                f'Строк: {script_lines}' if script_lines else '',
            )))
        elif is_hmi_screen:
            field_map = dict(fields)
            screen_no = field_map.get('Номер блока')
            row_count = len(smart.get('rows') or ())
            label = ' · '.join(filter(None, (
                'Экран HMI',
                f'№{screen_no}' if screen_no else '',
                f'Элементов: {row_count}' if row_count else '',
            )))
        self._tia_header_meta.set_full_text(label)
        source_format = prepared.get('format', 'XML')
        self._tia_xml.setText('Исходный ' + source_format)
        self._tia_header.show()
        tabbed = bool(networks) or is_hmi_screen
        self._tia_switch.setVisible(not tabbed)
        self._tia_engineering.setChecked(mode == 'engineering')
        self._tia_xml.setChecked(mode == 'xml')
        self._source_action.setText('К разделу' if mode == 'xml' else '</> ' + source_format)
        self._source_action.setVisible(tabbed)
        self.table_search.setPlaceholderText('Поиск по символу, адресу IEC, типу, комментарию…')
        if source_format == 'AML':
            self.table_search.setPlaceholderText('Поиск устройства, MLFB, IP, адреса…')
        if networks:
            tabs = ['Логика', 'Интерфейс', 'Вызовы', '</> ' + source_format]
            modes = ['engineering', 'interface', 'calls', 'xml']
            if smart.get('network_graphs'):
                tabs.append('Схема LAD/FBD')
                modes.append('diagram')
            self._tia_context_modes = tuple(modes)
            self._show_tabs(tabs, modes.index(mode) if mode in modes else 0)
            if mode == 'diagram':
                self._show_tia_visual('network_graphs', smart['network_graphs'])
                return
            if mode == 'interface':
                self._show_table(smart.get('columns') or ['Имя', 'Тип данных', 'Раздел'], smart.get('rows') or [])
                return
            if mode == 'calls':
                self._show_table(['Вызываемый блок'], [[name] for name in logic.get('calls') or ()])
                return
            if mode == 'engineering':
                self._show_tia_logic(logic)
                return
        if is_hmi_screen:
            tabs = []
            modes = []
            if smart.get('hmi_canvas'):
                tabs.append('Схема экрана')
                modes.append('diagram')
            tabs.extend(('Теги и события', '</> ' + source_format))
            modes.extend(('engineering', 'xml'))
            self._tia_context_modes = tuple(modes)
            self._show_tabs(tabs, modes.index(mode) if mode in modes else 0)
            if mode == 'diagram' and smart.get('hmi_canvas'):
                self._show_tia_visual('hmi_canvas', smart['hmi_canvas'])
                return
            if mode == 'engineering':
                note = smart.get('message') or ''
                self._message.setText(note)
                self._message.setVisible(bool(note))
                if smart.get('columns'):
                    self._show_table(smart['columns'], smart.get('rows') or [])
                    self._body_scroll.verticalScrollBar().setValue(0)
                else:
                    self._message.setText(note or 'На этом экране не найдены привязанные теги, события или анимации.')
                    self._message.show()
                return
        if mode=='engineering':
            if vbscript is not None:
                code = vbscript.get('code') or ''
                extra_fields = [(k, v) for k, v in fields if k not in ('Имя', 'Тип')]
                if extra_fields:
                    self._show_tia_fields(extra_fields, False)
                if code:
                    self._show_source(self._vbs, None, 'VBScript', vbscript.get('name') or title, code, None)
                else:
                    self._message.setText(tr('Тело скрипта пустое. Исходный XML доступен отдельно.'))
                    self._message.show()
                return
            note=smart.get('message') or ''
            self._message.setText(note)
            self._message.setVisible(bool(note))
            # Skip redundant single-row "Имя" properties card when a table already
            # displays the object's content beneath the matching object title.
            redundant_name_only = (
                bool(smart.get('columns'))
                and len(fields) == 1
                and fields[0][0] == 'Имя'
                and (title == str(fields[0][1]) or title.startswith(str(fields[0][1]) + ' ·'))
            )
            if fields and not redundant_name_only:
                self._show_tia_fields(fields, bool(smart.get('columns')))
            for visual_kind in ('network_graphs', 'hmi_canvas'):
                if smart.get(visual_kind):
                    self._show_tia_visual(visual_kind, smart[visual_kind])
                    break
            # Raw FlgNet Part/Access/Wire counts are parser implementation
            # details, not a meaningful engineering view of LAD/FBD logic.
            # The verified number of networks remains in the block properties;
            # exact structures remain accessible through Source XML.
            if smart.get('columns'):
                self._show_table(smart['columns'],smart.get('rows') or [])
                self._body_scroll.verticalScrollBar().setValue(0)
            return
        text=prepared.get('text') or ''
        self._text.setMinimumHeight(0)
        self._show_source(self._text, self._tia_header_meta, prepared.get('format', 'XML'),
                          title, text, prepared.get('source_pages'))
