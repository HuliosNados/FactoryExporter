"""Неизменяемая модель AWL и соединений LAD. Координаты задаёт потребитель."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Literal


class Status(str, Enum):
    """Результат для всей сети. Только RESTORED разрешает показывать графику."""

    RESTORED = "restored"
    UNSUPPORTED = "unsupported"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True, slots=True)
class Instruction:
    """Инструкция с номером строки от 1, мнемоникой верхнего регистра и аргументом."""

    line: int
    opcode: str
    operand: str = ""
    label: str = ""


@dataclass(frozen=True, slots=True)
class Pin:
    """Формальный параметр и фактический операнд. '?' означает неизвестную сторону."""

    name: str
    value: str
    direction: str = "?"


@dataclass(frozen=True, slots=True)
class Call:
    """Вызов с символическими именами, доступными номерами блоков и параметрами.

    guard поясняет только проверенный локальный пропуск вызова по JC/JU.
    В перечне сети остаются исходные присваивания, на схеме раскрываются BLD 103.
    """

    line: int
    opcode: str
    target: str
    instance: str = ""
    block_id: str = ""
    db_id: str = ""
    pins: tuple[Pin, ...] = ()
    guard: str = ""


@dataclass(frozen=True, slots=True)
class Element:
    """Элемент цепи или соединение дочерних цепей в исходном порядке.

    series соединяет выход с очередным входом, parallel имеет общие вход
    и выход, fanout имеет только общий вход и независимые выходы сверху вниз.
    opcode хранит исходную операцию листа, line указывает на неё в блоке.
    operands содержит адрес, пару IN1/IN2 для compare или таймер, TV и
    необязательный R для timer. У fanout может быть адрес общей записи в L.
    """

    kind: Literal["series", "parallel", "fanout", "contact", "coil", "compare",
                  "edge", "invert", "timer", "mcr", "operation", "call"]
    opcode: str = ""
    operands: tuple[str, ...] = ()
    line: int = 0
    children: tuple[Element, ...] = ()
    call: Call | None = None

    @property
    def inverted(self) -> bool:
        """Признак инверсии самого контакта. NOT является отдельным элементом."""
        return self.opcode in ("AN", "ON")


@dataclass(frozen=True, slots=True)
class Network:
    """Одна NETWORK, включая исходник и обе границы в строках от 1.

    circuits хранит независимые цепи в порядке AWL. При отказе оно пустое,
    diagnostics содержит причину. Для восстановленной сети там пояснения.
    """

    number: int
    title: str
    start_line: int
    end_line: int
    awl: str
    instructions: tuple[Instruction, ...]
    status: Status
    diagnostics: tuple[str, ...]
    circuits: tuple[Element, ...] = ()
    calls: tuple[Call, ...] = ()
    symbols: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class BlockModel:
    """Объявление блока, его TITLE и все сети, включая пустые разделители."""

    declaration: str
    title: str
    networks: tuple[Network, ...]
