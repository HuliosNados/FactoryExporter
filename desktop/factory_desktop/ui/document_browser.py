"""Read-only, page-at-a-time PDF viewer with explicit managed import."""
import threading,time
from PySide6.QtCore import Qt,Signal,QRectF,QTimer,QSize,QSignalBlocker
from PySide6.QtGui import QImage,QPixmap,QPainter,QColor,QValidator,QShortcut,QKeySequence
from PySide6.QtWidgets import (
    QWidget,QFrame,QDialog,QPlainTextEdit,QInputDialog,QComboBox,QVBoxLayout,
    QHBoxLayout,QLabel,QListWidget,QListWidgetItem,QTabWidget,QTreeWidget,
    QTreeWidgetItem,QSplitter,QScrollArea,QSpinBox,QDoubleSpinBox,QLineEdit,
    QFileDialog,QMessageBox,QStackedWidget,QMenu,QHeaderView,
    QGraphicsDropShadowEffect,QAbstractSpinBox,QSizePolicy,QStyledItemDelegate,QStyleOptionViewItem,
)
from factory_desktop.i18n import tr
from .motion import MotionButton
from .ui_kit import KitIcon
from .document_catalog_presentation import matches_document, document_details

class PercentZoom(QDoubleSpinBox):
    """Keep the engine scale factor; present and accept a readable percentage."""
    def textFromValue(self,value):return f'{value*100:g}%'
    def valueFromText(self,text):
        try:return float(text.replace('%','').replace(',','.').strip())/100
        except ValueError:return self.value()
    def validate(self,text,position):
        value=text.replace('%','').replace(',','.').strip()
        if not value:return QValidator.State.Intermediate,text,position
        try:number=float(value)
        except ValueError:return QValidator.State.Invalid,text,position
        return (QValidator.State.Acceptable if 5<=number<=400 else QValidator.State.Intermediate),text,position

class _DocumentRows(list):
    attention=None

class PdfStagePanel(QFrame):
    def paintEvent(self,event):
        from .theme import palette
        p=palette(getattr(self.window(),'theme','dark'));painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing);painter.setPen(QColor(p['line']));painter.setBrush(QColor(p['panel']));painter.drawRoundedRect(self.rect().adjusted(0,0,-1,-1),9,9)

class _PdfSnippetDelegate(QStyledItemDelegate):
    """Reserve two lines for a wrapped snippet and let Qt elide the overflow."""

    def sizeHint(self, option, index):
        single_line = QStyleOptionViewItem(option)
        single_line.features &= ~QStyleOptionViewItem.ViewItemFeature.WrapText
        size = super().sizeHint(single_line, index)
        size.setHeight(size.height() + option.fontMetrics.lineSpacing())
        return size


