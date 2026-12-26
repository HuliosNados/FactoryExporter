"""Conservative, read-only symbols for Siemens modules in recorded RAW.

The classifier never supplies unseen pinouts, I/O states, safety parameters,
channel wiring or online status. Catalog entries below are verified product
DESIGNATIONS, not substitutes for the configuration in the project.
"""
from dataclasses import dataclass
import re

@dataclass(frozen=True)
class ModuleVisual:
    kind: str
    label: str
    channels: tuple = ()
    interfaces: tuple = ()
    evidence: str = ''
    safety: bool = False
    safety_evidence: str = ''
    article: str = ''

# Order numbers and types explicitly documented by Siemens; safe to recognise
# only as *visual descriptions*. Counts describe nominal channels, not wiring.
_SAFETY_CATALOG = {
    '6ES71366BA000CA0': ('DI', 8, 'ET 200SP F-DI 8x24VDC HF'),
    '6ES71366BA010CA0': ('DI', 8, 'ET 200SP F-DI 8x24VDC HF'),
    '6ES71366DB000CA0': ('DO', 4, 'ET 200SP F-DQ 4x24VDC/2A'),
    '6ES71366DB010CA0': ('DO', 4, 'ET 200SP F-DQ 4x24VDC/2A'),
    '6ES71366DC000CA0': ('DO', 8, 'ET 200SP F-DQ 8x24VDC/0.5A'),
    '6ES72266BA320XB0': ('DI', 16, 'S7-1200 SM 1226 F-DI 16x24VDC'),
    '6ES72266DA320XB0': ('DO', 4, 'S7-1200 SM 1226 F-DQ 4x24VDC'),
    '6ES72266RA320XB0': ('relay', 2, 'S7-1200 SM 1226 F-DQ 2x Relay'),
    '6ES71366PA000BC0': ('power', None, 'ET 200SP F-PM-E 24VDC/8A'),
    '6ES71548FB010AB0': ('cpu', None, 'ET 200pro IM154-8F PN/DP CPU'),
}

# Do not assume that arbitrary digits in type/order number represent I/O channels.
_IO = re.compile(r'(?<![A-Z0-9])(?:(?:F[- ]?)?(DI|DO|DQ|AI|AO|AQ)\s*(\d{1,3})(?=X|[^A-Z0-9]|$)|(\d{1,3})\s*(?:F[- ]?)?(DI|DO|DQ|AI|AO|AQ)(?![A-Z0-9]))',re.I)
_IO_TYPE = re.compile(r'(?<![A-Z0-9])(?:F[- ]?)?(DI|DO|DQ|AI|AO|AQ)(?![A-Z0-9])',re.I)
_CPU = re.compile(r'(?<![A-Z0-9])CPU(?=\b|\d)',re.I)
_POWER = re.compile(r'^(?:PS\s*\d|(?:F[- ]?)?PM(?:[ -]E|\s*\d)|POWER(?:\s+SUPPLY)?\b|БЛОК\s+ПИТАНИЯ\b)',re.I)
_COMM = re.compile(r'^(?:CP\s*\d|CM(?:\s|\d|$)|IM\s*\d|INTERFACE\s+MODULE\b)',re.I)
_F_TYPE = re.compile(r'(?<![A-Z0-9])F[- ]?(?:DI|DO|DQ|AI|AO|AQ|RQ|PM)(?![A-Z0-9])',re.I)
_F_CPU = re.compile(r'(?:\bF[- ]?CPU\b|\bCPU[- ]?F\b|\bCPU\s*\d{3,5}F(?:[- /]|$)|\bIM\s*154[- ]?8F\b)',re.I)
_ORDER_KEYS = {'article','article number','order number','order no','order no.','order_number','order no','артикул','заказной номер','номер заказа','mlfb'}

def _canonical(direction):
    return {'DQ':'DO','AQ':'AO'}.get(direction.upper(),direction.upper())

def _order_from_fields(fields):
    for key,value in fields:
        if str(key).strip().casefold() in _ORDER_KEYS:
            candidate=re.sub(r'[^A-Z0-9]', '',str(value).upper())
            if re.fullmatch(r'6ES7[A-Z0-9]{12}',candidate):return candidate
    return ''

