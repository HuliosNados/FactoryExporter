"""Автономная SVG-отрисовка дерева LAD. Координаты в пикселях при масштабе 1:1."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape

from factory_desktop.services.awl import Call, Element


@dataclass(frozen=True)
class _Piece:
    """Габариты от входной оси y=0. В FBD выход может быть ниже неё на out_y."""

    width: int
    above: int
    below: int
    svg: str
    out_y: int = 0


def _wire(x: int, end: int) -> str:
    """Горизонтальный провод на уровне входа."""
    return f'<path d="M{x} 0H{end}"/>' if end > x else ""


def _move(x: int, y: int, svg: str) -> str:
    """Поместить фрагмент без пересчёта его внутренних координат."""
    return f'<g transform="translate({x} {y})">{svg}</g>'


def _text(x: int, y: int, value: str, style: str = "") -> str:
    """Экранировать в том числе символы операций сравнения и имена из AWL."""
    return f'<text class="{style}" x="{x}" y="{y}">{escape(value)}</text>'


def _width(text: str) -> int:
    """Запас для моноширинного шрифта 14 px и широких знаков в именах."""
    return sum(9 if ord(c) < 0x2E80 else 16 for c in text)


def _call_box(call: Call) -> _Piece:
    """Входы вызова идут слева, выходы справа. Параметр IN_OUT помечен ↔."""
    header = "  ".join(filter(None, (call.block_id or call.opcode, call.target)))
    instance = "  ".join(filter(None, (call.db_id, call.instance)))
    inputs = [p for p in call.pins if p.direction != "OUT"]
    outputs = [p for p in call.pins if p.direction == "OUT"]
    left = max((_width(p.value) for p in inputs), default=0) + 35
    right = max((_width(p.value) for p in outputs), default=0) + 35
    names = sum(max((_width(p.name) for p in pins), default=0) for pins in (inputs, outputs))
    inner = max(164, names + 70, _width(header) + 88, _width(instance) + 28)
    top = 43 if instance else 23
    bottom = 28 + 29 * max(len(inputs), len(outputs))
    width = left + inner + right
    body = _wire(0, left) + _wire(left + inner, width)
    body += f'<rect x="{left}" y="{-top}" width="{inner}" height="{top + bottom}" rx="5"/>'
    if instance:
        body += _text(left + inner // 2, -23, instance)
    body += _text(left + inner // 2, 5, header, "op")
    if call.opcode != "UC":
        body += _text(left + 17, 5, "EN", "pin") + _text(left + inner - 21, 5, "ENO", "pin")
    for side, pins in ((-1, inputs), (1, outputs)):
        edge = left if side < 0 else left + inner
        for i, pin in enumerate(pins):
            y = 40 + 29 * i
            name = ("↔ " if pin.direction == "IN_OUT" else "") + pin.name
            body += f'<path d="M{edge} {y}h{16 * side}"/>'
            body += _text(edge - side * 10, y + 4, name, "pin start" if side < 0 else "pin end")
            body += _text(edge + side * 23, y + 4, pin.value, "end" if side < 0 else "start")
    return _Piece(width, top + 6, bottom + 6, body)


def _data_lines(value: str) -> list[str]:
    """Перенести имя поля под именем DB, сохранив точное написание операнда."""
    return re.split(r'(?<=")(?=\.)', value, maxsplit=1)


def _data_port(edge: int, y: int, pin: str, value: str, *, output: bool = False) -> str:
    """Показать число и направление передачи вне корпуса блока, независимо от EN/ENO."""
    side = 1 if output else -1
    tip = edge + (16 if output else 0)
    body = f'<path class="data-wire" d="M{tip - 16} {y}h16m-5 -4l5 4 -5 4"/>'
    body += _text(edge - side * 8, y + 4, pin, "data-pin end" if output else "data-pin start")
    lines = _data_lines(value)
    span = max(map(_width, lines)) + 6
    x = edge + 19 if output else edge - 19 - span
    body += (f'<rect class="mark" x="{x}" y="{y - 11 - 17 * (len(lines) - 1)}" '
             f'width="{span}" height="{22 + 17 * (len(lines) - 1)}" rx="3"/>')
    style = "data-value start" if output else "data-value end"
    for i, line in enumerate(lines):
        body += _text(edge + side * 22, y + 5 + 17 * (i + 1 - len(lines)), line, style)
    return f'<g class="data-port" data-value="{escape(value)}">{body}</g>'


def _numeric_box(node: Element, fbd: bool) -> _Piece:
    """Развести цепь разрешения и порты данных для арифметики, MOVE и сравнений.

    В LAD верхняя линия проходит через блок. В FBD сравнение формирует
    самостоятельный бит, а ENO арифметики находится ниже числового OUT.
    Отступы рассчитываются по внешним подписям, включая двухстрочные имена.
    """
    compare = node.kind == "compare"
    inputs = node.operands if compare else node.operands[:-1]
    name = f"CMP {node.opcode}" if compare else node.opcode
    left = max(_width(line) for value in inputs for line in _data_lines(value)) + 30
    right = left + max(84, _width(name) + 18)
    width = right + (16 if compare else max(map(_width, _data_lines(node.operands[-1]))) + 30)
    # У компаратора FBD отсутствует вход EN. Первый операнд занимает его ряд.
    first = 0 if compare and fbd else 43
    rows = [first]
    if len(inputs) == 2:
        rows.append(first + (45 if len(_data_lines(inputs[1])) > 1 else 30))
    out_y = (rows[-1] if compare else rows[-1] + 30) if fbd else 0
    bottom = max(rows[-1], out_y) + 17
    body = f'<rect x="{left}" y="-46" width="{right - left}" height="{bottom + 46}" rx="4"/>'
    body += _text((left + right) // 2, -27, name, "op")
    body += f'<path class="rule" d="M{left} -18H{right}"/>'
    if not (compare and fbd):
        body += _wire(0, left)
    body += _move(0, out_y, _wire(right, width))
    if not compare:
        body += _text(left + 8, 4, "EN", "enable start")
        body += _text(right - 8, out_y + 4, "ENO", "enable end")
    for i, value in enumerate(inputs):
        pin = "IN" if len(inputs) == 1 else f"IN{i + 1}"
        body += _data_port(left, rows[i], pin, value)
    if not compare:
        body += _data_port(right, rows[-1] if fbd else first, "OUT", node.operands[-1], output=True)
    return _Piece(width, 49, bottom + 3, body, out_y)


def _box(node: Element, *, fbd: bool = False) -> _Piece:
    """Общие для LAD и FBD блоки с именованными входами и выходами."""
    if node.call:
        return _call_box(node.call)
    if node.kind in ("compare", "operation"):
        return _numeric_box(node, fbd)
    timer = {"SD": "S_ODT", "SF": "S_OFFDT", "SE": "S_PEXT"}[node.opcode]
    name = timer + "   " + node.operands[0]
    pins = ("TV", "R")
    values = node.operands[1:]
    width = max(174, 76 + max(map(_width, values)), 74 + _width(name))
    height = 37 + 24 * len(values)
    body = _wire(0, 15) + _wire(width - 15, width)
    body += f'<rect x="15" y="-16" width="{width - 30}" height="{height}" rx="4"/>'
    body += _text(width // 2, 5, name, "op")
    body += _text(30, 5, "S", "pin") + _text(width - 30, 5, "Q", "pin")
    body += f'<path class="rule" d="M15 14H{width - 15}"/>'
    for k, (pin, value) in enumerate(zip(pins, values)):
        body += _text(26, 34 + k * 24, pin, "pin start")
        body += _text(56, 34 + k * 24, value, "start")
    return _Piece(width, 20, height - 12, body)


def _symbol(node: Element) -> _Piece:
    """Контакты, инвертор, фронт и выходы. У выходов есть отдельный концевой штрих."""
    lines = []
    if node.operands:
        lines = _data_lines(node.operands[0])
    center = max(54, max(map(_width, lines), default=0) // 2 + 15)
    below = 17
    body = "".join(_text(center, -21 - 18 * k, label) for k, label in enumerate(reversed(lines)))
    if node.kind == "contact":
        symbol = '<path class="symbol" d="M-9 -12V12M9 -12V12"/>'
        if node.inverted:
            symbol += '<path class="slash" d="M-13 12L13 -12"/>'
        gap = 9
    elif node.kind == "invert":
        gap = 23
        symbol = '<path class="symbol" d="M-23 -10V10M23 -10V10"/>' + _text(0, 5, "NOT", "op")
    else:
        code = {"MCR(": "MCR<", ")MCR": "MCR>", "FP": "P"}.get(node.opcode, node.opcode)
        gap = max(17, len(code) * 5 + 9)
        symbol = (f'<path class="symbol" d="M{-gap+7} -13Q{-gap-7} 0 {-gap+7} 13'
                  f'M{gap-7} -13Q{gap+7} 0 {gap-7} 13"/>' + _text(0, 5, code, "op"))
        if node.kind in ("mcr", "coil"):
            body += f'<path d="M{center * 2} -9v18"/>'
        if node.opcode == "SD":
            body += _text(center, 30, node.operands[1])
            below = 39
    body += _wire(0, center - gap) + _move(center, 0, symbol) + _wire(center + gap, center * 2)
    return _Piece(center * 2, 23 + 18 * len(lines), below, body)


def _stack(parts: list[_Piece], kind: str) -> _Piece:
    """Расположить ветви с зазором между подписями и предыдущим рядом.

    У parallel две шины, у fanout только левая. Отступы не дают соединить
    нижние ветви соседних групп. Независимые цепи не имеют общих перемычек.
    """
    branch = kind in ("parallel", "fanout")
    left = 15 if branch else 0
    right = 15 if kind == "parallel" else 0
    width = max(p.width for p in parts)
    y = 0
    body = ""
    for k, part in enumerate(parts):
        if k:
            y += parts[k - 1].below + 23 + part.above
        row = part.svg + _wire(part.width, width) if branch else _wire(-12, 0) + part.svg
        if kind == "fanout":
            row = _wire(0, width - part.width) + _move(width - part.width, 0, part.svg)
        if branch:
            row += '<circle r="3"/>'
            if right:
                row += f'<circle cx="{width}" r="3"/>'
        body += _move(left, y, row)
    if branch:
        body += _wire(0, left) + f'<path d="M{left} 0V{y}"/>'
    if right:
        body += _wire(left + width, left + width + right) + f'<path d="M{left + width} 0V{y}"/>'
    return _Piece(left + width + right, parts[0].above, y + parts[-1].below, body)


def _draw(node: Element) -> _Piece:
    """Скомпоновать дерево снизу вверх, сохраняя общую высоту входов по горизонтали."""
    if node.kind in ("compare", "timer", "call", "operation"):
        return _box(node)
    if not node.children:
        return _symbol(node)
    parts = [_draw(child) for child in node.children]
    if node.kind != "series":
        return _stack(parts, node.kind)
    x, body = 0, ""
    for part in parts:
        body += _move(x, 0, part.svg)
        x += part.width
    return _Piece(x, max(p.above for p in parts), max(p.below for p in parts), body)


def render_lad(circuits: tuple[Element, ...], number: int) -> str:
    """Вернуть встроенный SVG непустой сети с её номером для средств доступности."""
    pieces = [_draw(node) for node in circuits]
    # Независимые цепи начинаются от общей шины, справа их выходы не соединяем.
    diagram = _stack(pieces, "circuits")
    width, height = diagram.width + 58, diagram.above + diagram.below + 28
    rail = f'<path class="rail" d="M16 12V{height - 12}"/>'
    body = _move(28, 14 + diagram.above, diagram.svg)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" role="img" aria-label="LAD · сеть {number}">'
            f'{rail}{body}</svg>')
