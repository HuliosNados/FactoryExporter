"""Native project selection with durable checks independent of row visibility."""
import ntpath
import re
from datetime import datetime, timezone
from collections import defaultdict

from PySide6.QtCore import QEvent, QModelIndex, Qt, Signal, QRectF, QVariantAnimation, QEasingCurve
from PySide6.QtWidgets import QTableView, QStyledItemDelegate, QStyle, QHeaderView
from PySide6.QtGui import QColor, QPainter, QPen, QPainterPath, QFont

from factory_desktop.services.component_metadata import present_component

from factory_desktop.i18n import tr
from factory_desktop.ui.tables import RecordModel, FilterProxy, RECORD_ROLE, SORT_ROLE, natural_key
from factory_desktop.ui.theme import palette
from factory_desktop.ui.ui_kit import paint_status_pill

ENVIRONMENTS = ('Все', 'Simatic Manager', 'WinCC', 'STARTER', 'TIA')
READINESS_FILTERS = ('Все', 'Готовы', 'Не готовы', 'Без RAW')
COLUMNS = [('', 'checked'), ('Название проекта', 'display_name'), ('Готовность', 'readiness_label'),
           ('Среда / версия', 'environment_label'), ('Состояние RAW', 'raw_label')]
_STATUS_TONES = {
    'Готов': 'ready', 'Есть RAW': 'ready',
    'Частично готов': 'partial', 'Частично': 'partial',
    'Не готов': 'error', 'Отсутствует по пути': 'error',
}


def environment(row):
    family = str(row.get('family') or row.get('format') or '').upper()
    if family in ('CLASSIC', 'STEP7_CLASSIC', 'SIMATIC MANAGER'):
        return 'Simatic Manager'
    if 'TIA' in family:
        return 'TIA'
    if 'WINCC' in family or family == 'HMI':
        return 'WinCC'
    if 'STARTER' in family or family in ('DRIVE', 'DRIVES'):
        return 'STARTER'
    return 'Не определена'


def project_environments(row):
    """Return all environment filter labels matched by a project row.

    STEP 7 containers with a detected STARTER database match both filters,
    including containers whose PLC composition could not be determined.
    """
    primary = row.get('environment') or environment(row)
    meta = row.get('metadata') or {}
    if primary == 'Simatic Manager' and (
        meta.get('classic_kind') == 'PLC_AND_STARTER' or meta.get('has_starter') is True
    ):
        labels = ('Simatic Manager', 'STARTER')
    else:
        labels = (primary,)
    return labels + (('WinCC',) if primary != 'WinCC' and meta.get('has_wincc_flex') else ())


def is_integrated_starter(row):
    meta = row.get('metadata') or {}
    kind = meta.get('classic_kind')
    return environment(row) == 'Simatic Manager' and (
        kind == 'PLC_AND_STARTER' or (kind is None and meta.get('has_starter') is True)
    )


def project_key(row):
    path = row.get('path')
    return environment(row) + ':' + (ntpath.normcase(ntpath.normpath(path)) if path else str(row['id']))


def _date(value):
    if not value:
        return ''
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed.astimezone().strftime('%d.%m.%Y, %H:%M') if parsed.tzinfo else parsed.strftime('%d.%m.%Y, %H:%M')
    except ValueError:
        return str(value)


