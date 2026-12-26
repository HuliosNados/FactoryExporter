"""Conservative, read-only LAD topology proof of concept.

A *simple sequential rung* may be reconstructed only when FlgNet explicitly
contains an unambiguous Powerrail -> Contact(s) -> Coil chain through named
'in'/'out' pins, with each displayed operand bound through an IdentCon to
'operand'. Other networks retain the existing abstract graph and XML source.

No interpretation of arbitrary FBD signals or runtime logic is attempted.
"""
from __future__ import annotations


SAFE_CONTACTS = {'contact': '—| |—', 'ncontact': '—|/|—'}
SAFE_COILS = {'coil': '—( )—'}
MAX_RUNG_PARTS = 48


def analyze_lad_topology(network: dict) -> dict:
    """Recover one *fully evidenced linear LAD rung*, or return a refusal reason.

    This is intentionally strict. The caller may display an abstract FlgNet
    network or the original XML for anything more complex. No edge direction
    is inferred from connector sequence; only 'out' to 'in' pins qualify.
    """
    fallback = lambda reason: {'status': 'unverified', 'reason': reason, 'rungs': []}
    if str(network.get('language', '')).upper() not in ('LAD', 'KOP'):
        return fallback('Для этого языка реконструкция последовательной LAD-цепи не выполняется')
    nodes = network.get('nodes') or []
    wires = network.get('raw_wires') or []
    if not wires:
        return fallback('Нет исходных данных о выводах проводников Wire')
    if network.get('limited') or len(wires) != int(network.get('wire_count', len(wires))):
        return fallback('Сеть ограничена по размеру; полная топология не проверена')
    parts = {str(n['uid']): n for n in nodes if n.get('type') == 'Part'}
    access = {str(n['uid']): n for n in nodes if n.get('type') == 'Access'}
    if not parts or len(parts) > MAX_RUNG_PARTS:
        return fallback('Нет операций или превышен лимит безопасного просмотра')
    if any(str(n.get('name', '')).lower() not in SAFE_CONTACTS | SAFE_COILS for n in parts.values()):
        return fallback('Содержатся операции за пределами поддерживаемой последовательной LAD-цепи')
    if any(n.get('negated_pins') and str(n['name']).lower() == 'contact'
           and 'operand' in {str(s).lower() for s in n['negated_pins']} for n in parts.values()):
        # Underlying Part is Contact with Negated operand -- an NC contact.
        # The model normalizes this below, so this branch is allowed.
        pass

    inbound = {}
    outbound = {}
    power_starts = []
    bindings = {}
    seen_wires = set()
    unsupported_wires = []
    for wire in wires:
        uid = str(wire.get('wire_uid', ''))
        if uid and uid in seen_wires:
            return fallback('Повторяющиеся UId проводников')
        seen_wires.add(uid)
        ends = wire.get('endpoints') or []
        if any(end.get('kind') in ('Openbranch', 'OpenCon', 'OpenConnection') for end in ends):
            return fallback('В XML есть открытые или разветвлённые соединения')
        power = [e for e in ends if e.get('kind') == 'Powerrail']
        names = [e for e in ends if e.get('kind') == 'NameCon']
        identifiers = [e for e in ends if e.get('kind') == 'IdentCon']
        # Access.operand -> Part.operand: confirmed variable, not an electrical edge.
        if len(names) == 1 and len(identifiers) == 1 and not power and len(ends) == 2:
            e = names[0]
            dest, pin = str(e.get('uid')), str(e.get('pin', '')).lower()
            source = str(identifiers[0].get('uid'))
            if dest in parts and source in access and pin == 'operand':
                if dest in bindings:
                    return fallback('У одного элемента несколько операндов')
                bindings[dest] = access[source]['name']
                continue
            unsupported_wires.append(uid)
            continue
        # Powerrail -> Part.in is an explicit entry point.
        if power and len(power) == 1 and len(names) == 1 and not identifiers and len(ends) == 2:
            entry = names[0]
            if str(entry.get('uid')) in parts and str(entry.get('pin', '')).lower() == 'in':
                power_starts.append(str(entry['uid']))
                continue
            unsupported_wires.append(uid)
            continue
        # Part.out -> Part.in is directional by named pins, not XML item order.
        if len(names) == 2 and not power and not identifiers and len(ends) == 2:
            outputs = [e for e in names if str(e.get('pin', '')).lower() == 'out']
            inputs = [e for e in names if str(e.get('pin', '')).lower() == 'in']
            if len(outputs) == 1 and len(inputs) == 1:
                src = str(outputs[0].get('uid'))
                dst = str(inputs[0].get('uid'))
                if src in parts and dst in parts and src != dst:
                    if src in outbound or dst in inbound:
                        return fallback('Есть ветвление либо более одной связи на вывод')
                    outbound[src] = dst
                    inbound[dst] = src
                    continue
        unsupported_wires.append(uid)
    if unsupported_wires:
        return fallback('Есть соединения с неподдерживаемыми типами или именами выводов')
    if len(power_starts) != 1 or len(set(power_starts)) != 1:
        return fallback('Не подтверждено ровно одно начало цепи от Powerrail')
    start = power_starts[0]
    if start in inbound:
        return fallback('Начальный контакт имеет дополнительный вход')
    chain = []
    seen = set()
    here = start
    while True:
        if here in seen or here not in parts:
            return fallback('Цикл или незавершённая цепь')
        seen.add(here)
        node = parts[here]
        kind = str(node['name']).lower()
        terminal = kind in SAFE_COILS
        if kind in SAFE_CONTACTS and here not in outbound:
            return fallback('Контакт не имеет подтверждённого продолжения')
        if terminal and here in outbound:
            return fallback('За катушкой обнаружено дополнительное соединение')
        operand = bindings.get(here)
        if not operand:
            return fallback('Для контакта или катушки отсутствует явная привязка операнда')
        negative = kind == 'ncontact' or ('operand' in {
            str(p).lower() for p in node.get('negated_pins') or []})
        symbol = '—|/|—' if negative and not terminal else (SAFE_COILS.get(kind) or SAFE_CONTACTS[kind])
        chain.append({'uid': here, 'symbol': symbol, 'operand': operand,
                      'operation': str(node['name'])})
        if terminal:
            break
        here = outbound[here]
    if len(chain) < 2 or len(seen) != len(parts) or len(bindings) != len(parts):
        return fallback('Сеть содержит отдельные элементы или несколько цепей')
    return {'status': 'linear', 'reason': 'Одна последовательная цепь подтверждена выводами XML',
            'rungs': [{'elements': chain}], 'source': 'FlgNet: Powerrail/NameCon/IdentCon'}


def topology_text(network: dict) -> str:
    report = analyze_lad_topology(network)
    if report['status'] == 'linear':
        return '   →   '.join(f"{item['symbol']} {item['operand']}" for item in report['rungs'][0]['elements'])
    return 'Нельзя однозначно восстановить LAD: ' + report['reason']
