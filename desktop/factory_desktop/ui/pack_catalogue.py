"""System editing plus the approved separate-card catalogue view."""
import re
from PySide6.QtCore import Qt,Signal
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QLabel,QLineEdit,QListWidget,QListWidgetItem,QDialogButtonBox,QCheckBox
from .pack_catalogue_view import PackCatalogue,ROLE,ROUTE,MODES,_name,_size,completeness
from .tables import natural_key
from .library_widgets import LibraryDialog
from .motion import MotionButton


def valid_system_name(value):
    name=value.strip()
    return bool(name and len(name.encode('utf-16-le'))//2<=255 and not re.search(r'[<>:"/\\|?*\x00-\x1f]',name)
                and not name.endswith('.') and name not in ('.','..')
                and not re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?',name,re.I))


class SystemEditor(LibraryDialog):
    save_requested=Signal(dict)
    def __init__(self,projects,parent=None,existing_system=None):
        super().__init__(parent);self.existing_system=existing_system;self.setWindowTitle('Изменить System Pack' if existing_system else 'Создать System Pack');self.resize(690,590)
        layout=QVBoxLayout(self);layout.setContentsMargins(22,20,22,20);layout.setSpacing(14)
        heading=QLabel(self.windowTitle());heading.setObjectName('dialogTitle');layout.addWidget(heading)
        intro=QLabel('Система хранит ссылки на выбранные Project Pack. RAW и PDF не копируются.');intro.setObjectName('muted');intro.setWordWrap(True);layout.addWidget(intro)
        layout.addWidget(QLabel('Название системы'))
        self.name_edit=QLineEdit(_name(existing_system) if existing_system else '');self.name_edit.setMaxLength(255);layout.addWidget(self.name_edit)
        self.search=QLineEdit();self.search.setPlaceholderText('Поиск проектов');self.search.setClearButtonEnabled(True);layout.addWidget(self.search)
        layout.addWidget(QLabel('Выберите Project Pack. Один проект может входить в несколько систем.'))
        self.project_list=QListWidget();self.project_list.setObjectName('systemPicker');layout.addWidget(self.project_list,1)
        chosen=set((existing_system or {}).get('member_project_pack_ids',()))
        records={str(p['project_pack_id']):p for p in projects}
        for identifier in chosen-records.keys():records[identifier]={'display_name':'Проект недоступен'}
        for identifier in sorted(records,key=lambda key:natural_key(_name(records[key]))):
            item=QListWidgetItem(_name(records[identifier]));item.setData(ROLE,identifier);item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if identifier in chosen else Qt.CheckState.Unchecked);self.project_list.addItem(item)
        self.search.textChanged.connect(self._filter)
        self.error_label=QLabel();self.error_label.setObjectName('notice');self.error_label.setWordWrap(True);self.error_label.hide();layout.addWidget(self.error_label)
        self.buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText('Сохранить' if existing_system else 'Создать систему');self.buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName('primaryButton');self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        self.buttons.accepted.connect(self.submit);self.buttons.rejected.connect(self.reject);layout.addWidget(self.buttons)
    def _filter(self,text):
        for n in range(self.project_list.count()):
            item=self.project_list.item(n);item.setHidden(text.strip().casefold() not in item.text().casefold())
    def show_error(self,text):
        self.error_label.setText(str(text));self.error_label.show();self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(True)
    def submit(self):
        if not valid_system_name(self.name_edit.text()):self.show_error('Введите допустимое имя Windows без запрещённых символов и служебных имён.');return
        members=[self.project_list.item(n).data(ROLE) for n in range(self.project_list.count()) if self.project_list.item(n).checkState()==Qt.CheckState.Checked]
        if not members and self.existing_system is None:self.show_error('Выберите хотя бы один Project Pack.');return
        payload={'display_name':self.name_edit.text().strip(),'member_project_pack_ids':members}
        if self.existing_system is not None:payload['system_id']=self.existing_system['system_id']
        self.error_label.hide();self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(False);self.save_requested.emit(payload)


