"""Virtualized PDF thumbnail navigation.

All page numbers have cheap QListWidget rows; only the visible neighborhood is
rasterized. The bounded 48-page LRU contains thumbnails, not original PDF bytes.
No batch paging is necessary to reach page 200, 500 or 1143.
"""
from collections import OrderedDict

from PySide6.QtCore import QPoint, Qt, QSize, Signal, QTimer
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QSpinBox, QStyledItemDelegate, QStyle,
    QVBoxLayout, QWidget,
)

from .motion import MotionButton


def _small_raster(value):
    """Detach at most 96 x 130 px of pixels before returning to the GUI thread."""
    formats = {
        'BGRX': QImage.Format.Format_RGB32,
        'RGB': QImage.Format.Format_RGB888,
        'RGBA': QImage.Format.Format_RGBA8888,
    }
    image = QImage(value['pixels'], value['width'], value['height'], value['stride'], formats[value['format']])
    if image.width() > 96 or image.height() > 130:
        image = image.scaled(QSize(96, 130), Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    return dict(page_index=value['page_index'], width=image.width(), height=image.height(),
                stride=image.bytesPerLine(), pixels=image.bits().tobytes(), format='BGRX')


class ThumbnailCardDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(142, 157)

    def paint(self, painter, option, index):
        from .theme import palette
        p = palette(getattr(option.widget.window(), 'theme', 'dark'))
        rect = option.rect.adjusted(7, 3, -7, -3)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        painter.setBrush(QColor('#f7fafb'))
        painter.setPen(QColor(p['accent'] if selected else p['line']))
        painter.drawRoundedRect(rect, 4, 4)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        area = rect.adjusted(7, 6, -7, -28)
        if icon and not icon.isNull():
            icon.paint(painter, area, Qt.AlignmentFlag.AlignCenter)
        else:
            # A legible placeholder is always available, even 1000 pages away.
            painter.setPen(QColor('#adbac5'))
            for offset in (14, 27, 40):
                painter.drawLine(area.left() + 9, area.top() + offset,
                                 area.right() - 9, area.top() + offset)
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor('#315065' if selected else '#506c80'))
        painter.drawText(rect.adjusted(0, 0, 0, -6),
                         Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
                         'Лист ' + str(index.data(Qt.ItemDataRole.UserRole) + 1))
        painter.restore()