class DocumentBrowser(QWidget):
    ocr_progress=Signal(dict)
    search_progress=Signal(dict)
    view_changed=Signal(str)
    back_to_project=Signal()
    back_to_catalogue=Signal()
    def __init__(self,tasks,documents,parent=None,*,prepare_documents=None):
        super().__init__(parent);self.tasks=tasks;self.documents=documents;self.write_documents=prepare_documents or documents;self.project_id=None;self.system_id=None;self._context_epoch=0
        self._revision=None;self._document=None;self._request=0;self._rotation=0;self._ocr_cancel=threading.Event();self._ocr_token=0;self._ocr_running=False;self._ocr_dialogs=[]
        self._mutation_count=0;self._mutation_running=False;self._search_hit=None;self._page_geometry=None;self._fit_mode=None;self._view_name='catalog'
        self._search_serial=0;self._search_cancel=threading.Event();self._search_running=False
        self._seen_search_hits=set();self._owner_name=None;self._thumbnail_preference=True;self._viewer_state={}
        self._sidebar_width = 310
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(10);self.views=QStackedWidget();layout.addWidget(self.views,1)
        self.catalog_page=QWidget();catalog=QVBoxLayout(self.catalog_page);catalog.setContentsMargins(0,0,0,0);catalog.setSpacing(13);self.views.addWidget(self.catalog_page)
        heading=QHBoxLayout();heading.setSpacing(12);heading.addWidget(KitIcon('program'))
        heading_text=QVBoxLayout();heading_text.setSpacing(2)
        self.catalog_heading=QLabel('Документация');self.catalog_heading.setObjectName('documentsTitle');heading_text.addWidget(self.catalog_heading)
        self.catalog_scope=QLabel('Документы и сохранённые редакции');self.catalog_scope.setObjectName('documentsScope');heading_text.addWidget(self.catalog_scope)
        heading.addLayout(heading_text,1);catalog.addLayout(heading)
        library=QHBoxLayout();self.library_mode=QComboBox();self.library_mode.addItems(('Документы проекта','Вся библиотека','Без привязок'));library.addWidget(self.library_mode)
        self.catalog_search=QLineEdit();self.catalog_search.setPlaceholderText('Поиск по названию, категории или редакции…');self.catalog_search.textChanged.connect(self._filter_documents);library.addWidget(self.catalog_search,1)
        self.category_filter=QComboBox();self.category_filter.setToolTip('Фильтр по подтверждённой категории документа');self.category_filter.addItem('Все категории',None);self.category_filter.currentIndexChanged.connect(self._filter_documents);library.addWidget(self.category_filter)
        self.add=MotionButton('Добавить PDF…');self.add.setObjectName('primary');self.add.clicked.connect(lambda:self.import_pdf(False));library.addWidget(self.add)
        actions=MotionButton('Действия');actions.clicked.connect(lambda:self.document_menu().exec(actions.mapToGlobal(actions.rect().bottomLeft())));library.addWidget(actions);catalog.addLayout(library)
        self.attach_button=MotionButton('Привязать к текущему проекту',self);self.attach_button.clicked.connect(self.attach_selected);library.insertWidget(library.count()-1,self.attach_button);self.attach_button.hide()
        self.library_mode.currentIndexChanged.connect(self._mode_changed)
        self.index_notice=QLabel();self.index_notice.setWordWrap(True);catalog.addWidget(self.index_notice);self.index_notice.hide()
        self.tree=QTreeWidget();self.tree.setObjectName('documentTable');self.tree.setHeaderLabels([tr('Документ'),tr('Тип'),tr('Редакция'),tr('Страниц'),tr('Размер'),tr('OCR')]);self.tree.setRootIsDecorated(True);self.tree.setItemsExpandable(True);self.tree.setAlternatingRowColors(False);self.tree.setUniformRowHeights(True);self.tree.itemActivated.connect(self.open_item);catalog.addWidget(self.tree,1)
        self.tree.header().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch);self.tree.setColumnWidth(1,160);self.tree.setColumnWidth(2,150);self.tree.setColumnWidth(3,70);self.tree.setColumnWidth(4,85);self.tree.setColumnWidth(5,145)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu);self.tree.customContextMenuRequested.connect(self._context_menu);self.tree.currentItemChanged.connect(self._update_attach_button);self.tree.currentItemChanged.connect(self._update_document_details);self.tree.itemExpanded.connect(self._update_document_details);self.tree.itemCollapsed.connect(self._update_document_details)
        self.catalog_count=QLabel();self.catalog_count.setObjectName('muted');catalog.addWidget(self.catalog_count)
        self.document_details=QFrame();self.document_details.setObjectName('documentDetails');details_row=QHBoxLayout(self.document_details);details_row.setContentsMargins(14,10,14,10);details_row.setSpacing(10)
        detail_text=QVBoxLayout();detail_text.setSpacing(3)
        self.document_detail_title=QLabel('Выберите документ');self.document_detail_title.setObjectName('documentDetailsTitle');self.document_detail_title.setTextFormat(Qt.TextFormat.PlainText);detail_text.addWidget(self.document_detail_title)
        self.document_detail_meta=QLabel('Здесь появятся категория, редакции и привязки выбранного документа.');self.document_detail_meta.setObjectName('muted');self.document_detail_meta.setWordWrap(True);detail_text.addWidget(self.document_detail_meta)
        details_row.addLayout(detail_text,1)
        self.revisions_button=MotionButton('Редакции');self.revisions_button.clicked.connect(self._toggle_selected_revisions);self.revisions_button.setEnabled(False);details_row.addWidget(self.revisions_button)
        self.open_document=MotionButton('Открыть PDF');self.open_document.setObjectName('primary');self.open_document.clicked.connect(lambda:self.open_item(self.tree.currentItem()));self.open_document.setEnabled(False);details_row.addWidget(self.open_document)
        catalog.addWidget(self.document_details)
        self.viewer_page=QWidget();viewer=QVBoxLayout(self.viewer_page);viewer.setContentsMargins(0,0,0,0);viewer.setSpacing(10);self.views.addWidget(self.viewer_page)
        breadcrumb=QHBoxLayout()
        catalogue_back=MotionButton('RAW-пакеты');catalogue_back.setObjectName('breadcrumb');catalogue_back.clicked.connect(self.back_to_catalogue.emit);breadcrumb.addWidget(catalogue_back)
        breadcrumb.addWidget(QLabel('›'))
        self.owner_back=MotionButton('Project Pack');self.owner_back.setObjectName('breadcrumb');self.owner_back.clicked.connect(self.back_to_project.emit);breadcrumb.addWidget(self.owner_back)
        breadcrumb.addWidget(QLabel('›'))
        self.document_title=QLabel();self.document_title.setTextFormat(Qt.TextFormat.PlainText);self.document_title.setMinimumWidth(0)
        self.document_title.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        breadcrumb.addWidget(self.document_title,1)
        self.back_button=MotionButton('К документам');self.back_button.setObjectName('breadcrumb');self.back_button.clicked.connect(self.back_to_documents);breadcrumb.addWidget(self.back_button)
        viewer.addLayout(breadcrumb)

        viewer.addWidget(self._build_pdf_toolbar())
        self.page_splitter=QSplitter();self.page_splitter.setChildrenCollapsible(False)
        self.page_splitter.setHandleWidth(8);viewer.addWidget(self.page_splitter,1)
        self._sidebar = self._build_pdf_sidebar()
        self.page_splitter.addWidget(self._sidebar)
        self._sidebar.hide()
        self.pdf_panel=PdfStagePanel();canvas=QVBoxLayout(self.pdf_panel)
        canvas.setContentsMargins(10,10,10,1)
        self.scroll=QScrollArea();self.scroll.setObjectName('transparentContainer')
        self.scroll.viewport().setObjectName('transparentContainer')
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        # Reserve the horizontal track in the lower inset so narrowing the
        # drawing at manual zoom cannot change the viewport's height.
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroll.horizontalScrollBar().setObjectName('pdfHorizontalScroll')
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter);self.scroll.setWidgetResizable(False)
        self.image=QLabel();self.image.setPixmap(QPixmap());self.scroll.setWidget(self.image)
        canvas.addWidget(self.scroll)
        self.page_splitter.addWidget(self.pdf_panel);self.page_splitter.setStretchFactor(1,1)
        shortcut_search=QShortcut(QKeySequence('Ctrl+F'),self.viewer_page)
        shortcut_search.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut_search.activated.connect(lambda:self._set_sidebar(self._search_tab, focus_search=True))
        shadow=QGraphicsDropShadowEffect(self.image);shadow.setBlurRadius(24);shadow.setOffset(0,6);shadow.setColor(QColor(0,0,0,65));self.image.setGraphicsEffect(shadow)
        self.ocr_results=MotionButton('Результаты OCR…',self);self.ocr_results.hide();self.ocr_results.clicked.connect(self.show_ocr_results)
        self.ocr_progress.connect(self._show_ocr_progress)
        self.message=QLabel('Добавляйте PDF: исходный файл сохранится, библиотека хранит проверяемую копию.');self.message.setObjectName('muted');self.message.setWordWrap(True);layout.addWidget(self.message)
        self.page.valueChanged.connect(self.render);self.zoom.valueChanged.connect(self._zoom_changed)
        self.page_splitter.splitterMoved.connect(self._refit)
        self._sidebar.currentChanged.connect(self._sync_sidebar_toggles)
        self.search_toggle.toggled.connect(self._toggle_search_mode)
        self.thumbnails_toggle.toggled.connect(self._toggle_thumbnails)
        self.search_progress.connect(self._show_search_progress)

    def _build_pdf_toolbar(self):
        """Create the single PDF control strip and connect its viewer actions."""
        toolbar = QFrame()
        toolbar.setObjectName('pdfToolbar')
        toolbar.setFixedHeight(40)
        tools = QHBoxLayout(toolbar)
        tools.setContentsMargins(6, 3, 6, 3)
        tools.setSpacing(5)

        self.thumbnails_toggle = MotionButton('Миниатюры')
        self.thumbnails_toggle.setCheckable(True)
        self.thumbnails_toggle.setToolTip('Показать или скрыть миниатюры страниц')
        tools.addWidget(self.thumbnails_toggle)
        self.search_toggle = MotionButton('Поиск')
        self.search_toggle.setCheckable(True)
        self.search_toggle.setToolTip('Показать или скрыть поиск по PDF (Ctrl+F)')
        tools.addWidget(self.search_toggle)
        tools.addSpacing(6)

        previous = MotionButton('‹')
        previous.setFixedWidth(28)
        previous.setToolTip('Предыдущий лист')
        previous.setAccessibleName('Предыдущий лист')
        previous.clicked.connect(lambda: self.page.setValue(self.page.value()-1))
        tools.addWidget(previous)
        self.page = QSpinBox()
        self.page.setObjectName('pdfPage')
        self.page.setRange(1, 1)
        self.page.setKeyboardTracking(False)
        self.page.setAccessibleName('Текущий лист')
        self.page.setToolTip('Текущий лист. Можно сразу ввести номер страницы.')
        self.page.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page.setFixedWidth(76)
        tools.addWidget(self.page)
        self.pages = QLabel('/ —')
        tools.addWidget(self.pages)
        following = MotionButton('›')
        following.setFixedWidth(28)
        following.setToolTip('Следующий лист')
        following.setAccessibleName('Следующий лист')
        following.clicked.connect(lambda: self.page.setValue(self.page.value()+1))
        tools.addWidget(following)
        tools.addSpacing(6)

        zoom_out = MotionButton('−')
        zoom_out.setFixedWidth(28)
        zoom_out.setToolTip('Уменьшить масштаб')
        zoom_out.setAccessibleName('Уменьшить масштаб')
        zoom_out.clicked.connect(lambda: self._step_zoom(-.25))
        tools.addWidget(zoom_out)
        self.zoom = PercentZoom()
        self.zoom.setObjectName('pdfZoom')
        self.zoom.setRange(.05, 4)
        self.zoom.setDecimals(2)
        self.zoom.setSingleStep(.25)
        self.zoom.setValue(1)
        self.zoom.setKeyboardTracking(False)
        self.zoom.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom.setFixedWidth(80)
        self.zoom.setToolTip('Ручной масштаб, 5–400%')
        tools.addWidget(self.zoom)
        for spin in (self.page, self.zoom):
            spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
            spin.lineEdit().setStyleSheet('border:0;padding:0;min-height:0;background:transparent;')
        zoom_in = MotionButton('+')
        zoom_in.setFixedWidth(28)
        zoom_in.setToolTip('Увеличить масштаб')
        zoom_in.setAccessibleName('Увеличить масштаб')
        zoom_in.clicked.connect(lambda: self._step_zoom(.25))
        tools.addWidget(zoom_in)
        self.zoom_mode = QComboBox()
        self.zoom_mode.addItems(('Вручную', 'По ширине', 'В окне'))
        self.zoom_mode.setToolTip('Автоматическая подгонка пересчитывается при изменении окна')
        self.zoom_mode.currentIndexChanged.connect(self._zoom_mode_selected)
        tools.addWidget(self.zoom_mode)
        rotate = MotionButton('↻')
        rotate.setFixedWidth(30)
        rotate.setToolTip('Повернуть просмотр на 90°')
        rotate.setAccessibleName('Повернуть')
        rotate.clicked.connect(self.rotate)
        tools.addWidget(rotate)

        tools.addStretch(1)
        self.ocr = MotionButton('OCR')
        self.ocr.setObjectName('pdfOcrStatus')
        self.ocr.setToolTip('Распознать скан вручную (OCR)')
        self.ocr.clicked.connect(self.manual_ocr)
        tools.addWidget(self.ocr)
        self.ocr_cancel = MotionButton('■')
        self.ocr_cancel.setFixedWidth(28)
        self.ocr_cancel.setToolTip('Отменить OCR после текущей страницы')
        self.ocr_cancel.setAccessibleName('Отменить OCR')
        self.ocr_cancel.clicked.connect(lambda: self._ocr_cancel.set())
        self.ocr_cancel.hide()
        tools.addWidget(self.ocr_cancel)
        more = MotionButton('⋯')
        more.setFixedWidth(34)
        more.setToolTip('Действия с документом')
        more.setAccessibleName('Действия с документом')
        more.clicked.connect(lambda: self.document_menu().exec(more.mapToGlobal(more.rect().bottomLeft())))
        tools.addWidget(more)
        for button in (previous, following, zoom_out, zoom_in, rotate, self.ocr_cancel, more):
            button.setObjectName('pdfIconButton')
        return toolbar

    def _build_pdf_sidebar(self):
        """Build the sidebar tabs over the existing search and thumbnail widgets."""
        from .pdf_thumbnails import PdfThumbnails

        sidebar = QTabWidget()
        sidebar.setObjectName('pdfSidebar')
        sidebar.tabBar().setExpanding(False)
        sidebar.tabBar().setUsesScrollButtons(False)
        close = MotionButton('×')
        close.setObjectName('pdfSidebarClose')
        close.setFixedSize(26, 24)
        close.setToolTip('Свернуть боковую панель')
        close.setAccessibleName('Свернуть боковую панель')
        close.clicked.connect(self._close_sidebar)
        sidebar.setCornerWidget(close, Qt.Corner.TopRightCorner)

        self._search_tab = QWidget()
        search_panel = QVBoxLayout(self._search_tab)
        search_panel.setContentsMargins(7, 7, 7, 7)
        search_panel.setSpacing(6)
        self.search_controls = QWidget()
        searchbar = QVBoxLayout(self.search_controls)
        searchbar.setContentsMargins(0, 0, 0, 0)
        searchbar.setSpacing(6)
        self.search_scope = QComboBox()
        self.search_scope.addItems(('Выбранный PDF', 'Все PDF в списке'))
        self.search_scope.setAccessibleName('Область поиска')
        searchbar.addWidget(self.search_scope)
        query = QHBoxLayout()
        query.setSpacing(6)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Найти в PDF…')
        self.search.returnPressed.connect(self.find_text)
        query.addWidget(self.search, 1)
        self.find_button = MotionButton('Найти')
        self.find_button.clicked.connect(self.find_text)
        query.addWidget(self.find_button)
        searchbar.addLayout(query)
        search_panel.addWidget(self.search_controls)

        self.search_info = QWidget()
        statusbar = QVBoxLayout(self.search_info)
        statusbar.setContentsMargins(0, 0, 0, 0)
        statusbar.setSpacing(5)
        self.search_status = QLabel()
        self.search_status.setWordWrap(True)
        statusbar.addWidget(self.search_status)
        matches = QHBoxLayout()
        self.search_previous = MotionButton('‹')
        self.search_previous.setObjectName('pdfIconButton')
        self.search_previous.setFixedWidth(28)
        self.search_previous.setToolTip('Предыдущее совпадение')
        self.search_previous.setAccessibleName('Предыдущее совпадение')
        self.search_previous.clicked.connect(lambda: self.next_result(-1))
        matches.addWidget(self.search_previous)
        self.search_next = MotionButton('›')
        self.search_next.setObjectName('pdfIconButton')
        self.search_next.setFixedWidth(28)
        self.search_next.setToolTip('Следующее совпадение')
        self.search_next.setAccessibleName('Следующее совпадение')
        self.search_next.clicked.connect(lambda: self.next_result(1))
        matches.addWidget(self.search_next)
        matches.addStretch(1)
        self.search_stop = MotionButton('Стоп')
        self.search_stop.setToolTip('Отменить поиск')
        self.search_stop.setAccessibleName('Отменить поиск')
        self.search_stop.clicked.connect(self.cancel_search)
        matches.addWidget(self.search_stop)
        statusbar.addLayout(matches)
        search_panel.addWidget(self.search_info)
        self.search_info.hide()

        self.results = QTreeWidget()
        self.results.setObjectName('pdfSearchResults')
        self.results.setHeaderLabels(['Документ', 'Лист', 'Совпадение'])
        self.results.setRootIsDecorated(False)
        self.results.setWordWrap(True)
        self.results.setUniformRowHeights(False)
        self.results.setItemDelegateForColumn(2, _PdfSnippetDelegate(self.results))
        header = self.results.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.results.setColumnWidth(1, 48)
        self.results.setColumnHidden(0, True)
        self.results.itemActivated.connect(self.open_result)
        self.results.itemClicked.connect(self.open_result)
        search_panel.addWidget(self.results, 1)
        self.results.hide()
        # The results take all extra height at stretch 1. While hidden, the
        # zero-weight spacer expands so controls and progress stay at the top.
        search_panel.addStretch()
        sidebar.addTab(self._search_tab, 'Поиск')

        self.thumbnails = PdfThumbnails(self.tasks)
        self.thumbnails.page_selected.connect(lambda page: self.page.setValue(page+1))
        sidebar.addTab(self.thumbnails, 'Миниатюры')

        self._revisions_tab = QWidget()
        revision_layout = QVBoxLayout(self._revisions_tab)
        revision_layout.setContentsMargins(7, 7, 7, 7)
        self._revision_list = QListWidget()
        self._revision_list.setObjectName('pdfRevisionList')
        self._revision_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._revision_list.itemActivated.connect(self._open_sidebar_revision)
        revision_layout.addWidget(self._revision_list, 1)
        self._revisions_empty = QLabel('Нет доступных редакций. Откройте PDF из каталога.')
        self._revisions_empty.setWordWrap(True)
        revision_layout.addWidget(self._revisions_empty, 1, Qt.AlignmentFlag.AlignTop)
        self._revision_list.hide()
        sidebar.addTab(self._revisions_tab, 'Редакции')
        return sidebar

    def _refit(self,*args):
        if self._fit_mode:QTimer.singleShot(0,self,lambda:self.fit_page(self._fit_mode) if self._fit_mode else None)

    def set_owner_name(self,name):
        self._owner_name=str(name) if name else None
        self.owner_back.setText(self._owner_name or ('System Pack' if self.system_id else 'Project Pack'))

    def _set_sidebar(self, tab, *, focus_search=False):
        """Select a tab or collapse the splitter child and restore its last width."""
        was_open = not self._sidebar.isHidden()
        if tab is None:
            if was_open:
                self._sidebar_width = max(self._sidebar.minimumSizeHint().width(), self._sidebar.width())
                self._sidebar.hide()
        else:
            self._sidebar.setCurrentWidget(tab)
            if not was_open:
                self._sidebar.show()
                remaining = self.page_splitter.width()-self.page_splitter.handleWidth()-self._sidebar_width
                self.page_splitter.setSizes([self._sidebar_width, max(1, remaining)])
        self._sync_sidebar_toggles()
        if focus_search:
            self.search.setFocus()
        if was_open != (tab is not None):
            self._refit()

    def _sync_sidebar_toggles(self, *args):
        """Reflect the visible tab without treating tab changes as user toggles."""
        tab = None if self._sidebar.isHidden() else self._sidebar.currentWidget()
        with QSignalBlocker(self.search_toggle), QSignalBlocker(self.thumbnails_toggle):
            self.search_toggle.setChecked(tab is self._search_tab)
            self.thumbnails_toggle.setChecked(tab is self.thumbnails)

    def _close_sidebar(self):
        """Dismiss the panel and invalidate callbacks from its pending search."""
        if self._sidebar.currentWidget() is self.thumbnails:
            self._thumbnail_preference = False
        self.cancel_search(invalidate=True)
        self.results.hide()
        self._set_sidebar(None)

    def _toggle_search_mode(self, enabled):
        """Open and focus lookup, or dismiss it through the toolbar toggle."""
        if enabled:
            self._set_sidebar(self._search_tab, focus_search=True)
        else:
            self._close_sidebar()

    def _toggle_thumbnails(self, enabled):
        """Open the thumbnail tab and remember when the user explicitly hides it."""
        if enabled:
            self._thumbnail_preference = True
            self._set_sidebar(self.thumbnails)
        else:
            self._close_sidebar()

    def _show_view(self,name):
        self.views.setCurrentWidget(self.viewer_page if name=='viewer' else self.catalog_page)
        if name!=self._view_name:self._view_name=name;self.view_changed.emit(name)

    def _remember_view_state(self):
        if self._revision and self._view_name=='viewer':
            self._viewer_state[(self.project_id,self.system_id,self._revision)] = dict(
                page=self.page.value()-1,zoom=self.zoom.value(),fit=self._fit_mode,rotation=self._rotation)

    def back_to_documents(self):
        self._remember_view_state()
        self.cancel_search(invalidate=True)
        self._set_sidebar(None)
        self._request+=1;self.results.hide();item=self.tree.currentItem()
        if item and item.parent():self.tree.setCurrentItem(item.parent())
        self._show_view('catalog')
        if self.tree.topLevelItemCount():self.message.setText('Выберите документ для открытия PDF. История редакций и управление доступны в меню «Действия».')

    def _populate_categories(self):
        # Use only actual category metadata. Keep a user's filter across a refresh.
        current=self.category_filter.currentData();categories={}
        for n in range(self.tree.topLevelItemCount()):
            doc=self.tree.topLevelItem(n).data(0,Qt.ItemDataRole.UserRole)
            if doc:categories[doc.get('category','OTHER')]=doc.get('category_name') or 'Другое'
        self.category_filter.blockSignals(True);self.category_filter.clear();self.category_filter.addItem('Все категории',None)
        for key,name in sorted(categories.items(),key=lambda pair:(pair[1].casefold(),pair[0])):
            self.category_filter.addItem(name,key)
        index=self.category_filter.findData(current) if current else 0
        self.category_filter.setCurrentIndex(index if index>=0 else 0);self.category_filter.blockSignals(False)

    def _filter_documents(self,*args):
        query=self.catalog_search.text();category=self.category_filter.currentData();visible=0;revisions=0
        for n in range(self.tree.topLevelItemCount()):
            item=self.tree.topLevelItem(n);doc=item.data(0,Qt.ItemDataRole.UserRole) or {}
            entries=[item.child(j).data(0,Qt.ItemDataRole.UserRole) for j in range(item.childCount())]
            match=matches_document(query,category,doc,entries)
            item.setHidden(not match);visible+=int(match)
            if match:revisions+=len(entries)
        self.catalog_count.setText(f'Документов: {visible} / {self.tree.topLevelItemCount()}  ·  редакций: {revisions}')
        self._update_document_details()

    def _toggle_selected_revisions(self):
        item=self.tree.currentItem()
        if item is None:return
        root=item.parent() or item
        if root.childCount():root.setExpanded(not root.isExpanded())
        self._update_document_details()

    def _update_document_details(self,*args):
        item=self.tree.currentItem();root=(item.parent() or item) if item is not None else None
        doc=root.data(0,Qt.ItemDataRole.UserRole) if root is not None else None
        if root is None or not doc:
            self.document_detail_title.setText('Выберите документ');self.document_detail_meta.setText('Здесь появятся категория, редакции и привязки выбранного документа.')
            self.open_document.setEnabled(False);self.revisions_button.setEnabled(False);self.revisions_button.setText('Редакции');return
        self.document_detail_title.setText(str(doc.get('display_name','Документ')))
        self.document_detail_meta.setText(document_details(doc,root.childCount()))
        self.open_document.setEnabled(root.childCount()>0);self.revisions_button.setEnabled(root.childCount()>0)
        self.revisions_button.setText('Скрыть редакции' if root.isExpanded() else f'Редакции ({root.childCount()})')

    def _context_menu(self,position):
        item=self.tree.itemAt(position)
        if item:self.tree.setCurrentItem(item)
        self.document_menu().exec(self.tree.viewport().mapToGlobal(position))

    def _selected_item(self):
        if self._view_name=='viewer' and self._revision:
            for n in range(self.tree.topLevelItemCount()):
                root=self.tree.topLevelItem(n)
                for k in range(root.childCount()):
                    if root.child(k).data(0,Qt.ItemDataRole.UserRole).get('revision_id')==self._revision:return root.child(k)
        return self.tree.currentItem()

    def _viewer_document_item(self):
        """Look up the displayed document in the live catalogue after refresh."""
        if self._document is not None:
            for index in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(index)
                if item.data(0, Qt.ItemDataRole.UserRole).get('document_id') == self._document:
                    return item
        return None

    def _update_viewer_revisions(self):
        """List the displayed document's revisions with the current one selected."""
        root = self._viewer_document_item()
        self._revision_list.clear()
        if root is not None:
            for index in reversed(range(root.childCount())):
                child = root.child(index)
                revision = child.data(0, Qt.ItemDataRole.UserRole)['revision_id']
                label = f'{child.text(2)} · {child.text(0)}'
                entry = QListWidgetItem(label)
                entry.setToolTip(label)
                entry.setData(Qt.ItemDataRole.UserRole, revision)
                self._revision_list.addItem(entry)
                if revision == self._revision:
                    self._revision_list.setCurrentItem(entry)
        has_revisions = self._revision_list.count() > 0
        self._revision_list.setVisible(has_revisions)
        self._revisions_empty.setVisible(not has_revisions)

    def _open_sidebar_revision(self, entry):
        """Resolve the selected revision against the catalogue and open it in place."""
        revision = entry.data(Qt.ItemDataRole.UserRole)
        if revision == self._revision:
            return
        root = self._viewer_document_item()
        if root is not None:
            for index in range(root.childCount()):
                item = root.child(index)
                if item.data(0, Qt.ItemDataRole.UserRole)['revision_id'] == revision:
                    self._open_revision(item)
                    return

    def document_menu(self):
        menu=QMenu(self);menu.aboutToHide.connect(menu.deleteLater);item=self._selected_item();value=item.data(0,Qt.ItemDataRole.UserRole) if item else None
        def action(label,callback,enabled=True):
            entry=menu.addAction(label);entry.setEnabled(enabled);entry.triggered.connect(lambda checked=False:callback());return entry
        action('Открыть PDF',lambda:self.open_item(item),bool(item))
        history=menu.addMenu('История редакций');root=item.parent() or item if item else None
        if root:
            for n in reversed(range(root.childCount())):
                revision=root.child(n);metadata=revision.data(0,Qt.ItemDataRole.UserRole);entry=history.addAction(metadata['created_at'][:10]+' · '+metadata['source_name']);entry.triggered.connect(lambda checked=False,row=revision:self._open_revision(row))
        history.setEnabled(bool(root and root.childCount()))
        if self._view_name == 'viewer':
            action('Редакции в боковой панели', lambda: self._set_sidebar(self._revisions_tab))
        action('Новая редакция…',lambda:self.import_pdf(True),bool(value));action('Категория…',self.edit_category,bool(value))
        owner=self.project_id or self.system_id
        action('Основной документ',self.set_primary_document,bool(value and owner));action('Основная редакция',self.set_primary,bool(value and value.get('revision_id') and owner))
        menu.addSeparator();action('Привязать к текущей системе' if self.system_id else 'Привязать к текущему проекту',self.attach_selected,bool(value and owner));action('Отвязать документ',self.detach,bool(value and owner))
        menu.addSeparator();action('Распознать скан (OCR)…',lambda:self._revision_action(self.manual_ocr),bool(root and root.childCount() and not self._ocr_running));action('Результаты OCR…',lambda:self._revision_action(self.show_ocr_results),bool(root and root.childCount()))
        action('Поиск по документации',self.search_documents);menu.addSeparator();action('Удалить редакцию…',self.delete_revision,bool(value and value.get('revision_id')))
        return menu

    def _open_revision(self,item):
        self.tree.setCurrentItem(item);self.open_item(item)

    def _revision_action(self,callback):
        item=self._selected_item()
        if item and not item.data(0,Qt.ItemDataRole.UserRole).get('revision_id') and item.childCount():
            value=item.data(0,Qt.ItemDataRole.UserRole);primary=value.get('primary_revision_id')
            child=next((item.child(n) for n in range(item.childCount()) if item.child(n).data(0,Qt.ItemDataRole.UserRole)['revision_id']==primary),item.child(item.childCount()-1));self.tree.setCurrentItem(child)
        callback()

    def search_documents(self):
        self._show_view('viewer');self.search_scope.setCurrentIndex(1)
        self._set_sidebar(self._search_tab, focus_search=True)

    def _step_zoom(self,delta):
        self.zoom.setValue(max(.05,min(4,round(self.zoom.value()+delta,2))))

    def _zoom_mode_selected(self,index):
        if index==1:self.fit_page('width')
        elif index==2:self.fit_page('window')
        else:
            self._fit_mode=None

    def _select_fit_mode(self,mode):
        index={'width':1,'window':2}.get(mode,0)
        if self.zoom_mode.currentIndex()!=index:
            self.zoom_mode.blockSignals(True);self.zoom_mode.setCurrentIndex(index)
            self.zoom_mode.blockSignals(False)

    def _zoom_changed(self):
        self._fit_mode=None;self._select_fit_mode(None);self.render()

    def fit_page(self,mode):
        if mode not in ('width','window'):return
        old_mode=self._fit_mode;self._fit_mode=mode;self._select_fit_mode(mode)
        if not self._revision:return
        if not self._page_geometry:
            if old_mode!=mode:self.render()
            return
        width,height=self._page_geometry
        if self._rotation in (90,270):width,height=height,width
        scale=(self.scroll.viewport().width()-24)/width
        if mode=='window':scale=min(scale,(self.scroll.viewport().height()-24)/height)
        scale=max(.05,min(4,round(scale,2)))
        if abs(scale-self.zoom.value())>=.005:
            self.zoom.blockSignals(True);self.zoom.setValue(scale);self.zoom.blockSignals(False)
            self.render()
        elif old_mode!=mode:
            # Even when the rounded percentage matches, keep the selected mode.
            self._fit_mode=mode

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if self._fit_mode:QTimer.singleShot(0,self,lambda:self.fit_page(self._fit_mode) if self._fit_mode and self._view_name=='viewer' else None)

    def _update_attach_button(self,*args):
        owner=self.system_id or self.project_id
        self.attach_button.setText('Привязать к системе' if self.system_id else 'Привязать к проекту')
        self.attach_button.setVisible(bool(owner and self.library_mode.currentIndex()!=0))
        self.attach_button.setEnabled(bool(owner and self.tree.currentItem()))

    def _mode_changed(self):
        pid=self.project_id;sid=self.system_id;self.clear_context();self.refresh(pid,system_id=sid)

    def _scope(self):return self._context_epoch,self.project_id,self.system_id

    def clear_context(self):
        self._remember_view_state()
        self.cancel_search(invalidate=True)
        self._context_epoch+=1;self._request+=1;self.project_id=None;self.system_id=None
        self._ocr_cancel.set();self._ocr_token+=1;self._ocr_running=False;self.ocr.setEnabled(True);self.ocr_cancel.hide()
        self._set_sidebar(None)
        for dialog in list(self._ocr_dialogs):dialog.close()
        self._revision=None;self._document=None;self._rotation=0;self._search_hit=None;self.index_notice.clear();self.index_notice.hide()
        self.tree.clear();self._update_attach_button();self.results.clear();self.results.hide();self.search.clear()
        self._update_viewer_revisions();self._update_ocr_status()
        self.image.setPixmap(QPixmap());self.image.resize(0,0);self.thumbnails.clear_document()
        self.page.blockSignals(True);self.page.setRange(1,1);self.page.setValue(1);self.page.blockSignals(False)
        self.zoom.blockSignals(True);self.zoom.setValue(1);self.zoom.blockSignals(False);self.pages.setText('/ —')
        self.message.setText('Документы ещё не добавлены. Выберите библиотеку и добавьте PDF.')
        self._page_geometry=None;self._fit_mode=None;self._show_view('catalog')
        self._owner_name=None
        self.catalog_count.clear();self._update_document_details()

    def _provider(self,scope,write=False):
        # Only Python context scalars are read here; providers run on the worker.
        if scope!=self._scope():raise InterruptedError('DOCUMENT_CONTEXT_CHANGED')
        value=(self.write_documents if write else self.documents)()
        if scope!=self._scope():raise InterruptedError('DOCUMENT_CONTEXT_CHANGED')
        return value

    def _mutate(self,operation,*,require_project=True,clear_view=False):
        scope=self._scope();pid=self.project_id;sid=self.system_id
        if require_project and pid is None and sid is None:self.message.setText('Выберите проект или систему и библиотеку.');return
        self._mutation_count+=1;self._mutation_running=True
        completed=[False]
        def finished():
            if completed[0]:return
            completed[0]=True;self._mutation_count=max(0,self._mutation_count-1);self._mutation_running=self._mutation_count>0
        def work():return operation(self._provider(scope,True))
        def ready(_):
            try:
                if scope==self._scope():
                    if clear_view:self.clear_context();self.project_id=pid;self.system_id=sid
                    self.refresh(pid,system_id=sid)
            finally:finished()
        def failed(error):
            try:
                if scope==self._scope():self.failed(error)
            finally:finished()
        try:self.tasks.start(work,ready,failed)
        except BaseException:finished();raise

    def refresh(self,project_id=None,*,system_id=None,owner_name=None,open_revision_id=None,page_index=0,highlight=''):
        if project_id is not None and system_id is not None:raise ValueError('Выберите один контекст документа: проект или система.')
        if (project_id,system_id)!=(self.project_id,self.system_id):self.clear_context()
        if project_id is None and system_id is None and self.library_mode.currentIndex()==0:
            self.library_mode.blockSignals(True);self.library_mode.setCurrentIndex(1);self.library_mode.blockSignals(False)
        self.project_id=project_id;self.system_id=system_id;self._request+=1;generation=self._request;scope=self._scope();mode=self.library_mode.currentIndex()
        self.set_owner_name(owner_name or self._owner_name)
        context='System Pack' if system_id else 'Project Pack' if project_id else 'Общая библиотека'
        self.catalog_scope.setText(f'{context}: {self._owner_name}' if self._owner_name else context+' · документы и редакции')
        self.library_mode.setItemText(0,'Документы системы' if system_id else 'Документы проекта');self._update_attach_button()
        self.search.setToolTip('Поиск по текстовому слою и сохранённому OCR. Выберите область над полем.')
        self.add.setToolTip('Добавить PDF в текущую систему' if mode==0 and system_id else 'Добавить PDF в текущий проект' if mode==0 and project_id else 'Добавить PDF в библиотеку без привязки')
        def read():
            from coordinator.pack_catalog import NotFound
            docs=self._provider(scope)
            if docs is None:return []
            try:projects=docs.list_documents(system_id=system_id) if mode==0 and system_id else docs.list_documents(project_id if mode==0 and project_id is not None else None)
            except NotFound:return []
            rows=[]
            ocr_by_revision={}
            if hasattr(docs,'catalog'):
                from coordinator.pack_ocr import list_jobs
                for job in list_jobs(docs):ocr_by_revision.setdefault(job['revision_id'],job['status'])
            for d in projects:
                d=dict(d)
                if hasattr(docs,'get_category'):
                    d.update(docs.get_category(d['document_id']))
                    main=docs.get_primary_document(None,d['category'],d['subcategory'],system_id=system_id) if system_id else docs.get_primary_document(project_id,d['category'],d['subcategory']) if project_id else None
                    d['is_primary_document']=bool(main and main['document_id']==d['document_id'])
                revisions=docs.list_revisions(d['document_id'])
                for revision in revisions:revision['ocr_status']=ocr_by_revision.get(revision['revision_id'],'NOT_REQUESTED')
                links=docs.list_links(d['document_id'])
                if hasattr(docs,'list_system_links'):links=links+docs.list_system_links(d['document_id'])
                d['_ux_link_count']=len(links)
                rows.append((d,revisions,links))
            result=_DocumentRows([row for row in rows if not row[2]] if mode==2 else rows)
            if hasattr(docs,'index_attention') and (project_id or system_id):result.attention=docs.index_attention(system_id=system_id) if system_id else docs.index_attention(project_id)
            return result
        def ready(rows):
            if generation!=self._request or scope!=self._scope():return
            attention=getattr(rows,'attention',None);stale=attention and attention.get('status')=='STALE';unknown=attention and attention.get('status')=='UNKNOWN'
            self.index_notice.setText('Индекс требует обновления: он использует другой основной документ или редакцию. Обновите индекс вручную.' if stale else 'Состояние источников активного индекса не подтверждено.' if unknown else '')
            self.index_notice.setVisible(bool(stale or unknown))
            previous=self.selected() or {};scroll_position=self.tree.verticalScrollBar().value()
            expanded={self.tree.topLevelItem(i).data(0,Qt.ItemDataRole.UserRole).get('document_id') for i in range(self.tree.topLevelItemCount()) if self.tree.topLevelItem(i).isExpanded()}
            self.tree.clear()
            for doc,revisions,links in rows:
                from coordinator.document_preferences import CATEGORIES
                label=CATEGORIES.get(doc.get('category'),'Другое')+(' / '+doc['subcategory'] if doc.get('subcategory') else '')
                main=next((link['primary_revision_id'] for link in links if (link.get('system_id')==system_id if system_id else link.get('project_pack_id')==project_id)),None)
                doc['category_name']=CATEGORIES.get(doc.get('category'),'Другое');doc['category_label']=label
                doc['primary_revision_id']=main;chosen=next((r for r in revisions if r['revision_id']==main),revisions[-1] if revisions else {})
                statuses={'NOT_REQUESTED':'Не запрошен','COMPLETED':'Готово','COMPLETED_NO_TEXT':'Текст не найден','FAILED':'Ошибка','CANCELLED':'Отменён','ENGINE_UNAVAILABLE':'Нет Tesseract','RUNNING':'Выполняется','QUEUED':'Ожидает','STATE_UNCONFIRMED':'Не подтверждено'}
                date=chosen.get('created_at','')[:10]+(' · основная' if main else ' · последняя') if chosen else 'Нет редакций'
                size=chosen.get('size_bytes',doc.get('size_bytes',0));size_text=f'{size/1024**2:.1f} МБ' if size>=1024**2 else f'{size/1024:.0f} КБ'
                item=QTreeWidgetItem([doc['display_name'],label,date,str(chosen.get('page_count') or '—'),size_text,statuses.get(chosen.get('ocr_status','NOT_REQUESTED'),'Не подтверждено')]);item.setData(0,Qt.ItemDataRole.UserRole,doc);self.tree.addTopLevelItem(item)
                item.setSizeHint(0,QSize(0,44));item.setToolTip(2,date+'\n'+chosen.get('source_name',''))
                item.setToolTip(0,doc['display_name']+(' · основной документ' if doc.get('is_primary_document') else '')+f"\nРедакций: {len(revisions)}");item.setToolTip(1,label)
                for revision in revisions:
                    revision=dict(revision,category=doc.get('category','OTHER'),subcategory=doc.get('subcategory',''))
                    revision_size=revision.get('size_bytes') or 0
                    revision_size_text=f'{revision_size/1024**2:.1f} МБ' if revision_size>=1024**2 else f'{revision_size/1024:.0f} КБ' if revision_size else '—'
                    child_date=revision.get('created_at','')[:10]+(' · основная' if revision['revision_id']==main else '')
                    child=QTreeWidgetItem([revision['source_name'],'Редакция',child_date,str(revision.get('page_count') or '—'),revision_size_text,statuses.get(revision.get('ocr_status','NOT_REQUESTED'),'Не подтверждено')])
                    child.setData(0,Qt.ItemDataRole.UserRole,revision);item.addChild(child)
                item.setExpanded(doc['document_id'] in expanded)
                if doc['document_id']==previous.get('document_id'):self.tree.setCurrentItem(item)
            self._populate_categories();self._filter_documents()
            self._update_viewer_revisions();self._update_ocr_status()
            self.tree.verticalScrollBar().setValue(scroll_position)
            if open_revision_id:
                for n in range(self.tree.topLevelItemCount()):
                    parent=self.tree.topLevelItem(n)
                    for child_index in range(parent.childCount()):
                        item=parent.child(child_index)
                        if item.data(0,Qt.ItemDataRole.UserRole).get('revision_id')==open_revision_id:
                            self.tree.setCurrentItem(item);self.open_item(item,page_index=page_index,highlight=highlight,exact_page=True);return
                self.message.setText('Выбранная редакция недоступна в этом списке. Переключите режим на всю библиотеку.')
            if not rows:self.message.setText('Документы ещё не добавлены. Выберите библиотеку и добавьте PDF.')
            elif not self._revision:self.message.setText(f'Документов: {len(rows)}. Откройте редакцию для просмотра. OCR запускается только вручную.')
        def failed(error):
            if generation==self._request and scope==self._scope():self.failed(error)
        self.tasks.start(read,ready,failed)

    def selected(self):
        item=self._selected_item()
        return item.data(0,Qt.ItemDataRole.UserRole) if item else None

    def open_item(self,item,column=0,*,page_index=0,highlight='',exact_page=False):
        if item is None:return
        value=item.data(0,Qt.ItemDataRole.UserRole)
        if not value.get('revision_id'):
            if not item.childCount():self.message.setText('У документа нет сохранённых редакций. Добавьте PDF через «Новая редакция».');return
            chosen=value.get('primary_revision_id');item=next((item.child(n) for n in range(item.childCount()) if item.child(n).data(0,Qt.ItemDataRole.UserRole)['revision_id']==chosen),item.child(item.childCount()-1));value=item.data(0,Qt.ItemDataRole.UserRole)
        if value['revision_id'] != self._revision:
            self.cancel_search(invalidate=True);self.results.clear();self.results.hide()
            if self.search_toggle.isChecked():
                self._set_sidebar(None)
        self._remember_view_state()
        self.thumbnails.clear_document()
        self._revision=value['revision_id'];self._document=value['document_id'];self._rotation=0
        saved=self._viewer_state.get((self.project_id,self.system_id,self._revision)) if page_index==0 and not exact_page else None
        if saved:
            page_index=saved['page'];self._rotation=saved['rotation']
            self.zoom.blockSignals(True);self.zoom.setValue(saved['zoom']);self.zoom.blockSignals(False)
        self.tree.setCurrentItem(item);self.document_title.setText(value['source_name']);self.document_title.setToolTip(value['source_name'])
        self._page_geometry=None;self._fit_mode=saved['fit'] if saved else 'window';self._select_fit_mode(self._fit_mode)
        self._search_hit=dict(query=highlight,page_index=page_index) if highlight else None;self._show_view('viewer');self.search_scope.setCurrentIndex(0)
        if self._sidebar.isHidden() and self._thumbnail_preference:
            self._set_sidebar(self.thumbnails)
        self._update_viewer_revisions();self._update_ocr_status()
        self.page.blockSignals(True);self.page.setRange(1,max(1,value.get('page_count') or page_index+1));self.page.setValue(page_index+1);self.page.blockSignals(False);self.render()

    def render(self,*args):
        if not self._revision:return
        self._request+=1;generation=self._request;scope=self._scope();revision=self._revision
        page=self.page.value()-1;scale=self.zoom.value();rotation=self._rotation;hit=self._search_hit
        fit_mode=self._fit_mode
        viewport=(max(1,self.scroll.viewport().width()),max(1,self.scroll.viewport().height()))
        def read():
            from coordinator.pdf_engine import render_page
            docs=self._provider(scope)
            value=render_page(docs.resolve_revision(revision),page,scale=scale,rotation=rotation,
                              fit_mode=fit_mode,viewport=viewport if fit_mode else None)
            effective_scale=value.get('render_scale',scale)
            target = hit if hit and hit['page_index']==page else None
            if target and 'query' in target and 'revision_id' not in target:
                # A trace jump knows the page. Avoid searching the entire PDF.
                from coordinator.pdf_engine import search_pages, PdfError
                try:
                    rev = docs.get_revision(revision)
                    result = next(iter(search_pages(docs.resolve_revision(revision), target['query'], page_index=page)))
                    target = dict(result['hit'], revision_id=revision, document_id=rev['document_id'],
                                  source_sha256=rev['sha256'], source='EMBEDDED_TEXT', page_index=page) if result['hit'] else None
                except (PdfError, StopIteration, ValueError, OSError):
                    target = None
            rectangles=docs.highlight_rectangles(target,scale=effective_scale,rotation=rotation) if target else []
            value['highlights']=rectangles;return value
        def ready(value):
            if generation!=self._request or revision!=self._revision or scope!=self._scope():return
            fmt={'BGRX':QImage.Format.Format_RGB32,'RGB':QImage.Format.Format_RGB888,'RGBA':QImage.Format.Format_RGBA8888}[value['format']]
            image=QImage(value['pixels'],value['width'],value['height'],value['stride'],fmt).copy()
            if value.get('highlights'):
                painter=QPainter(image);painter.setPen(Qt.PenStyle.NoPen);painter.setBrush(QColor(255,210,0,100))
                for left,top,right,bottom in value['highlights']:painter.drawRect(QRectF(left,top,right-left,bottom-top))
                painter.end()
            self.image.setPixmap(QPixmap.fromImage(image));self.image.resize(image.size())
            if value.get('highlights') and hit and 'query' in hit:
                x,y,_,_=value['highlights'][0]
                self.scroll.ensureVisible(int(x),int(y),60,60)
            effective=value.get('render_scale',scale)
            self._page_geometry=value.get('page_size')
            if not self._page_geometry:
                dimensions=(value['width']/effective,value['height']/effective)
                self._page_geometry=dimensions[::-1] if rotation in (90,270) else dimensions
            if abs(self.zoom.value()-effective)>=.005:
                self.zoom.blockSignals(True);self.zoom.setValue(effective);self.zoom.blockSignals(False)
            self.page.blockSignals(True);self.page.setMaximum(value['page_count']);self.page.blockSignals(False);self.pages.setText('/ '+str(value['page_count']))
            self.thumbnails.set_document(revision,value['page_count'],lambda:self._provider(scope).resolve_revision(revision),scope,current_page=page)
            self.thumbnails.set_current_page(page)
            self.message.setText('Проверенная копия PDF · страница '+str(page+1)+'. Поворот и масштаб меняют только просмотр.')
        def failed(error):
            if generation==self._request and scope==self._scope():self.failed(error)
        self.tasks.start(read,ready,failed)

    def rotate(self):self._rotation=(self._rotation+90)%360;self.render()
    def failed(self,error):
        text=str(error).strip().splitlines()[-1]
        if 'DOCUMENT_DELETE_PROTECTED_BY_REFERENCE' in text:text='Редакция защищена: документ привязан к проекту или используется индексом. Сначала уберите соответствующие ссылки.'
        if 'DOCUMENT_PROJECT_LINK_REQUIRED' in text:text='Сначала привяжите документ к текущему проекту.'
        if 'DOCUMENT_BYTES_MISSING_OR_CHANGED' in text:text='Копия PDF отсутствует или изменена. Проверьте библиотеку; восстановление выполняется только явным действием.'
        self.message.setText('Не удалось выполнить действие. '+text)

    def import_pdf(self,new_revision):
        scope=self._scope();selected=self.selected()
        if new_revision and not selected:self.message.setText('Выберите документ для новой редакции.');return
        path,_=QFileDialog.getOpenFileName(self,'Добавить PDF','','PDF (*.pdf)')
        if not path or scope!=self._scope():return
        project_id=self.project_id;system_id=self.system_id;document_id=selected['document_id'] if new_revision else None
        targets=[project_id] if project_id and not new_revision and self.library_mode.currentIndex()==0 else []
        systems=[system_id] if system_id and not new_revision and self.library_mode.currentIndex()==0 else []
        self._mutate(lambda docs:docs.import_pdf(path,document_id=document_id,project_ids=targets,system_ids=systems) if system_id else docs.import_pdf(path,document_id=document_id,project_ids=targets),require_project=False)

    @staticmethod
    def _owner_call(docs,method,pid,sid,*args):
        return getattr(docs,method)(None,*args,system_id=sid) if sid else getattr(docs,method)(pid,*args)

    def attach_selected(self):
        value=self.selected();pid=self.project_id;sid=self.system_id
        if not value:self.message.setText('Выберите документ из библиотеки.');return
        self._mutate(lambda docs:self._owner_call(docs,'attach',pid,sid,value['document_id']))

    def set_primary(self):
        value=self.selected()
        if not value or not value.get('revision_id'):self.message.setText('Выберите редакцию документа.');return
        pid=self.project_id;sid=self.system_id
        self._mutate(lambda docs:self._owner_call(docs,'set_primary_revision',pid,sid,value['document_id'],value['revision_id']))

    def set_primary_document(self):
        value=self.selected();pid=self.project_id;sid=self.system_id
        if not value:self.message.setText('Выберите документ.');return
        self._mutate(lambda docs:self._owner_call(docs,'set_primary_document',pid,sid,value['document_id']))

    def edit_category(self):
        value=self.selected();scope=self._scope()
        if not value:self.message.setText('Выберите документ.');return
        from coordinator.document_preferences import CATEGORIES
        categories=list(CATEGORIES);labels=list(CATEGORIES.values())
        label,ok=QInputDialog.getItem(self,'Категория документа','Категория:',labels, categories.index(value.get('category','OTHER')),False)
        if not ok or scope!=self._scope():return
        subcategory,ok=QInputDialog.getText(self,'Подкатегория','Подкатегория (необязательно):',QLineEdit.EchoMode.Normal,value.get('subcategory',''))
        if not ok or scope!=self._scope():return
        self._mutate(lambda docs:docs.set_category(value['document_id'],categories[labels.index(label)],subcategory),require_project=False)

    def detach(self):
        scope=self._scope();value=self.selected()
        if not value:return
        pid=self.project_id;sid=self.system_id
        if QMessageBox.question(self,'Отвязать документ','Убрать документ из этой системы? Копии PDF сохранятся в библиотеке.' if sid else 'Убрать документ из этого проекта? Копии PDF сохранятся в библиотеке.')!=QMessageBox.StandardButton.Yes:return
        if scope!=self._scope():return
        self._mutate(lambda docs:self._owner_call(docs,'detach',pid,sid,value['document_id']),clear_view=True)

    def delete_revision(self):
        scope=self._scope();value=self.selected()
        if not value or not value.get('revision_id'):self.message.setText('Выберите редакцию. Привязанные к проектам или индексам файлы удалить нельзя.');return
        if QMessageBox.question(self,'Удалить редакцию PDF','Удалить выбранную редакцию из библиотеки? Действие необратимо. Если на документ ссылается проект или индекс, удаление будет запрещено.')!=QMessageBox.StandardButton.Yes:return
        pid=self.project_id
        if scope!=self._scope():return
        self._mutate(lambda docs:docs.delete_revision(value['revision_id'],confirm=True),require_project=False,clear_view=True)

    def find_text(self):
        query=self.search.text().strip()
        if not query:return
        self._set_sidebar(self._search_tab)
        selected=self.selected() or {};rid=selected.get('revision_id') or (self._revision if not selected or selected.get('document_id')==self._document else None)
        only_selected=self.search_scope.currentIndex()==0
        if only_selected and not rid:self.message.setText('Выберите редакцию PDF для поиска.');return
        self.results.setColumnHidden(0, only_selected)
        self.cancel_search(invalidate=True);self._search_serial+=1;serial=self._search_serial;self._search_cancel=threading.Event();cancel=self._search_cancel;self._search_running=True
        pid=self.project_id;sid=self.system_id;scope=self._scope();mode=self.library_mode.currentIndex()
        self.results.clear();self._seen_search_hits.clear();self.results.hide();self.search_info.show();self.search_status.setText('Поиск начинается… Проверяется текст PDF и сохранённый ручной OCR.');self.search_stop.show();self.search_previous.setEnabled(False);self.search_next.setEnabled(False)
        def read():
            from factory_desktop.workers.cancellation import check_cancelled
            check_cancelled();docs=self._provider(scope)
            last=[0.0]
            def cancelled():
                check_cancelled();return cancel.is_set()
            def progress(value):
                now=time.monotonic()
                if now-last[0]>=.1 or value.get('page_hits') or value.get('pages_scanned')==value.get('total_pages'):
                    last[0]=now;self.search_progress.emit(dict(value,ui_scope=scope,ui_serial=serial))
            if only_selected:return docs.search_text(query,revision_id=rid,system_id=sid,cancel=cancelled,progress=progress) if mode==0 and sid else docs.search_text(query,revision_id=rid,cancel=cancelled,progress=progress)
            return docs.search_text(query,system_id=sid,unattached=mode==2,cancel=cancelled,progress=progress) if mode==0 and sid else docs.search_text(query,project_id=pid if mode==0 else None,unattached=mode==2,cancel=cancelled,progress=progress)
        def ready(result):
            if serial!=self._search_serial or pid!=self.project_id or scope!=self._scope():return
            self._search_running=False;self.search_stop.hide()
            self.results.clear();self._seen_search_hits.clear();self._append_search_hits(result['hits'])
            if result['hits']:
                self._set_sidebar(self._search_tab)
            ocr_hits=sum(hit['source']=='MANUAL_OCR' for hit in result['hits'])
            scanned=result.get('pages_scanned');total=result.get('total_pages');text_pages=result.get('text_pages')
            if result.get('cancelled'):status=f'Поиск отменён. Проверено страниц: {scanned or 0}'+(f' из {total}.' if total else '.')
            elif result['hits']:status=f"Найдено страниц: {len(result['hits'])}. Из сохранённого OCR: {ocr_hits}."
            elif scanned and text_pages==0 and not result.get('ocr_pages_checked') and result.get('status','COMPLETE')=='COMPLETE':status=f'На {scanned} проверенных страницах не найден извлекаемый текст. Это могут быть изображения или контуры букв. Для поиска нужен ручной OCR; он не запускался автоматически.'
            elif result.get('status')=='PARTIAL':status='Поиск выполнен не полностью: часть источников недоступна. Проверьте сообщения библиотеки.'
            else:status='Совпадений не найдено.'+(f' Проверено страниц: {scanned}.' if scanned else '')+' Попробуйте обозначение, которое видно на странице.'
            status+=(f" Проверен сохранённый OCR: {result['ocr_pages_checked']} стр." if result.get('ocr_pages_checked') else '')+(' Есть недоступные результаты OCR.' if result.get('gaps') else '')+(' Показаны первые результаты; уточните запрос.' if result.get('truncated') else '')
            self.results.setVisible(bool(result['hits']));self.search_status.setText(status);self.search_info.show();self.search_previous.setEnabled(bool(result['hits']));self.search_next.setEnabled(bool(result['hits']))
        def failed(error):
            if serial!=self._search_serial or scope!=self._scope():return
            self._search_running=False;self.search_stop.hide();self.search_status.setText('Поиск отменён.' if cancel.is_set() else 'Поиск не выполнен: '+str(error).strip().splitlines()[-1]);self.search_info.show()
        self.tasks.start(read,ready,failed)

    def cancel_search(self,*args,invalidate=False):
        self._search_cancel.set()
        if invalidate:
            self._search_serial+=1;self._search_running=False
            if hasattr(self,'search_info'):self.search_info.hide()
        elif self._search_running:self.search_status.setText('Остановка поиска после текущей страницы…')

    def _show_search_progress(self,value):
        if not self._search_running or value.get('ui_serial')!=self._search_serial or value.get('ui_scope')!=self._scope():return
        scanned=value.get('pages_scanned',0);total=value.get('total_pages');hits=value.get('hits',value.get('hit_count',0))
        if isinstance(hits,list):hits=len(hits)
        self.search_status.setText(f'Поиск: проверено {scanned}'+(f' из {total}' if total else '')+f' страниц; совпадений: {hits}.')
        if value.get('page_hits'):
            self._set_sidebar(self._search_tab)
            self._append_search_hits(value['page_hits'])
            self.results.show()
            self.search_previous.setEnabled(True)
            self.search_next.setEnabled(True)

    def _append_search_hits(self,hits):
        for hit in hits:
            key=(hit['revision_id'],hit['page_index'],hit['source'],hit.get('job_id'))
            if key in self._seen_search_hits:continue
            self._seen_search_hits.add(key)
            item=QTreeWidgetItem([hit['display_name']+(' · OCR' if hit['source']=='MANUAL_OCR' else ''),str(hit['page_number']),hit['snippet'].replace('\n',' ')])
            item.setToolTip(2, item.text(2))
            item.setToolTip(0,hit.get('source_name','')+'\nРедакция: '+hit['revision_id']);item.setData(0,Qt.ItemDataRole.UserRole,hit);self.results.addTopLevelItem(item)

    def next_result(self,direction=1):
        count=self.results.topLevelItemCount()
        if not count:return
        current=self.results.indexOfTopLevelItem(self.results.currentItem());index=(current+direction)%count if current>=0 else (0 if direction>0 else count-1)
        item=self.results.topLevelItem(index);self.results.setCurrentItem(item);self.results.scrollToItem(item);self.open_result(item)

    def open_result(self,item,column=0):
        hit=item.data(0,Qt.ItemDataRole.UserRole);self._revision=hit['revision_id'];self._document=hit['document_id'];self._search_hit=hit;self._rotation=0;page=hit['page_index']
        self.document_title.setText(hit.get('source_name') or hit['display_name']);self._show_view('viewer');self._page_geometry=None;self._fit_mode='window'
        self._select_fit_mode(self._fit_mode)
        self._update_viewer_revisions();self._update_ocr_status()
        self.page.blockSignals(True);self.page.setMaximum(max(self.page.maximum(),page+1));self.page.setValue(page+1);self.page.blockSignals(False);self.render()

    def _update_ocr_status(self, status=None):
        """Style the toolbar button from a manual job or the displayed revision."""
        if self._ocr_running:
            status = 'RUNNING'
        elif status is None and self._revision:
            item = self._selected_item()
            revision = item.data(0, Qt.ItemDataRole.UserRole) if item else {}
            if revision.get('revision_id') == self._revision:
                status = revision.get('ocr_status')
        label, tone = {
            'RUNNING': ('идёт', 'running'),
            'QUEUED': ('в очереди', 'neutral'),
            'COMPLETED': ('готово', 'ready'),
            'COMPLETED_NO_TEXT': ('нет текста', 'partial'),
            'FAILED': ('ошибка', 'error'),
            'ENGINE_UNAVAILABLE': ('недоступен', 'error'),
            'RENDERER_UNAVAILABLE': ('недоступен', 'error'),
            'CANCELLED': ('отменён', 'neutral'),
            'STATE_UNCONFIRMED': ('не подтверждён', 'partial'),
        }.get(status, ('', 'neutral'))
        description = f'Состояние OCR: {label}.' if label else ''
        if not self._ocr_running:
            description = (description + ' Нажмите для ручного распознавания (OCR).').strip()
        self.ocr.setToolTip(description)
        self.ocr.setAccessibleDescription(description)
        if tone != self.ocr.property('tone'):
            self.ocr.setProperty('tone', tone)
            self.ocr.style().unpolish(self.ocr)
            self.ocr.style().polish(self.ocr)
            self.ocr.update()

    def _show_ocr_progress(self,value):
        if value.get('ui_scope')==self._scope() and value.get('ui_token')==self._ocr_token:self.message.setText(value['message'])

    def manual_ocr(self):
        if self._ocr_running:return
        selected=self.selected() or {};revision=selected.get('revision_id') or self._revision
        if not revision:self.message.setText('Выберите редакцию PDF для ручного OCR.');return
        scope=self._scope()
        choice,ok=QInputDialog.getItem(self,'Ручной OCR','Производный текст будет сохранён отдельно от PDF. Какие страницы распознать?',('Текущая страница','Все страницы'),0,False)
        if not ok or scope!=self._scope():return
        language,ok=QInputDialog.getText(self,'Язык OCR','Код установленного языка Tesseract (например eng, rus или rus+eng):',QLineEdit.EchoMode.Normal,'eng')
        if not ok or scope!=self._scope():return
        pages=None if choice=='Все страницы' else [self.page.value()-1 if revision==self._revision else 0]
        self._ocr_token+=1;token=self._ocr_token;cancel=threading.Event();self._ocr_cancel=cancel
        self._ocr_running=True;self.ocr.setEnabled(False);self.ocr_cancel.show();self.message.setText('Запрошен ручной OCR. Проверка источника и наличия Tesseract…')
        self._update_ocr_status()
        def work():
            from coordinator.pack_ocr import run_ocr
            from factory_desktop.workers.cancellation import check_cancelled
            def cancelled():
                check_cancelled();return cancel.is_set()
            docs=self._provider(scope,True)
            return run_ocr(docs,revision,pages=pages,language=language.strip(),cancel=cancelled,
                           progress=lambda value:self.ocr_progress.emit(dict(value,ui_scope=scope,ui_token=token)))
        def ready(job):
            if scope!=self._scope() or token!=self._ocr_token:return
            self._ocr_running=False;self.ocr.setEnabled(True);self.ocr_cancel.hide();self.message.setText(job['message'])
            self._update_ocr_status(job.get('status') if revision == self._revision else None)
        def failed(error):
            if scope!=self._scope() or token!=self._ocr_token:return
            self._ocr_running=False;self.ocr.setEnabled(True);self.ocr_cancel.hide();self.failed(error)
            self._update_ocr_status('FAILED' if revision == self._revision else None)
        self.tasks.start(work,ready,failed)

    def show_ocr_results(self):
        selected=self.selected() or {};revision=selected.get('revision_id') or self._revision
        if not revision:self.message.setText('Выберите редакцию PDF.');return
        scope=self._scope()
        def read():
            from coordinator.pack_ocr import list_jobs
            return list_jobs(self._provider(scope),revision)
        def ready(jobs):
            if scope!=self._scope():return
            if not jobs:self.message.setText('Для этой редакции ручной OCR ещё не запускался.');return
            statuses={'COMPLETED':'готово','COMPLETED_NO_TEXT':'текст не найден','ENGINE_UNAVAILABLE':'Tesseract отсутствует','RENDERER_UNAVAILABLE':'PDFium отсутствует','FAILED':'ошибка','CANCELLED':'отменено','RUNNING':'выполняется','QUEUED':'ожидает','STATE_UNCONFIRMED':'состояние не подтверждено'}
            labels=[job['created_at'][:19].replace('T',' ')+f" · {statuses.get(job['status'],job['status'])} · страниц {job['completed_pages']}" for job in jobs]
            label,ok=QInputDialog.getItem(self,'Результаты ручного OCR','Выберите сохранённое задание:',labels,0,False)
            if not ok or scope!=self._scope():return
            job=jobs[labels.index(label)]
            if not job.get('result_reference') and not job.get('page_references'):self.message.setText(job['message']);return
            def text_read():
                from coordinator.pack_ocr import read_result
                return read_result(self._provider(scope),job['job_id'])
            def show(result):
                if scope!=self._scope():return
                dialog=QDialog(self);dialog.setWindowTitle('Производный текст OCR');dialog.resize(800,600);layout=QVBoxLayout(dialog)
                notice=QLabel('Ручной OCR · '+statuses.get(result['status'],result['status'])+'. Текст может содержать ошибки распознавания; оригинальный PDF не изменялся.');notice.setWordWrap(True);layout.addWidget(notice)
                text=QPlainTextEdit();text.setReadOnly(True);text.setPlainText('\n\n'.join(f"Страница {page['page_number']}\n{page['text']}" for page in result['pages']));layout.addWidget(text)
                self._ocr_dialogs.append(dialog);dialog.finished.connect(lambda _:self._ocr_dialogs.remove(dialog) if dialog in self._ocr_dialogs else None);dialog.open()
            self.tasks.start(text_read,show,lambda error:self.failed(error) if scope==self._scope() else None)
        self.tasks.start(read,ready,lambda error:self.failed(error) if scope==self._scope() else None)