def _timestamp(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        stamp = None
        for pattern in ('%d.%m.%Y, %H:%M', '%d.%m.%Y %H:%M', '%d.%m.%Y'):
            try:
                stamp = datetime.strptime(str(value), pattern)
                break
            except ValueError:
                continue
    if stamp is not None:
        return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
    return None


def _raw_state(row, count):
    if not count:
        return 'Нет RAW'
    complete = row.get('raw_complete')
    if complete is None:
        complete = row.get('raw_export_state') == 'SUCCEEDED' or row.get('coverage', {}).get('complete') is True
    return 'Есть RAW' if complete else 'Частично'


def _split_issues(issues):
    """Split newline-delimited readiness issues into unique non-empty lines."""
    if not issues:
        return []
    if isinstance(issues, (list, tuple)):
        raw = [part for item in issues for part in str(item).splitlines()]
    else:
        raw = str(issues).splitlines()
    return list(dict.fromkeys(line.strip() for line in raw if line and line.strip()))


def _abbreviate_issue(line):
    """Turn a verbose readiness blocker into a concise, meaningful Russian label."""
    text = line.strip()
    low = text.casefold()
    if low == 'не выбрана папка выгрузки' or low.startswith('не выбрана папка выгрузки'):
        return 'Не выбрана папка выгрузки'
    if 'папка выгрузки недоступна' in low or 'пересекается с исходниками' in low:
        return 'Недоступна папка выгрузки'
    if low.startswith('архив tia portal') or 'project → retrieve' in low:
        return 'Архив TIA (.zap) — распакуйте'
    if 'пределе 143' in low or '143 символ' in low or 'tia_project_path_too_long' in low:
        return 'Путь > 143 симв.'
    if 'pedata.plf' in low:
        return 'Нет System/PEData.plf'
    match = re.search(r'(?:tia portal\s+v|openness\s+для\s+v)([0-9]+(?:\.[0-9]+)?)', text, re.I)
    if match and ('не установлен' in low or 'не найден' in low):
        return f'Нет TIA V{match.group(1)} + Openness'
    if 'нет допуска siemens tia openness' in low or 'нет действующего допуска siemens tia openness' in low:
        return 'Нет допуска TIA Openness'
    match = re.search(r'проверьте среду\s+tia portal\s+v([0-9]+(?:\.[0-9]+)?)', text, re.I)
    if match:
        return f'Проверьте среду TIA V{match.group(1)}'
    if 'не установлен tia portal' in low:
        return 'Нет TIA Portal'
    if 'нет точного соответствия в сохранённом списке com' in low:
        return 'Нет в списке COM'
    if 'неоднозначный logpath' in low:
        return 'Дубликат в списке COM'
    if ('step7' in low or 'step 7' in low or 'simatic manager' in low) and (
        'не установлен' in low or 'нет step' in low or 'не зарегистрирован com' in low
        or 'не найден файл simatic manager' in low
    ):
        return 'Нет STEP 7 / COM'
    if 'не найдена папка контейнера step7' in low or 'не найдена папка контейнера step 7' in low:
        return 'Неполный контейнер STEP 7'
    if 'проверка среды simatic manager' in low:
        return 'Проверьте среду Classic'
    if low.startswith('не найден источник') or low.startswith('не найден файл проекта'):
        return 'Источник недоступен'
    if 'файл проекта пуст' in low:
        return 'Файл проекта пуст'
    if 'native-контекст' in low or 'open_only' in low:
        return 'Нужна проверка native-контекста'
    if 'не подключён маршрут выгрузки' in low or 'маршрут выгрузки не подключён' in low:
        return 'Версия не поддерживается'
    if 'устаревший формат starter' in low or 'требуется конвертация в формат step 7' in low:
        return 'Устаревший STARTER (.mcp)'
    if 'не установлен siemens starter' in low or 'не зарегистрирован 32-bit com' in low or 'starter_com_not_registered' in low:
        return 'Нет STARTER / COM'
    if 'проверить среду starter' in low or 'проверьте среду starter' in low or 'starter_environment_check_required' in low:
        return 'Проверьте среду STARTER'
    if 'адаптера starter' in low or 'выгрузка приводов starter' in low:
        return 'Нет адаптера STARTER'
    if 'c3 worker' in low:
        return 'Требуется пересборка Worker'
    head = text.split('. ', 1)[0].split(':', 1)[0].strip() if len(text) > 36 else text
    candidate = head or text
    if len(candidate) > 36:
        cut = candidate[:35].rsplit(' ', 1)[0].strip()
        candidate = (cut or candidate[:35]).rstrip(',;·') + '…'
    return candidate


def short_readiness_reason(row):
    """Dynamically summarize the primary active blocker for a non-ready project."""
    if not row or row.get('ready') is True or row.get('readiness_label') == 'Готов':
        return ''
    lines = _split_issues(row.get('issues'))
    if not lines:
        return ''
    summary = _abbreviate_issue(lines[0])
    extra = len(lines) - 1
    return f'{summary} · +{extra}' if extra > 0 else summary


def _readiness(row):
    if row.get('metadata',{}).get('source_state')=='MISSING' or row.get('source_state') in ('Не найден','Отсутствует по пути'):
        return 'Отсутствует по пути'
    if row.get('ready') is True:
        return 'Готов'
    code = str(row.get('readiness_code') or row.get('status') or '').upper()
    if code in ('PARTIAL', 'PARTIALLY_READY'):
        return 'Частично готов'
    if row.get('ready') is False or code in ('BLOCKED', 'FAILED', 'ERROR'):
        return 'Не готов'
    return 'Не проверен'


def _readiness_slices(row):
    """Return all filter keys that include this project. The RAW slice overlaps readiness."""
    keys = ('Все', 'Готовы' if row.get('ready') is True else 'Не готовы')
    return (*keys, 'Без RAW') if row['raw_state'] == 'Нет RAW' else keys


def project_rows(projects, raws=()):
    raw_by_project = defaultdict(list)
    for raw in raws:
        raw_by_project[raw.get('project_id')].append(raw)
    groups = {}
    for source in projects:
        key = project_key(source)
        if key not in groups:
            groups[key] = dict(source, _key=key, _members=[])
        groups[key]['_members'].append(source)
    for row in groups.values():
        members = row['_members']
        env = environment(row)
        row['environment'] = env
        row['environments'] = project_environments(row)
        meta = row.get('metadata') or {}
        version = str(row.get('version') or '')
        if env == 'Simatic Manager':
            if is_integrated_starter(row):
                row['environment_label'] = 'Simatic Manager + STARTER'
            elif meta.get('classic_kind') == 'UNDETERMINED':
                row['environment_label'] = 'Simatic Manager · состав требует проверки'
            else:
                if version in ('CLASSIC_INSTALLED', ''):
                    version = ''
                row['environment_label'] = env + (' ' + version if version else '')
        elif env == 'STARTER':
            if meta.get('legacy_mcp_only') or version == 'STARTER_LEGACY_MCP':
                row['environment_label'] = 'STARTER (≤ V3.0 .mcp)'
            elif version in ('STARTER', ''):
                row['environment_label'] = 'STARTER'
            else:
                row['environment_label'] = env + ' ' + version
        else:
            row['environment_label'] = env + (' ' + version if version else '')
        if row.get('family') == 'WINCC_FLEX':
            row['environment_label'] = 'WinCC flexible 2008'
        elif meta.get('has_wincc_flex'):
            row['environment_label'] = ' + '.join('WinCC flex' if v == 'WinCC' else v for v in row['environments'])
        row['display_name'] = ntpath.basename(row.get('path') or '') or row.get('name', '')
        row['ready'] = all(m.get('ready') is True for m in members)
        labels = {_readiness(m) for m in members}
        row['readiness_label'] = next(iter(labels)) if len(labels) == 1 else 'Частично готов'
        row['issues'] = '\n'.join(dict.fromkeys(m.get('issues', '') for m in members if m.get('issues')))
        row['readiness_reason_short'] = short_readiness_reason(row)
        history = [raw for m in members for raw in raw_by_project.get(m['id'], ())]
        count = max([len(history)] + [m.get('raw_count') or 0 for m in members])
        stamps = [str(m.get('export_date') or '') for m in members]
        stamps += [str(raw.get('export_timestamp') or raw.get('acquired') or '') for raw in history]
        parsed = [stamp for value in stamps if (stamp := _timestamp(value)) is not None]
        stamp = max(parsed).isoformat() if parsed else ''
        row['raw_state'] = _raw_state(row, count)
        row['raw_date'] = stamp
        row['raw_label'] = row['raw_state'] + ('   ' + _date(stamp) if stamp and count else '')
        components = {}
        for member in members:
            for position, component in enumerate(member.get('components', ())):
                # Anonymous entries have no proven identity; equal names are not a link.
                identity = str(component.get('id') or f"anonymous:{member['id']}:{position}")
                components.setdefault(identity, dict(component))
        for raw in history:
            owner = raw.get('owner')
            if not owner or owner in ('UNKNOWN', 'Объекты проекта', 'Аппаратная конфигурация'):
                continue
            key = str(raw.get('metadata', {}).get('controller_or_hmi_id') or owner)
            component = components.setdefault(key, {'id': key, 'name': '' if key == owner else owner.split(' · ', 1)[-1],
                                                    'kind': raw.get('device') or owner.split(' · ')[0],
                                                    'raw_count': 0, 'from_saved_raw': True,
                                                    'raw_complete': row.get('raw_complete'), 'raw_export_state': row.get('raw_export_state')})
            if not component.get('_history_counting'):
                component['raw_count'] = 0
                component['_history_counting'] = True
            component['raw_count'] += 1
            exported = _timestamp(raw.get('export_timestamp') or raw.get('acquired'))
            previous = _timestamp(component.get('export_date'))
            if exported is not None and (previous is None or exported > previous):
                component['export_date'] = exported.isoformat()
        row['components'] = list(components.values())
        env_tip = 'Среда исходного проекта. Интегрированные компоненты входят в один результат этого проекта.'
        if is_integrated_starter(row):
            env_tip = 'Интегрированный проект STEP 7 Classic с базой приводов STARTER. Показывается в фильтрах Simatic Manager и STARTER.'
        elif meta.get('classic_kind') == 'UNDETERMINED':
            env_tip = 'Состав проекта не подтверждён. Ошибки чтения показаны в карточке «Состав проекта».'
        elif meta.get('classic_kind') == 'PLC_WITH_HW_DRIVES':
            env_tip = 'Проект STEP 7 Classic с приводами в HW Config (GSD/GSDML), без базы STARTER.'
        elif env == 'STARTER':
            env_tip = ('Устаревший автономный проект STARTER (≤ V3.0, формат .mcp).'
                       if meta.get('legacy_mcp_only') or version == 'STARTER_LEGACY_MCP'
                       else 'Автономный проект приводов STARTER в контейнере STEP 7 (.s7p).')
        row['_tooltips'] = {
            'display_name': row.get('path') or row['display_name'],
            'readiness_label': row['issues'] or 'Предварительные условия выгрузки. Результат открытия и экспорта появится в заданиях.',
            'environment_label': env_tip,
            'raw_label': ('Сохранённые результаты последней выгрузки. Дата не сравнивается с исходным проектом.' if count
                          else 'Для этого исходного проекта сохранённые результаты пока не найдены.'),
        }
    return sorted(groups.values(), key=lambda row: natural_key(row['display_name']))


class ProjectModel(RecordModel):
    selection_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(COLUMNS, parent=parent)
        self.checked = set()
        self.expanded = set()
        self.visible_rows = []
        self.header_tips = {
            'checked': 'Выбрать все показанные проекты. Скрытые фильтрами отметки сохраняются.',
            'display_name': 'Исходный проект. Раскрытие показывает известные компоненты без открытия Siemens.',
            'readiness_label': 'Предварительные условия запуска. Подробная причина доступна при наведении.',
            'environment_label': 'Инженерная среда и версия исходного проекта.',
            'raw_label': 'Наличие сохранённого RAW и дата последней выгрузки, независимо от готовности.',
        }

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible_rows)

    def replace(self, rows, *, prune_state=True):
        self.beginResetModel()
        self.rows = rows
        if prune_state:
            keys = {row['_key'] for row in rows}
            self.checked.intersection_update(keys)
            self.expanded.intersection_update(keys)
        self._flatten()
        self.endResetModel()
        self.selection_changed.emit()

    def _flatten(self):
        self.visible_rows = []
        for row in self.rows:
            self.visible_rows.append(row)
            if row['_key'] in self.expanded:
                for order, component in enumerate(row.get('components', ()), 1):
                    label = _readiness(component)
                    raw = _raw_state(component, component.get('raw_count'))
                    date = component.get('export_date') if component.get('raw_count') else None
                    presentation = present_component(component)
                    self.visible_rows.append({
                        'subtitle': presentation['subtitle'],
                        '_parent': row, '_child_order': order,
                        'display_name': presentation['title'], 'readiness_label': label,
                        'environment_label': component.get('environment_label') or component.get('kind') or 'Компонент',
                        'raw_state': raw, 'raw_date': date,
                        'raw_label': raw + ('   ' + _date(date) if date else ''),
                        '_tooltips': {'display_name': presentation['tooltip'],
                                      'readiness_label': 'Готовность компонента не проверялась отдельно.' if label == 'Не проверен' else label},
                    })

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.visible_rows):
            return None
        row = self.visible_rows[index.row()]
        key = self.columns[index.column()][1]
        if role == RECORD_ROLE:
            return row
        if role == SORT_ROLE:
            return row.get('_parent', row).get(key, '')
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0 and '_parent' not in row:
            return Qt.CheckState.Checked if row['_key'] in self.checked else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.DisplayRole:
            value='' if index.column()==0 else row.get(key,'')
            if key=='display_name' and self._is_new(row):value+='   · новый'
            return value
        if role == Qt.ItemDataRole.ToolTipRole:
            return row.get('_tooltips', {}).get(key) or row.get(key, '')
        if role == Qt.ItemDataRole.BackgroundRole and '_parent' not in row and row['_key'] in self.checked:
            from factory_desktop.ui.theme import palette
            return QColor(palette('dark' if self.parent().property('projectDark') else 'light')['selected'])
        if role == Qt.ItemDataRole.BackgroundRole:
            parent=row.get('_parent',row)
            dark=self.parent().property('projectDark') if self.parent() else True
            if parent.get('metadata',{}).get('source_state')=='MISSING':
                return QColor('#302035' if dark else '#FFF0F1')
            if self._is_new(parent):return QColor('#133c43' if dark else '#DFF8EE')
        if role == Qt.ItemDataRole.ForegroundRole and key in ('readiness_label', 'raw_label'):
            from factory_desktop.ui.theme import palette
            dark = self.parent().property('projectDark') if self.parent() else True
            colors = palette('dark' if dark else 'light')
            value = row.get(key, '')
            if value.startswith(('Готов', 'Есть RAW')):
                return QColor('#81dcd1' if dark else '#087c73')
            if key == 'readiness_label':
                if value.startswith(('Не готов', 'Отсутствует по пути')):
                    return QColor(colors['blocked'])
                if value.startswith('Частично'):
                    return QColor(colors['partial'])
        return None

    @staticmethod
    def _is_new(row):
        import time
        return row.get('_new_until',0)>time.monotonic()

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == 0 and '_parent' not in self.visible_rows[index.row()]:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.CheckStateRole or index.column() != 0:
            return False
        row = self.visible_rows[index.row()]
        if '_parent' in row:
            return False
        checked = value == Qt.CheckState.Checked or value == Qt.CheckState.Checked.value
        self.checked.add(row['_key']) if checked else self.checked.discard(row['_key'])
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        self.selection_changed.emit()
        return True

    def toggle_expanded(self, source_index):
        row = self.visible_rows[source_index.row()]
        if '_parent' in row or not row.get('components'):
            return
        key = row['_key']
        self.beginResetModel()
        self.expanded.discard(key) if key in self.expanded else self.expanded.add(key)
        self._flatten()
        self.endResetModel()

    def checked_projects(self):
        return [row for row in self.rows if row['_key'] in self.checked]

    def clear_checked(self):
        self.checked.clear()
        if self.visible_rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.visible_rows)-1, 0), [Qt.ItemDataRole.CheckStateRole])
        self.selection_changed.emit()

    def restrict_environment(self, selected):
        self.checked.intersection_update(row['_key'] for row in self.rows
                                         if selected == 'Все' or selected in project_environments(row))
        if self.visible_rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.visible_rows)-1, 0), [Qt.ItemDataRole.CheckStateRole])
        self.selection_changed.emit()


