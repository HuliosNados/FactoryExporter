"""Подготовка схем выбранного блока в фоновом задании просмотра RAW."""

import re
from pathlib import Path

from factory_desktop.services.preview import MAX_PREVIEW_BYTES, preview_raw
from factory_desktop.workers.cancellation import check_cancelled

from . import Catalog, parse_awl

# Ограничения относятся только к дополнительному разбору. Исходник доступен
# в штатном постраничном просмотре вплоть до общего лимита выбранного файла.
_MAX_TEXT = 2 * 1024 * 1024
_MAX_INTERFACES = 16
_REFERENCE = re.compile(r'\bCALL\s+("(?:[^"\r\n]|"")+"|F[BC]\s*\d+)\s*'
                        r'(?:,\s*(?:"(?:[^"\r\n]|"")+"|DB\s*\d+)\s*)?\(', re.I)
_FIELD = re.compile(r'("(?:[^"\r\n]|"")+")\.\w+')


def _catalog(raw, text, siblings, workspace):
    """Сопоставить вызовы и поля с однозначными символами текущей программы.

    siblings — снимок соседних узлов из дерева, без обхода файловой системы.
    Номера берутся из каталога, направления и комментарии только из объявлений
    доступных файлов. За пределами бюджета остаются неизвестные параметры.
    """
    folder = Path(raw['path']).parent
    records = {}
    symbols = {}
    for peer in siblings:
        check_cancelled()
        path = Path(peer.get('path') or '')
        if (path.parent != folder or path.suffix.lower() not in {'.awl', '.stl'}
                or any(peer.get(key) != raw.get(key) for key in ('project_id', 'owner', 'software_id'))):
            continue
        address = path.stem.upper()
        if not re.fullmatch(r'(?:F[BC]|DB)\d+', address):
            continue
        records[address] = peer if address not in records else None
        name = (peer.get('metadata') or {}).get('block_symbol')
        if name:
            key = name.casefold()
            symbols[key] = address if key not in symbols else None

    catalog = Catalog()
    catalog.ids.update({key: value for key, value in symbols.items() if records.get(value)})
    # Сначала интерфейсы вызовов с параметрами, затем пояснения полей DB.
    targets = dict.fromkeys(catalog.identify(match[1]) for pattern in (_REFERENCE, _FIELD)
                            for match in pattern.finditer(text))
    reads = 0
    for target in targets:
        check_cancelled()
        peer = records.get(target)
        if not peer or peer.get('path') == raw.get('path'):
            continue
        if reads >= _MAX_INTERFACES:
            break
        if isinstance(peer.get('size'), int) and peer['size'] > MAX_PREVIEW_BYTES:
            continue
        reads += 1
        data = preview_raw(peer, workspace=workspace)
        if data.get('error') or data['binary'] or data['truncated']:
            continue
        try:
            symbol = (peer.get('metadata') or {}).get('block_symbol', '')
            catalog.add_source(target, data['text'], expected_symbol=symbol)
        except ValueError:
            # Противоречие между таблицей символов и заголовком блока.
            # Не используем спорное объявление для графики.
            continue
    return catalog


def prepare_diagrams(result, raw, siblings, workspace):
    """Дополнить проверенный текст моделью либо пояснением без изменения AWL.

    Вызывается только для текстовых AWL/STL. Ошибки разбора нельзя превращать
    в отказ чтения RAW. Отмена фоновой задачи передаётся диспетчеру.
    """
    text = result['text']
    if result['truncated'] or not re.search(r'(?im)^[ \t\ufeff]*NETWORK\b', text):
        return
    if len(text) > _MAX_TEXT or text.count('\n') > 50000:
        result['diagram_note'] = 'Для схем доступно до 2 млн символов и 50 000 строк.'
        return
    try:
        check_cancelled()
        catalog = _catalog(raw, text, siblings, workspace) if siblings else None
        result['awl_model'] = parse_awl(text, catalog=catalog)
        check_cancelled()
    except ValueError as exc:
        result['diagram_note'] = str(exc)
    except RecursionError:
        result['diagram_note'] = 'Слишком глубокая вложенность для схемы.'
