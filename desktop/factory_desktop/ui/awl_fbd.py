"""FBD из той же модели связей, что и LAD. Все входы читаются слева направо."""

from __future__ import annotations

import re

from .awl_lad import _Piece, _box, _move, _stack, _text, _width, _wire
from factory_desktop.services.awl import Element


def _input(node: Element) -> _Piece:
    """Подписать вход перед проводом. Пустой кружок инвертирует только этот вход."""
    labels = re.split(r'(?<=")(?=\.)', node.operands[0], maxsplit=1)
    w = max(map(_width, labels)) + 37
    body = "".join(_text(w - 34, 5 - 17 * i, label, "end")
                   for i, label in enumerate(reversed(labels)))
    body += _wire(w - 26, w - 10 if node.inverted else w)
    if node.inverted:
        body += f'<circle class="negated" cx="{w - 5}" cy="0" r="5"/>'
    return _Piece(w, 16 + 17 * (len(labels) - 1), 15, body)


def _gate(op: str, inputs: list[_Piece], incoming: bool = False) -> _Piece:
    """Развести входы AND/OR по высоте. Каждая ветвь заканчивается на своём порте."""
    x = max(p.width for p in inputs)
    y = 0
    # При выравнивании короткого первого входа продлить его до шины fanout.
    body = _wire(0, x - inputs[0].width) if incoming else ""
    for i, part in enumerate(inputs):
        if i:
            y += inputs[i - 1].below + 12 + part.above
        body += _move(x - part.width, y, part.svg)
    # Подключаем фактические выходы источников, включая нижний ENO и бит CMP.
    top = inputs[0].out_y
    bottom = y + inputs[-1].out_y
    out_y = bottom if any(p.out_y for p in inputs) else top
    body += f'<rect class="gate" x="{x}" y="{top-18}" width="60" height="{bottom-top+36}" rx="5"/>'
    body += _text(x + 30, (top + bottom) // 2 + 5, op, "op")
    body += _move(0, out_y, _wire(x + 60, x + 84))
    return _Piece(x + 84, max(inputs[0].above, 21), max(y + inputs[-1].below, bottom + 21), body, out_y)


def _action(node: Element) -> _Piece:
    """Показать действие над входным сигналом отдельно от его логических условий."""
    if node.kind in ("operation", "call", "timer"):
        return _box(node, fbd=True)
    label = {"FP": "P", "MCR(": "MCR<", ")MCR": "MCR>"}.get(node.opcode, node.opcode)
    lines = [s for operand in node.operands for s in re.split(r'(?<=")(?=\.)', operand, maxsplit=1)]
    w = max(84, _width(label) + 32, *(24 + _width(s) for s in lines))
    height = 37 + 20 * len(lines)
    body = _wire(0, 7) + f'<rect x="7" y="-18" width="{w}" height="{height}" rx="5"/>'
    body += _text(7 + w // 2, 5, label, "op")
    for i, line in enumerate(lines):
        body += _text(7 + w // 2, 27 + 20 * i, line)
    if node.kind in ("invert", "edge"):
        body += _wire(7 + w, w + 27)
    return _Piece(w + 27, 21, height - 14, body)


def _join(signal: _Piece, action: _Piece) -> _Piece:
    """Сместить вход действия на высоту логического выхода предыдущей операции."""
    y = signal.out_y
    return _Piece(signal.width + action.width, max(signal.above, action.above - y),
                  max(signal.below, y + action.below),
                  signal.svg + _move(signal.width, y, action.svg), y + action.out_y)


def _path(node: Element, *, incoming: bool = False) -> _Piece:
    """Сгруппировать только смежные условия AND, сохраняя порядок вычислений.

    FP, NOT, таймер и арифметика потребляют весь уже собранный сигнал.
    Последующие контакты образуют новый AND с их выходом. Ветви fanout
    получают провод от общей шины как первый вход, без повторного чтения бита.
    """
    pending = [_Piece(23, 4, 4, _wire(0, 23))] if incoming else []
    nodes = node.children if node.kind == "series" else (node,)
    for position, part in enumerate(nodes):
        if part.kind == "contact":
            pending.append(_input(part))
        elif part.kind == "compare":
            pending.append(_box(part, fbd=True))
        elif part.kind == "parallel":
            pending.append(_gate("≥1", [_path(branch) for branch in part.children]))
        else:
            if part.kind == "fanout":
                action = _stack([_path(branch, incoming=True) for branch in part.children], "fanout")
            else:
                action = _action(part)
            if pending:
                # Один контакт перед выходом также имеет входной блок &, как в STEP 7.
                single = position == 1 and nodes[0].kind == "contact" and not incoming
                signal = _gate("&", pending, incoming) if len(pending) > 1 or single else pending[0]
                action = _join(signal, action)
            pending = [action]
    return _gate("&", pending, incoming) if len(pending) > 1 else pending[0]


def render_fbd(circuits: tuple[Element, ...], number: int) -> str:
    """Вернуть SVG непустой сети. Независимые цепи не имеют общих проводов."""
    rows = [_path(root) for root in circuits]
    width = max(r.width for r in rows) + 36
    height = 16
    body = ""
    for row in rows:
        body += _move(18, height + row.above, row.svg)
        height += row.above + row.below + 24
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" role="img" aria-label="FBD · сеть {number}">'
            f'{body}</svg>')
