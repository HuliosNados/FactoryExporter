"""Prepare, review, copy and switch a library root; the source is retained."""
import threading
from PySide6.QtCore import Signal,Qt
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QLabel,QLineEdit,QFileDialog,QProgressBar,QPlainTextEdit
from .motion import MotionButton

class LibraryRelocation(QDialog):
    progress=Signal(dict)
    def __init__(self,tasks,catalog,resolver,validate_target,adopt,parent=None):
        super().__init__(parent);self.tasks=tasks;self.catalog=catalog;self.resolver=resolver;self.validate_target=validate_target;self.adopt=adopt
        self._request=0;self._plan=None;self._cancel=threading.Event();self.running=False
        self.setWindowTitle('Переезд инженерной библиотеки');self.resize(780,500)
        layout=QVBoxLayout(self);source=QLabel('Исходная библиотека: '+str(catalog.root));source.setWordWrap(True);source.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse);layout.addWidget(source)
        hint=QLabel('Будет создана проверенная копия управляемых данных и истории. Исходная папка останется резервной копией. Настройка приложения изменится только после успешной проверки. Siemens не запускается.');hint.setWordWrap(True);layout.addWidget(hint)
        row=QHBoxLayout();self.target=QLineEdit();self.target.setPlaceholderText('Новая пустая папка библиотеки');row.addWidget(self.target,1)
        self.browse_button=MotionButton('Выбрать папку…');self.browse_button.clicked.connect(self.browse);row.addWidget(self.browse_button);layout.addLayout(row)
        self.notice=QLabel('Укажите новую папку и проверьте план переезда.');self.notice.setWordWrap(True);layout.addWidget(self.notice)
        self.overall=QProgressBar();self.overall.setFormat('Общий прогресс · %p%');layout.addWidget(self.overall)
        self.current=QProgressBar();self.current.setFormat('Текущий файл · %p%');layout.addWidget(self.current)
        details_button=MotionButton('Технические подробности');self.details=QPlainTextEdit();self.details.setReadOnly(True);self.details.hide();details_button.clicked.connect(lambda:self.details.setVisible(not self.details.isVisible()));layout.addWidget(details_button);layout.addWidget(self.details,1)
        row=QHBoxLayout();self.plan_button=MotionButton('Проверить план');self.plan_button.clicked.connect(self.prepare_plan);row.addWidget(self.plan_button)
        self.copy_button=MotionButton('Создать копию и переключить');self.copy_button.clicked.connect(self.start_copy);self.copy_button.setEnabled(False);row.addWidget(self.copy_button)
        self.cancel_button=MotionButton('Закрыть');self.cancel_button.clicked.connect(self.cancel_or_close);row.addWidget(self.cancel_button);layout.addLayout(row)
        self.target.textChanged.connect(self.target_changed);self.progress.connect(self.show_progress)
    def target_changed(self,*args):self._request+=1;self._plan=None;self.copy_button.setEnabled(False)
    def browse(self):
        path=QFileDialog.getExistingDirectory(self,'Новая пустая папка библиотеки',self.target.text())
        if path:self.target.setText(path)
    def set_running(self,value):
        self.running=value;self.target.setEnabled(not value);self.browse_button.setEnabled(not value);self.plan_button.setEnabled(not value)
        self.cancel_button.setText('Отменить' if value else 'Закрыть');self.copy_button.setEnabled(not value and self._plan is not None)
    def cancel_or_close(self):
        if self.running:self._cancel.set();self.notice.setText('Отмена запрошена. Ожидание безопасной границы копирования…')
        else:self.reject()
    def reject(self):
        if self.running:self.cancel_or_close()
        else:super().reject()
    def failed(self,error):
        self.set_running(False);self.details.setPlainText(str(error))
        last=str(error).strip().splitlines()[-1]
        if 'CANCEL' in last.upper():self.notice.setText('Переезд отменён. Исходная библиотека и прежняя настройка сохранены.');return
        if 'EXIST' in last or 'EMPTY' in last or 'FOREIGN' in last:self.notice.setText('Нужна новая или пустая папка. Выберите другое место. Исходная библиотека сохранена.');return
        if 'HASH' in last or 'CHANGED' in last or 'MISSING' in last or 'NOT_FOUND' in last:
            self.notice.setText('Часть сохранённых данных недоступна или изменилась. Восстановите их из архива либо перенесите доступные версии через экспорт пакетов. Исходная папка сохранена.');return
        self.notice.setText('Переезд не завершён. Проверьте доступ и свободное место в новой папке; исходная библиотека и настройка сохранены. Подробности доступны ниже.')
    def prepare_plan(self):
        target=self.target.text().strip()
        if not target:self.notice.setText('Укажите новую пустую папку.');return
        self._request+=1;request=self._request;self._cancel.clear();self.set_running(True);self.notice.setText('Проверка папки и состава библиотеки…')
        def work():
            from coordinator.pack_relocation import prepare_relocation
            self.validate_target(target);return prepare_relocation(self.catalog,target,resolver=self.resolver)
        def ready(plan):
            if request!=self._request:return
            if self._cancel.is_set():self.set_running(False);self.notice.setText('Проверка плана отменена. Данные и настройка не менялись.');return
            self._plan=(target,plan);self.set_running(False)
            self.notice.setText(f'План: версий RAW — {plan["version_count"]}, документов — {plan["document_count"]}, индексов — {plan["index_count"]}; проверяемых файлов — {plan["file_count"]}, их объём — {plan["bytes"]:,} байт. Служебный каталог займёт дополнительное место. Проверьте папку и запустите копирование.')
        self.tasks.start(work,ready,lambda error:self.failed(error) if request==self._request else None)
    def start_copy(self):
        if self._plan is None:return
        target,plan=self._plan
        if target!=self.target.text().strip():return
        self._cancel.clear();self.set_running(True);self.notice.setText('Копирование библиотеки…')
        def work():
            from coordinator.pack_relocation import relocate_library
            self.validate_target(target);return relocate_library(self.catalog,target,resolver=self.resolver,cancel=self._cancel.is_set,progress=lambda **value:self.progress.emit(value))
        def ready(catalog):
            self.set_running(False)
            try:self.adopt(catalog)
            except Exception as error:
                self.details.setPlainText(str(error));self.notice.setText('Копия проверена, но переключить настройку не удалось. Прежняя папка остаётся выбранной. Новую копию можно выбрать вручную.');return
            self.accept()
        self.tasks.start(work,ready,self.failed)
    def show_progress(self,value):
        total=value.get('overall_total',0);done=value.get('overall_done',0);size=value.get('current_total_bytes',0);count=value.get('current_bytes',0)
        self.overall.setValue(int(100*done/total) if total else 0);self.current.setValue(int(100*count/size) if size else 0)
        stage={'PREPARE':'Подготовка','COPY':'Копирование','VERIFY':'Проверка копии','PUBLISH':'Регистрация новой папки'}.get(value.get('stage'),'Переезд')
        self.notice.setText(f'{stage} · файлов: {done} / {total} · текущий файл: {count:,} / {size:,} байт')