class SystemRemoval(LibraryDialog):
    confirmed=Signal()
    def __init__(self,system,parent=None):
        super().__init__(parent);self.setWindowTitle('Удалить System Pack?');self.resize(690,270)
        layout=QVBoxLayout(self);layout.setContentsMargins(22,20,22,20);layout.setSpacing(18)
        top=QHBoxLayout();heading=QLabel(self.windowTitle());heading.setObjectName('dialogTitle');top.addWidget(heading,1)
        close=MotionButton('×');close.setObjectName('smallGhost');close.setFixedWidth(30);close.clicked.connect(self.reject);top.addWidget(close);layout.addLayout(top)
        description=QLabel('Будет удалена только система «'+_name(system)+'» и её состав.');description.setWordWrap(True);layout.addWidget(description)
        self.notice=QLabel(f"{len(system.get('member_project_pack_ids',[]))} Project Pack, RAW, история версий, PDF и индексы останутся на месте. Физического удаления инженерных данных не происходит.");self.notice.setObjectName('libraryNotice');self.notice.setWordWrap(True);layout.addWidget(self.notice)
        buttons=QHBoxLayout();buttons.addStretch();self.cancel_button=MotionButton('Отмена');self.cancel_button.clicked.connect(self.reject);buttons.addWidget(self.cancel_button)
        self.confirm_button=MotionButton('Удалить только систему');self.confirm_button.setObjectName('dangerButton');self.confirm_button.clicked.connect(self._confirm);buttons.addWidget(self.confirm_button);layout.addLayout(buttons)
    def _confirm(self):
        self.confirm_button.setEnabled(False);self.confirmed.emit();self.accept()


def _format_disk_hint(inspection):
    """Describe optional RAW disk cleanup size and safety boundaries."""
    disk_bytes=inspection.get('disk_bytes_estimate',0)
    skipped=inspection.get('skipped_paths') or []
    if isinstance(disk_bytes,int) and disk_bytes>0:
        hint=f'Ориентировочно будет освобождено {_size(disk_bytes)} в папке библиотеки / подтверждённой рабочей папке. Оригинальные проекты Siemens не затрагиваются.'
    else:
        hint='Эксклюзивных локальных файлов RAW для удаления с диска не найдено. Оригинальные проекты Siemens не затрагиваются.'
    if skipped:
        hint+=f' Защищённые или внешние пути ({len(skipped)}) будут пропущены.'
    return hint


class ProjectPackRemoval(LibraryDialog):
    """Confirmation dialog for deleting a Project Pack (metadata + optional RAW files).

    Emits ``confirmed(bool)`` where the boolean indicates whether the user
    explicitly opted into removing exclusive RAW files from disk.
    """
    confirmed=Signal(bool)
    def __init__(self,inspection,parent=None):
        super().__init__(parent)
        self._blocked=bool(inspection.get('blocked'))
        self.setWindowTitle('Удалить Project Pack?')
        self.resize(690,390)
        layout=QVBoxLayout(self);layout.setContentsMargins(22,20,22,20);layout.setSpacing(14)

        top=QHBoxLayout()
        heading=QLabel(self.windowTitle());heading.setObjectName('dialogTitle');top.addWidget(heading,1)
        self.close_button=MotionButton('×');self.close_button.setObjectName('smallGhost');self.close_button.setFixedWidth(30);self.close_button.clicked.connect(self.reject);top.addWidget(self.close_button)
        layout.addLayout(top)

        name=_name(inspection)
        count=inspection.get('version_count',0)
        size_text=_size(inspection.get('size_bytes'))
        self.description=QLabel(f'Будет удалён Project Pack «{name}» (версий RAW: {count}, размер: {size_text}) из каталога библиотеки.')
        self.description.setTextFormat(Qt.TextFormat.PlainText);self.description.setWordWrap(True)
        layout.addWidget(self.description)

        lines=[]
        if self._blocked:
            lines.append(str(inspection.get('block_reason') or 'Удаление заблокировано подключённым индексом Copilot.'))
        else:
            systems=inspection.get('affected_systems') or []
            if systems:
                names=', '.join(_name(item) for item in systems)
                lines.append(f'Затронутые System Pack ({len(systems)}): {names} — проект будет исключён из их состава, сами системы сохранятся.')
            docs=inspection.get('linked_documents') or []
            if docs:
                lines.append(f'Связанные PDF-документы ({len(docs)}) будут отвязаны от проекта, но останутся в библиотеке документов.')
            inactive=inspection.get('inactive_index_count',0)
            if inactive:
                lines.append(f'Сохранённые (неактивные) снимки индекса Copilot ({inactive}) ссылаются на этот пакет; используемые ими файлы на диске не удаляются.')
            if not lines:
                lines.append('Связанных System Pack, PDF-документов и снимков индекса не обнаружено.')
            lines.append('Повторная реальная выгрузка этого проекта в будущем зарегистрируется как новая версия.')

        self.notice=QLabel('\n'.join(lines))
        self.notice.setObjectName('libraryNotice');self.notice.setTextFormat(Qt.TextFormat.PlainText);self.notice.setWordWrap(True)
        layout.addWidget(self.notice)

        self.delete_files_checkbox=QCheckBox('Удалить также сохранённые файлы RAW с диска')
        self.delete_files_checkbox.setChecked(False)
        self.delete_files_checkbox.setEnabled(not self._blocked)
        layout.addWidget(self.delete_files_checkbox)

        self.files_hint=QLabel(_format_disk_hint(inspection))
        self.files_hint.setObjectName('muted');self.files_hint.setTextFormat(Qt.TextFormat.PlainText);self.files_hint.setWordWrap(True)
        layout.addWidget(self.files_hint)

        buttons=QHBoxLayout();buttons.addStretch()
        self.cancel_button=MotionButton('Отмена');self.cancel_button.clicked.connect(self.reject);buttons.addWidget(self.cancel_button)
        self.confirm_button=MotionButton('Удалить Project Pack');self.confirm_button.setObjectName('dangerButton')
        self.confirm_button.setEnabled(not self._blocked)
        self.confirm_button.clicked.connect(self._confirm);buttons.addWidget(self.confirm_button)
        layout.addLayout(buttons)

    def _confirm(self):
        if self._blocked:return
        self.confirm_button.setEnabled(False)
        self.confirmed.emit(self.delete_files_checkbox.isChecked())
        self.accept()


