"""Read-only rack and simultaneous properties of the original RAW module."""
from PySide6.QtCore import Qt,Signal,QRectF,QSize
from PySide6.QtGui import QPainter,QColor,QPen,QFont
from PySide6.QtWidgets import QScrollArea,QWidget,QVBoxLayout,QHBoxLayout,QLabel,QFrame,QFormLayout,QAbstractButton,QPushButton,QSizePolicy
from .theme import palette
from .module_visual import module_visual

def _slot(node):
    for caption,value in (node.get('preview') or {}).get('fields',[]):
        if caption=='Слот':return str(value)
    return '—'

class ModuleButton(QAbstractButton):
    """Dedicated painted control, isolated from QPushButton size rules."""
    FACE_WIDTH=148
    FACE_HEIGHT=216

    def __init__(self,node,parent=None):
        super().__init__(parent)
        self.setObjectName('rackFace');self.setText(node.get('name') or 'Модуль')
        self.node=node;self.visual=module_visual(node);self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed,QSizePolicy.Policy.Fixed)
        self.setFixedSize(self.FACE_WIDTH,self.FACE_HEIGHT)
        self.setAccessibleName(f"Слот {_slot(node)} · {self.text()}")

    def sizeHint(self):
        return QSize(self.FACE_WIDTH,self.FACE_HEIGHT)

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self,event):
        c=palette(getattr(self.window(),'theme','dark'));p=QPainter(self);p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(c['selected'] if self.isChecked() else c['kit_card']));p.setPen(QPen(QColor(c['kit_icon'] if self.isChecked() else c['kit_line']),2 if self.isChecked() else 1));scale=min(self.width()/124,self.height()/182);p.translate((self.width()-124*scale)/2,(self.height()-182*scale)/2);p.scale(scale,scale);p.drawRoundedRect(QRectF(2,2,120,178),8,8)
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor(c['kit_icon'] if self.isChecked() else c['kit_track']));p.drawRoundedRect(QRectF(10,10,104,4),2,2)
        # Siemens STEP 7 uses yellow for fail-safe hardware. Paint a partial,
        # high-contrast stripe, never suggest real pin wiring or safety state.
        if self.visual.safety:
            safety_color=QColor(c['kit_partial'])
            p.setBrush(safety_color);p.drawRoundedRect(QRectF(3,14,5,148),2,2)
            p.setBrush(QColor(c['kit_safe_bg']));p.setPen(QPen(safety_color,1))
            p.drawRoundedRect(QRectF(90,17,22,16),3,3)
            f=QFont('Arial');f.setPixelSize(11);f.setBold(True);p.setFont(f)
            p.setPen(safety_color);p.drawText(QRectF(90,17,22,16),Qt.AlignmentFlag.AlignCenter,'F')

        font=QFont('Arial');font.setPixelSize(11);p.setFont(font);p.setPen(QColor(c['kit_secondary']));p.drawText(QRectF(11,21,102,16),Qt.AlignmentFlag.AlignLeft,self.visual.label)
        font.setPixelSize(12);font.setBold(True);p.setFont(font);p.setPen(QColor(c['kit_text']));p.drawText(QRectF(11,40,102,42),Qt.TextFlag.TextWrapAnywhere|Qt.AlignmentFlag.AlignTop,self.text())
        p.setPen(QColor(c['kit_line']));p.drawLine(11,83,113,83)
        self._draw_symbol(p,c)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush);p.setPen(QPen(QColor(c['kit_icon']),1,Qt.PenStyle.DashLine));p.drawRoundedRect(QRectF(5,5,114,172),6,6)
        p.end()
    def _draw_symbol(self,p,c):
        v=self.visual;ink=c['kit_icon'];muted=c['kit_secondary'];background=c['kit_bg'];font=QFont('Arial');font.setPixelSize(10);p.setFont(font)
        p.setPen(QPen(QColor(ink),1.4));p.setBrush(QColor(background))
        if v.kind=='relay':
            p.setPen(QPen(QColor(c['kit_partial'] if v.safety else ink),1.4))
            for y in (107,126):
                p.drawLine(39,y,55,y);p.drawLine(55,y,65,y-8);p.drawLine(69,y,85,y)
            p.setPen(QColor(muted));p.drawText(QRectF(7,150,110,20),Qt.AlignmentFlag.AlignCenter,'Релейные выходы')
        elif v.kind=='io':
            total=sum(n or 0 for _,n in v.channels)
            if len(v.channels)==1 and v.channels[0][1] is not None and total<=64:
                direction,n=v.channels[0];cols=min(8,n);rows=(n+cols-1)//cols
                step=min(13,68//max(rows,1));w=cols*13-3;left=(124-w)//2;top=91+max(0,(65-rows*step)//2)
                for i in range(n):
                    x=left+(i%cols)*13;y=top+(i//cols)*step
                    p.setPen(QPen(QColor(c['kit_partial'] if direction.startswith('A') else ink),1.1));p.setBrush(QColor(c['kit_icon_bg'] if direction.endswith('O') else background))
                    rect=QRectF(x,y,10,max(4,step-3))
                    if direction.startswith('A'):p.drawEllipse(rect)
                    else:p.drawRoundedRect(rect,1.7,1.7)
                p.setPen(QColor(muted));p.drawText(QRectF(7,161,110,15),Qt.AlignmentFlag.AlignCenter,f'{direction}: {n}')
            else:
                # Combined types/large or unknown channel counts: print exact available count, no fictitious pins.
                for i,(direction,n) in enumerate(v.channels[:4]):
                    p.setPen(QColor(muted));p.drawText(QRectF(8,91+18*i,108,17),Qt.AlignmentFlag.AlignCenter,direction+': '+(str(n) if n is not None else 'неизв.'))
        elif v.kind=='power':
            # Symbol of power, not a socket/pinout claim.
            p.drawRoundedRect(QRectF(39,97,46,42),6,6);p.drawEllipse(QRectF(48,110,6,6));p.drawEllipse(QRectF(70,110,6,6));p.drawLine(62,123,62,131);p.drawLine(56,131,68,131);p.setPen(QColor(muted));p.drawText(QRectF(8,152,108,18),Qt.AlignmentFlag.AlignCenter,'Питание')
        elif v.kind=='cpu':
            p.setBrush(QColor(c['kit_icon_bg']));p.drawRoundedRect(QRectF(43,98,38,38),4,4);p.setBrush(QColor(background));p.drawRoundedRect(QRectF(51,106,22,22),2,2)
            for i in range(4):
                x=49+i*8;y=104+i*8;p.drawLine(x,93,x,98);p.drawLine(x,136,x,141);p.drawLine(38,y,43,y);p.drawLine(81,y,86,y)
            p.setPen(QColor(muted));p.drawText(QRectF(7,147,110,27),Qt.AlignmentFlag.AlignCenter|Qt.TextFlag.TextWordWrap,' · '.join(v.interfaces) if v.interfaces else 'Контроллер')
        elif v.kind=='network':
            if 'PN / Ethernet' in v.interfaces:
                # Recognisable Ethernet glyph, not inferred number of physical ports.
                p.drawRoundedRect(QRectF(37,96,50,42),4,4)
                for i in range(8):p.drawLine(42+i*5,101,42+i*5,113)
                p.drawLine(51,130,73,130);p.drawLine(51,130,51,135);p.drawLine(73,130,73,135)
            else:
                p.drawLine(32,119,92,119)
                for x in (32,62,92):p.drawRoundedRect(QRectF(x-6,113,12,12),2,2)
            p.setPen(QColor(muted));p.drawText(QRectF(7,146,110,29),Qt.AlignmentFlag.AlignCenter|Qt.TextFlag.TextWordWrap,' · '.join(v.interfaces) or 'Интерфейс')
        else:
            p.setPen(QPen(QColor(muted),1.3));p.drawRoundedRect(QRectF(42,98,40,40),5,5);p.setFont(QFont('Arial',18));p.drawText(QRectF(42,98,40,40),Qt.AlignmentFlag.AlignCenter,'?');p.setFont(font);p.drawText(QRectF(7,150,110,24),Qt.AlignmentFlag.AlignCenter,'Нет сведений')

class RackDiagram(QWidget):
    """Full-width racks above the selected module, no competing horizontal panes."""
    module_selected=Signal(dict)
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setObjectName('transparentContainer');self.module_buttons=[];self.selected_node=None
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0)
        self.racks=QScrollArea();self.racks.setWidgetResizable(True)
        self.racks.setFrameShape(QFrame.Shape.NoFrame);self.racks.setObjectName('rackDiagram')
        self.racks.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.racks,1)
        self.body=QWidget();self.body.setObjectName('transparentContainer')
        self.body_layout=QVBoxLayout(self.body);self.body_layout.setContentsMargins(0,0,4,0);self.body_layout.setSpacing(12)
        self.rack_blocks=QWidget();self.rack_blocks.setObjectName('transparentContainer')
        self.rack_layout=QVBoxLayout(self.rack_blocks);self.rack_layout.setContentsMargins(0,0,0,0);self.rack_layout.setSpacing(12)
        self.body_layout.addWidget(self.rack_blocks)
        self.properties=QFrame();self.properties.setObjectName('kitRackProperties')
        self.property_layout=QVBoxLayout(self.properties);self.property_layout.setContentsMargins(16,14,16,14);self.property_layout.setSpacing(10)
        self.selected_caption=QLabel('ВЫБРАННЫЙ МОДУЛЬ');self.selected_caption.setObjectName('kitRackSelected');self.property_layout.addWidget(self.selected_caption)
        self.module_title=QLabel('Выберите модуль');self.module_title.setWordWrap(True);self.module_title.setObjectName('kitOverviewTitle');self.module_title.setTextFormat(Qt.TextFormat.PlainText);self.property_layout.addWidget(self.module_title)
        self.field_body=QWidget();self.field_body.setObjectName('transparentContainer');self.property_layout.addWidget(self.field_body)
        note=QLabel('Характеристики из сохранённой аппаратной конфигурации. Отсутствующие сведения не подставляются.');note.setWordWrap(True);note.setObjectName('libraryNotice');self.property_layout.addWidget(note)
        self.body_layout.addWidget(self.properties);self.body_layout.addStretch(1);self.racks.setWidget(self.body)
        # One shared vertical scrollbar: properties are below, not a tiny separate right-hand pane.
        self.field_scroll=self.racks

    def select_module(self,node):
        """Show engineering attributes first and preserve original IDs in a disclosure."""
        self.selected_node=node;self.module_title.setText(node.get('name') or 'Модуль');self.selected_caption.setText('ВЫБРАННЫЙ МОДУЛЬ · СЛОТ '+_slot(node))
        for button in self.module_buttons:
            button.setChecked(button.node is node)
        old=self.field_body;self.field_body=QWidget();self.field_body.setObjectName('transparentContainer')
        column = QVBoxLayout(self.field_body)
        column.setContentsMargins(0, 0, 0, 0)

        def field_form():
            form = QFormLayout()
            form.setContentsMargins(0, 0, 0, 0)
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            return form

        def add_field(form, key, value):
            caption=QLabel(str(key));caption.setObjectName('muted');caption.setWordWrap(True);caption.setTextFormat(Qt.TextFormat.PlainText)
            content=QLabel(str(value));content.setWordWrap(True);content.setTextFormat(Qt.TextFormat.PlainText);content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(caption,content)

        form = field_form()
        column.addLayout(form)
        visual = module_visual(node)
        names = {'cpu':'Контроллер (CPU)', 'io':'Модуль ввода-вывода', 'network':'Связь / интерфейс',
                 'power':'Питание', 'relay':'Релейный модуль', 'unknown':'Не определено'}
        add_field(form, 'Тип', names.get(visual.kind, 'Не определено'))
        if visual.article:
            add_field(form, 'Заказной номер (MLFB)', visual.article)
        directions = {'DI': 'Дискретные входы (DI)', 'DO': 'Дискретные выходы (DO)',
                      'AI': 'Аналоговые входы (AI)', 'AO': 'Аналоговые выходы (AO)',
                      'RQ': 'Релейные выходы (RQ)'}
        for direction, count in visual.channels:
            add_field(form, directions.get(direction, direction), count if count is not None else 'Количество не установлено')
        if visual.interfaces:
            add_field(form, 'Интерфейсы', ', '.join(visual.interfaces))
        technical = [('Основание классификации', visual.evidence)]
        if visual.safety:
            add_field(form, 'Безопасность', 'F-компонент')
            technical.append(('Основание F-классификации', visual.safety_evidence))
        technical_labels = {'ID объекта', 'Домен', 'Тип объекта', 'Внешний тип', 'Идентификатор'}

        def project_fields(item, prefix=''):
            """Keep child interface attribution and move internal attributes to the drawer."""
            for key, value in (item.get('preview') or {}).get('fields', []):
                if key in technical_labels:
                    technical.append((prefix + key, value))
                elif prefix or key not in ('Слот', 'Артикул') or (key == 'Артикул' and not visual.article):
                    add_field(form, prefix + key, value)
            for child in item.get('children', ()):
                name = str(child.get('name') or 'Интерфейс')
                project_fields(child, prefix + name + ' · ')

        project_fields(node)
        toggle = QPushButton(f'Технические атрибуты STEP 7 ({len(technical)})')
        toggle.setObjectName('kitSecondaryButton')
        toggle.setCheckable(True)
        column.addWidget(toggle, 0, Qt.AlignmentFlag.AlignLeft)
        panel = QWidget()
        form = field_form()
        panel.setLayout(form)
        for key, value in technical:
            add_field(form, key, value)
        column.addWidget(panel)
        panel.hide()
        toggle.toggled.connect(panel.setVisible)
        self.property_layout.replaceWidget(old,self.field_body);old.hide();old.deleteLater();self.field_body.show();self.module_selected.emit(node)

    def set_racks(self,racks):
        """Render station racks and omit empty rail/property placeholders when no modules exist."""
        while self.rack_layout.count():
            item=self.rack_layout.takeAt(0);widget=item.widget()
            if widget is not None:widget.hide();widget.deleteLater()
        self.module_buttons=[];self.selected_node=None;self.module_title.setText('Выберите модуль');self.selected_caption.setText('ВЫБРАННЫЙ МОДУЛЬ');self.field_body.hide()
        for number,rack in enumerate(racks,1):
            block=QFrame();block.setObjectName('rackPanel');column=QVBoxLayout(block);column.setContentsMargins(14,12,14,12);column.setSpacing(10)
            title=QLabel(f'Рейка {number}'+(' · '+rack['name'] if rack.get('name') and rack['name']!='UR' else ''));title.setTextFormat(Qt.TextFormat.PlainText);title.setWordWrap(True);title.setObjectName('librarySection');column.addWidget(title)
            modules=list(rack.get('children',[]))
            if modules and all(_slot(module).isdigit() for module in modules):modules.sort(key=lambda module:int(_slot(module)))
            if not modules:
                empty=QLabel('Отдельные модули для этой рейки в сохранённой описи RAW не указаны.')
                empty.setWordWrap(True);empty.setObjectName('muted');column.addWidget(empty)
                self.rack_layout.addWidget(block)
                continue
            count=QLabel(f'Шина монтажа · модулей: {len(modules)}');count.setObjectName('muted');column.addWidget(count)
            scroll=QScrollArea();scroll.setObjectName('rackRailScroll');scroll.setWidgetResizable(False);scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.setMinimumWidth(0);scroll.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
            rail=QFrame();rail.setObjectName('moduleRail');row=QHBoxLayout(rail);row.setContentsMargins(12,12,12,12);row.setSpacing(10)
            cell_height=ModuleButton.FACE_HEIGHT+28+6
            for module in modules:
                cell=QWidget();cell.setObjectName('transparentContainer');cell.setFixedSize(ModuleButton.FACE_WIDTH,cell_height)
                v=QVBoxLayout(cell);v.setContentsMargins(0,0,0,0);v.setSpacing(6)
                button=ModuleButton(module);button.setToolTip((module.get('name') or 'Модуль')+'\n'+button.visual.evidence+('\nF: '+button.visual.safety_evidence if button.visual.safety else '')+'\nУсловный символ, не фактическая распиновка.')
                button.clicked.connect(lambda checked=False,node=module:self.select_module(node));v.addWidget(button,0,Qt.AlignmentFlag.AlignHCenter)
                caption=QLabel('Слот '+_slot(module));caption.setObjectName('muted');caption.setAlignment(Qt.AlignmentFlag.AlignCenter);caption.setFixedHeight(28);v.addWidget(caption);row.addWidget(cell,0,Qt.AlignmentFlag.AlignTop);self.module_buttons.append(button)
            # Explicit canvas dimensions: a horizontal scrollbar, NEVER a scaled-down row.
            rail_width=max(160,24+len(modules)*ModuleButton.FACE_WIDTH+max(0,len(modules)-1)*10+12)
            rail_height=cell_height+36
            row.addStretch(1);rail.setFixedSize(rail_width,rail_height);scroll.setWidget(rail)
            scroll.setFixedHeight(rail_height+18);column.addWidget(scroll)
            hint=QLabel('Условные обозначения по RAW · выберите модуль для просмотра свойств ниже. Длинные рейки прокручиваются по горизонтали.');hint.setWordWrap(True);hint.setObjectName('muted');column.addWidget(hint);self.rack_layout.addWidget(block)
        if self.module_buttons:
            self.properties.show()
            self.select_module(self.module_buttons[0].node)
        else:
            self.module_title.setText('Модули отсутствуют')
            self.properties.hide()
        self.racks.verticalScrollBar().setValue(0)
