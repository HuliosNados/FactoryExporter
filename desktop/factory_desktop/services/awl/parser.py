"""Разделение декодированного AWL на сети и инструкции без файлового ввода."""

from __future__ import annotations

import io
import re

from .calls import Catalog, call_circuit, calls_in
from .logic import restore
from .model import BlockModel, Instruction, Network, Status

_NETWORK = re.compile(r"NETWORK\s*;?\s*(?://.*)?", re.I)
_END = re.compile(r"END_(?:FUNCTION(?:_BLOCK)?|ORGANIZATION_BLOCK)\s*;?\s*(?://.*)?", re.I)
_TITLE = re.compile(r"TITLE\s*=(.*)", re.I)
_DECLARATION = re.compile(r"(?:FUNCTION(?:_BLOCK)?|ORGANIZATION_BLOCK)\s+", re.I)
# Кавычки защищают разделители внутри символического имени или литерала.
_PARTS = re.compile(r'''"(?:""|[^"])*"|'(?:''|[^'])*'|//.*|;|[^;"'/]+|.''')
_LABEL = re.compile(r"(\w+)\s*:\s*(?![=])")


def _statements(line: str):
    """Выдать инструкции одной строки без комментариев и внешних точек с запятой."""
    parts = []
    for token in _PARTS.findall(line):
        if token.startswith("//"):
            break
        if token == ";":
            if value := "".join(parts).strip():
                yield value
            parts.clear()
        else:
            parts.append(token)
    if value := "".join(parts).strip():
        yield value


def _instructions(lines: list[str], first: int) -> tuple[str, tuple[Instruction, ...]]:
    """Разобрать тело сети со строки first. Аргументы CALL входят в один CALL."""
    title = ""
    instructions = []
    for number, line in enumerate(lines, first):
        if not instructions and (match := _TITLE.fullmatch(line.strip())):
            title = match[1].strip()
            continue
        for statement in _statements(line):
            # Ограничиваем сложность последовательной компоновки и глубину
            # SVG по одной сети. Исходный текст всегда остаётся доступен.
            if len(instructions) >= 512:
                raise ValueError("Больше 512 инструкций в сети.")
            if (instructions and instructions[-1].opcode == "CALL"
                    and (":=" in statement or statement == ")")
                    and "(" in instructions[-1].operand and not instructions[-1].operand.endswith(")")):
                call = instructions[-1]
                instructions[-1] = Instruction(call.line, "CALL", call.operand + "\n" + statement, call.label)
                continue
            label = _LABEL.match(statement)
            if label:
                statement = statement[label.end():]
            parts = statement.split(None, 1)
            instructions.append(Instruction(
                number, parts[0].upper() if parts else "LABEL",
                parts[1] if len(parts) == 2 else "", label[1] if label else "",
            ))
    return title, tuple(instructions)


def parse_awl(text: str, *, catalog: Catalog | None = None) -> BlockModel:
    """Вернуть модель одного блока из str, не меняя текст, пробелы и окончания строк.

    Допускается фрагмент с NETWORK без обрамления FUNCTION. Отсутствие NETWORK
    или несколько блоков вызывают ValueError. Ошибки отдельной сети остаются
    в её диагностике. MCR отмечаем только как контекст графики, без симуляции.
    Необязательный catalog задаёт интерфейсы вызываемых блоков и поля DB.
    """
    catalog = catalog or Catalog()
    # splitlines() считает \f в комментарии переводом строки. StringIO
    # с newline="" оставляет CRLF и нумерацию редактора без изменений.
    lines = list(io.StringIO(text, newline=""))
    starts = []
    end = len(lines)
    declaration = title = ""
    for index, raw in enumerate(lines):
        line = raw.strip().removeprefix("\ufeff")
        if _NETWORK.fullmatch(line):
            if index >= end:
                raise ValueError("Ожидался AWL одного блока, найдена NETWORK после END.")
            if len(starts) >= 2048:
                raise ValueError("Больше 2048 сетей в блоке.")
            starts.append(index)
        elif _END.fullmatch(line):
            end = min(index, end)
        elif _DECLARATION.match(line):
            if declaration or starts:
                raise ValueError("Передайте один блок AWL за вызов.")
            declaration = line
        elif not starts and (match := _TITLE.fullmatch(line)):
            title = match[1].strip()
    if not starts:
        raise ValueError("Не найдено ни одной строки NETWORK.")

    networks = []
    mcr = []
    for number, start in enumerate(starts, 1):
        stop = starts[number] if number < len(starts) else end
        try:
            if stop - start > 2048 or any(len(row) > 4096 for row in lines[start:stop]):
                raise ValueError("Слишком длинная сеть или строка для графического просмотра.")
            heading, code = _instructions(lines[start + 1:stop], start + 2)
        except ValueError as exc:
            networks.append(Network(number, "", start + 1, stop, "".join(lines[start:stop]),
                                    (), Status.UNSUPPORTED, (str(exc),)))
            continue
        calls = tuple(calls_in(code, catalog))
        recovered = call_circuit(code, calls) if calls else None
        status, diagnostics, circuits = recovered or restore(code)
        if mcr and not any(i.opcode == ")MCR" for i in code):
            diagnostics += (f"Внутри зоны MCR, начало в сети {mcr[-1]}.",)
        if status == Status.RESTORED:
            if code[-1].opcode == "MCR(":
                mcr.append(number)
            elif code[-1].opcode == ")MCR" and mcr:
                mcr.pop()
        networks.append(Network(number, heading, start + 1, stop, "".join(lines[start:stop]),
                                code, status, diagnostics, circuits, calls, catalog.symbols(code)))
    return BlockModel(declaration, title, tuple(networks))
