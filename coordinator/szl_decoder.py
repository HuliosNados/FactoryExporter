"""Strict offline decoder for Siemens S7-300/400 diagnostic buffer (SZL 0x00A0 / 0x01A0).

Stage L0 guarantees (BACKUPS_LIVE_MCP_ROADMAP_RU.md §5 & Acceptance L02):
- 100% offline: operates strictly on saved binary payloads, with zero network or STEP 7 calls.
- Preserves raw bytes (hex + SHA-256) and records ``decoder_version``.
- Validates SSL/SZL header fields (``szl_id``, ``index``, ``lenthdr == 20``, ``n_dr``),
  record boundaries, trailing bytes, and S7 BCD ``DATE_AND_TIME`` timestamps.
- Explicitly separates valid decoded events from unknown Event IDs (never guesses!),
  header defects, truncated records, count mismatches, and corrupted BCD timestamps.
"""
from __future__ import annotations

import hashlib
import struct
from typing import Any

SZL_DECODER_VERSION = 'szl-xya0-decoder-v1'
SZL_RECORD_SIZE = 20
DIAG_BUFFER_SZL_IDS = frozenset((0x00A0, 0x01A0))

# Siemens S7-300/400 diagnostic event classes (high nibble of Event ID).
EVENT_CLASSES: dict[int, str] = {
    0x1: 'Стандартный FB / SFB',
    0x2: 'Синхронная ошибка',
    0x3: 'Асинхронная ошибка',
    0x4: 'Смена режима работы CPU',
    0x5: 'Событие времени выполнения',
    0x6: 'Коммуникационное событие',
    0x7: 'Событие резервированной системы (H)',
    0x8: 'Диагностические данные модуля',
    0x9: 'Пользовательское событие',
    0xA: 'Системное событие (A)',
    0xB: 'Системное событие (B)',
    0xF: 'Внутреннее событие системы',
}

# Authentic Siemens S7-300/400 diagnostic Event IDs (System Software for S7-300/400 reference).
KNOWN_SZL_EVENTS: dict[int, tuple[str, str]] = {
    # Mode transitions (Class 4)
    0x4201: ('INFO', 'Включение питания (Power ON)'),
    0x4300: ('INFO', 'Включение питания / холодный рестарт'),
    0x4301: ('INFO', 'Переход режима: STOP → STARTUP'),
    0x4302: ('INFO', 'Переход режима: STARTUP → RUN'),
    0x4303: ('WARNING', 'Переход режима: RUN → STOP'),
    0x4304: ('WARNING', 'Переход в режим STOP (внутренний)'),
    0x4306: ('WARNING', 'Переход в режим HOLD'),
    0x430D: ('WARNING', 'STOP по команде PG/OP или переключателя'),
    0x430E: ('WARNING', 'Выполнен сброс памяти CPU (MRES)'),
    0x430F: ('INFO', 'Запуск памяти / перезагрузка после MRES'),
    0x4541: ('ERROR', 'STOP из-за приоритетного класса (не загружен OB)'),
    0x4546: ('ERROR', 'STOP из-за ошибки управления памятью CPU'),
    0x4562: ('ERROR', 'STOP из-за ошибки программирования (OB121 не загружен)'),
    0x4563: ('ERROR', 'STOP из-за ошибки доступа к периферии (OB122 не загружен)'),
    0x4567: ('ERROR', 'STOP из-за превышения времени цикла (OB80 не загружен)'),
    0x4568: ('ERROR', 'STOP из-за ошибки времени (Time Error)'),
    0x457F: ('WARNING', 'STOP по инструкции STOP в программе'),
    0x4580: ('ERROR', 'STOP из-за отсутствия требуемого OB'),
    # Synchronous programming / access errors (Class 2)
    0x2521: ('ERROR', 'Ошибка преобразования BCD'),
    0x2522: ('ERROR', 'Ошибка длины области при чтении (OB121)'),
    0x2523: ('ERROR', 'Ошибка длины области при записи (OB121)'),
    0x2524: ('ERROR', 'Ошибка области памяти при чтении (OB121)'),
    0x2525: ('ERROR', 'Ошибка области памяти при записи (OB121)'),
    0x2530: ('ERROR', 'Ошибка записи при обращении к глобальному DB'),
    0x2532: ('ERROR', 'Блок данных DB не загружен'),
    0x253C: ('ERROR', 'Функция FC не загружена'),
    0x253D: ('ERROR', 'Функциональный блок FB не загружен'),
    0x2942: ('ERROR', 'Ошибка доступа к периферии при чтении (OB122)'),
    0x2943: ('ERROR', 'Ошибка доступа к периферии при записи (OB122)'),
    # Asynchronous errors (Class 3)
    0x3501: ('ERROR', 'Превышено максимальное время цикла (OB80)'),
    0x3502: ('WARNING', 'Ошибка запуска OB (OB80)'),
    0x3582: ('ERROR', 'Ошибка доступа к периферии при обновлении образа процесса (OB85)'),
    0x3585: ('ERROR', 'Ошибка доступа к периферии при записи образа процесса (OB85)'),
    0x3842: ('INFO', 'Модуль исправен / уход диагностического прерывания (OB82)'),
    0x3942: ('ERROR', 'Неисправность модуля / диагностическое прерывание (OB82)'),
    0x3861: ('INFO', 'Модуль вставлен (OB83)'),
    0x3961: ('WARNING', 'Модуль извлечён (OB83)'),
    0x38C4: ('INFO', 'Восстановление станции распределённой периферии DP (OB86)'),
    0x39C4: ('ERROR', 'Отказ станции распределённой периферии DP (OB86)'),
    0x38CB: ('INFO', 'Восстановление станции PROFINET IO (OB86)'),
    0x39CB: ('ERROR', 'Отказ станции PROFINET IO (OB86)'),
    # Runtime / System events (Class 5)
    0x530D: ('INFO', 'Новая информация запуска в состоянии STOP'),
    0x5371: ('WARNING', 'Отказ резервной батареи / питания памяти'),
}