class VersionRemoval(LibraryDialog):
    """Confirmation dialog for deleting a single RAW version from a Project Pack.

    Emits ``confirmed(bool)`` where the boolean indicates whether the user
    explicitly opted into removing exclusive RAW files from disk.
    """
    confirmed=Signal(bool)
    def __init__(self,inspection,parent=None):
        super().__init__(parent)
        self._blocked=bool(inspection.get('blocked'))
        self.setWindowTitle('Удалить версию RAW?')
        self.resize(690,380)
        layout=QVBoxLayout(self);layout.setContentsMargins(22,20,22,20);layout.setSpacing(14)

        top=QHBoxLayout()
        heading=QLabel(self.windowTitle());heading.setObjectName('dialogTitle');top.addWidget(heading,1)
        self.close_button=MotionButton('×');self.close_button.setObjectName('smallGhost');self.close_button.setFixedWidth(30);self.close_button.clicked.connect(self.reject);top.addWidget(self.close_button)
        layout.addLayout(top)

        from .project_pack_view import format_exported
        name=_name(inspection)
        stamp=format_exported(inspection.get('exported_at',''))
        size_text=_size(inspection.get('size_bytes'))
        full_text=completeness(inspection)
        self.description=QLabel(f'Будет удалена версия RAW от {stamp} ({full_text}, {size_text}) из Project Pack «{name}».')
        self.description.setTextFormat(Qt.TextFormat.PlainText);self.description.setWordWrap(True)
        layout.addWidget(self.description)

        lines=[]
        if self._blocked:
            lines.append(str(inspection.get('block_reason') or 'Удаление заблокировано подключённым индексом Copilot.'))
        else:
            if inspection.get('is_primary'):
                lines.append('Удаляемая версия является основной. После удаления отметка основной версии будет сброшена без автоматического переназначения.')
            remaining=inspection.get('remaining_version_count',0)
            lines.append(f'В Project Pack останется версий RAW: {remaining}. PDF-документы и состав System Pack не затрагиваются.')
            inactive=inspection.get('inactive_index_count',0)
            if inactive:
                lines.append(f'Сохранённые (неактивные) снимки индекса Copilot ({inactive}) ссылаются на эту версию; используемые ими файлы на диске не удаляются.')

        self.notice=QLabel('\n'.join(lines))
        self.notice.setObjectName('libraryNotice');self.notice.setTextFormat(Qt.TextFormat.PlainText);self.notice.setWordWrap(True)
        layout.addWidget(self.notice)

        self.delete_files_checkbox=QCheckBox('Удалить также сохранённые файлы RAW с диска')
        self.delete_files_checkbox.setChecked(False)
        self.delete_files_checkbox.setEnabled(not self._blocked)
        layout.addWidget(self.delete_files_checkbox)

        self.files_hint=QLabel(_format_disk_hint(inspection))
        self.files_hint.setObjectName('muted');self.files_hint.setTextFormat(Qt.TextFormat.PlainText);self.files_hint.setWordWrap(True)
        layout.addWidget(self.files_hint)

        buttons=QHBoxLayout();buttons.addStretch()
        self.cancel_button=MotionButton('Отмена');self.cancel_button.clicked.connect(self.reject);buttons.addWidget(self.cancel_button)
        self.confirm_button=MotionButton('Удалить версию RAW');self.confirm_button.setObjectName('dangerButton')
        self.confirm_button.setEnabled(not self._blocked)
        self.confirm_button.clicked.connect(self._confirm);buttons.addWidget(self.confirm_button)
        layout.addLayout(buttons)

    def _confirm(self):
        if self._blocked:return
        self.confirm_button.setEnabled(False)
        self.confirmed.emit(self.delete_files_checkbox.isChecked())
        self.accept()


