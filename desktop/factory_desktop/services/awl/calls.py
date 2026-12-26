"""Разбор вызовов и необязательная привязка к объявлениям той же программы."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Iterable

from .model import Call, Element, Instruction, Pin, Status

_NAME = r'"(?:[^"]|"")+"'
_TARGET = re.compile(
    rf'({_NAME}|S?F[BC]\s*\d+)(?:\s*,\s*({_NAME}|DB\s*\d+))?'
    r'(?:\s*\((.*)\))?', re.I | re.S,
)
_PARAM = re.compile(rf'\s*(\w+)\s*:=\s*((?:{_NAME}|[^",()])++)(?:,|$)', re.S)
_ID = re.compile(r"(?:S?F[BC]|DB)\d+", re.I)


def _key(value: str) -> str:
    """Сравнивать символические имена без изменения исходных подписей."""
    return value.strip('"').casefold()


class Catalog:
    """Справочник одной программы. Хранит интерфейсы и комментарии, без значений DB."""

    def __init__(self):
        self.ids: dict[str, str] = {}
        self.directions: dict[str, dict[str, str]] = {}
        self.fields: dict[str, str] = {}

    def add_source(self, block_id: str, text: str, *, expected_symbol: str = "") -> None:
        """Добавить объявление из декодированного AWL, например FB12 или DB8.

        Для DB читаются лишь поля внешнего STRUCT. Смещения из имён полей
        не вычисляются. Повтор имени или конфликт с ожидаемым символом
        expected_symbol отклоняется до сохранения направлений параметров.
        """
        header = re.split(r"(?im)^\s*BEGIN\s*$", text, maxsplit=1)[0]
        decl = re.match(rf'\s*(FUNCTION_BLOCK|FUNCTION|DATA_BLOCK)\s+({_NAME}|(?:F[BC]|DB)\s*\d+)', header, re.I)
        block_id = block_id.upper()
        if not decl or not _ID.fullmatch(block_id):
            return
        kind = {"FUNCTION_BLOCK": "FB", "FUNCTION": "FC", "DATA_BLOCK": "DB"}[decl[1].upper()]
        name = decl[2]
        if not block_id.startswith(kind):
            return
        if name.startswith('"'):
            if expected_symbol and _key(name) != _key(expected_symbol):
                raise ValueError("Разные имена блока в таблице символов и объявлении.")
            if self.ids.setdefault(_key(name), block_id) != block_id:
                raise ValueError(f"Дублирующееся имя блока {name} в справочнике.")
        elif self.identify(name) != block_id:
            return
        direction = ""
        depth = 0
        for line in header.splitlines():
            source, _, comment = line.partition("//")
            upper = source.strip().upper()
            if upper in ("VAR", "VAR_TEMP", "VAR_STAT", "VAR_CONSTANT"):
                direction = ""
            if upper in ("VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT"):
                direction = {"VAR_INPUT": "IN", "VAR_OUTPUT": "OUT", "VAR_IN_OUT": "IN_OUT"}[upper]
            elif upper.startswith("END_VAR"):
                direction = ""
            if upper.startswith("END_STRUCT"):
                depth -= 1
                continue
            field = re.match(r"\s*(\w+)\s*:", source)
            if field and depth == 0 and direction:
                self.directions.setdefault(block_id, {})[field[1].casefold()] = direction
            if field and depth == 1 and block_id.upper().startswith("DB"):
                self.fields[f"{name}.{field[1]}".casefold()] = (
                    f"{block_id.upper()} · {comment.strip()}" if comment.strip() else block_id.upper()
                )
            if re.search(r"(?:^|:)\s*STRUCT\b", upper):
                depth += 1

    def identify(self, name: str) -> str:
        """Вернуть номер по однозначному имени, прямому адресу или пустую строку."""
        direct = "".join(name.split()).upper()
        return direct if _ID.fullmatch(direct) else self.ids.get(_key(name), "")

    def symbols(self, code: tuple[Instruction, ...]) -> tuple[tuple[str, str], ...]:
        """Найти поля DB в операндах этой сети, сохраняя порядок первого появления."""
        result = {}
        if self.fields:
            for inst in code:
                for name in re.findall(rf'{_NAME}\.\w+(?![\w.])', inst.operand):
                    if detail := self.fields.get(name.casefold()):
                        result[name] = detail
        return tuple(result.items())


def _guard(code: tuple[Instruction, ...], index: int) -> str:
    """Отметить переход через один вызов на NOP. Не восстанавливать произвольный CFG."""
    if index < 1:
        return ""
    jump = code[index - 1]
    if jump.opcode not in ("JC", "JU") or not jump.operand:
        return ""
    for item in code[index + 1:]:
        if item.opcode in {"CALL", "UC"}:
            break
        if item.label == jump.operand and item.opcode == "NOP" and item.operand == "0":
            if jump.opcode == "JU":
                return f"Пропуск по JU {jump.operand}"
            if index >= 2 and index + 1 < len(code) and item is code[index + 1]:
                test = code[index - 2]
                if test.opcode in {"A", "AN"} and (index == 2 or code[index - 3].opcode == "CALL"):
                    # JC при истинном RLO обходит CALL. Для A нужен исходный
                    # бит 0, для AN нужен бит 1, чтобы остаться на пути CALL.
                    return f"Вызов при {test.operand} = {int(test.opcode == 'AN')} · JC {jump.operand}"
            return f"Условный пропуск по JC {jump.operand}"
    return ""


def calls_in(code: tuple[Instruction, ...], catalog: Catalog) -> Iterable[Call]:
    """Выдать синтаксически разобранные вызовы даже для сетей, оставленных в AWL.

    Направление берётся из интерфейса. Запись := сама по себе его не определяет.
    Неразобранный список целиком исключается из графического восстановления.
    """
    for index, inst in enumerate(code):
        if inst.opcode not in ("CALL", "UC"):
            continue
        match = _TARGET.fullmatch(inst.operand)
        if not match:
            continue
        name, db, params = (s or "" for s in match.groups())
        # Прямой вызов FB 8 использует интерфейс того же номера, даже если
        # объявление в выгрузке носит символическое имя.
        directions = catalog.directions.get(catalog.identify(name), {})
        pins = {}
        pos = 0
        while pos < len(params):
            part = _PARAM.match(params, pos)
            if not part or part[1].casefold() in pins or not part[2].strip():
                break
            key = part[1].casefold()
            pins[key] = Pin(part[1], part[2].strip(), directions.get(key, "?"))
            pos = part.end()
        if pos != len(params) or params.rstrip().endswith(","):
            continue
        yield Call(inst.line, inst.opcode, name, db, catalog.identify(name), catalog.identify(db),
                   tuple(pins.values()), _guard(code, index))


def call_circuit(code: tuple[Instruction, ...], calls: tuple[Call, ...]):
    """Распознать одиночный UC либо CALL с NOP 0 и прямыми входами BLD 103.

    У каждой временной записи должен быть ровно один потребитель. При
    несовпадении формы сохраняем исходный AWL, не теряя ни одной инструкции.
    """
    if any(i.label for i in code) or len(calls) != 1:
        return None
    call = calls[0]
    if call.opcode == "UC":
        if len(code) != 1 or call.pins or call.instance:
            return None
    else:
        if (len(code) < 2 or code[-2].opcode != "CALL"
                or (code[-1].opcode, code[-1].operand) != ("NOP", "0")):
            return None
    notes = []
    prefix = code[:-2]
    if len(prefix) % 3:
        return None
    pins = list(call.pins)
    seen = set()
    for k in range(0, len(prefix), 3):
        read, write, mark = prefix[k:k + 3]
        bit = "".join(write.operand.upper().split())
        if ((read.opcode, write.opcode, mark.opcode, mark.operand) != ("A", "=", "BLD", "103")
                or not read.operand or not re.fullmatch(r"L\d+\.[0-7]", bit) or bit in seen):
            return None
        indices = [i for i, pin in enumerate(call.pins) if "".join(pin.value.upper().split()) == bit]
        if len(indices) != 1 or call.pins[indices[0]].direction in {"OUT", "IN_OUT"}:
            return None
        seen.add(bit)
        pin = pins[indices[0]]
        pins[indices[0]] = replace(pin, value=read.operand)
        notes.append(f"{pin.name} через {bit}")
    if any(pin.direction == "?" for pin in pins):
        return Status.AMBIGUOUS, ("Неизвестны направления параметров. Нужен интерфейс блока.",), ()
    node = Element("call", call.opcode, tuple(filter(None, (call.target, call.instance))),
                   call.line, call=replace(call, pins=tuple(pins)))
    return Status.RESTORED, ((", ".join(notes) + ".",) if notes else ()), (node,)