class ProjectProxy(FilterProxy):
    """Apply the same filters to project rows, their children and bulk actions."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.environment = 'Все'
        self.readiness_filter = 'Все'
        self.source_filter = ''
        self._source_roots = ()

    def set_project_filters(self, query, readiness, source, sources):
        """Set readiness and source criteria before the query invalidates rows."""
        self.readiness_filter = readiness
        self.source_filter = ntpath.normcase(ntpath.normpath(source)) if source else ''
        self._source_roots = tuple(sorted(
            (ntpath.normcase(ntpath.normpath(path)) for path in sources), key=len, reverse=True))
        self.set_query(query)

    def _project_source(self, row):
        """Resolve scanner ownership or the most specific root for legacy rows.

        COM and older rows can lack source metadata. Match their paths using
        Windows path boundaries without reading the source on each filter change.
        """
        owner = row.get('source_path')
        if owner:
            owner = ntpath.normcase(ntpath.normpath(owner))
            if owner in self._source_roots:
                return owner
        path = row.get('path')
        if not path:
            return ''
        path = ntpath.normcase(ntpath.normpath(path))
        return next((root for root in self._source_roots
                     if path == root or path.startswith(root.rstrip('\\') + '\\')), '')

    def _matches_scope(self, row):
        """Match source, environment and case-insensitive name or Windows path."""
        if self.environment != 'Все' and self.environment not in project_environments(row):
            return False
        if self.query and self.query not in row['display_name'].casefold():
            path = str(row.get('path') or '').replace('/', '\\').casefold()
            if self.query.replace('/', '\\') not in path:
                return False
        return not self.source_filter or self._project_source(row) == self.source_filter

    def _accepts_project(self, row):
        """Test the parent record so expanded components follow its visibility."""
        return self._matches_scope(row) and self.readiness_filter in _readiness_slices(row)

    def readiness_counts(self):
        """Count scoped parent projects in every slice, regardless of the active chip."""
        counts = dict.fromkeys(READINESS_FILTERS, 0)
        for row in self.sourceModel().rows:
            if self._matches_scope(row):
                for key in _readiness_slices(row):
                    counts[key] += 1
        return counts

    def record(self, index):
        row = super().record(index)
        return row.get('_parent', row)

    def filterAcceptsRow(self, source_row, parent):
        model = self.sourceModel()
        row = model.data(model.index(source_row, 0, parent), RECORD_ROLE)
        return self._accepts_project(row.get('_parent', row))

    def lessThan(self, left, right):
        model = self.sourceModel()
        a, b = model.visible_rows[left.row()], model.visible_rows[right.row()]
        pa, pb = a.get('_parent', a), b.get('_parent', b)
        if pa['_key'] == pb['_key']:
            left_order, right_order = a.get('_child_order', 0), b.get('_child_order', 0)
            return left_order > right_order if self.sortOrder() == Qt.SortOrder.DescendingOrder else left_order < right_order
        key = model.columns[left.column()][1]
        av = (pa['raw_state'], pa['raw_date']) if key == 'raw_label' else natural_key(pa.get(key, ''))
        bv = (pb['raw_state'], pb['raw_date']) if key == 'raw_label' else natural_key(pb.get(key, ''))
        return (av, natural_key(pa['display_name']), pa['_key']) < (bv, natural_key(pb['display_name']), pb['_key'])

    def visible_projects(self):
        """Return the matching parent records once each."""
        return [row for row in self.sourceModel().rows if self._accepts_project(row)]


class ProjectDelegate(QStyledItemDelegate):
    """Draw project details, checkboxes and theme-aware two-line statuses."""

    def __init__(self, parent):
        super().__init__(parent)
        self.changed_key = None
        self._changed_row = -1
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(150)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.valueChanged.connect(self._update_check_cell)
        parent.model().sourceModel().dataChanged.connect(self.animate_check)

    def _update_check_cell(self, _):
        view = self.parent()
        if self._changed_row >= 0:
            proxy_idx = view.model().mapFromSource(view.model().sourceModel().index(self._changed_row, 0))
            if proxy_idx.isValid():
                view.viewport().update(view.visualRect(proxy_idx))
                return
        view.viewport().update()

    def animate_check(self, first, last, roles):
        from factory_desktop.ui.motion import motion_enabled
        if first != last or Qt.ItemDataRole.CheckStateRole not in roles or not motion_enabled():
            return
        self._changed_row = first.row()
        self.changed_key = self.parent().model().sourceModel().visible_rows[first.row()].get('_key')
        self.animation.stop()
        self.animation.start()

    def paint(self, painter, option, index):
        """Draw one continuous row surface behind all column contents."""
        model = index.model().sourceModel()
        owner = model.parent()
        colors = palette('dark' if owner is None or owner.property('projectDark') else 'light')
        row = index.data(RECORD_ROLE)
        column = index.column()
        rect = option.rect
        painter.save()
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
        if option.state & QStyle.StateFlag.State_Selected:
            background = QColor(colors['selected'])
        elif index.row() == self.parent().hovered_row:
            background = QColor(colors['hover'])
        else:
            background = index.data(Qt.ItemDataRole.BackgroundRole) or QColor(colors['panel'])
        painter.fillRect(rect, background)
        painter.setPen(QColor(colors['soft']))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        painter.setFont(option.font)
        painter.setPen(QColor(colors['fg']))
        area = rect.adjusted(8, 2, -6, -2)
        if column == 0:
            if '_parent' not in row:
                self._paint_check(painter, rect, row['_key'], model.checked, colors)
        elif column == 1:
            self._paint_name(painter, area, row, index.data(), model.expanded, colors)
        elif column in (2, 4):
            self._paint_status(painter, area, row, column, colors)
        else:
            self._draw_text(painter, area, tr(index.data() or ''))
        painter.restore()

    def _paint_check(self, painter, cell, key, checks, colors):
        """Draw the existing checkbox and animate its checkmark after a change."""
        rect = QRectF(cell.center().x() - 7, cell.center().y() - 7, 15, 15)
        checked = key in checks
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(colors['check_bg'] if checked else colors['check']), 1))
        painter.setBrush(QColor(colors['check_bg'] if checked else colors['panel']))
        painter.drawRoundedRect(rect, 3, 3)
        if checked:
            if self.changed_key == key and self.animation.state() == QVariantAnimation.State.Running:
                painter.setOpacity(float(self.animation.currentValue()))
            _paint_checkmark(painter, rect, colors['check_fg'])

    def _paint_name(self, painter, area, row, name, expanded, colors):
        """Keep the expand control next to the name and show the path underneath it."""
        child = '_parent' in row
        subtitle = row.get('subtitle') if child else row.get('path')
        two_lines = bool(subtitle) and area.height() >= 36
        top = area.adjusted(0, 0, 0, 21 - area.height()) if two_lines else area
        font = painter.font()
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.Normal if child else QFont.Weight.DemiBold)
        painter.setFont(font)
        if not child and row.get('components'):
            self._draw_text(painter, top.adjusted(0, 0, 14 - top.width(), 0),
                            '−' if row['_key'] in expanded else '+')
        indent = 20 if child else 14
        self._draw_text(painter, top.adjusted(indent, 0, 0, 0), name)
        if two_lines:
            font.setPixelSize(10)
            font.setWeight(QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(QColor(colors['secondary']))
            self._draw_text(painter, area.adjusted(indent, 21, 0, 0), subtitle,
                            Qt.TextElideMode.ElideRight if child else Qt.TextElideMode.ElideMiddle)

    def _paint_status(self, painter, area, row, column, colors):
        """Show RAW absence as text and reserve pills for the other states."""
        if column == 2:
            status = row['readiness_label']
            subtitle = row.get('readiness_reason_short', '')
        else:
            status = row['raw_state']
            if status == 'Нет RAW':
                painter.setPen(QColor(colors['secondary']))
                self._draw_text(painter, area, tr(status))
                return
            subtitle = _date(row['raw_date'])
        # Expansion animates children through short heights. At those heights
        # reserve the whole cell for the pill until its second line fits.
        two_lines = bool(subtitle) and area.height() >= 36
        top = area.adjusted(0, 0, 0, -(area.height() - 23)) if two_lines else area
        paint_status_pill(painter, top, status, _STATUS_TONES.get(status, 'neutral'), colors)
        if two_lines:
            font = painter.font()
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(QColor(colors['secondary']))
            self._draw_text(painter, area.adjusted(0, 23, 0, 0), tr(subtitle) if column == 2 else subtitle)

    @staticmethod
    def _draw_text(painter, rect, text, elide=Qt.TextElideMode.ElideRight):
        """Elide text to the cell's available width and align it on one line."""
        caption = painter.fontMetrics().elidedText(text, elide, rect.width())
        painter.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, caption)


