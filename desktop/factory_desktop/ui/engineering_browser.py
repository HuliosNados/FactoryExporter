"""Metadata-first library navigation over the existing 0.5.6 RAW viewer."""
from pathlib import Path
import copy,math,threading,time
from PySide6.QtCore import Qt,Signal,QUrl,Slot,QSignalBlocker,QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QWidget,QFrame,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,QStackedWidget,QTreeWidget,QTreeWidgetItem,QFileDialog,QMessageBox,QAbstractItemView,QSizePolicy,QMenu,QComboBox,QButtonGroup,QProgressBar,QToolButton
from coordinator.pack_catalog import Catalog,NotFound,initialise,DATABASE,MARKER
from coordinator.file_identity import change_signature
from coordinator.files import atomic_json,read_json,within
from factory_desktop.i18n import tr
from .motion import MotionButton
from .ui_kit import LoadingIndicator,KitIcon,BusyIcon
from .pack_catalogue import PackCatalogue,SystemEditor,SystemRemoval,ProjectPackRemoval,ProjectPackMergeDialog,VersionRemoval,_size
from .raw_browser import RawBrowser
from .index_browser import IndexBrowser

INTEGRITY={'VERIFIED':'Квитанция проверена','UNKNOWN':'Не проверена','FAILED':'Ошибка','MISSING':'Недоступна'}
COMPLETENESS={'COMPLETE':'Полная','PARTIAL':'Частичная','UNKNOWN':'Не определена'}

class LibraryNotice(QLabel):
    def setText(self,text):
        raw = str(text or '')
        display = tr(raw)
        super().setText(display);self.setToolTip(display)
        self.setVisible(bool(raw) and not raw.startswith(('Проектов:','Открыта сохранённая версия ')))

class StoragePathLabel(QLabel):
    """Selectable, elided storage address; the tooltip always retains the full path."""
    def __init__(self):
        super().__init__();self._path=tr('Папка не выбрана')
        self.setObjectName('kitStoragePath');self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
    def set_path(self,path):
        self._path=str(path or tr('Папка не выбрана'));self.setToolTip(self._path);self._elide()
    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self._path,Qt.TextElideMode.ElideMiddle,max(0,self.contentsRect().width())))
    def resizeEvent(self,event):
        super().resizeEvent(event);self._elide()


class LibraryIndexBrowser(IndexBrowser):
    """Publish active-snapshot state after the existing async index refresh."""

    active_snapshot_changed = Signal(bool)

    def _open_snapshot(self, *selection_change):
        """Publish the new connection when refresh opens a snapshot without a row signal."""
        if not selection_change:
            self.active_snapshot_changed.emit(bool(self._active_snapshot))
        super()._open_snapshot(*selection_change)