_DIRECTION_CLASSES = frozenset((0x3, 0x5, 0x7, 0x8))


def _bcd_byte(value: int) -> int | None:
    hi = (value >> 4) & 0x0F
    lo = value & 0x0F
    if hi > 9 or lo > 9:
        return None
    return hi * 10 + lo


def _encode_bcd_byte(value: int) -> int:
    if not (0 <= value <= 99):
        raise ValueError(f'BCD byte out of range: {value}')
    return ((value // 10) << 4) | (value % 10)


def decode_s7_bcd_timestamp(raw8: bytes) -> dict[str, Any]:
    """Strictly decode an 8-byte Siemens S7 ``DATE_AND_TIME`` BCD field.

    Never invents or clamps invalid BCD nibbles or calendar dates.
    """
    if len(raw8) != 8:
        return {
            'valid': False,
            'iso': None,
            'issue': 'TRUNCATED_TIMESTAMP',
            'raw_hex': raw8.hex().upper(),
        }
    yy = _bcd_byte(raw8[0])
    mo = _bcd_byte(raw8[1])
    dd = _bcd_byte(raw8[2])
    hh = _bcd_byte(raw8[3])
    mi = _bcd_byte(raw8[4])
    ss = _bcd_byte(raw8[5])
    ms_hi = _bcd_byte(raw8[6])
    ms_lo = (raw8[7] >> 4) & 0x0F
    dow = raw8[7] & 0x0F

    raw_hex = raw8.hex().upper()
    if any(v is None for v in (yy, mo, dd, hh, mi, ss, ms_hi)) or ms_lo > 9:
        return {
            'valid': False,
            'iso': None,
            'issue': 'CORRUPTED_BCD',
            'raw_hex': raw_hex,
        }

    year = (1900 + yy) if yy >= 90 else (2000 + yy)
    ms = ms_hi * 10 + ms_lo
    # Validate actual Gregorian calendar date & clock range (including leap years).
    from datetime import datetime
    try:
        dt = datetime(year, mo, dd, hh, mi, ss, ms * 1000)
    except ValueError:
        return {
            'valid': False,
            'iso': None,
            'issue': 'INVALID_CALENDAR_DATE',
            'raw_hex': raw_hex,
        }

    dow_warning = None if (1 <= dow <= 7) else f'INVALID_DOW:{dow}'
    iso = dt.strftime('%Y-%m-%dT%H:%M:%S') + f'.{ms:03d}'
    return {
        'valid': dow_warning is None,
        'iso': iso,
        'day_of_week': dow,
        'issue': dow_warning,
        'raw_hex': raw_hex,
    }


def encode_s7_bcd_timestamp(
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
    second: int,
    ms: int = 0,
    day_of_week: int = 1,
) -> bytes:
    """Encode a valid Siemens S7 8-byte ``DATE_AND_TIME`` BCD timestamp (for tests/fixtures)."""
    if not (1990 <= year <= 2089):
        raise ValueError(f'S7 DATE_AND_TIME year out of range [1990..2089]: {year}')
    if not (0 <= ms <= 999):
        raise ValueError(f'Milliseconds out of range: {ms}')
    if not (1 <= day_of_week <= 7):
        raise ValueError(f'Day of week out of range [1..7]: {day_of_week}')
    yy = year - 1900 if year < 2000 else year - 2000
    return bytes([
        _encode_bcd_byte(yy),
        _encode_bcd_byte(month),
        _encode_bcd_byte(day),
        _encode_bcd_byte(hour),
        _encode_bcd_byte(minute),
        _encode_bcd_byte(second),
        _encode_bcd_byte(ms // 10),
        ((ms % 10) << 4) | (day_of_week & 0x0F),
    ])


def encode_szl_record(
    event_id: int,
    *,
    info1: int = 0,
    info2: int = 0,
    info3: int = 0,
    timestamp_bytes: bytes | None = None,
) -> bytes:
    """Encode one authentic 20-byte Siemens S7 ``SZL xyA0`` diagnostic buffer record."""
    ts = timestamp_bytes if timestamp_bytes is not None else encode_s7_bcd_timestamp(2026, 12, 30, 12, 0, 0, 0, 4)
    if len(ts) != 8:
        raise ValueError('timestamp_bytes must be exactly 8 bytes')
    return struct.pack('>HHII8s', event_id & 0xFFFF, info1 & 0xFFFF, info2 & 0xFFFFFFFF, info3 & 0xFFFFFFFF, ts)


def encode_szl_xya0_buffer(
    records: list[bytes],
    *,
    szl_id: int = 0x00A0,
    index: int = 0x0000,
    lenthdr: int = SZL_RECORD_SIZE,
    declared_count: int | None = None,
    include_header: bool = True,
) -> bytes:
    """Encode an SSL/SZL ``xyA0`` binary payload (optionally with mismatched header for fault testing)."""
    body = b''.join(records)
    if not include_header:
        return body
    n_dr = len(records) if declared_count is None else int(declared_count)
    header = struct.pack('>HHHH', szl_id & 0xFFFF, index & 0xFFFF, lenthdr & 0xFFFF, n_dr & 0xFFFF)
    return header + body


def _decode_one_record(raw20: bytes, ordinal: int) -> dict[str, Any]:
    event_id, info1, info2, info3, ts_raw = struct.unpack('>HHII8s', raw20)
    ev_class = (event_id >> 12) & 0x0F
    class_label = EVENT_CLASSES.get(ev_class, f'Класс 0x{ev_class:X}')
    direction = None
    if ev_class in _DIRECTION_CLASSES:
        direction = 'INCOMING' if ((event_id >> 8) & 1) else 'OUTGOING'

    known = KNOWN_SZL_EVENTS.get(event_id)
    if known is not None:
        severity, summary = known
        known_event = True
    else:
        severity = 'UNKNOWN'
        summary = f'Неизвестный код события 0x{event_id:04X}'
        known_event = False

    ts = decode_s7_bcd_timestamp(ts_raw)
    return {
        'index': ordinal,
        'event_id': event_id,
        'event_id_hex': f'0x{event_id:04X}',
        'event_class': ev_class,
        'event_class_label': class_label,
        'direction': direction,
        'known_event': known_event,
        'severity': severity,
        'summary': summary,
        'info1': info1,
        'info1_hex': f'0x{info1:04X}',
        'info2': info2,
        'info2_hex': f'0x{info2:08X}',
        'info3': info3,
        'info3_hex': f'0x{info3:08X}',
        'timestamp_iso': ts['iso'],
        'timestamp_valid': ts['valid'],
        'timestamp_issue': ts['issue'],
        'timestamp_raw_hex': ts['raw_hex'],
        'raw_hex': raw20.hex().upper(),
    }


def decode_szl_xya0(
    payload: bytes,
    *,
    framing: str = 'AUTO',
) -> dict[str, Any]:
    """Strictly decode a Siemens S7 ``SZL xyA0`` diagnostic buffer payload.

    Parameters:
        payload: Raw binary bytes from an offline dump or snapshot.
        framing: ``'SSL_HEADER'`` (8-byte ``szl_id, index, lenthdr, n_dr``),
            ``'COMPACT_HEADER'`` (4-byte ``lenthdr, n_dr``), ``'RAW_RECORDS'``
            (headerless 20-byte records), or ``'AUTO'`` (detects 8-byte SSL header
            when ``(szl_id & 0x00FF) == 0x00A0`` or payload starts with header).

    Returns:
        Structured report with ``decoder_version``, ``raw_sha256``, ``raw_bytes``,
        ``integrity`` (``'COMPLETE'`` | ``'TRUNCATED'`` | ``'HEADER_DEFECT'`` | ``'CORRUPTED'``),
        ``header``, ``events``, ``defects``, ``unknown_event_count``, and
        ``corrupted_timestamp_count``.
    """
    if not isinstance(payload, (bytes, bytearray)):
        raise TypeError('SZL payload must be bytes')
    raw = bytes(payload)
    raw_sha = hashlib.sha256(raw).hexdigest()
    mode = str(framing or 'AUTO').upper()

    defects: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    header_info: dict[str, Any] = {
        'framing': mode,
        'szl_id': None,
        'szl_id_hex': None,
        'index': None,
        'lenthdr': None,
        'declared_count': None,
        'header_bytes': 0,
    }

    if len(raw) == 0:
        defects.append({'code': 'EMPTY_PAYLOAD', 'message': 'Буфер SZL пуст (0 байт).'})
        return {
            'decoder_version': SZL_DECODER_VERSION,
            'raw_sha256': raw_sha,
            'raw_bytes': 0,
            'integrity': 'CORRUPTED',
            'header': header_info,
            'declared_count': 0,
            'decoded_count': 0,
            'unknown_event_count': 0,
            'corrupted_timestamp_count': 0,
            'truncated_tail_hex': '',
            'trailing_bytes_hex': '',
            'events': [],
            'defects': defects,
        }

    # Resolve framing explicitly without guessing silently.
    resolved_framing = mode
    if mode == 'AUTO':
        if len(raw) >= 8:
            cand_szl, _cand_idx, cand_len, _cand_n = struct.unpack('>HHHH', raw[:8])
            if (cand_szl & 0x00FF) == 0x00A0 or cand_len == SZL_RECORD_SIZE:
                resolved_framing = 'SSL_HEADER'
            elif len(raw) >= 4 and struct.unpack('>HH', raw[:4])[0] == SZL_RECORD_SIZE:
                resolved_framing = 'COMPACT_HEADER'
            else:
                resolved_framing = 'SSL_HEADER'
        else:
            resolved_framing = 'SSL_HEADER'

    header_info['framing'] = resolved_framing

    header_defect = False
    truncated = False
    body = b''
    record_size = SZL_RECORD_SIZE
    declared_count: int | None = None

    if resolved_framing == 'SSL_HEADER':
        if len(raw) < 8:
            header_defect = True
            defects.append({
                'code': 'TRUNCATED_HEADER',
                'message': f'Заголовок SSL/SZL обрезан: получено {len(raw)} Б вместо 8 Б.',
            })
        else:
            szl_id, idx, lenthdr, n_dr = struct.unpack('>HHHH', raw[:8])
            header_info.update({
                'szl_id': szl_id,
                'szl_id_hex': f'0x{szl_id:04X}',
                'index': idx,
                'lenthdr': lenthdr,
                'declared_count': n_dr,
                'header_bytes': 8,
            })
            if szl_id not in DIAG_BUFFER_SZL_IDS and (szl_id & 0x00FF) != 0x00A0:
                header_defect = True
                defects.append({
                    'code': 'UNEXPECTED_SZL_ID',
                    'message': f'Неожиданный SZL_ID 0x{szl_id:04X} (ожидался 0x00A0 / 0x01A0).',
                })
            if lenthdr != SZL_RECORD_SIZE:
                header_defect = True
                defects.append({
                    'code': 'INVALID_RECORD_LENGTH',
                    'message': f'Неверная длина записи LENTHDR={lenthdr} Б (для SZL xyA0 требуется 20 Б).',
                })
            else:
                declared_count = n_dr
                body = raw[8:]
    elif resolved_framing == 'COMPACT_HEADER':
        if len(raw) < 4:
            header_defect = True
            defects.append({
                'code': 'TRUNCATED_HEADER',
                'message': f'Компактный заголовок SZL обрезан: получено {len(raw)} Б вместо 4 Б.',
            })
        else:
            lenthdr, n_dr = struct.unpack('>HH', raw[:4])
            header_info.update({
                'lenthdr': lenthdr,
                'declared_count': n_dr,
                'header_bytes': 4,
            })
            if lenthdr != SZL_RECORD_SIZE:
                header_defect = True
                defects.append({
                    'code': 'INVALID_RECORD_LENGTH',
                    'message': f'Неверная длина записи LENTHDR={lenthdr} Б (требуется 20 Б).',
                })
            else:
                declared_count = n_dr
                body = raw[4:]
    elif resolved_framing == 'RAW_RECORDS':
        header_info['lenthdr'] = SZL_RECORD_SIZE
        header_info['header_bytes'] = 0
        body = raw
        declared_count = len(body) // SZL_RECORD_SIZE
        header_info['declared_count'] = declared_count
    else:
        raise ValueError(f'Unsupported SZL framing mode: {framing}')

    truncated_tail_hex = ''
    trailing_bytes_hex = ''

    if not header_defect or (resolved_framing == 'SSL_HEADER' and header_info['lenthdr'] == SZL_RECORD_SIZE and body):
        full_records_available = len(body) // record_size
        rem_bytes = len(body) % record_size

        if declared_count is not None:
            expected_bytes = declared_count * record_size
            if len(body) < expected_bytes:
                truncated = True
                missing = declared_count - full_records_available
                defects.append({
                    'code': 'TRUNCATED_BUFFER',
                    'message': (
                        f'Буфер SZL обрезан: объявлено записей {declared_count} ({expected_bytes} Б), '
                        f'доступно полных {full_records_available} ({len(body)} Б; отсутствует {missing}).'
                    ),
                    'declared_count': declared_count,
                    'decoded_count': full_records_available,
                    'missing_records': missing,
                    'truncated_tail_bytes': rem_bytes,
                })
                if rem_bytes:
                    truncated_tail_hex = body[full_records_available * record_size:].hex().upper()
                decode_count = full_records_available
            elif len(body) > expected_bytes:
                extra = len(body) - expected_bytes
                trailing_bytes_hex = body[expected_bytes:].hex().upper()
                defects.append({
                    'code': 'TRAILING_BYTES',
                    'message': f'Обнаружены лишние хвостовые байты после {declared_count} записей: +{extra} Б.',
                    'trailing_bytes': extra,
                })
                decode_count = declared_count
            else:
                decode_count = declared_count
        else:
            if rem_bytes:
                truncated = True
                truncated_tail_hex = body[full_records_available * record_size:].hex().upper()
                defects.append({
                    'code': 'TRUNCATED_RECORD',
                    'message': f'Неполная последняя запись SZL: {rem_bytes} Б вместо 20 Б.',
                    'truncated_tail_bytes': rem_bytes,
                })
            decode_count = full_records_available

        for idx in range(decode_count):
            chunk = body[idx * record_size:(idx + 1) * record_size]
            events.append(_decode_one_record(chunk, idx + 1))

    unknown_count = sum(1 for ev in events if not ev['known_event'])
    bad_ts_count = sum(1 for ev in events if not ev['timestamp_valid'])
    if bad_ts_count:
        defects.append({
            'code': 'CORRUPTED_TIMESTAMP',
            'message': f'Обнаружены повреждённые BCD-метки времени S7: {bad_ts_count} шт.',
            'count': bad_ts_count,
        })

    if header_defect:
        integrity = 'HEADER_DEFECT'
    elif truncated:
        integrity = 'TRUNCATED'
    elif defects:
        integrity = 'CORRUPTED'
    else:
        integrity = 'COMPLETE'

    return {
        'decoder_version': SZL_DECODER_VERSION,
        'raw_sha256': raw_sha,
        'raw_bytes': len(raw),
        'integrity': integrity,
        'header': header_info,
        'declared_count': declared_count if declared_count is not None else 0,
        'decoded_count': len(events),
        'unknown_event_count': unknown_count,
        'corrupted_timestamp_count': bad_ts_count,
        'truncated_tail_hex': truncated_tail_hex,
        'trailing_bytes_hex': trailing_bytes_hex,
        'events': events,
        'defects': defects,
    }