class ProjectPackMergeDialog(LibraryDialog):
    """Picker dialog for merging one Project Pack into another of the same environment.

    Emits ``confirmed(str)`` with the chosen target ``project_pack_id``.
    """
    confirmed=Signal(str)
    def __init__(self,source_pack,candidates,parent=None,*,recommended_ids=()):
        super().__init__(parent)
        self._recommended=set(recommended_ids or ())
        self.setWindowTitle('Объединить Project Pack')
        self.resize(690,540)
        layout=QVBoxLayout(self);layout.setContentsMargins(22,20,22,20);layout.setSpacing(14)

        top=QHBoxLayout()
        heading=QLabel(self.windowTitle());heading.setObjectName('dialogTitle');top.addWidget(heading,1)
        self.close_button=MotionButton('×');self.close_button.setObjectName('smallGhost');self.close_button.setFixedWidth(30);self.close_button.clicked.connect(self.reject);top.addWidget(self.close_button)
        layout.addLayout(top)

        src_name=_name(source_pack)
        src_count=len(source_pack.get('versions') or ()) or int(source_pack.get('version_count') or 0)
        src_size=_size(source_pack.get('size_bytes'))
        self.description=QLabel(f'Исходный Project Pack: «{src_name}» (версий RAW: {src_count}, размер: {src_size}).')
        self.description.setTextFormat(Qt.TextFormat.PlainText);self.description.setWordWrap(True)
        layout.addWidget(self.description)

        self.notice=QLabel('Все версии RAW, псевдонимы, членство в System Pack и связи PDF будут перенесены в выбранный целевой Project Pack, а исходная запись будет удалена. Файлы RAW на диске не копируются, не перемещаются и не удаляются.')
        self.notice.setObjectName('libraryNotice');self.notice.setTextFormat(Qt.TextFormat.PlainText);self.notice.setWordWrap(True)
        layout.addWidget(self.notice)

        self.search=QLineEdit();self.search.setPlaceholderText('Поиск целевого Project Pack');self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)

        layout.addWidget(QLabel('Выберите целевой Project Pack:'))
        self.target_list=QListWidget();self.target_list.setObjectName('systemPicker')
        layout.addWidget(self.target_list,1)

        from factory_desktop.i18n import tr
        for cand in candidates:
            pid=str(cand['project_pack_id'])
            cname=_name(cand)
            vcount=len(cand.get('versions') or ()) or int(cand.get('version_count') or 0)
            csize=_size(cand.get('size_bytes'))
            prof=str(cand.get('tia_profile_label') or '').strip()
            parts=[cname]
            if prof:parts.append(prof)
            parts.append(tr(f'{vcount} вер.'))
            parts.append(csize)
            if pid in self._recommended:
                parts.append(tr('совпадает проект'))
            item=QListWidgetItem(' · '.join(parts))
            item.setData(ROLE,pid)
            item.setToolTip(cname)
            self.target_list.addItem(item)

        if self.target_list.count()>0 and (self.target_list.count()==1 or self.target_list.item(0).data(ROLE) in self._recommended):
            self.target_list.setCurrentRow(0)

        self.search.textChanged.connect(self._filter)
        self.target_list.currentItemChanged.connect(lambda *_:self._sync_confirm())
        self.target_list.itemActivated.connect(lambda *_:self._confirm())

        self.error_label=QLabel();self.error_label.setObjectName('notice');self.error_label.setWordWrap(True);self.error_label.hide()
        layout.addWidget(self.error_label)

        buttons=QHBoxLayout();buttons.addStretch()
        self.cancel_button=MotionButton('Отмена');self.cancel_button.clicked.connect(self.reject);buttons.addWidget(self.cancel_button)
        self.confirm_button=MotionButton('Объединить');self.confirm_button.setObjectName('primaryButton')
        self.confirm_button.clicked.connect(self._confirm);buttons.addWidget(self.confirm_button)
        layout.addLayout(buttons)
        self._sync_confirm()

    def _selected_target_id(self):
        item=self.target_list.currentItem()
        if item is None or item.isHidden():return None
        return item.data(ROLE)

    def _sync_confirm(self):
        self.confirm_button.setEnabled(self._selected_target_id() is not None)

    def _filter(self,text):
        needle=text.strip().casefold()
        for n in range(self.target_list.count()):
            item=self.target_list.item(n)
            item.setHidden(bool(needle) and needle not in item.text().casefold())
        self._sync_confirm()

    def show_error(self,text):
        self.error_label.setText(str(text));self.error_label.show();self._sync_confirm()

    def _confirm(self):
        target_id=self._selected_target_id()
        if not target_id:return
        self.confirm_button.setEnabled(False)
        self.confirmed.emit(target_id)
        self.accept()


SystemPackDialog=SystemEditor