class EngineeringBrowser(QWidget):
    # Worker threads emit Python snapshots only. The queued slot owns all widgets.
    scan_event=Signal(object)
    route_changed = Signal()
    package_count_changed = Signal(int)
    index_connection_changed = Signal(object)
    _auto_refresh_progress = Signal(object)
    def __init__(self,workspace,tasks,parent=None):
        super().__init__(parent);self.workspace=Path(workspace);self.tasks=tasks
        self._generation=0;self._version_request=0;self._packs={};self._current=None;self._catalog=None;self._scan=None;self._library_epoch=0;self._write_lock=threading.RLock()
        self._destination='';self._root='';self._source_projects=[];self._creation_authorized=False;self._current_system=None;self._deletion_running=False;self._pending_notice='';self._scan_active=None;self._scan_task=None;self._transfer_busy=False
        self._catalog_signature=None;self._scanning_signature=None
        self._scan_has_snapshot=False;self._last_stream_at=None;self._pending_scan_batch=None
        self._system_trace_pins={};self._trace_pin=None;self._trace_scope=None;self._trace_request=0
        self._raw_loaded_key=None;self._raw_loaded_components=set();self._return_to_trace=None
        self._scan_stream_timer=QTimer(self);self._scan_stream_timer.setSingleShot(True)
        self._scan_stream_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._scan_stream_timer.timeout.connect(self._flush_scan_batch)
        self._shell_attached = False
        self._index_connection_revision = 0
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(14)
        self.navigation=QWidget();navigation=QHBoxLayout(self.navigation);navigation.setContentsMargins(0,0,0,0);navigation.setSpacing(12);self.back=MotionButton('← К списку проектов');self.back.setObjectName('breadcrumb');self.back.clicked.connect(self.show_catalogue);navigation.addWidget(self.back)
        self.up_button=MotionButton('↑ На уровень выше');self.up_button.setObjectName('breadcrumb');self.up_button.clicked.connect(self.go_up);navigation.addWidget(self.up_button)
        self.pack_link=MotionButton('Project Pack');self.pack_link.setObjectName('breadcrumb');self.pack_link.clicked.connect(self.show_owner);navigation.addWidget(self.pack_link)
        self.crumb=QLabel('Инженерная библиотека');self.crumb.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);navigation.addWidget(self.crumb,1)
        self.raw_selectors=QWidget();selectorbar=QHBoxLayout(self.raw_selectors);selectorbar.setContentsMargins(0,0,0,0);self.raw_project=QComboBox();self.raw_project.setMaximumWidth(220);self.raw_project.setToolTip('Project Pack');selectorbar.addWidget(self.raw_project);self.raw_version=QComboBox();self.raw_version.setMaximumWidth(230);self.raw_version.setToolTip('Сохранённая версия RAW');selectorbar.addWidget(self.raw_version);navigation.addWidget(self.raw_selectors);self.raw_selectors.hide();self.raw_project.currentIndexChanged.connect(self._raw_project_changed);self.raw_version.currentIndexChanged.connect(self._raw_version_changed)
        self.tools = self.raw_selectors
        layout.addWidget(self.navigation)
        self.storage_bar=QFrame();self.storage_bar.setObjectName('kitStorageBar')
        actions=QHBoxLayout(self.storage_bar);actions.setContentsMargins(12,8,12,8);actions.setSpacing(8)
        actions.addWidget(KitIcon('database'));caption=QLabel('Хранилище:');caption.setObjectName('kitStorageCaption');actions.addWidget(caption)
        self.storage_path_label=StoragePathLabel();actions.addWidget(self.storage_path_label,1)
        self.open_storage_button=MotionButton('Открыть папку');self.open_storage_button.clicked.connect(self.open_storage)
        self.choose_storage_button=MotionButton('Выбрать…');self.choose_storage_button.clicked.connect(self.choose_root)
        self.relocate_storage_button=MotionButton('Переезд…');self.relocate_storage_button.clicked.connect(self.relocate_library)
        for button in (self.open_storage_button,self.choose_storage_button,self.relocate_storage_button):
            button.setObjectName('smallGhost');actions.addWidget(button)
        self.root_button=self.choose_storage_button
        self.scan_banner=QFrame();self.scan_banner.setObjectName('kitScanBanner');banner=QHBoxLayout(self.scan_banner);banner.setContentsMargins(12,8,12,8);banner.setSpacing(10)
        banner.addWidget(BusyIcon(size=24));message=QLabel('Проверка квитанций и маркеров в фоне…');message.setObjectName('kitScanText');banner.addWidget(message)
        self.scan_count=QLabel('0 / 0');self.scan_count.setObjectName('kitScanText');banner.addWidget(self.scan_count)
        self.scan_progress=QProgressBar();self.scan_progress.setObjectName('kitIndexTrack');self.scan_progress.setTextVisible(False);self.scan_progress.setRange(0,0);banner.addWidget(self.scan_progress,1)
        available=QLabel('Список уже доступен');available.setObjectName('kitScanText');banner.addWidget(available)
        self.scan_banner.hide();self.scan_event.connect(self._scan_event,Qt.ConnectionType.QueuedConnection)
        self.notice=LibraryNotice();self.notice.setWordWrap(True);self.notice.setTextFormat(Qt.TextFormat.PlainText);self.notice.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse);self.notice.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);self.notice.setObjectName('muted');self.notice.hide();layout.addWidget(self.notice)
        self.read_activity=LoadingIndicator();layout.addWidget(self.read_activity);self._read_token=None
        from .project_pack_view import ProjectPackView
        self.project_pack=ProjectPackView(self);self.project_header=self.project_pack.header;self.project_header.setObjectName('transparentContainer');self.project_header.layout().setContentsMargins(0,0,0,0)
        self.project_frame=QFrame();self.project_frame.setObjectName('transparentContainer');self.project_layout=QVBoxLayout(self.project_frame);self.project_layout.setContentsMargins(0,0,0,0);self.project_layout.setSpacing(14);layout.addWidget(self.project_frame,1);self.project_layout.addWidget(self.project_header);self.project_header.hide()
        self.stack=QStackedWidget();self.stack.setObjectName('transparentContainer');self.project_layout.addWidget(self.stack,1)
        from .system_pack_view import SystemPackView
        self.system_page=SystemPackView();self.system_header=self.system_page.header;self.project_layout.insertWidget(1,self.system_header);self.system_header.hide();self.stack.addWidget(self.system_page)
        self.system_page.raw_requested.connect(lambda: self.open_system_raw(self._current_system))
        self.system_page.open_project.connect(self.open_project);self.system_page.tab_requested.connect(self._system_tab)
        self.catalogue=PackCatalogue();self.stack.addWidget(self.catalogue)
        transfer_button=MotionButton(tr('Перенос (ZIP)'));transfer_button.clicked.connect(self.show_transfer)
        library_index=MotionButton(tr('Поисковый индекс'));library_index.clicked.connect(self.show_library_index)
        self.library_nav=QFrame();self.library_nav.setObjectName('libraryNav');tabs=QHBoxLayout(self.library_nav);tabs.setContentsMargins(0,0,0,12);tabs.setSpacing(10)
        catalogue_tab=MotionButton(tr('Библиотека проектов'));catalogue_tab.clicked.connect(self.show_catalogue)
        self.library_tabs=(catalogue_tab,transfer_button,library_index)
        self.library_tab_group=QButtonGroup(self);self.library_tab_group.setExclusive(True)
        for button in self.library_tabs:button.setObjectName('libraryNavTab');button.setCheckable(True);self.library_tab_group.addButton(button);tabs.addWidget(button)
        tabs.addStretch();layout.insertWidget(0,self.library_nav);layout.insertWidget(1,self.storage_bar);layout.insertWidget(2,self.scan_banner)
        self.versions_page=self.project_pack;self.versions=self.project_pack.versions
        self.project_pack.open_requested.connect(self.open_version);self.project_pack.primary_requested.connect(self._primary_version);self.project_pack.compare_requested.connect(self.compare_versions);self.project_pack.tab_requested.connect(self._project_tab);self.project_pack.edit_system_requested.connect(self.edit_system)
        self.project_pack.trace_signals_requested.connect(self.show_project_signal_trace);self.project_pack.merge_project_requested.connect(self.merge_current_project);self.project_pack.delete_project_requested.connect(self.delete_current_project);self.project_pack.delete_version_requested.connect(self.delete_version)
        self.stack.addWidget(self.versions_page)
        self.raw_browser=RawBrowser(self.workspace,tasks,self);self.raw_browser.trace_signal_requested.connect(self.trace_signal_from_raw);self.stack.addWidget(self.raw_browser)
        from .signal_trace_view import SignalTraceView
        self.signal_trace=SignalTraceView(self)
        self.signal_trace.jump_requested.connect(self.open_trace_jump)
        self.signal_trace.refresh_requested.connect(self._refresh_signal_trace)
        self.signal_trace.versions_button.clicked.connect(self._choose_trace_versions)
        self.signal_trace.expand_system_requested.connect(lambda sid:self.show_system_signal_trace(sid,initial_query=self.signal_trace.search.text().strip(),version_pin=self._trace_pin))
        self.stack.addWidget(self.signal_trace)
        from .document_browser import DocumentBrowser
        self.documents=DocumentBrowser(tasks,self._documents,self,prepare_documents=self._prepare_documents);self.stack.addWidget(self.documents)
        self.documents.view_changed.connect(lambda mode:self._page_changed());self.documents.back_to_project.connect(self.show_owner)
        if hasattr(self.documents,'back_to_catalogue'):self.documents.back_to_catalogue.connect(self.show_catalogue)
        self._index_choices=[];self._index_selection_pending=False;self._index_empty_prompted=False
        from coordinator.index_refresh import IndexRefreshCoordinator
        self._index_refresher = IndexRefreshCoordinator(self.workspace)
        self._index_refresh_running = False
        self._index_refresh_timer = QTimer(self)
        self._index_refresh_timer.setInterval(15_000)
        self._index_refresh_timer.timeout.connect(self._tick_index_auto_refresh)
        self._auto_refresh_progress.connect(self._on_auto_refresh_progress)
        from factory_desktop.services.pack_payloads import index_objects
        self.index_browser=LibraryIndexBrowser(tasks,self._read_catalog,self._index_selections,lambda catalog,choices:index_objects(catalog,choices,self.workspace),self,prepare_catalog=self._prepare_index,selection_snapshot=lambda:copy.deepcopy(self._index_choices),workspace=self.workspace)
        self.index_browser.active_snapshot_changed.connect(self._publish_index_connection)
        self.index_browser.auto_refresh_requested.connect(lambda: self.run_index_auto_refresh(force=True))
        self.index_browser.auto_refresh_cancel_requested.connect(self._index_refresher.cancel_active)
        self.index_browser.auto_refresh_policy_changed.connect(self._on_index_auto_policy_changed)
        self.index_browser.source_requested.connect(self.open_index_source);self.index_browser.choose_sources_requested.connect(self.choose_library_index_sources);self.stack.addWidget(self.index_browser)
        from .pack_transfer import PackTransfer
        from factory_desktop.services.pack_payloads import resolve_payloads
        from factory_desktop.services.library_selection import selection_catalog
        self.transfer=PackTransfer(tasks,self._read_catalog,self._prepare,lambda catalog,version:resolve_payloads(catalog,version,self.workspace),self,
            selection_metadata=lambda ids:selection_catalog(self._catalog,list(self._packs.values()),ids),
            system_selection_metadata=lambda ids,sids:selection_catalog(self._catalog,list(self._packs.values()),ids,system_ids=sids))
        self.transfer.busy_changed.connect(self._storage_busy_changed)
        self.stack.addWidget(self.transfer);self.transfer.completed.connect(self._refresh_after_library_change)
        from .live_diagnostics import LiveDiagnosticsView
        self.live_diagnostics = LiveDiagnosticsView(
            self.workspace,
            tasks,
            store_root_provider=lambda: (self._catalog.root if self._catalog is not None else (self._root or self._destination or None)),
            projects_provider=lambda: list(self._packs.values()),
            parent=self,
        )
        self.stack.addWidget(self.live_diagnostics)
        self.versions.itemActivated.connect(lambda item,col:self.open_version(item.data(0,Qt.ItemDataRole.UserRole)))
        self.catalogue.open_project.connect(self.open_project);self.catalogue.create_system.connect(self.create_system)
        self.catalogue.open_system.connect(self.open_system)
        self.catalogue.open_system_raw.connect(self.open_system_raw)
        self.catalogue.edit_system.connect(self.edit_system);self.catalogue.delete_system.connect(self.delete_system);self.catalogue.merge_project.connect(self.merge_project);self.catalogue.delete_project.connect(self.delete_project)
        self._config=self.workspace/'config/engineering_library.json'
        if self._config.is_file():
            try:self._root=read_json(self._config)['root']
            except (OSError,ValueError,KeyError):self.notice.setText('Не удалось прочитать папку библиотеки. Выберите её заново.')
        self.stack.currentChanged.connect(self._page_changed);self.stack.setCurrentWidget(self.catalogue);self._page_changed();self._update_storage_bar()

    def attach_shell(self, header):
        """Move live RAW selectors and storage actions into the main window header.

        Embedded and standalone browsers share the same actions and selection
        state. The standalone layout keeps its own navigation and storage rows.
        """
        self._shell_attached = True
        self.library_nav.hide()
        self.storage_bar.hide()
        self.navigation.hide()
        self.layout().setSpacing(6)
        self.project_layout.setSpacing(6)
        for field, name, width in ((self.raw_project, 'Проект RAW', 128), (self.raw_version, 'Версия RAW', 164)):
            field.setAccessibleName(name)
            field.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            field.setFixedWidth(width)
            field.currentTextChanged.connect(field.setToolTip)
        header.addWidget(self.tools)
        self.tools.hide()
        self.storage_menu_button = QToolButton()
        self.storage_menu_button.setText('Папка…')
        self.storage_menu_button.setAccessibleName('Папка инженерной библиотеки')
        self.storage_menu_button.setObjectName('shellStorageButton')
        self.storage_menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.storage_menu_button)
        self.storage_menu_button.setMenu(menu)
        self.storage_menu_actions = (
            menu.addAction('Открыть папку', self.open_storage),
            menu.addAction('Выбрать…', self.choose_root),
            menu.addAction('Переезд…', self.relocate_library),
        )
        header.addWidget(self.storage_menu_button)
        self.storage_menu_button.hide()
        # The PDF viewer's first layout is its standalone address row.
        # The shell provides the address and back action when embedded.
        address = self.documents.viewer_page.layout().itemAt(0).layout()
        for index in range(address.count()):
            address.itemAt(index).widget().hide()
        self._update_storage_bar()

    def _publish_index_connection(self, connected):
        """Propagate fresh snapshot state and supersede any older library scan."""
        self._index_connection_revision += 1
        self.index_connection_changed.emit(connected)

    def _begin_read(self,token,title,detail=''):
        self._read_token=token;self.read_activity.start(title,detail)

    def _end_read(self,token):
        if self._read_token==token:
            self._read_token=None;self.read_activity.finish()

    def _update_storage_bar(self):
        """Reflect the effective root and action availability after any catalog change."""
        root=self._root or self._destination
        self.storage_path_label.set_path(root)
        self.open_storage_button.setEnabled(bool(root) and Path(root).is_dir())
        enabled=not (self._transfer_busy or self._deletion_running)
        self.choose_storage_button.setEnabled(enabled);self.relocate_storage_button.setEnabled(enabled)
        if self._shell_attached:
            self.storage_menu_button.setToolTip('Хранилище библиотеки\n'+str(root or 'Папка не выбрана'))
            for action, button in zip(self.storage_menu_actions,
                                      (self.open_storage_button, self.choose_storage_button, self.relocate_storage_button)):
                action.setEnabled(button.isEnabled())

    def _storage_busy_changed(self,busy):
        self._transfer_busy=bool(busy);self._update_storage_bar()

    def open_storage(self):
        root=self._root or self._destination
        if root and Path(root).is_dir():QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(root).absolute())))

    def _cancel_scan(self):
        """Invalidate already queued events and cooperatively stop the previous worker."""
        self._generation+=1;self._scan_active=None;self.scan_banner.hide()
        if self._scan_task is not None:self._scan_task.cancel_event.set()
        self._scan_task=None;self._scanning_signature=None
        self._scan_stream_timer.stop();self._pending_scan_batch=None

    @staticmethod
    def _catalog_location(root,destination):
        """Normalize the two paths that select the catalogue and its job history."""
        def resolved(value):
            try:return Path(value).resolve() if value else None
            except (OSError,ValueError,RuntimeError):return Path(value).absolute()
        return resolved(root),resolved(destination)

    def _catalog_source_signature(self,root,destination):
        """Check SQLite and its WAL without reading database contents on the GUI thread."""
        root,destination=self._catalog_location(root,destination)
        def database_signature(path):
            return tuple(change_signature(file,content=False) for file in (path,path.with_name(path.name+'-wal')))
        return (root,destination,database_signature(self.workspace/'state/jobs/queue.sqlite'),
                database_signature(root/DATABASE) if root else None)

    def catalogue_requested(self,destination,*,check_changes=False):
        """Check whether the selected location is already displayed or being read."""
        signature=self._scanning_signature or self._catalog_signature
        if signature is None:return False
        root=self._root or destination
        if check_changes:return signature==self._catalog_source_signature(root,destination)
        return signature[:2]==self._catalog_location(root,destination)

    def set_source_projects(self,projects):
        """Keep project names and source validation current without rescanning RAW."""
        self._source_projects=list(projects)

    def _refresh_after_library_change(self):
        """Discard verified RAW lookups and read again after a library mutation."""
        from factory_desktop.services.raw_lazy import clear_cache
        clear_cache()
        self._trace_request+=1;self._trace_pin=None
        self._raw_loaded_key=None;self._raw_loaded_components=set();self._return_to_trace=None
        self.refresh(self._destination,self._source_projects,force=True)
        self.notify_index_library_changed('library_updated')

    def _on_auto_refresh_progress(self, payload: dict):
        if self._index_refresh_running:
            self.index_browser.update_auto_refresh_status({
                'status': 'BUILDING',
                'progress': dict(payload or {}),
            })

    def _on_index_auto_policy_changed(self):
        from coordinator.settings import load_settings
        try:
            enabled = bool(load_settings(self.workspace).index_refresh_policy.get('auto_enabled', False))
        except (OSError, ValueError):
            enabled = False
        self.index_browser._sync_auto_refresh_button()
        if enabled:
            self._index_refresh_timer.start()
            self.notify_index_library_changed('policy_updated')
        else:
            self._index_refresh_timer.stop()
            if not self._index_refresh_running:
                self.index_browser.update_auto_refresh_status({'status': 'IDLE'})

    def notify_index_library_changed(self, reason: str = 'library_updated'):
        """Queue a coalesced background FTS5 index refresh when Stage I1 auto-refresh is enabled."""
        from coordinator.settings import load_settings
        try:
            enabled = bool(load_settings(self.workspace).index_refresh_policy.get('auto_enabled', False))
        except (OSError, ValueError):
            return
        if not enabled or self._catalog is None:
            return
        snap = self._index_refresher.notify_change(reason)
        self.index_browser.update_auto_refresh_status(snap)
        if not self._index_refresh_timer.isActive():
            self._index_refresh_timer.start()

    def _tick_index_auto_refresh(self):
        snap = self._index_refresher.status_snapshot()
        self.index_browser.update_auto_refresh_status(snap)
        if self._index_refresher.is_due():
            self.run_index_auto_refresh(force=False)

    def run_index_auto_refresh(self, *, force: bool = False):
        """Run one background Stage I1 FTS5 refresh cycle off the GUI thread with conditional activation."""
        if self._index_refresh_running or self.index_browser._busy or self._catalog is None:
            return
        catalog = self._catalog
        self._index_refresh_running = True
        self.index_browser.update_auto_refresh_status({'status': 'BUILDING', 'progress': {'processed': 0, 'total': 0}})

        def _work():
            from factory_desktop.services.pack_payloads import index_objects
            return self._index_refresher.run_once(
                catalog,
                lambda cat, choices: index_objects(cat, choices, self.workspace),
                force=force,
                on_progress=lambda info: self._auto_refresh_progress.emit(dict(info or {})),
            )

        def _done(res: dict):
            self._index_refresh_running = False
            self.index_browser.update_auto_refresh_status(self._index_refresher.status_snapshot())
            if res.get('activated'):
                self.index_browser.refresh(preferred=res.get('index_id'))
                self._publish_index_connection(True)
            elif res.get('built_index_id'):
                self.index_browser.refresh()

        def _fail(err: str):
            self._index_refresh_running = False
            self.index_browser.update_auto_refresh_status(self._index_refresher.status_snapshot())

        self.tasks.start(_work, _done, _fail)

    def refresh(self,destination,projects=(),*,force=False):
        """Read SQLite and receipt observations once per source signature, unless forced."""
        previous_root = self._catalog_location(self._root or self._destination,self._destination)[0]
        self._destination=str(destination or '');self._source_projects=list(projects)
        root=self._root or self._destination;destination=self._destination;explicit_root=bool(self._root)
        signature=self._catalog_source_signature(root,destination)
        self._update_storage_bar()
        if not force:
            if self._scan_active is not None and self._scanning_signature==signature:return
            if self._scan_active is None and self._scan is not None and self._catalog_signature==signature:return
        self._cancel_scan()
        generation=self._generation;library_epoch=self._library_epoch
        track_index = self._shell_attached
        if signature[0]!=previous_root:
            from factory_desktop.services.raw_lazy import clear_cache
            clear_cache()
            self._catalog = None
            if track_index:self._reset_index_view()
        index_revision = self._index_connection_revision
        self.notice.setText(self._pending_notice);self._scan_active=(generation,library_epoch);self._scanning_signature=signature
        self._scan_has_snapshot=bool(self._packs and self._catalog_signature and self._catalog_signature[:2]==signature[:2])
        self._last_stream_at=None
        self.scan_count.setText('0 / 0');self.scan_progress.setRange(0,0)
        self.scan_banner.setVisible(not (self.stack.currentWidget() is self.documents and self.documents._view_name=='viewer'))
        def emit(kind,**payload):
            self.scan_event.emit(dict(kind=kind,generation=generation,library_epoch=library_epoch,**payload))
        def read():
            from factory_desktop.services.pack_sources import (
                find_classic_starter_pairs, merge_saved_catalog, register_saved_packs, scan_library_sources,
            )
            catalog=None
            if root and (Path(root)/MARKER).is_file():
                catalog=Catalog(root)
                emit('snapshot',catalog=catalog,scan=dict(projects=catalog.list_projects_with_versions(),warnings=[]),systems=catalog.list_systems())
            elif explicit_root:raise ValueError('Папка библиотеки недоступна или не содержит каталог. Выберите существующую папку; прежний путь сохранён.')
            scan=scan_library_sources(self.workspace,destination,catalog,probe_markers=True,
                on_progress=lambda event:emit('progress',catalog=catalog,**event))
            if catalog:
                scan=merge_saved_catalog(catalog,scan)
            classified=find_classic_starter_pairs(scan['projects'])
            if catalog:
                pairs=classified['pairs']
                if pairs:
                    existing_systems=catalog.list_systems()
                    deleted_systems={
                        entry['entity_id'] for entry in catalog.list_audit()
                        if entry.get('operation')=='DELETE_SYSTEM'
                    }
                    unlinked_member_ids=set()
                    for pair in pairs:
                        if pair['system_id'] in deleted_systems:
                            continue
                        member_set=set(pair['member_project_pack_ids'])
                        if any(member_set<=set(s['member_project_pack_ids']) for s in existing_systems):
                            continue
                        unlinked_member_ids.update(member_set)
                    if unlinked_member_ids:
                        with self._write_lock:
                            to_register=[
                                p for p in scan['projects']
                                if p['project_pack_id'] in unlinked_member_ids and 'legacy_alias' in p
                            ]
                            register_saved_packs(catalog,dict(scan,projects=to_register),link_scan=scan)
                        scan=merge_saved_catalog(catalog,scan)
                        classified=find_classic_starter_pairs(scan['projects'])
            scan['ambiguous_system_candidates']=classified['ambiguous']
            connected = False
            if track_index and catalog:
                from coordinator.pack_index import get_active_index
                from sqlite3 import Error
                try:
                    connected = bool(get_active_index(catalog))
                except (OSError, ValueError, Error):
                    connected = None
            return scan,catalog,connected
        def ready(value):
            if generation!=self._generation:return
            if library_epoch!=self._library_epoch:
                self.refresh(self._destination,self._source_projects,force=True);return
            self._scan_active=None;self._scan_task=None;self._scanning_signature=None;self.scan_banner.hide()
            self._scan_stream_timer.stop();self._pending_scan_batch=None
            self._catalog_signature=signature
            self._catalog=value[1];self.apply_catalog(value[0]);self._update_storage_bar()
            self._pending_notice=''
            if track_index and index_revision == self._index_connection_revision:
                self.index_connection_changed.emit(value[2])
            if track_index and self.stack.currentWidget() is self.index_browser and not self.index_browser._busy:
                if self._catalog:
                    self.index_browser.refresh(on_empty=self._prompt_empty_index)
                else:
                    self._prompt_empty_index()
        def failed(error):
            if generation!=self._generation:return
            self._flush_scan_batch()
            self._scan_active=None;self._scan_task=None;self._scanning_signature=None;self.scan_banner.hide()
            if library_epoch==self._library_epoch:
                self.notice.setText(' '.join(filter(None,(self._pending_notice,self._human_error(error)))))
                self._pending_notice=''
                if track_index and index_revision == self._index_connection_revision:
                    self.index_connection_changed.emit(None)
        task=self.tasks.start(read,ready,failed)
        # Synchronous test/embedded runners may have completed before start returns.
        if self._scan_active==(generation,library_epoch):self._scan_task=task

    def _reset_index_view(self):
        """Discard active-snapshot data and pending reads for a previous library."""
        self.index_browser.clear_results()
        with QSignalBlocker(self.index_browser.snapshots):
            self.index_browser.snapshots.clear()
        self.index_browser._active_snapshot = None
        self.index_browser._sync_snapshot_controls()
        self._publish_index_connection(False)

    @Slot(object)
    def _scan_event(self,event):
        """Accept current worker snapshots on the GUI thread, never revive tombstones."""
        key=(event['generation'],event['library_epoch'])
        if key!=(self._generation,self._library_epoch) or key!=self._scan_active:return
        catalog=event.get('catalog')
        if event['kind']=='snapshot':
            self._catalog=catalog
            if not self._scan_has_snapshot:
                self.apply_catalog(event['scan'],systems=event['systems'])
                self._scan_has_snapshot=bool(self._packs)
            return
        self.scan_count.setText(f"{event['done']} / {event['total']}")
        self.scan_progress.setRange(0,max(1,event['total']));self.scan_progress.setValue(event['done'])
        if self._scan_has_snapshot:return
        self._pending_scan_batch=event
        if event['done']<event['total'] and self._last_stream_at is not None:
            delay=self._last_stream_at+.5-time.monotonic()
            if delay>0:
                # Publish the newest accumulated batch even if the worker pauses.
                if not self._scan_stream_timer.isActive():self._scan_stream_timer.start(math.ceil(delay*1000))
                return
        self._flush_scan_batch()

    def _flush_scan_batch(self):
        """Publish the latest eligible startup batch, preserving current tombstones."""
        self._scan_stream_timer.stop()
        event,self._pending_scan_batch=self._pending_scan_batch,None
        if event is None or self._scan_has_snapshot:return
        key=(event['generation'],event['library_epoch'])
        if key!=(self._generation,self._library_epoch) or key!=self._scan_active:return
        catalog=event.get('catalog')
        scan=dict(projects=event['partial_projects'],warnings=[])
        if catalog:
            # Re-read current tombstones at delivery time, not at worker start.
            from factory_desktop.services.pack_sources import merge_saved_catalog
            try:scan=merge_saved_catalog(catalog,scan)
            except (OSError,ValueError) as error:
                self._cancel_scan();self.notice.setText(self._human_error(error));return
        if self._scan is None or scan['projects']!=self._scan['projects']:
            self._last_stream_at=time.monotonic()
            self._catalog=catalog;self.apply_catalog(scan)

    def apply_catalog(self,scan,*,systems=None):
        from factory_desktop.services.pack_sources import pack_display_name, project_tia_profile_summary
        self._update_storage_bar()
        previous=self._packs.get(self._current)
        projects=[dict(p,display_name=pack_display_name(p)) for p in scan['projects']]
        self._scan=dict(scan,projects=projects);self._packs={p['project_pack_id']:p for p in projects};self.index_browser.set_available_projects(len(self._packs))
        self.package_count_changed.emit(len(self._packs))
        rows=[]
        for p in projects:
            date=p.get('latest_exported_at') or ''
            env_label={'TIA_PORTAL':'TIA Portal','STEP7_CLASSIC':'STEP 7 Classic','STARTER':'STARTER','WINCC_FLEXIBLE':'WinCC flexible 2008'}.get(p.get('environment'),p.get('environment',''))
            tia_code, tia_label = project_tia_profile_summary(p)
            rows.append(dict(p,environment=env_label,tia_profile=tia_code,tia_profile_label=tia_label,
                last_export=date[:10] or '—',integrity=INTEGRITY.get(p.get('integrity'),'Не проверена'),completeness=COMPLETENESS.get(p.get('completeness'),'Не определена')))
        systems=systems if systems is not None else self._catalog.list_systems() if self._catalog else []
        self.catalogue.set_catalog(rows,systems)
        if self._current is not None and self.stack.currentWidget() is self.versions_page:
            if self._current not in self._packs:self.show_catalogue()
            elif self.project_pack.tabs.currentIndex()==3:
                # Receipt observations must not replace the user's membership tab.
                self.project_pack.show_systems(systems,self._current)
            elif previous!=self._packs[self._current]:
                scroll=self.project_pack.scroll.verticalScrollBar().value()
                self.project_pack.set_pack(self._packs[self._current])
                self.project_pack.scroll.verticalScrollBar().setValue(scroll)
        if self._current_system and self.stack.currentWidget() is self.system_page:
            system=next((s for s in systems if s['system_id']==self._current_system),None)
            if system:self.system_page.set_system(system,self._packs)
            else:self.show_catalogue()
        self.notice.setText(f'Проектов: {len(rows)} · папка: {self._root or self._destination or "не выбрана"}. '
            'Квитанции проверены; состояние маркеров Classic указано для проверенных версий. Полная проверка RAW не выполнялась. '+(f'Недоступных квитанций: {len(scan["warnings"])}.' if scan['warnings'] else ''))
        if scan['warnings']:self.notice.setText(f'Недоступных квитанций: {len(scan["warnings"])}. Часть сохранённых пакетов не удалось прочитать. Подробности доступны в папке библиотеки.')
        candidate_messages=[candidate['message'] for candidate in scan.get('ambiguous_system_candidates',())]
        if self._pending_notice or candidate_messages:
            notice=self._pending_notice or (self.notice.text() if scan['warnings'] else '')
            self.notice.setText('\n'.join(filter(None,[notice,*candidate_messages])))

    def show_catalogue(self):
        self._current=None;self._current_system=None
        self.documents.cancel_search(invalidate=True)
        self._version_request+=1;self.raw_browser.cancel_component_loads();self.stack.setCurrentWidget(self.catalogue);self.back.hide();self.notice.clear();self.crumb.setText('Инженерная библиотека');self._page_changed()

    def go_up(self):
        if self.stack.currentWidget() is self.raw_browser and self.raw_browser.select_parent():return
        self.go_back()

    def go_back(self):
        """Return to the owning package, the PDF list or the library catalogue."""
        page=self.stack.currentWidget()
        if page is self.documents and self.documents._view_name=='viewer':
            if self._return_to_trace:
                scope=self._return_to_trace;self._return_to_trace=None
                self._restore_signal_trace(scope);return
            self.documents.back_to_documents();return
        if page is self.raw_browser and self._return_to_trace:
            scope=self._return_to_trace;self._return_to_trace=None
            self._restore_signal_trace(scope);return
        if page in (self.documents,self.signal_trace) and self._current_system:self.open_system(self._current_system);return
        if page in (self.raw_browser,self.documents,self.signal_trace) and self._current in self._packs:self.show_versions(self._current);return
        self.show_catalogue()

    def _restore_signal_trace(self,scope):
        self.notice.clear()
        kind,sid_or_pid=scope
        self.documents.cancel_search(invalidate=True)
        self._version_request+=1
        if kind=='system' and self._catalog:
            self._current_system=sid_or_pid;self._current=None
            try:
                system=self._catalog.get_system(sid_or_pid)
                self.system_page.set_system(system,self._packs)
                self.system_page.tabs.blockSignals(True);self.system_page.tabs.setCurrentIndex(2);self.system_page.tabs.blockSignals(False)
            except NotFound:
                pass
        elif kind=='project' and sid_or_pid in self._packs:
            self._current=sid_or_pid;self._current_system=None
        self.stack.setCurrentWidget(self.signal_trace);self.crumb.setText('› Сквозная навигация');self._page_changed()

    def show_owner(self):
        if self._current_system:self.open_system(self._current_system)
        elif self._current in self._packs:self.show_versions(self._current)
        else:self.show_catalogue()

    def open_system(self,sid):
        if not sid or not self._catalog:return
        self.documents.cancel_search(invalidate=True)
        self._version_request+=1;self._current_system=sid;self._current=None
        self.system_page.set_system(self._catalog.get_system(sid),self._packs);self.stack.setCurrentWidget(self.system_page);self.crumb.setText('› Проекты системы');self._page_changed()

    def open_system_raw(self, system_id):
        """Open the current member versions in one tree with exact lazy routing."""
        if not system_id or self._catalog is None:
            return
        from factory_desktop.services.pack_version import load_system_versions
        from factory_desktop.services.raw_lazy import load_component

        catalog = self._catalog
        try:
            system = catalog.get_system(system_id)
        except NotFound:
            self.notice.setText('Система больше недоступна в каталоге.')
            return
        packs = dict(self._packs)
        self.documents.cancel_search(invalidate=True)
        self._version_request += 1
        generation = self._version_request
        token = ('version', generation)
        self.notice.clear()
        self._begin_read(token, 'Чтение RAW системы', system['display_name'])

        def ready(data):
            if generation != self._version_request:
                return
            self._end_read(token)
            routes = data['routes']
            if not routes:
                self.notice.setText(' '.join(data['warnings']) or 'В системе пока нет доступных RAW.')
                return

            def component(spec):
                pack, version = routes[spec['project_pack_id']]
                return load_component(self.workspace, pack, version, (), spec, catalog.root)

            self._system_trace_pins = {pid: v['version_id'] for pid, (_, v) in routes.items()}
            self._current_system, self._current = system_id, None
            self._raw_loaded_key = None; self._raw_loaded_components = set(); self._return_to_trace = None
            self.raw_browser.set_component_loader(component)
            self.raw_browser.set_catalog(data['projects'], data['raws'], data['artifacts'], system=True)
            self.crumb.setText(system['display_name'] + ' / RAW')
            self.stack.setCurrentWidget(self.raw_browser)
            self.notice.setText(' '.join(data['warnings']))
            self._page_changed()

        def failed(error):
            if generation == self._version_request:
                self._end_read(token)
                details = str(error).strip().splitlines()
                self.notice.setText('Не удалось открыть RAW системы. ' + (details[-1] if details else ''))

        self.tasks.start(lambda: load_system_versions(self.workspace, catalog, system, packs), ready, failed)

    def _system_tab(self,index):
        if index==1:self.show_system_documents()
        elif index==2:self.show_system_signal_trace()
        else:self.open_system(self._current_system)

    def show_system_signal_trace(self,system_id=None,*,initial_query='',force=False,version_pin=None):
        sid=system_id or self._current_system
        if not sid or not self._catalog:return
        self.documents.cancel_search(invalidate=True)
        self._version_request+=1;self._current_system=sid;self._current=None
        system=self._catalog.get_system(sid)
        self.system_page.set_system(system,self._packs)
        self.system_page.tabs.blockSignals(True);self.system_page.tabs.setCurrentIndex(2);self.system_page.tabs.blockSignals(False)
        self.signal_trace.set_expand_system()
        self.stack.setCurrentWidget(self.signal_trace);self.crumb.setText('› Сквозная навигация');self._page_changed()
        self._load_signal_trace('system',sid,system['display_name'],initial_query=initial_query,force=force,version_pin=version_pin)

    def show_project_signal_trace(self,project_id=None,*,initial_query='',force=False,version_pin=None):
        pid=project_id or self._current
        if not pid or pid not in self._packs:return
        self.documents.cancel_search(invalidate=True)
        self._version_request+=1;self._current=pid;self._current_system=None
        pack=self._packs[pid]
        owners=[s for s in (self._catalog.list_systems() if self._catalog else ()) if pid in (s.get('member_project_pack_ids') or ())]
        owner_sys=owners[0] if len(owners)==1 else None
        self.signal_trace.set_expand_system(owner_sys['system_id'],owner_sys['display_name']) if owner_sys else self.signal_trace.set_expand_system()
        self.stack.setCurrentWidget(self.signal_trace);self.crumb.setText('› Сквозная навигация');self._page_changed()
        self._load_signal_trace('project',pid,pack['display_name'],initial_query=initial_query,force=force,version_pin=version_pin)

    def trace_signal_from_raw(self,query):
        # Pin the actual loaded receipt, including historical non-primary RAW.
        pin = self._system_trace_pins if self._current_system else self._raw_loaded_key
        if not pin and self._current:
            row = self.raw_version.currentData() or {}
            if self.raw_project.currentData() == self._current and row.get('version_id'):
                pin = (self._current, row['version_id'])
        if self._current_system:
            self.show_system_signal_trace(self._current_system, initial_query=query, version_pin=pin)
        elif self._current in self._packs:
            owners = [s for s in (self._catalog.list_systems() if self._catalog else ())
                      if self._current in (s.get('member_project_pack_ids') or ())]
            if len(owners) == 1:
                self.show_system_signal_trace(owners[0]['system_id'], initial_query=query, version_pin=pin)
            else:
                self.show_project_signal_trace(self._current, initial_query=query, version_pin=pin)

    def _choose_trace_versions(self):
        # Selection only affects this view. Never change the primary RAW in the library.
        graph = self.signal_trace._graph
        if not graph or not self._catalog:
            return
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QScrollArea
        dlg = QDialog(self)
        dlg.setWindowTitle(tr('Версии RAW'))
        dlg.resize(620, min(520, 135 + len(graph.projects) * 55))
        layout = QVBoxLayout(dlg)
        area = QScrollArea()
        area.setWidgetResizable(True)
        body = QWidget()
        form = QFormLayout(body)
        fields = {}
        for pid, project in graph.projects.items():
            combo = QComboBox()
            versions = self._catalog.list_versions(pid)
            for row in versions:
                label = row['exported_at'].replace('T', ' ')[:19]
                if sum(r['exported_at'] == row['exported_at'] for r in versions) > 1:
                    label += ' · ' + row['version_id'][-8:]
                if row.get('is_primary'):
                    label += ' ★'
                combo.addItem(label, row['version_id'])
            combo.setCurrentIndex(combo.findData(project.get('version_id')))
            combo.setEnabled(combo.count() > 1)
            form.addRow(project['display_name'], combo)
            fields[pid] = combo
        area.setWidget(body)
        layout.addWidget(area)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr('Отмена'))
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        try:
            if dlg.exec() and self.signal_trace._graph is graph:
                self._trace_pin = {pid: c.currentData() for pid, c in fields.items() if c.currentData()}
                self._refresh_signal_trace()
        finally:
            dlg.deleteLater()

    def _refresh_signal_trace(self):
        if not self._trace_scope:return
        kind,sid_or_pid=self._trace_scope
        q=self.signal_trace.search.text().strip()
        if kind=='system':self.show_system_signal_trace(sid_or_pid,initial_query=q,force=True,version_pin=self._trace_pin)
        else:self.show_project_signal_trace(sid_or_pid,initial_query=q,force=True,version_pin=self._trace_pin)

    def _load_signal_trace(self,scope_kind,scope_id,label,*,initial_query='',force=False,version_pin=None):
        self._trace_scope=(scope_kind,scope_id)
        self._trace_pin=version_pin
        self._return_to_trace=None
        epoch=self._library_epoch
        # Always resolve current receipt pins in the worker, even on a disk cache hit.
        self._trace_request+=1;req=self._trace_request;token=('signal-trace',req)
        self.signal_trace.set_loading(label)
        self._begin_read(token,'Сквозная навигация',label);self.notice.clear()
        def build():
            from coordinator.signal_trace import build_signal_graph_from_catalog
            with self._write_lock:
                catalog=self._catalog
                if scope_kind=='project':
                    registered=False
                    if catalog is not None:
                        try:catalog.get_project(scope_id);registered=True
                        except NotFound:registered=False
                    if not registered:
                        self._creation_authorized=True
                        catalog=self._prepare_locked([scope_id])
            if catalog is None:
                raise ValueError('Выберите папку библиотеки для построения карты сигналов.')
            graph=build_signal_graph_from_catalog(
                catalog,self.workspace,
                system_id=scope_id if scope_kind=='system' else None,
                project_pack_id=scope_id if scope_kind=='project' else None,
                version_pin=version_pin, refresh=force,
                cancel=lambda: req!=self._trace_request or epoch!=self._library_epoch,
            )
            graph.prepare_directory()
            return graph
        def ready(graph):
            self._end_read(token)
            if req!=self._trace_request:return
            if epoch!=self._library_epoch or self.stack.currentWidget() is not self.signal_trace:return
            if version_pin and isinstance(version_pin,tuple):
                pinned=graph.projects.get(version_pin[0],{})
                self.notice.setText(f"RAW · {pinned.get('display_name','')} · {pinned.get('exported_at') or version_pin[1]}")
            self.signal_trace.set_graph(graph,initial_query=initial_query)
        def failed(error):
            self._end_read(token)
            if req!=self._trace_request:return
            if epoch!=self._library_epoch or self.stack.currentWidget() is not self.signal_trace:return
            self.signal_trace.set_graph(None)
            self.notice.setText(self._human_error(error))
        self.tasks.start(build,ready,failed)

    def open_trace_jump(self,jump):
        if not isinstance(jump,dict) or not self._catalog:return
        self.notice.clear()
        self._return_to_trace=self._trace_scope
        if jump.get('kind')=='pdf':
            self.open_index_source(dict(
                revision_id=jump.get('revision_id'),
                raw_sha256=jump.get('raw_sha256'),
                project_pack_id=jump.get('project_pack_id'),
                system_id=jump.get('system_id'),
                provenance=dict(page_index=jump.get('page_index',0)),
                _highlight=jump.get('highlight',''),
            ))
            return
        if jump.get('kind')!='raw':
            return
        pid=jump.get('project_pack_id');vid=jump.get('version_id')
        if not pid or not vid:
            return
        member=str(jump.get('member') or '').replace('\\','/')
        member_low=member.casefold()
        suffix=Path(member).suffix.lower() if member else ''
        needed_comp=None
        if suffix in ('.awl','.stl','.scl','.db','.udt') or member_low.endswith('symbol_table.asc'):
            needed_comp='programs'
        elif 'stored_symbols/' in member_low or member_low.endswith('/symbols.csv') or member_low=='symbols.csv':
            needed_comp='project_symbols'
        elif member_low.endswith('step7_hardware_network.json'):
            needed_comp='hardware'

        # Instant reuse (< 50 ms) when this exact project+version (and Classic section) is already loaded!
        if (self._raw_loaded_key==(pid,vid)
                and (needed_comp is None or needed_comp in self._raw_loaded_components)):
            if self.raw_browser.select_native_target(jump):
                self._current_system=None;self._current=pid
                self.stack.setCurrentWidget(self.raw_browser)
                pack=self._packs.get(pid) or {}
                label=jump.get('object_name') or Path(member).name
                line_hint=f" · строка {jump['line_no']}" if jump.get('line_no') else ''
                self.crumb.setText(f"{pack.get('display_name','')} / {label}")
                self.notice.setText(f"Переход к первоисточнику: {label}{line_hint}")
                self._page_changed()
                return

        catalog=self._catalog
        try:
            pack=catalog.get_project(pid);version=catalog.get_version(vid)
        except (ValueError,OSError) as error:
            self.notice.setText(self._human_error(error));return
        self._current_system=None;self._current=pid
        if pid not in self._packs:
            from factory_desktop.services.pack_sources import pack_display_name
            loaded=dict(pack,versions=catalog.list_versions(pid))
            loaded['display_name']=pack_display_name(loaded)
            self._packs[pid]=loaded
        pack=self._packs[pid]
        env=pack.get('environment','')
        self._version_request+=1;generation=self._version_request;token=('version',generation)
        self._opening_version_key=None;self._opening_index_source=None
        label=jump.get('object_name') or Path(member).name or str(jump.get('highlight') or '')
        self._begin_read(token,'Открытие первоисточника',f"{pack['display_name']} · {label}");self.notice.clear()
        projects=list(self._source_projects)

        def read():
            from factory_desktop.services.pack_version import load_saved_version
            from factory_desktop.services.raw_lazy import load_component
            use_lazy=env in ('STEP7_CLASSIC','STARTER','WINCC_FLEXIBLE')
            data=load_saved_version(self.workspace,pack,version,projects,library_root=catalog.root,lazy=use_lazy)
            preloaded=set()
            if env=='STEP7_CLASSIC' and needed_comp:
                comp=load_component(self.workspace,pack,version,projects,{'kind':needed_comp},catalog.root)
                preloaded.add(needed_comp)
                data['raws']=list(data.get('raws') or ())+list(comp.get('raws') or ())
                for nodes in (data.get('artifacts') or {}).values():
                    for node in nodes:
                        if node.get('kind')==needed_comp or (node.get('lazy') or {}).get('kind')==needed_comp:
                            node.pop('lazy',None)
                            node['children']=list(comp.get('children') or ())
                            if comp.get('preview'):
                                node['preview']={**(node.get('preview') or {}),**comp['preview']}
                            break
            return dict(data,_preloaded=preloaded,_library_root=catalog.root)

        def ready(data):
            if generation!=self._version_request:return
            self._end_read(token)
            from factory_desktop.services.raw_lazy import load_component
            preloaded=data.pop('_preloaded',set())
            actual_root=data.pop('_library_root',catalog.root)
            if env in ('STEP7_CLASSIC','STARTER'):
                self.raw_browser.set_component_loader(
                    lambda spec:load_component(self.workspace,pack,version,projects,spec,actual_root)
                )
            else:
                self.raw_browser.set_component_loader(None)
            self.raw_browser.set_catalog(data['projects'],data['raws'],data['artifacts'],pack_display_name=pack['display_name'])
            self._raw_loaded_key=(pid,vid)
            self._raw_loaded_components=set(preloaded)
            self.stack.setCurrentWidget(self.raw_browser)
            matched=self.raw_browser.select_native_target(jump)
            if not matched:
                self.open_index_source(dict(
                    project_pack_id=pid,version_id=vid,raw_sha256=jump.get('raw_sha256'),
                    object_id=jump.get('object_id') or member,
                    provenance=dict(member=member),
                    _highlight=jump.get('highlight',''),
                    _line_no=jump.get('line_no',0),
                ))
                return
            self._set_raw_selectors(pid,version)
            line_hint=f" · строка {jump['line_no']}" if jump.get('line_no') else ''
            self.crumb.setText(f"{pack['display_name']} / {label}")
            self.notice.setText(f"Версия RAW: {version['exported_at'][:10]}{line_hint}")
            self._page_changed()

        def failed(error):
            self._end_read(token)
            if generation==self._version_request:
                self.notice.setText('Не удалось открыть первоисточник. '+str(error).strip().splitlines()[-1])

        self.tasks.start(read,ready,failed)

    def show_system_documents(self):
        if not self._current_system:return
        self._version_request+=1;system=self._catalog.get_system(self._current_system);self.documents.back_to_documents()
        self.documents.library_mode.blockSignals(True);self.documents.library_mode.setCurrentIndex(0);self.documents.library_mode.blockSignals(False)
        self.stack.setCurrentWidget(self.documents);self.crumb.setText('› Документация системы')
        self.documents.refresh(None,system_id=self._current_system)
        if hasattr(self.documents,'set_owner_name'):self.documents.set_owner_name(system['display_name'])
        self._page_changed()

    def _page_changed(self,*args):
        """Reconcile browser navigation and publish the active shell route."""
        if self._read_token and self._read_token[0] in ('version','compare') and self._read_token[1]!=self._version_request:
            self._end_read(self._read_token)
        page=self.stack.currentWidget();inside=page is not self.catalogue
        if page is not self.signal_trace and self._read_token and self._read_token[0]=='signal-trace':
            self._trace_request += 1
            self._end_read(self._read_token)
        for index,button in enumerate(self.library_tabs):button.setChecked(index==(1 if page is self.transfer else 2 if page is self.index_browser else 0))
        if not self._shell_attached:
            self.navigation.setVisible(inside)
            self.raw_selectors.setVisible(page is self.raw_browser and self._current_system is None)
        self.back.setVisible(inside)
        self.pack_link.setVisible(inside and self._current in self._packs)
        if self._current in self._packs:self.pack_link.setText(self._packs[self._current]['display_name'])
        if inside and self._current_system and self._catalog:
            self.pack_link.setVisible(True);self.pack_link.setText(self._catalog.get_system(self._current_system)['display_name'])
        pdf_full=page is self.documents and self.documents._view_name=='viewer'
        system_context=page is self.system_page or page in (self.documents,self.signal_trace) and self._current_system is not None
        self.system_header.setVisible(system_context and not pdf_full)
        project_context=self._current in self._packs
        self.project_header.setVisible(project_context and not system_context and (page in (self.versions_page,self.signal_trace) or page is self.documents and not pdf_full))
        panel=page in (self.versions_page,self.system_page,self.signal_trace) or page is self.documents and not pdf_full and (system_context or project_context)
        name='projectPackPanel' if panel else 'transparentContainer'
        if self.project_frame.objectName()!=name:
            self.project_frame.setObjectName(name);self.project_frame.style().unpolish(self.project_frame);self.project_frame.style().polish(self.project_frame)
        margin=19 if panel else 0;self.project_layout.setContentsMargins(margin,margin,margin,margin)
        self.project_frame.setMaximumHeight(16777215);self.layout().setAlignment(self.project_frame,Qt.AlignmentFlag(0))
        self.project_header.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Maximum);self.system_header.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Maximum)
        # PDF has its own address breadcrumbs; no extra permanent header above it.
        self.storage_bar.setVisible(not pdf_full and not self._shell_attached)
        self.scan_banner.setVisible(not pdf_full and self._scan_active is not None)
        if pdf_full:self.navigation.hide()
        self.route_changed.emit()

    def open_project(self,pid):
        if pid not in self._packs:return
        self.show_versions(pid)

    def _project_tab(self,index):
        if self._current not in self._packs:return
        self._version_request+=1
        if index==2:self.show_documents();return
        if index==1:
            item=self.versions.currentItem()
            if item:self.open_version(item.data(0,Qt.ItemDataRole.UserRole))
            else:self.notice.setText('В этом Project Pack пока нет сохранённых RAW-версий.');return
        elif index==3:
            self.project_pack.show_systems(self._catalog.list_systems() if self._catalog else [],self._current);self.stack.setCurrentWidget(self.versions_page);self.crumb.setText('System Pack');self._page_changed()
        else:self.show_versions(self._current)

    def _primary_version(self,version):
        for n in range(self.versions.topLevelItemCount()):
            item=self.versions.topLevelItem(n)
            candidate=item.data(0,Qt.ItemDataRole.UserRole)
            if candidate['receipt_sha256']==version['receipt_sha256']:self.versions.setCurrentItem(item);self.make_primary();return

    def _set_raw_selectors(self,pid,version):
        from factory_desktop.services.pack_sources import version_tia_profile
        self.raw_project.blockSignals(True);self.raw_version.blockSignals(True);self.raw_project.clear();self.raw_version.clear()
        for key,pack in sorted(self._packs.items(),key=lambda pair:pair[1]['display_name'].casefold()):self.raw_project.addItem(pack['display_name'],key)
        self.raw_project.setCurrentIndex(self.raw_project.findData(pid))
        pack_rec=self._packs.get(pid,{})
        versions=pack_rec.get('versions',[])
        for row in versions:
            parts=[row['exported_at'].replace('T',' ')[:19]]
            prof=version_tia_profile(row,pack_rec.get('environment'))
            if prof:
                parts.append('Compact' if prof=='COMPACT' else 'Full')
            if row.get('is_primary'):
                parts.append('основная')
            self.raw_version.addItem(' · '.join(parts),row)
        wanted=next((n for n,row in enumerate(versions) if row.get('version_id')==version.get('version_id') and row.get('receipt_sha256')==version.get('receipt_sha256')),-1)
        self.raw_version.setCurrentIndex(wanted);self.raw_project.blockSignals(False);self.raw_version.blockSignals(False)
        if self._shell_attached:
            for field in (self.raw_project, self.raw_version):
                field.setToolTip(field.currentText() or field.accessibleName())

    def _raw_project_changed(self,index):
        pid=self.raw_project.itemData(index)
        if pid not in self._packs:return
        self.show_versions(pid);versions=self._packs[pid].get('versions',[])
        if versions:self.open_version(next((v for v in versions if v.get('is_primary')),versions[0]))

    def _raw_version_changed(self,index):
        version=self.raw_version.itemData(index)
        if version:self.open_version(version)

    def show_versions(self,pid):
        if pid not in self._packs:return
        self.documents.cancel_search(invalidate=True)
        self._current_system=None
        if self.documents.project_id is not None and self.documents.project_id!=pid:self.documents.clear_context()
        self._current=pid;pack=self._packs[pid]
        self._version_request+=1
        self.project_pack.set_pack(pack);self.project_pack.tabs.blockSignals(True);self.project_pack.tabs.setCurrentIndex(0);self.project_pack.tabs.blockSignals(False)
        self.stack.setCurrentWidget(self.versions_page);self.back.show();self.crumb.setText('› Версии RAW');self._page_changed()
        if pack.get('has_new_arrivals') and self._catalog:
            catalog=self._catalog
            def opened(_):
                if self._catalog is not catalog:return
                pack.update(has_new_arrivals=False,new_project=False,unseen_version_count=0)
                for row in pack.get('versions',[]):row['is_new']=False
                if self._scan:self.apply_catalog(self._scan)
            self.tasks.start(lambda:catalog.mark_project_opened(pid),opened,lambda error:self.notice.setText(self._human_error(error)))

    def open_selected(self):
        item=self.versions.currentItem()
        if item:self.open_version(item.data(0,Qt.ItemDataRole.UserRole))

    def compare_versions(self):
        selected=[item.data(0,Qt.ItemDataRole.UserRole) for item in self.versions.selectedItems()]
        if len(selected)!=2:self.notice.setText('Отметьте две версии видимыми флажками «Сравнить», затем нажмите «Сравнить две версии».');return
        from factory_desktop.services.pack_compare import compare_members, refine_tia_xml_comparison
        from factory_desktop.services.pack_sources import version_tia_profile
        from factory_desktop.services.pack_version import load_saved_version
        from .version_compare import VersionComparison
        selected.sort(key=lambda v:v['exported_at']);pack=self._packs[self._current]
        before_prof = version_tia_profile(selected[0], pack.get('environment'))
        after_prof = version_tia_profile(selected[1], pack.get('environment'))
        after_complete = selected[1]['completeness'] == 'COMPLETE'
        self._version_request+=1;generation=self._version_request
        token=('compare',generation)
        self._begin_read(token,'Подготовка сравнения RAW',
                         'Проверка квитанций и чтение двух выбранных версий')
        self.notice.clear()
        def read():
            catalog=self._prepare([pack['project_pack_id']]);versions={v['receipt_sha256']:v for v in catalog.list_versions(pack['project_pack_id'])}
            loaded=[load_saved_version(self.workspace,pack,versions[v['receipt_sha256']],self._source_projects,library_root=catalog.root) for v in selected]
            rows = compare_members(
                loaded[0]['raws'], loaded[1]['raws'],
                after_complete=after_complete,
                before_profile=before_prof, after_profile=after_prof,
            )
            if pack.get('environment') == 'TIA_PORTAL':
                refine_tia_xml_comparison(rows, self.workspace)
            return loaded, rows
        def ready(data):
            self._end_read(token)
            if generation!=self._version_request:return
            loaded, rows = data
            try:
                old_lbl = str(selected[0].get('exported_at') or '')[:16].replace('T', ' ')
                new_lbl = str(selected[1].get('exported_at') or '')[:16].replace('T', ' ')
                self._comparison=VersionComparison(
                    self.workspace, self.tasks, loaded[0]['raws'], loaded[1]['raws'],
                    after_complete, self,
                    before_profile=before_prof, after_profile=after_prof, precomputed_rows=rows,
                    old_label=old_lbl, new_label=new_lbl, auto_select=True,
                )
                self._comparison.open()
            except ValueError as error:self.notice.setText(str(error))
        def failed(error):
            self._end_read(token)
            if generation==self._version_request:self.notice.setText(self._human_error(error))
        self.tasks.start(read,ready,failed)

    def open_version(self,version):
        if self._current not in self._packs:return
        from factory_desktop.services.pack_version import load_saved_version
        marker=version.get('raw_marker') or {}
        if marker.get('state') in ('FAILED','MISSING'):
            self.notice.setText('RAW недоступен: '+str(marker.get('reason') or 'нарушена проверка маркера.'));return
        key=(self._current,version.get('receipt_sha256') or version.get('version_id'))
        if self._read_token==('version',self._version_request) and getattr(self,'_opening_version_key',None)==key:return
        self._opening_version_key=key;self._opening_index_source=None
        self._version_request+=1;generation=self._version_request;pack=self._packs[self._current]
        projects=list(self._source_projects);library_root=self._root or None
        token=('version',generation);self._begin_read(token,'Чтение RAW',pack['display_name']+' · '+str(version.get('exported_at',''))[:19].replace('T',' '));self.notice.clear()
        def ready(data):
            if generation!=self._version_request:return
            self._end_read(token)
            from factory_desktop.services.raw_lazy import load_component
            actual=data.pop('_loaded_version',version)
            actual_root=data.pop('_library_root',library_root)
            self.raw_browser.set_component_loader(lambda spec:load_component(self.workspace,pack,actual,projects,spec,actual_root))
            self.raw_browser.set_catalog(data['projects'],data['raws'],data['artifacts'],pack_display_name=pack['display_name']);self.stack.setCurrentWidget(self.raw_browser)
            self._raw_loaded_key=(pack['project_pack_id'],actual['version_id']);self._raw_loaded_components=set();self._return_to_trace=None
            self._set_raw_selectors(pack['project_pack_id'],version)
            self.notice.setText('Открыта сохранённая версия '+version['exported_at'][:10]+'. '+' '.join(data.get('warnings',[])));self.crumb.setText(pack['display_name']+' / RAW '+version['exported_at'][:10]);self._page_changed()
        def failed(error):
            self._end_read(token)
            if generation==self._version_request:
                self.notice.setText('Не удалось открыть RAW: '+str(error).strip().splitlines()[-1])
                try:
                    from factory_desktop.paths import APPLICATION_ROOT
                    log=APPLICATION_ROOT/'storage'/'raw_open_errors.log';log.parent.mkdir(parents=True,exist_ok=True)
                    with log.open('a',encoding='utf-8') as out:out.write(f"\nProject: {pack['display_name']} / {pack['project_pack_id']}\nReceipt: {version.get('receipt_sha256')}\n{error}\n")
                except OSError:pass
        def read():
            pid=pack['project_pack_id']
            with self._write_lock:
                catalog=self._catalog;matches=[]
                if catalog is not None:
                    try:matches=[v for v in catalog.list_versions(pid) if v['receipt_sha256']==version['receipt_sha256']]
                    except NotFound:pass
                if not matches:
                    catalog=self._prepare_locked([pid])
                    matches=[v for v in catalog.list_versions(pid) if v['receipt_sha256']==version['receipt_sha256']]
            if len(matches)!=1:raise ValueError('Выбранная версия не зарегистрирована. Обновите каталог библиотеки.')
            data=load_saved_version(self.workspace,pack,matches[0],projects,library_root=catalog.root,lazy=True)
            return dict(data,_loaded_version=matches[0],_library_root=catalog.root)
        self.tasks.start(read,ready,failed)

    def _prepare(self,project_ids=None):
        with self._write_lock:return self._prepare_locked(project_ids)

    def _prepare_locked(self,project_ids):
        from factory_desktop.services.pack_sources import register_saved_packs
        if not self._catalog:
            if not self._creation_authorized:raise ValueError('Сначала создайте или выберите каталог кнопкой «Папка библиотеки…».')
            root=self._root or self._destination
            if not root:raise ValueError('Сначала выберите папку библиотеки.')
            self._validate_root(root)
            # Called only after explicit library creation or System Pack creation.
            already_exists=(Path(root)/MARKER).is_file()
            self._catalog=initialise(root,allow_existing=True);self._root=str(self._catalog.root)
            if not already_exists:
                from factory_desktop.services.raw_lazy import clear_cache
                clear_cache();self._library_epoch+=1
            atomic_json(self._config,{'schema':'factory-engineering-library-settings-v1','root':self._root})
        wanted=set(project_ids if project_ids is not None else [self._current])
        scan=self._scan or {'projects':[]}
        selected=[p for p in scan['projects'] if p['project_pack_id'] in wanted]
        register_saved_packs(self._catalog,dict(scan,projects=selected),link_scan=scan,
                             link_systems=self._scan_active is None)
        return self._catalog

    def _validate_root(self,root):
        from coordinator.delivery import validate_destination
        validate_destination(root,self.workspace)
        for project in self._source_projects:
            if project.get('path'):validate_destination(root,self.workspace,project['path'])

    def _documents(self):
        from coordinator.pack_documents import Documents
        return Documents(self._read_catalog())

    def _prepare_documents(self):
        from coordinator.pack_documents import Documents
        return Documents(self._prepare([self.documents.project_id] if self.documents.project_id else []))

    def _read_catalog(self):
        if self._catalog is None:raise ValueError('Выберите или создайте папку библиотеки кнопкой «Папка библиотеки…».')
        return self._catalog

    def show_documents(self):
        if not self._current:return
        self._version_request+=1
        self.documents.library_mode.blockSignals(True);self.documents.library_mode.setCurrentIndex(0);self.documents.library_mode.blockSignals(False)
        self.documents.back_to_documents()
        self.project_pack.tabs.blockSignals(True);self.project_pack.tabs.setCurrentIndex(2);self.project_pack.tabs.blockSignals(False)
        self.stack.setCurrentWidget(self.documents);self.back.show()
        self.crumb.setText(self._packs[self._current]['display_name']+' / Документация PDF')
        self.documents.refresh(self._current)
        if hasattr(self.documents,'set_owner_name'):self.documents.set_owner_name(self._packs[self._current]['display_name'])
        self._page_changed()

    def show_index(self):
        if not self._current:return
        defaults=[{'project_pack_id':self._current,'receipt_sha256':item.data(0,Qt.ItemDataRole.UserRole)['receipt_sha256']} for item in self.versions.selectedItems()]
        self._select_index_sources([self._current],defaults)

    def show_library_index(self):
        if self.stack.currentWidget() is self.index_browser:
            self._page_changed();return
        self.documents.cancel_search(invalidate=True);self._version_request+=1
        self._current=None;self._current_system=None;self.notice.clear()
        self.stack.setCurrentWidget(self.index_browser);self.crumb.setText('Индекс Copilot');self._page_changed()
        if self.index_browser._busy:return
        if self._catalog:self.index_browser.refresh(on_empty=self._prompt_empty_index)
        else:self._prompt_empty_index()

    def _prompt_empty_index(self):
        if self.stack.currentWidget() is not self.index_browser or self._index_choices or self._index_empty_prompted or self.index_browser._busy:return
        if not self._packs:return
        self._index_empty_prompted=True;self.choose_library_index_sources()

    def choose_library_index_sources(self):
        if self.index_browser._busy or self._index_selection_pending:return
        if getattr(self,'_index_selector',None) is not None and self._index_selector.isVisible():
            self._index_selector.raise_();return
        systems=[row['system_id'] for row in self._catalog.list_systems()] if self._catalog else []
        self._select_index_sources(list(self._packs),copy.deepcopy(self._index_choices),system_ids=systems)

    def _select_index_sources(self,ids,defaults,*,system_ids=()):
        """Load the source picker and return confirmed choices to the index build dialog."""
        from factory_desktop.services.library_selection import selection_catalog
        from .index_selection import IndexSelection
        if self._index_selection_pending or self.index_browser._busy:return
        self._index_selection_pending=True
        self._version_request+=1;request=self._version_request;catalog=self._catalog;packs=list(self._packs.values())
        browser = self.index_browser
        wizard = browser.build_dialog
        from_wizard = wizard.isVisible()
        def ready(projects):
            self._index_selection_pending=False
            if request!=self._version_request or browser._busy or (from_wizard and not wizard.isVisible()):return
            self._index_selector=IndexSelection(projects,wizard if wizard.isVisible() else self,defaults=defaults)
            def chosen(choices):
                self._index_choices=choices;self._sync_index_choices();self.stack.setCurrentWidget(browser);self.back.show();self.crumb.setText('Индекс Copilot');self._page_changed()
                if self._catalog is not None:
                    from coordinator import pack_index
                    try:
                        pack_index.bump_selection_version(self._catalog)
                    except (OSError, ValueError):
                        pass
                if self._catalog and browser.snapshots.count()==0:browser.refresh()
                elif not self._catalog:
                    browser.selection_info.setText(browser.selection_info.text()+'\nКаталог будет сохранён в выбранной папке выгрузки.')
            self._index_selector.selection_saved.connect(chosen)
            # Wait for the picker to close before opening the wizard from a project or an empty library.
            self._index_selector.accepted.connect(browser.show_build_dialog)
            self._index_selector.open()
        def failed(error):
            self._index_selection_pending=False
            if request!=self._version_request or (from_wizard and not wizard.isVisible()):return
            message=self._human_error(error)
            if wizard.isVisible():browser.selection_info.setText(message)
            else:self.notice.setText(message)
        self.tasks.start(lambda:selection_catalog(catalog,packs,ids,system_ids=system_ids) if system_ids else selection_catalog(catalog,packs,ids),ready,failed)

    def _prepare_index(self,choices=None):
        self._creation_authorized=True
        return self._prepare([v['project_pack_id'] for v in (self._index_choices if choices is None else choices) if v.get('project_pack_id')])

    def show_transfer(self):
        self.documents.cancel_search(invalidate=True);self._current=None;self._current_system=None;self.notice.clear()
        self._version_request+=1
        if self.transfer._running:
            self.stack.setCurrentWidget(self.transfer);self.back.show();return
        if self.stack.currentWidget() is not self.transfer:self.transfer.refresh(list(self._packs.values()),self._catalog.list_systems() if self._catalog else [])
        self.stack.setCurrentWidget(self.transfer);self.back.show();self.crumb.setText('Перенос инженерных пакетов');self._page_changed()

    def show_live_diagnostics(self):
        self.documents.cancel_search(invalidate=True);self._current=None;self._current_system=None;self.notice.clear()
        self._version_request+=1
        self.stack.setCurrentWidget(self.live_diagnostics);self.back.hide();self.crumb.setText('Диагностика ПЛК');self._page_changed()
        self.live_diagnostics.refresh()

    def _index_selections(self,catalog,choices=None):
        from factory_desktop.services.library_selection import resolve_index_choices
        return resolve_index_choices(catalog,list(self._index_choices if choices is None else choices))

    def open_index_source(self,hit):
        from factory_desktop.services.pack_version import load_saved_version
        if not self._catalog:return
        if not hit.get('version_id'):
            try:
                from coordinator.pack_documents import Documents
                revision=Documents(self._catalog).get_revision(hit['revision_id'])
                if revision['sha256']!=hit['raw_sha256']:raise ValueError('Ссылка PDF не совпала с источником индекса.')
                if hit.get('system_id'):
                    sid=hit['system_id'];self._version_request+=1;self._current=None
                    try:owner=self._catalog.get_system(sid);self._current_system=sid
                    except ValueError:owner={'display_name':'Сохранённый источник удалённой системы'};self._current_system=None
                    self.documents.library_mode.blockSignals(True);self.documents.library_mode.setCurrentIndex(1);self.documents.library_mode.blockSignals(False)
                    self.stack.setCurrentWidget(self.documents);self.documents.refresh(None,system_id=self._current_system,open_revision_id=hit['revision_id'],page_index=hit.get('provenance',{}).get('page_index',0),highlight=hit.get('_highlight',''))
                    if hasattr(self.documents,'set_owner_name'):self.documents.set_owner_name(owner['display_name'])
                    self._page_changed();return
                pack=self._catalog.get_project(hit['project_pack_id'])
            except (ValueError,OSError) as error:self.notice.setText(self._human_error(error));return
            self._current_system=None;self._current=hit['project_pack_id'];self._version_request+=1
            if self._current not in self._packs:self._packs[self._current]=dict(pack,versions=self._catalog.list_versions(self._current))
            self.project_pack.set_pack(self._packs[self._current]);self.project_pack.tabs.blockSignals(True);self.project_pack.tabs.setCurrentIndex(2);self.project_pack.tabs.blockSignals(False)
            self.documents.library_mode.blockSignals(True);self.documents.library_mode.setCurrentIndex(1);self.documents.library_mode.blockSignals(False)
            self.stack.setCurrentWidget(self.documents);self.back.show();self.crumb.setText(pack['display_name']+' / PDF из индекса')
            self.documents.refresh(self._current,open_revision_id=hit['revision_id'],page_index=hit.get('provenance',{}).get('page_index',0),highlight=hit.get('_highlight',''));self._page_changed();return
        source_key=(hit.get('index_id'),hit.get('project_pack_id'),hit.get('version_id'),hit.get('object_id'))
        if self._read_token==('version',self._version_request) and getattr(self,'_opening_index_source',None)==source_key:return
        catalog=self._catalog
        try:pack=catalog.get_project(hit['project_pack_id']);version=catalog.get_version(hit['version_id'])
        except (ValueError,OSError) as error:self.notice.setText(self._human_error(error));return
        self._current_system=None;self._current=hit['project_pack_id']
        if self._current not in self._packs:
            from factory_desktop.services.pack_sources import pack_display_name
            loaded=dict(pack,versions=catalog.list_versions(self._current))
            loaded['display_name']=pack_display_name(loaded)
            self._packs[self._current]=loaded
        pack=self._packs[self._current]
        self._version_request+=1;generation=self._version_request;token=('version',generation);self._opening_index_source=source_key;self._opening_version_key=None
        self._begin_read(token,'Открытие первоисточника',pack['display_name']+' · '+str(hit.get('object_id','')));self.notice.clear()
        def ready(data):
            if generation!=self._version_request:return
            self._end_read(token);self._opening_index_source=None
            exact=data.pop('exact_source')
            # Prefer an existing native RAW node matching the verified SHA-256 / path so
            # source jumps open rich views (LAD/FBD, HMI screens, VBScript) instead of a bare leaf.
            native_match=next(
                (r for r in data['raws'] if r.get('sha256')==exact['sha256'] and (
                    Path(str(r.get('path') or '')).name.casefold()==Path(str(exact.get('path') or '')).name.casefold()
                )),
                None,
            )
            if native_match is None:
                native_match=next((r for r in data['raws'] if r.get('id')==exact['id']),None)
            target_raw_id=native_match['id'] if native_match is not None else exact['id']
            if native_match is None:
                data['raws'].append(exact)
            self.raw_browser.set_component_loader(None)
            self.raw_browser.set_catalog(data['projects'],data['raws'],data['artifacts'],pack_display_name=pack['display_name']);self.stack.setCurrentWidget(self.raw_browser)
            self._raw_loaded_key=None;self._raw_loaded_components=set()
            if hit.get('_highlight') or hit.get('_line_no'):
                self.raw_browser.focus_highlight(hit.get('_highlight',''),line_no=hit.get('_line_no',0))
            self.raw_browser.select_raw(target_raw_id)
            self._set_raw_selectors(self._current,version)
            self.crumb.setText(pack['display_name']+' / точный источник индекса');self.notice.setText('Версия RAW: '+version['exported_at'][:10]);self._page_changed()
        def read():
            from factory_desktop.services.index_sources import source_record
            exact=source_record(catalog,hit,self.workspace)
            data=load_saved_version(self.workspace,pack,version,self._source_projects,library_root=catalog.root)
            data['exact_source']=exact;return data
        def failed(error):
            self._end_read(token)
            if generation==self._version_request:
                self._opening_index_source=None;self.notice.setText('Не удалось открыть первоисточник. '+str(error).strip().splitlines()[-1])
        self.tasks.start(read,ready,failed)

    def create_system(self):self._edit_system(None)
    def edit_system(self,sid):self._edit_system(sid)
    def _edit_system(self,sid):
        existing=self._catalog.get_system(sid) if sid and self._catalog else None
        editor=SystemEditor(list(self._packs.values()),self,existing)
        def save(payload):
            self._creation_authorized=True
            def operation():
                catalog=self._prepare(payload['member_project_pack_ids'])
                return (catalog.update_system(sid,payload['display_name'],payload['member_project_pack_ids']) if sid else
                        catalog.create_system(payload['display_name'],payload['member_project_pack_ids']))
            def done(_):editor.accept();self._refresh_systems()
            self.tasks.start(operation,done,lambda error:editor.show_error(self._human_error(error)))
        editor.save_requested.connect(save);editor.open();self._editor=editor

    @staticmethod
    def _human_error(error):
        text=str(error).strip().splitlines()[-1]
        if 'NAME_CONFLICT' in text:return 'Система с таким именем уже существует. Выберите другое имя.'
        if 'CATALOG_MERGE_ENVIRONMENT_MISMATCH' in text:return 'Нельзя объединить Project Pack разных сред.'
        if 'CATALOG_MERGE_BLOCKED_BY_ACTIVE_INDEX' in text:return 'Нельзя объединить исходный Project Pack, пока он входит в активный поисковый индекс. Выберите его как целевой или пересоберите индекс.'
        if 'CATALOG_MERGE_SAME_PROJECT' in text:return 'Нельзя объединить Project Pack сам с собой.'
        return 'Не удалось сохранить изменения. '+text

    def delete_system(self,sid):
        if not self._catalog:return
        catalog=self._catalog;dialog=SystemRemoval(catalog.get_system(sid),self)
        dialog.confirmed.connect(lambda:self.tasks.start(lambda:catalog.delete_system(sid),lambda _:self._refresh_systems(),lambda error:self.notice.setText(self._human_error(error))))
        dialog.open();self._removal=dialog

    def _refresh_systems(self):
        """Keep receipt observations; invalidate snapshots predating the system edit."""
        if self._scan is not None:
            self._cancel_scan();self.apply_catalog(self._scan)
        else:self.refresh(self._destination,self._source_projects)

    def _apply_deletion(self,pid,*,version=False):
        """Update only the affected local pack, invalidating all pre-delete scan events."""
        if self._scan is None or self._catalog is None:
            self._refresh_after_library_change();return
        self._cancel_scan()
        rows=[p for p in self._scan['projects'] if p['project_pack_id']!=pid]
        if version:
            observations={v['receipt_sha256']:v.get('raw_marker',{}) for v in self._packs[pid]['versions']}
            project=self._catalog.get_project(pid);versions=self._catalog.list_versions(pid)
            for v in versions:v['raw_marker']=observations.get(v['receipt_sha256'],{})
            rows.append(dict(project,versions=versions))
        self.apply_catalog(dict(self._scan,projects=rows))
        self._refresh_after_library_change()

    @staticmethod
    def _format_deletion_notice(report):
        """Build a concise user-facing summary after Project Pack or RAW version deletion."""
        name=report.get('display_name') or 'Без названия'
        if report.get('scope')=='project':
            base=f"Удалён Project Pack «{name}» (версий RAW: {report.get('deleted_version_count',0)})."
        else:
            base=f"Удалена версия RAW из Project Pack «{name}»."
        if report.get('delete_files'):
            files=report.get('deleted_files_count',0);dirs=report.get('deleted_dirs_count',0)
            if files or dirs:
                base+=f" Освобождено {_size(report.get('bytes_freed',0))} (удалено файлов: {files}, папок: {dirs})."
            else:
                base+=' Эксклюзивных файлов RAW для удаления с диска не найдено.'
            skipped=report.get('skipped_paths') or []
            if skipped:
                base+=f' Пропущено защищённых или внешних путей: {len(skipped)}.'
        else:
            base+=' Файлы RAW на диске сохранены.'
        return base

    def _sync_index_choices(self):
        choices=self._index_choices
        self.index_browser.set_selection_count(
            len(choices),
            len({v['project_pack_id'] for v in choices if v.get('project_pack_id')}),
            sum(bool(v.get('receipt_sha256')) for v in choices),
            sum(bool(v.get('revision_id')) for v in choices),
        )

    def merge_current_project(self):
        if self._current:self.merge_project(self._current)

    def merge_project(self,source_pid):
        if not source_pid or source_pid not in self._packs or self._library_busy():return
        from factory_desktop.services.pack_sources import _tia_container_keys,project_tia_profile_summary
        from .tables import natural_key
        source_pack=dict(self._packs[source_pid])
        env=source_pack.get('environment')
        candidates=[dict(p) for pid,p in self._packs.items() if pid!=source_pid and p.get('environment')==env]
        if not candidates:
            self.notice.setText('Нет других Project Pack той же среды для объединения.')
            return
        source_keys=_tia_container_keys(source_pack)
        source_name_norm=str(source_pack.get('display_name') or '').strip().casefold()
        recommended=set()
        for cand in candidates:
            _,label=project_tia_profile_summary(cand)
            cand['tia_profile_label']=label
            c_match=bool(source_keys and (_tia_container_keys(cand)&source_keys))
            n_match=bool(source_name_norm and str(cand.get('display_name') or '').strip().casefold()==source_name_norm)
            if c_match or n_match:
                recommended.add(cand['project_pack_id'])
        candidates.sort(key=lambda c:(
            0 if (source_keys and (_tia_container_keys(c)&source_keys)) else 1,
            0 if (source_name_norm and str(c.get('display_name') or '').strip().casefold()==source_name_norm) else 1,
            natural_key(str(c.get('display_name') or '')),
            c['project_pack_id'],
        ))
        dialog=ProjectPackMergeDialog(source_pack,candidates,self,recommended_ids=recommended)
        dialog.confirmed.connect(lambda target_pid:self._run_project_merge(source_pid,target_pid))
        dialog.open();self._merge_dialog=dialog

    def _run_project_merge(self,source_pid,target_pid):
        if self._library_busy():return
        self._deletion_running=True;self._update_storage_bar()
        source_pack=dict(self._packs.get(source_pid) or {})
        source_name=source_pack.get('display_name') or ''
        token=('merge-exec',source_pid,target_pid);self._begin_read(token,'Объединение Project Pack',source_name)
        def execute():
            with self._write_lock:
                catalog=self._catalog
                need=[]
                for pid in (target_pid,source_pid):
                    if catalog is None:
                        need.append(pid)
                    else:
                        try:catalog.get_project(pid)
                        except NotFound:need.append(pid)
                if need:
                    self._creation_authorized=True
                    catalog=self._prepare_locked(need)
                try:
                    catalog.get_project(source_pid)
                except NotFound:
                    target=catalog.get_project(target_pid)
                    return dict(target=target,source_display_name=source_name,
                                target_display_name=target['display_name'],
                                moved_count=len(source_pack.get('versions') or ()),duplicate_count=0)
                return catalog.merge_projects(source_pid,target_pid)
        def done(report):
            from factory_desktop.services.pack_sources import pack_display_name
            self._deletion_running=False;self._update_storage_bar();self._end_read(token)
            self._index_choices=[c for c in self._index_choices if c.get('project_pack_id')!=source_pid]
            self._sync_index_choices()
            src_label=pack_display_name({'display_name':report.get('source_display_name','')})
            dst_label=pack_display_name({'display_name':report.get('target_display_name','')})
            moved=int(report.get('moved_count',0));dups=int(report.get('duplicate_count',0))
            msg=f'Объединены Project Pack: «{src_label}» → «{dst_label}» (перенесено версий RAW: {moved}).'
            if dups:msg+=f' Совпадающих версий пропущено: {dups}.'
            msg+=' Файлы RAW на диске сохранены.'
            self._pending_notice=msg
            if self._current==source_pid:
                self._current=target_pid
            self._refresh_after_library_change()
        def failed(error):
            self._deletion_running=False;self._update_storage_bar();self._end_read(token)
            self.notice.setText(self._human_error(error))
        self.tasks.start(execute,done,failed)

    def delete_current_project(self):
        if self._current:self.delete_project(self._current)

    def delete_project(self,pid):
        if not pid or pid not in self._packs or self._library_busy():return
        pack=dict(self._packs[pid]);catalog=self._catalog
        token=('delete-inspect',pid);self._begin_read(token,'Проверка перед удалением',pack.get('display_name',''))
        def inspect():
            from factory_desktop.services.pack_deletion import inspect_project_deletion
            if catalog is not None:
                try:return inspect_project_deletion(catalog,pid,workspace=self.workspace)
                except NotFound:pass
            versions=list(pack.get('versions') or ())
            return dict(scope='project',project_pack_id=pid,display_name=pack.get('display_name') or 'Без названия',
                        environment=pack.get('environment',''),version_count=len(versions),
                        version_ids=[v.get('version_id') for v in versions],size_bytes=pack.get('size_bytes',0),
                        disk_bytes_estimate=0,affected_systems=[],linked_documents=[],blocked=False,
                        block_reason='',active_index_id=None,inactive_index_count=0,inactive_index_ids=[],
                        deletable_paths=[],skipped_paths=[])
        def ready(inspection):
            self._end_read(token)
            dialog=ProjectPackRemoval(inspection,self)
            dialog.confirmed.connect(lambda delete_files:self._run_project_deletion(pid,delete_files))
            dialog.open();self._removal=dialog
        def failed(error):
            self._end_read(token);self.notice.setText(self._human_error(error))
        self.tasks.start(inspect,ready,failed)

    def _run_project_deletion(self,pid,delete_files):
        if self._library_busy():return
        self._deletion_running=True;self._update_storage_bar()
        label=(self._packs.get(pid) or {}).get('display_name','')
        token=('delete-exec',pid);self._begin_read(token,'Удаление Project Pack',label)
        def execute():
            from factory_desktop.services.pack_deletion import execute_project_deletion
            with self._write_lock:
                catalog=self._catalog
                registered=False
                if catalog is not None:
                    try:catalog.get_project(pid);registered=True
                    except NotFound:registered=False
                if not registered:
                    self._creation_authorized=True
                    catalog=self._prepare_locked([pid])
                return execute_project_deletion(catalog,pid,delete_files=bool(delete_files),workspace=self.workspace)
        def done(report):
            self._deletion_running=False;self._update_storage_bar();self._end_read(token)
            self._index_choices=[c for c in self._index_choices if c.get('project_pack_id')!=pid]
            self._sync_index_choices()
            self._pending_notice=self._format_deletion_notice(report)
            if self._current==pid:self.show_catalogue()
            self._apply_deletion(pid)
        def failed(error):
            self._deletion_running=False;self._update_storage_bar();self._end_read(token)
            self.notice.setText(self._human_error(error))
        self.tasks.start(execute,done,failed)

    def delete_version(self,version):
        if not self._current or self._current not in self._packs or not isinstance(version,dict) or self._library_busy():return
        pid=self._current;pack=dict(self._packs[pid]);catalog=self._catalog
        token=('delete-version-inspect',pid);self._begin_read(token,'Проверка перед удалением',pack.get('display_name',''))
        def inspect():
            from factory_desktop.services.pack_deletion import inspect_version_deletion
            if catalog is not None:
                try:
                    versions=catalog.list_versions(pid)
                    matched=next((v for v in versions if v['version_id']==version.get('version_id') or v['receipt_sha256']==version.get('receipt_sha256')),None)
                    if matched is not None:return inspect_version_deletion(catalog,pid,matched['version_id'],workspace=self.workspace)
                except NotFound:pass
            all_versions=list(pack.get('versions') or ())
            return dict(scope='version',project_pack_id=pid,display_name=pack.get('display_name') or 'Без названия',
                        environment=pack.get('environment',''),version_id=version.get('version_id'),
                        receipt_sha256=version.get('receipt_sha256'),exported_at=version.get('exported_at',''),
                        completeness=version.get('completeness','UNKNOWN'),size_bytes=version.get('size_bytes',0),
                        is_primary=bool(version.get('is_primary')),remaining_version_count=max(0,len(all_versions)-1),
                        disk_bytes_estimate=0,blocked=False,block_reason='',active_index_id=None,
                        inactive_index_count=0,inactive_index_ids=[],deletable_paths=[],skipped_paths=[])
        def ready(inspection):
            self._end_read(token)
            dialog=VersionRemoval(inspection,self)
            dialog.confirmed.connect(lambda delete_files:self._run_version_deletion(pid,version,delete_files))
            dialog.open();self._removal=dialog
        def failed(error):
            self._end_read(token);self.notice.setText(self._human_error(error))
        self.tasks.start(inspect,ready,failed)

    def _run_version_deletion(self,pid,version,delete_files):
        if self._library_busy():return
        self._deletion_running=True;self._update_storage_bar()
        label=(self._packs.get(pid) or {}).get('display_name','')
        token=('delete-version-exec',pid);self._begin_read(token,'Удаление версии RAW',label)
        def execute():
            from factory_desktop.services.pack_deletion import execute_version_deletion
            with self._write_lock:
                catalog=self._catalog;matched=None
                if catalog is not None:
                    try:
                        matched=next((v for v in catalog.list_versions(pid) if v['version_id']==version.get('version_id') or v['receipt_sha256']==version.get('receipt_sha256')),None)
                    except NotFound:matched=None
                if matched is None:
                    self._creation_authorized=True
                    catalog=self._prepare_locked([pid])
                    matched=next((v for v in catalog.list_versions(pid) if v['version_id']==version.get('version_id') or v['receipt_sha256']==version.get('receipt_sha256')),None)
                    if matched is None:raise ValueError('Выбранная версия RAW не найдена в каталоге.')
                return execute_version_deletion(catalog,pid,matched['version_id'],delete_files=bool(delete_files),workspace=self.workspace)
        def done(report):
            self._deletion_running=False;self._update_storage_bar();self._end_read(token)
            vid=report.get('version_id');sha=report.get('receipt_sha256')
            self._index_choices=[c for c in self._index_choices if not (c.get('project_pack_id')==pid and (c.get('version_id')==vid or c.get('receipt_sha256')==sha))]
            self._sync_index_choices()
            self._pending_notice=self._format_deletion_notice(report)
            self._apply_deletion(pid,version=True)
        def failed(error):
            self._deletion_running=False;self._update_storage_bar();self._end_read(token)
            self.notice.setText(self._human_error(error))
        self.tasks.start(execute,done,failed)

    def make_primary(self):
        item=self.versions.currentItem()
        if not item:return
        version=item.data(0,Qt.ItemDataRole.UserRole);pid=self._current
        self._creation_authorized=True
        def operation():
            catalog=self._prepare([pid])
            found=next(v for v in catalog.list_versions(pid) if v['receipt_sha256']==version['receipt_sha256'])
            catalog.set_primary_version(pid,found['version_id']);return catalog.list_versions(pid)
        def ready(versions):
            observations={v['receipt_sha256']:v.get('raw_marker',{}) for v in self._packs[pid]['versions']}
            for v in versions:v['raw_marker']=observations.get(v['receipt_sha256'],{})
            self._packs[pid]['versions']=versions
            if self._current==pid:self.show_versions(pid)
        self.tasks.start(operation,ready,lambda error:self.notice.setText(self._human_error(error)))

    def choose_root(self):
        if self._library_busy():return
        root=QFileDialog.getExistingDirectory(self,'Папка инженерной библиотеки',self._root or self._destination)
        if not root:return
        def select():
            self._validate_root(root)
            catalog=Catalog(root) if (Path(root)/MARKER).is_file() else initialise(root,allow_existing=True)
            return catalog
        if not (Path(root)/MARKER).is_file() and QMessageBox.question(self,'Создать каталог','Создать инженерный каталог в выбранной папке? Существующие файлы останутся на месте.')!=QMessageBox.StandardButton.Yes:return
        def ready(catalog):
            try:self._adopt_catalog(catalog)
            except (ValueError,OSError) as error:self.notice.setText(self._human_error(error))
        self.tasks.start(select,ready,lambda error:self.notice.setText(self._human_error(error)))

    def _library_busy(self):
        relocation=getattr(self,'_relocation',None)
        if self._deletion_running or self.transfer._running or not self.index_browser.build.isEnabled() or self.documents._ocr_running or getattr(self.documents,'_mutation_running',0) or relocation is not None and relocation.running:
            self.notice.setText('Сначала дождитесь завершения переноса, удаления, OCR или индекса либо отмените действие. Папка работающей операции остаётся прежней.');return True
        return False

    def _adopt_catalog(self,catalog,*,save=True):
        if self._library_busy():raise ValueError('Смена папки отложена: дождитесь текущей операции и выберите папку заново.')
        if save:atomic_json(self._config,{'schema':'factory-engineering-library-settings-v1','root':str(catalog.root)})
        self.documents.clear_context();self.raw_browser.cancel_component_loads();self.transfer.invalidate()
        with self._write_lock:
            self._root=str(catalog.root);self._catalog=catalog;self._version_request+=1;self._library_epoch+=1
        self._trace_request+=1;self._trace_pin=None
        self._raw_loaded_key=None;self._raw_loaded_components=set();self._return_to_trace=None
        self._reset_index_view()
        self.raw_browser.set_catalog([],[]);self._current=None;self._index_choices=[];self._index_empty_prompted=False;self.index_browser.set_selection_count(0);self.index_browser.set_available_projects(0);self.index_browser.hide_build_result()
        self.show_catalogue();self._refresh_after_library_change()

    def relocate_library(self):
        if self._library_busy():return
        try:catalog=self._read_catalog()
        except ValueError as error:self.notice.setText(str(error));return
        from factory_desktop.services.pack_payloads import resolve_payloads
        from .library_relocation import LibraryRelocation
        self._relocation=LibraryRelocation(self.tasks,catalog,lambda version:list(resolve_payloads(catalog,version,self.workspace)),self._validate_root,self._adopt_catalog,self)
        self._relocation.open()