class PdfThumbnails(QWidget):
    page_selected = Signal(int)
    BATCH = 8              # Background raster work, never a navigation limit.
    CACHE = 48             # At least 40 page previews retained, with bounded LRU.
    PREFETCH = 6           # A few pages above/below the visible area.

    def __init__(self, tasks, parent=None):
        super().__init__(parent)
        self.tasks = tasks
        self._generation = 0
        self._key = None
        self._total = 0
        self._page = 0
        self._cache = OrderedDict()
        self._pending = None
        self._resolve = None
        self.setMinimumWidth(170)
        self.setMaximumWidth(320)
        self.setObjectName('pdfThumbnailPanel')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(7, 9, 7, 9)
        layout.setSpacing(7)
        self.heading = QLabel('СТРАНИЦЫ')
        self.heading.setObjectName('muted')
        layout.addWidget(self.heading)
        self.list = QListWidget()
        self.list.setObjectName('transparentContainer')
        self.list.viewport().setObjectName('transparentContainer')
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setItemDelegate(ThumbnailCardDelegate(self.list))
        self.list.setIconSize(QSize(96, 130))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setUniformItemSizes(True)
        self.list.setWrapping(False)
        layout.addWidget(self.list, 1)
        self.list.currentItemChanged.connect(self._selected)
        self.list.verticalScrollBar().valueChanged.connect(self._schedule_load)
        self.status = QLabel('Миниатюры загружаются при прокрутке')
        self.status.setWordWrap(True)
        self.status.setObjectName('muted')
        layout.addWidget(self.status)
        goto = QHBoxLayout()
        goto.setSpacing(5)
        self.jump = QSpinBox()
        self.jump.setRange(1, 1)
        self.jump.setPrefix('Лист ')
        self.jump.setKeyboardTracking(False)
        self.jump.setToolTip('Номер листа для быстрого перехода')
        self.jump.lineEdit().returnPressed.connect(self._jump)
        self.jump_button = MotionButton('Перейти')
        self.jump_button.clicked.connect(self._jump)
        goto.addWidget(self.jump, 1)
        goto.addWidget(self.jump_button)
        layout.addLayout(goto)
        self._load_timer = QTimer(self)
        self._load_timer.setSingleShot(True)
        self._load_timer.setInterval(65)
        self._load_timer.timeout.connect(self._load_visible)
        self.jump_button.setEnabled(False)

    def paintEvent(self, event):
        from .theme import palette
        p = palette(getattr(self.window(), 'theme', 'dark'))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(p['line']))
        painter.setBrush(QColor(p['button']))
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 9, 9)

    def clear_document(self):
        self._generation += 1
        self._load_timer.stop()
        self._key = None
        self._total = 0
        self._page = 0
        self._cache.clear()
        self._pending = None
        self._resolve = None
        self.list.blockSignals(True)
        self.list.clear()
        self.list.blockSignals(False)
        self.jump.setRange(1, 1)
        self.jump.setValue(1)
        self.jump_button.setEnabled(False)
        self.status.setText('Миниатюры загружаются при прокрутке')
        self.heading.setText('СТРАНИЦЫ')

    def set_document(self, revision, page_count, resolve, scope=None, *, current_page=0):
        key = (revision, scope)
        if key != self._key:
            self.clear_document()
            self._key = key
        page_count = max(0, int(page_count))
        if page_count != self._total:
            self._generation += 1
            self._pending = None
            self._cache.clear()
            self._total = page_count
            self.list.blockSignals(True)
            self.list.clear()
            for page in range(page_count):
                item = QListWidgetItem('Лист ' + str(page + 1))
                item.setData(Qt.ItemDataRole.UserRole, page)
                self.list.addItem(item)
            self.list.blockSignals(False)
            self.jump.setRange(1, max(1, page_count))
            self.jump_button.setEnabled(page_count > 0)
            self.heading.setText(f'СТРАНИЦЫ · {page_count}')
        self._resolve = resolve
        self.set_current_page(current_page)
        if self.isVisible():
            self._load_visible()

    def set_current_page(self, page):
        if not self._total:
            return
        new_page = max(0, min(int(page), self._total - 1))
        previous = self._page
        self._page = new_page
        if self.jump.value() != new_page + 1:
            self.jump.blockSignals(True)
            self.jump.setValue(new_page + 1)
            self.jump.blockSignals(False)
        if self.list.currentRow() != new_page:
            self.list.blockSignals(True)
            self.list.setCurrentRow(new_page)
            self.list.blockSignals(False)
            self.list.scrollToItem(self.list.item(new_page),
                                   QAbstractItemView.ScrollHint.PositionAtCenter)
        elif previous != new_page:
            self.list.scrollToItem(self.list.item(new_page),
                                   QAbstractItemView.ScrollHint.EnsureVisible)
        self._schedule_load()
        if self.isVisible():
            self._load_visible()

    def _jump(self):
        if self._total:
            self.page_selected.emit(self.jump.value() - 1)

    def _selected(self, item, previous):
        if item:
            self.page_selected.emit(item.data(Qt.ItemDataRole.UserRole))

    def showEvent(self, event):
        super().showEvent(event)
        self._load_visible()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._schedule_load()

    def hideEvent(self, event):
        self._generation += 1
        self._pending = None
        self._load_timer.stop()
        super().hideEvent(event)

    def _schedule_load(self, *_):
        if self._key is not None and self._total and self.isVisible():
            self._load_timer.start()

    def _visible_pages(self):
        """Read Qt's actual viewport geometry, not a guessed scrollbar offset."""
        if not self._total:
            return []
        mid_x = 10  # The row may be narrower than a wide viewport.
        top = self.list.indexAt(QPoint(mid_x, 2))
        bottom = self.list.indexAt(QPoint(mid_x, max(2, self.list.viewport().height() - 3)))
        first = top.row() if top.isValid() else max(0, self._page)
        last = bottom.row() if bottom.isValid() else min(self._total - 1, first + 6)
        if last < first:
            last = first
        return list(range(first, min(self._total, last + 1)))

    def _load_visible(self):
        if not self.isVisible() or self._key is None or not self._total:
            return
        visible = self._visible_pages()
        if not visible:
            return
        first, last = visible[0], visible[-1]
        neighborhood = range(max(0, first - self.PREFETCH),
                             min(self._total, last + self.PREFETCH + 1))
        # Prioritize what the user can see, then nearest adjacent rows.
        targets = sorted(neighborhood, key=lambda p: (max(first-p, p-last, 0), p))
        missing = [page for page in targets if page not in self._cache]
        self.status.setText(f'Видны листы {first+1}–{last+1} из {self._total} · кэш {len(self._cache)}/{self.CACHE}')
        if self._pending is not None:
            generation, key, pending_pages = self._pending
            if generation == self._generation and key == self._key and any(page in targets for page in pending_pages):
                return
            # A distant scroll supersedes the old viewport's remaining work.
            self._generation += 1
            self._pending = None
        if not missing:
            return
        pages = missing[:self.BATCH]
        generation, key, resolve = self._generation, self._key, self._resolve
        self._pending = (generation, key, tuple(pages))

        def read():
            from coordinator.pdf_engine import render_page
            from factory_desktop.workers.cancellation import check_cancelled
            check_cancelled()
            if generation != self._generation or key != self._key:
                raise InterruptedError('PDF_THUMBNAIL_CONTEXT_CHANGED')
            path = resolve()
            values = []
            for page in pages:
                check_cancelled()
                if generation != self._generation or key != self._key:
                    raise InterruptedError('PDF_THUMBNAIL_CONTEXT_CHANGED')
                values.append(_small_raster(render_page(path, page, scale=.15)))
            return values

        def ready(values):
            if generation != self._generation or key != self._key or not self.isVisible():
                return
            self._pending = None
            for value in values:
                fmt = {'BGRX': QImage.Format.Format_RGB32,
                       'RGB': QImage.Format.Format_RGB888,
                       'RGBA': QImage.Format.Format_RGBA8888}[value['format']]
                image = QImage(value['pixels'], value['width'], value['height'], value['stride'], fmt).copy()
                page = value['page_index']
                pixmap = QPixmap.fromImage(image)
                self._cache[page] = pixmap
                self._cache.move_to_end(page)
                item = self.list.item(page)
                if item:
                    item.setIcon(QIcon(pixmap))
            while len(self._cache) > self.CACHE:
                obsolete, _ = self._cache.popitem(last=False)
                item = self.list.item(obsolete)
                if item:
                    item.setIcon(QIcon())
            self._schedule_load()

        def failed(error):
            if generation == self._generation and key == self._key:
                self._pending = None
                self.status.setText('Часть миниатюр недоступна. Можно переходить по номерам страниц.')
        self.tasks.start(read, ready, failed)
