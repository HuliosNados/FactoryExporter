"""Структурное восстановление LAD для ограниченного набора идиом STEP 7.

Моделируются связи графики, без вычисления RLO, ACCU и состояния таймеров.
Нераспознанный хвост отменяет всю схему, включая уже разобранные выходы.
"""

from __future__ import annotations

import re

from .model import Element, Instruction, Status

_CONTACTS = {"A", "AN", "O", "ON"}
_COILS = {"=", "S", "R"}
_COMPARE = {relation + kind for relation in ("==", "<>", "<", ">", "<=", ">=") for kind in "IDR"}
_KNOWN = _CONTACTS | _COILS | _COMPARE | {
    "A(", "O(", ")", "L", "FP", "NOT", "SD", "SF", "SE", "NOP", "BLD", "MCRA", "MCR(", ")MCR",
    "T", "JNB", "+I", "-I", "+D", "SAVE", "CLR",
}
_LOCAL = re.compile(r"L\s*\d+\.[0-7]", re.I)
# Различаем имя и прямой адрес, но не выводим тип из имени символа.
_OPERAND = re.compile(
    r'(?:"(?:[^"]|"")+"|#?[\w$]+)(?:\.(?:"(?:[^"]|"")+"|[\w$]+))*'
    r'|(?:[IQML]|(?:DB\d+\.)?DBX)\s*\d+\.[0-7]'
    r'|(?:(?:DB\d+\.)?DB[BWD]|[IQML][BWD]|T|C)\s*\d+'
    r'|(?:L#)?[+-]?\d+(?:\.\d+)?(?:E[+-]?\d+)?', re.I,
)


class _Problem(Exception):
    """Локальный отказ с категорией и пояснением для вызывающего интерфейса."""

    def __init__(self, inst: Instruction, reason: str, status: Status = Status.AMBIGUOUS):
        super().__init__(f"Строка {inst.line} · {reason}")
        self.status = status


def _group(kind: str, nodes: list[Element]) -> Element:
    """Свернуть одно звено, для остальных сохранить порядок и тип соединения."""
    if len(nodes) == 1:
        return nodes[0]
    if kind == "parallel":
        # У вложенных альтернатив совпадают обе шины, лишнее раздвоение
        # и слияние затрудняет чтение. Границы series и fanout сохраняем.
        nodes = [part for n in nodes for part in (n.children if n.kind == kind else (n,))]
    return Element(kind, children=tuple(nodes))


def _parts(node: Element) -> tuple[Element, ...]:
    """Вернуть последовательные участки, не раскрывая параллельные ветви."""
    return node.children if node.kind == "series" else (node,)


def _series(*nodes: Element) -> Element:
    """Соединить участки без дополнительных узлов между соседними контактами."""
    return _group("series", [part for node in nodes for part in _parts(node)])


def _operand(inst: Instruction) -> str:
    """Проверить наличие одного операнда и оставить написание AWL без изменений."""
    if not inst.operand:
        raise _Problem(inst, f"У {inst.opcode} отсутствует операнд.")
    if not _OPERAND.fullmatch(inst.operand):
        raise _Problem(inst, f"Не разобран операнд {inst.operand} у {inst.opcode}.", Status.UNSUPPORTED)
    return inst.operand


def _address(value: str) -> str:
    """Для сравнения прямых адресов L/T игнорировать выравнивание пробелами."""
    if _LOCAL.fullmatch(value) or re.fullmatch(r"T\s*\d+", value, re.I):
        return "".join(value.upper().split())
    return value


def _fanout(circuits: list[Element]) -> Element | None:
    """Найти запись в L x.y и не менее двух ветвей, читающих этот же бит.

    При иных чтениях, перезаписи или отсутствии общего начала сохраняются
    отдельные цепи. Сама запись остаётся в модели на узле разветвления.
    """
    if len(circuits) < 3:
        return None
    *prefix, store = _parts(circuits[0])
    if not prefix or store.opcode != "=" or not _LOCAL.fullmatch(store.operands[0]):
        return None
    address = _address(store.operands[0])
    outputs = []
    for circuit in circuits[1:]:
        read, *rest = _parts(circuit)
        if not rest or read.opcode != "A" or _address(read.operands[0]) != address:
            return None
        outputs.append(_group("series", rest))
    return _series(*prefix, Element("fanout", "=", store.operands, store.line, tuple(outputs)))