class ProjectView(QTableView):
    """Keep row interactions consistent across the project's five columns."""

    def __init__(self):
        super().__init__()
        self.hovered_row = -1
        self._hover_y = None
        self.setMouseTracking(True)
        self.expanding_key = None
        self.expansion_animation = QVariantAnimation(self)
        self.expansion_animation.setDuration(160)
        self.expansion_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.expansion_animation.valueChanged.connect(self.animate_rows)

    def _update_hovered_row(self, y):
        """Invalidate both row surfaces when the viewport pointer crosses a row boundary."""
        self._hover_y = y
        row = self.rowAt(y) if y is not None else -1
        previous = self.hovered_row
        if row != previous:
            self.hovered_row = row
            viewport = self.viewport()
            for index in (previous, row):
                if index >= 0:
                    viewport.update(0, self.rowViewportPosition(index), viewport.width(), self.rowHeight(index))

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.MouseMove:
            self._update_hovered_row(event.position().toPoint().y())
        elif event.type() == QEvent.Type.Leave:
            self._update_hovered_row(None)
        return super().viewportEvent(event)

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        if dy and self._hover_y is not None:
            self._update_hovered_row(self._hover_y)

    def animate_rows(self, height):
        proxy = self.model()
        for index in range(proxy.rowCount()):
            row = proxy.sourceModel().visible_rows[proxy.mapToSource(proxy.index(index, 1)).row()]
            if row.get('_parent', {}).get('_key') == self.expanding_key:
                self.setRowHeight(index, int(height))

    def set_expanded(self, index, expanded=None):
        proxy = self.model()
        source = proxy.mapToSource(index)
        row = proxy.sourceModel().visible_rows[source.row()]
        if '_parent' in row or not row.get('components'):
            return
        current = row['_key'] in proxy.sourceModel().expanded
        if expanded is not None and expanded == current:
            return
        self.expansion_animation.stop()
        self.animate_rows(self.verticalHeader().defaultSectionSize())
        proxy.sourceModel().toggle_expanded(source)
        source_row = next(i for i, item in enumerate(proxy.sourceModel().visible_rows) if item is row)
        restored = proxy.mapFromSource(proxy.sourceModel().index(source_row, 1))
        self.setCurrentIndex(restored)
        self.scrollTo(restored, QTableView.ScrollHint.EnsureVisible)
        from factory_desktop.ui.motion import motion_enabled
        if not current and motion_enabled():
            self.expanding_key = row['_key']
            self.expansion_animation.setStartValue(12)
            self.expansion_animation.setEndValue(self.verticalHeader().defaultSectionSize())
            self.expansion_animation.start()

    def mousePressEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if index.isValid() and index.column() == 1 and event.position().x() < self.visualRect(index).left() + 29:
            self.set_expanded(index)
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Left) and self.currentIndex().isValid():
            self.set_expanded(self.currentIndex(), event.key() == Qt.Key.Key_Right)
            event.accept()
            return
        super().keyPressEvent(event)