def module_visual(node):
    name=str(node.get('name') or '').strip();upper=name.upper()
    fields=(node.get('preview') or {}).get('fields') or []
    article=_order_from_fields(fields)
    catalog=_SAFETY_CATALOG.get(article)
    explicit=' '.join([upper]+[str(v).upper() for k,v in fields if str(k).casefold() in {'protocol','протокол','интерфейс','interface','interface type'}])
    interfaces=tuple(label for label,pattern in (
        ('PN / Ethernet',r'(?<![A-Z0-9])(?:PN|PROFINET|ETHERNET|RJ45|RJ-45)(?![A-Z0-9])'),
        ('DP / PROFIBUS',r'(?<![A-Z0-9])(?:DP|PROFIBUS)(?![A-Z0-9])'),
        ('RS-422/485',r'(?<![A-Z0-9])RS[ -]?(?:422|485)'),
        ('MPI',r'(?<![A-Z0-9])MPI(?![A-Z0-9])'),
    ) if re.search(pattern,explicit))
    named_safety=bool(_F_TYPE.search(upper) or _F_CPU.search(upper) or re.search(r'\bFAIL[- ]?SAFE\b',upper))
    # SM 326 is an explicitly fail-safe signal-module family in S7-300.
    sm326=bool(re.search(r'(?<![A-Z0-9])SM\s*326(?![A-Z0-9])',upper))
    safety=bool(catalog or named_safety or sm326)
    safety_evidence=('Каталожный артикул Siemens' if catalog else 'Явное F-/fail-safe обозначение' if named_safety else 'Семейство S7-300 SM 326' if sm326 else '')
    def make(kind,label,channels=(),evidence=''):
        return ModuleVisual(kind,label,tuple(channels),interfaces,evidence,safety,safety_evidence,article)
    # For a catalog-only identifier, the documented nominal channel count may
    # be shown, unless a contradictory raw designation is present.
    if catalog and not (_CPU.search(upper) or _IO_TYPE.search(upper) or _POWER.search(upper)):
        c,n,_=catalog
        if c=='cpu':return make('cpu','F-CPU',evidence='Подтверждённый артикул Siemens')
        if c=='power':return make('power','F-PM',evidence='Подтверждённый артикул Siemens')
        if c=='relay':return make('relay','F-RQ',(('RQ',n),), 'Подтверждённый артикул Siemens')
        return make('io','F-'+c,((c,n),),'Номинальное количество каналов по артикулу Siemens')
    if _CPU.search(upper):return make('cpu','F-CPU' if safety else 'CPU',evidence='Обозначение CPU в имени RAW')
    if _POWER.search(upper):return make('power','F-Питание' if safety else 'Питание',evidence='Обозначение модуля питания в RAW')
    if re.search(r'(?<![A-Z0-9])F[- ]?RQ(?![A-Z0-9])',upper):
        match=re.search(r'F[- ]?RQ\s*(\d{1,3})(?=X|[^A-Z0-9]|$)',upper)
        n=int(match[1]) if match and 1<=int(match[1])<=256 else None
        return make('relay','F-RQ',(('RQ',n),),'Обозначение релейного F-модуля в RAW')
    groups={};conflicts=set()
    for m in _IO.finditer(upper):
        direction=_canonical(m[1] or m[4]);count=int(m[2] or m[3])
        if not 1<=count<=256 or (m[1] and re.match(r'\s*(?:V|A|MA|VDC|VAC)\b',upper[m.end():])):continue
        if direction in groups and groups[direction]!=count:conflicts.add(direction)
        if direction in conflicts:groups[direction]=None
        else:groups[direction]=count
    for direction in _IO_TYPE.findall(upper):groups.setdefault(_canonical(direction),None)
    if groups:
        if len(groups)==1:
            direction=next(iter(groups));counts=set()
            for key,value in fields:
                normalized=re.sub(r'[^a-zа-яё0-9]','',str(key).casefold())
                if normalized not in {'channelcount','numberofchannels','количествоканалов','числоканалов','каналов'}:continue
                v=str(value).strip()
                if v.isdecimal() and 1<=int(v)<=256:counts.add(int(v))
            if len(counts)==1 and direction not in conflicts:
                n=next(iter(counts));groups[direction]=n if groups[direction] in (None,n) else None
            elif len(counts)>1:groups[direction]=None
            if catalog and catalog[0] in ('DI','DO') and direction==catalog[0] and direction not in conflicts:
                n=catalog[1];groups[direction]=n if groups[direction] in (None,n) else None
        return make('io',('F-' if safety else '')+' / '.join(groups),tuple(groups.items()),evidence='Обозначение каналов из RAW или подтверждённый артикул Siemens; фактическая распиновка неизвестна')
    if _COMM.search(upper) or interfaces:
        return make('network','Интерфейс',evidence='Обозначение интерфейса или коммуникационного модуля в RAW')
    return make('unknown','Модуль',evidence='Тип и число каналов не определены по имеющимся сведениям')