class _Parser:
    """Последовательный разбор одной сети с локальным курсором и без состояния PLC."""

    def __init__(self, code: tuple[Instruction, ...]):
        self.code = code
        self.pos = 0

    @property
    def current(self) -> Instruction:
        """В конце сети дать ошибке номер последней инструкции."""
        return self.code[self.pos] if self.pos < len(self.code) else Instruction(self.code[-1].line, "")

    def take(self, label: str = "") -> Instruction:
        """Принять только ожидаемую метку. Произвольный вход в цепь не допускается."""
        inst = self.current
        if not inst.opcode:
            raise _Problem(inst, "Неожиданный конец цепи.")
        if inst.label != label:
            raise _Problem(inst, f"Не подтверждена цель перехода {label or inst.label}.", Status.UNSUPPORTED)
        self.pos += 1
        return inst

    def matches(self, *ops: str) -> bool:
        """Сравнить ближайшие мнемоники без изменения позиции."""
        return tuple(i.opcode for i in self.code[self.pos:self.pos + len(ops)]) == ops

    def comparison(self) -> Element:
        """Разобрать только две смежные загрузки, первая задаёт IN1, вторая IN2."""
        first, second = self.take(), self.take()
        op = self.take()
        if op.opcode not in _COMPARE or op.operand:
            raise _Problem(op, "После двух L ожидается сравнение I, D или R.", Status.UNSUPPORTED)
        return Element("compare", op.opcode, (_operand(first), _operand(second)), op.line)

    def operation(self, *, guarded: bool, chained: bool) -> Element:
        """Распознать MOVE или целочисленный блок с известными границами EN/ENO.

        JNB должен обойти ровно одну операцию до своего NOP 0 или A BR.
        Для арифметики внутри группы проверяем полный перенос результата
        без переполнения в BR. Одного совпадения номеров меток недостаточно.
        """
        label = ""
        if guarded:
            jump = self.take()
            label = jump.operand
            if not re.fullmatch(r"\w+", label) or sum(i.label == label for i in self.code) != 1:
                raise _Problem(jump, "Нет однозначной цели JNB.")
        if not self.matches("L", "T") and not self.matches("L", "L"):
            raise _Problem(self.current, "После JNB нет известного блока.", Status.UNSUPPORTED)
        first = self.take()
        args = [_operand(first)]
        op = "MOVE"
        if self.current.opcode == "L":
            args.append(_operand(self.take()))
            arithmetic = self.take()
            op = {"+I": "ADD_I", "-I": "SUB_I", "+D": "ADD_DI"}.get(arithmetic.opcode)
            if not op or arithmetic.operand:
                raise _Problem(arithmetic, "Неизвестный арифметический блок.", Status.UNSUPPORTED)
        store = self.take()
        if store.opcode != "T" or (chained and op == "MOVE"):
            raise _Problem(store, "Не распознана запись OUT.", Status.UNSUPPORTED)
        args.append(_operand(store))
        if chained:
            for expected in (("AN", "OV"), ("SAVE", ""), ("CLR", "")):
                step = self.take()
                if (step.opcode, step.operand.upper()) != expected:
                    raise _Problem(step, "Не подтверждена передача ENO через BR.", Status.UNSUPPORTED)
        end = self.take(label)
        if (end.opcode, end.operand.upper()) != (("A", "BR") if chained else ("NOP", "0")):
            raise _Problem(end, "Неизвестное завершение арифметики или MOVE.", Status.UNSUPPORTED)
        return Element("operation", op, tuple(args), first.line)

    def timer(self, terminal: bool = False) -> Element:
        """Сопоставить S5T с SD/SF/SE, контролируя сброс, заглушки и чтение того же Q.

        У одиночной катушки SD после присваивания нет NOP и чтения Q.
        В блочной форме SD/SE без потребителя Q используется четыре NOP 0.
        """
        tv, op = self.take(), self.take()
        if not re.fullmatch(r"S5T#(?:\d+(?:MS|H|M|S))+", tv.operand, re.I):
            raise _Problem(tv, "Для таймера ожидается литерал S5T.", Status.UNSUPPORTED)
        name = _operand(op)
        if terminal:
            return Element("coil", "SD", (name, tv.operand), op.line)
        pins = (name, tv.operand)
        if op.opcode == "SF":
            if not self.matches("A", "R"):
                raise _Problem(op, "Не распознан вход R у SF.", Status.UNSUPPORTED)
            reset, target = self.take(), self.take()
            if _address(_operand(target)) != _address(name):
                raise _Problem(target, "Вход R относится к другому таймеру.")
            pins += (_operand(reset),)
        for _ in range(2 if op.opcode == "SF" else 3):
            nop = self.take()
            if nop.opcode != "NOP" or nop.operand != "0":
                raise _Problem(nop, "Не подтверждена структура выводов таймера.", Status.UNSUPPORTED)
        q = self.take()
        unused = op.opcode in {"SD", "SE"} and q.opcode == "NOP" and q.operand == "0"
        if not unused and (q.opcode != "A" or _address(q.operand) != _address(name)):
            raise _Problem(q, f"Не подтверждено чтение выхода Q таймера {name}.")
        return Element("timer", op.opcode, pins, op.line)

    def expression(self, depth: int = 0) -> Element:
        """Собрать условие до выхода или закрывающей скобки.

        O без операнда отделяет целые последовательные пути. O с операндом
        и O( присоединяют альтернативу к текущему результату. NOT и FP
        остаются именно в той точке пути, где встретилась инструкция.
        """
        if depth > 64:
            raise _Problem(self.current, "Слишком глубокая вложенность.", Status.UNSUPPORTED)
        paths = []
        term = None
        while self.current.opcode not in _COILS | {"", ")", "MCR(", "BLD"}:
            inst = self.current
            op = inst.opcode
            if op == "JNB" and not depth:
                break
            if op == "O" and not inst.operand:
                if term is None:
                    raise _Problem(inst, "У O отсутствует левая ветвь.")
                paths.append(term)
                term = None
                self.take()
                continue
            if op in _CONTACTS:
                node = Element("contact", op, (_operand(self.take()),), inst.line)
            elif op in ("A(", "O(") and not inst.operand:
                self.take()
                node = self.expression(depth + 1)
                if self.current.opcode != ")" or self.current.operand:
                    raise _Problem(inst, f"Нет парной скобки для {op}.")
                self.take()
            elif op == "JNB" and term and depth:
                node = self.operation(guarded=True, chained=True)
            elif (depth and term is None and self.matches("L", "L")
                  and self.pos + 2 < len(self.code) and self.code[self.pos + 2].opcode in {"+I", "-I", "+D"}):
                node = self.operation(guarded=False, chained=True)
            elif op == "L" and self.matches("L", "L") and term is None:
                node = self.comparison()
            elif op == "L" and term and any(self.matches("L", mode) for mode in ("SD", "SF", "SE")):
                node = self.timer()
            elif op == "FP" and term:
                node = Element("edge", op, (_operand(self.take()),), inst.line)
            elif op == "NOT" and term and not inst.operand:
                node = Element("invert", op, line=self.take().line)
            else:
                raise _Problem(inst, f"Не распознано применение {op}.", Status.UNSUPPORTED)
            if term is None:
                term = node
            elif op.startswith("O"):
                term = _group("parallel", [term, node])
            else:
                term = _series(term, node)
            if node.kind == "timer" and self.code[self.pos - 1].opcode == "NOP":
                break
        if term is None:
            raise _Problem(self.current, "Нет условия для ветви или выхода.")
        return _group("parallel", paths + [term])

    def circuit(self) -> Element:
        """Прочитать цепь с конечным выходом, включая проверенные формы MCR/SD."""
        if self.matches("L", "T"):
            if not self.matches("L", "T", "NOP"):
                raise _Problem(self.current, "Передача L/T вне формы MOVE с NOP 0.", Status.UNSUPPORTED)
            return self.operation(guarded=False, chained=False)
        condition = self.expression()
        if _parts(condition)[-1].kind == "timer" and self.code[self.pos - 1].opcode == "NOP":
            return condition
        if self.current.opcode == "JNB":
            return _series(condition, self.operation(guarded=True, chained=False))
        if not self.current.opcode:
            raise _Problem(self.current, "У цепи нет выхода.")
        if self.current.opcode == "BLD":
            mark = self.take()
            if (mark.operand != "102" or self.current.opcode not in _COILS
                    or condition.opcode != "A" or not _LOCAL.fullmatch(condition.operands[0])):
                raise _Problem(mark, "Неизвестный шаблон BLD.", Status.UNSUPPORTED)
        out = self.take()
        if out.opcode == "MCR(" and not out.operand and not self.current.opcode:
            return _series(condition, Element("mcr", out.opcode, line=out.line))
        if out.opcode not in _COILS:
            raise _Problem(out, f"Вместо выхода встретилась {out.opcode}.")
        output = Element("coil", out.opcode, (_operand(out),), out.line)
        if self.current.opcode == "=":
            # Две катушки используют один результат. Второе присваивание
            # подключено к тому же входу, а не к сохранённому значению S/R.
            second = self.take()
            output = Element("fanout", children=(output, Element("coil", "=", (_operand(second),), second.line)))
        if out.opcode == "=" and self.matches("L", "SD") and self.pos + 2 == len(self.code):
            output = Element("fanout", children=(output, self.timer(terminal=True)))
        return _series(condition, output)