def _paint_checkmark(painter, rect, color):
    """Draw the same checkmark in project rows and the select-all header."""
    path = QPainterPath()
    path.moveTo(rect.left()+3, rect.top()+7)
    path.lineTo(rect.left()+6, rect.top()+10)
    path.lineTo(rect.left()+12, rect.top()+4)
    painter.setPen(QPen(QColor(color), 2.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)


class ProjectHeader(QHeaderView):
    def __init__(self, parent):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setAccessibleName('Сортировка проектов и выбор всех показанных')

    def mousePressEvent(self, event):
        if self.logicalIndexAt(event.position().toPoint()) == 0:
            self.sectionClicked.emit(0)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintSection(self, painter, rect, section):
        super().paintSection(painter, rect, section)
        if section != 0:
            return
        from factory_desktop.ui.theme import palette
        proxy = self.model()
        checked = proxy.sourceModel().checked
        rows = proxy.visible_projects()
        marked = sum(row['_key'] in checked for row in rows)
        dark = proxy.sourceModel().parent().property('projectDark')
        colors = palette('dark' if dark else 'light')
        color = QColor(colors['check_bg'] if marked else colors['check'])
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(rect.center().x()-7, rect.center().y()-7, 15, 15)
        painter.setPen(QPen(color, 1))
        painter.setBrush(color if marked else Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(box, 3, 3)
        if marked and marked == len(rows):
            _paint_checkmark(painter, box, colors['check_fg'])
        elif marked:
            painter.setPen(QPen(QColor(colors['check_fg']), 2.0))
            painter.drawLine(box.center().x()-4, box.center().y(), box.center().x()+4, box.center().y())
        painter.restore()