def restore(code: tuple[Instruction, ...]) -> tuple[Status, tuple[str, ...], tuple[Element, ...]]:
    """Проверить всю сеть, вернуть статус, пояснения и только полные цепи."""
    if not code:
        return Status.AMBIGUOUS, ("Нет инструкций. Возможна пустая сеть или разделитель.",), ()
    unknown = {}
    for inst in code:
        if inst.opcode not in _KNOWN:
            unknown.setdefault(inst.opcode, inst.line)
        if inst.label and inst.opcode not in {"NOP", "A"}:
            unknown.setdefault("метка", inst.line)
    if unknown:
        reasons = ", ".join(f"{op} (стр. {line})" for op, line in unknown.items())
        return Status.UNSUPPORTED, (f"Схема не построена. Вне распознанных шаблонов — {reasons}.",), ()
    if len(code) == 1 and code[0].opcode in {"MCRA", ")MCR"} and not code[0].operand:
        return Status.RESTORED, (), (Element("mcr", code[0].opcode, line=code[0].line),)

    parser = _Parser(code)
    circuits = []
    try:
        while parser.current.opcode:
            circuits.append(parser.circuit())
        fork = _fanout(circuits)
        if fork:
            # Исключить дополнительные обращения к общему биту вне точного шаблона.
            addr = _address(fork.children[-1].operands[0])
            if sum(_address(i.operand) == addr for i in code) != len(circuits):
                fork = None
        for inst in code:
            if inst.opcode == "BLD" and not fork:
                raise _Problem(inst, "BLD вне распознанного разветвления.", Status.UNSUPPORTED)
        if fork:
            bit = " ".join(fork.children[-1].operands[0].split())
            return Status.RESTORED, (f"Общий сигнал через {bit}. Ветви в порядке AWL.",), (fork,)
        return Status.RESTORED, (), tuple(circuits)
    except _Problem as problem:
        return problem.status, (str(problem),), ()
