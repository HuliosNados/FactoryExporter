"""Синтетические проверки контракта, логики, диагностики и экранирования без файлов PLC."""

import unittest
from xml.etree import ElementTree

from factory_desktop.services.awl import Catalog, Status, parse_awl
from factory_desktop.ui.awl_fbd import render_fbd
from factory_desktop.ui.awl_lad import render_lad


def network(code):
    """Разобрать тело одной тестовой сети без заголовка блока."""
    return parse_awl("NETWORK\n" + code).networks[0]


class LogicTests(unittest.TestCase):
    """Проверяем порядок соединений и перенос операндов в SVG."""

    def test_series(self):
        net = network('AN "Limit"; A M 1.0; S #Latch;')
        self.assertEqual(net.status, Status.RESTORED)
        chain, = net.circuits
        self.assertEqual(chain.kind, "series")
        a, b, coil = chain.children
        self.assertEqual((a.kind, a.inverted, a.operands), ("contact", True, ('"Limit"',)))
        self.assertEqual((b.inverted, b.operands), (False, ("M 1.0",)))
        self.assertEqual((coil.kind, coil.opcode, coil.operands), ("coil", "S", ("#Latch",)))

    def test_parallel_then_common_contact(self):
        chain, = network("A(; ON #x; O #y; ); A #z; = Q 0.1;").circuits
        fork, common, out = chain.children
        self.assertEqual(fork.kind, "parallel")
        self.assertEqual([(n.inverted, n.operands[0]) for n in fork.children], [(True, "#x"), (False, "#y")])
        self.assertEqual((common.operands, out.opcode, out.operands), (("#z",), "=", ("Q 0.1",)))

    def test_bare_or_and_group(self):
        chain, = network("A #a; AN #b; O; A #c; A #d; O(; A #e; A #f; ); R #r;").circuits
        fork, out = chain.children
        self.assertEqual(fork.kind, "parallel")
        self.assertEqual([[p.operands[0] for p in path.children] for path in fork.children],
                         [["#a", "#b"], ["#c", "#d"], ["#e", "#f"]])
        self.assertEqual(out.opcode, "R")

    def test_local_bit_drives_ordered_outputs(self):
        net = network("A #run; = L 3.1; A L   3.1; A(; L #low; L #pv; <R; ); S #x;\n"
                      "A L 3.1; A(; L #high; L #pv; >=R; ); R #x;")
        source, fork = net.circuits[0].children
        self.assertEqual(source.operands, ("#run",))
        self.assertEqual((fork.kind, fork.operands), ("fanout", ("L 3.1",)))
        for branch, a, op, coil in zip(fork.children, ("#low", "#high"), ("<R", ">=R"), "SR", strict=True):
            compare, output = branch.children
            self.assertEqual((compare.kind, compare.opcode, compare.operands), ("compare", op, (a, "#pv")))
            self.assertEqual((output.opcode, output.operands), (coil, ("#x",)))

    def test_rewritten_local_stays_explicit(self):
        net = network("A #x; = L 2.0; A L 2.0; = L 2.0; A L 2.0; = #z;")
        self.assertEqual(len(net.circuits), 3)
        ElementTree.fromstring(render_lad(net.circuits, 1))

    def test_bld_is_not_a_general_noop(self):
        """Признаём BLD 102 только внутри проверенной формы с общим битом."""
        code = "A #x; = L 3.1; A L 3.1; BLD 102; = #a; A L 3.1; = #b;"
        self.assertEqual(network(code).circuits[0].children[-1].kind, "fanout")
        for bad in (code.replace("102", "103"), code.replace("BLD", "A #extra; BLD"),
                    "A #x; BLD 102; = #y;"):
            self.assertEqual(network(bad).status, Status.UNSUPPORTED)

    def test_timer_and_edge(self):
        code = "A #x; FP #mem; L S5T#2S; SD T 2; NOP 0; NOP 0; NOP 0; A T 2; = #out;"
        _, edge, timer, _ = network(code).circuits[0].children
        self.assertEqual((edge.kind, timer.kind, timer.operands), ("edge", "timer", ("T 2", "S5T#2S")))
        self.assertEqual(network(code.replace("A T 2", "A T 3")).status, Status.AMBIGUOUS)

    def test_reset_and_terminal_timer(self):
        off = network("A #x; L S5T#1S; SF T1; A #r; R T1; NOP 0; NOP 0; A T1; = #z;")
        self.assertEqual(off.circuits[0].children[1].operands, ("T1", "S5T#1S", "#r"))
        on = network("A #x; NOT; A #y; = #z; L S5T#5S; SD T2;")
        _, invert, _, outputs = on.circuits[0].children
        self.assertEqual((invert.kind, outputs.kind), ("invert", "fanout"))
        self.assertEqual([o.opcode for o in outputs.children], ["=", "SD"])

    def test_context_is_bounded(self):
        nets = parse_awl("NETWORK\nA #go; MCR(;\nNETWORK\nA #a; S #b;\n"
                         "NETWORK\n)MCR;\nNETWORK\nA #e; S #f;").networks
        self.assertIn("MCR", nets[1].diagnostics[0])
        self.assertFalse(nets[3].diagnostics)


class FunctionTests(unittest.TestCase):
    """Синтетические проверки общих для LAD и FBD конструкций STEP 7."""

    def test_gate_order_and_inversion(self):
        chain = network('A(; ON #bad; O #other; ); A #enable; S #alarm;')
        xml = ElementTree.fromstring(render_fbd(chain.circuits, 1))
        self.assertEqual([t.text for t in xml.findall('.//{*}text[@class="op"]')], ["≥1", "&", "S"])
        self.assertEqual(len(xml.findall('.//{*}circle[@class="negated"]')), 1)

    def test_nested_fanout(self):
        net = network("A #a; = L 6.0; A L 6.0; AN #b; S #x; = #y; A L 6.0; A #b; R #x;")
        _, fork = net.circuits[0].children
        upper, lower = fork.children
        self.assertEqual(upper.children[-1].kind, "fanout")
        self.assertEqual([c.opcode for c in upper.children[-1].children], ["S", "="])
        self.assertEqual(lower.children[-1].opcode, "R")
        ElementTree.fromstring(render_fbd(net.circuits, 1))

    def test_se_stops_before_new_circuit(self):
        net = network("A #in; L S5T#3S; SE T 7; NOP 0; NOP 0; NOP 0; NOP 0; A #a; = #b;")
        self.assertEqual(len(net.circuits), 2)
        self.assertIn("S_PEXT", render_fbd(net.circuits, 1))

    def test_guarded_operations_require_matching_label(self):
        for ops, op in (("L #a; T #b;", "MOVE"), ("L #a; L 1; +I; T #b;", "ADD_I")):
            src = "A #go; JNB skip; " + ops + " skip: NOP 0;"
            group, = network(src).circuits
            self.assertEqual(group.children[1].opcode, op)
            self.assertFalse(network(src.replace("skip:", "wrong:")).circuits)
            self.assertFalse(network(src.replace("NOP 0", "NOP 1")).circuits)

    def test_eno_requires_full_pattern(self):
        code = ("A(; A(; L #a; L #b; +I; T #sum; AN OV; SAVE; CLR; A BR; ); "
                "JNB nxt; L #a; L #b; -I; T #diff; AN OV; SAVE; CLR; nxt: A BR; ); "
                "A(; L #diff; L 0; <=I; ); JNB done; L 0; T #diff; done: NOP 0;")
        chain, = network(code).circuits
        self.assertEqual([el.opcode for el in chain.children], ["ADD_I", "SUB_I", "<=I", "MOVE"])
        self.assertFalse(network(code.replace("AN OV", "A OV")).circuits)

    def test_numeric_ports_are_separate_from_enable(self):
        """OUT справа от корпуса, входы слева. FBD передаёт ENO с нижнего порта."""
        circuits = network("A #ok; JNB done; L #x; L #y; +I; T #z; done: NOP 0;").circuits
        for render in (render_lad, render_fbd):
            root = ElementTree.fromstring(render(circuits, 1))
            pins = {p.get("data-value"): p for p in root.findall('.//{*}g[@class="data-port"]')}
            self.assertEqual(set(pins), {"#x", "#y", "#z"})
            enable = {t.text: int(t.get("y")) for t in root.findall(".//{*}text")
                      if t.text in ("EN", "ENO")}
            for name, group in pins.items():
                port, label = group.findall("{*}text")
                self.assertEqual(int(label.get("x")) > int(port.get("x")), name == "#z")
                self.assertNotEqual(int(port.get("y")), enable["ENO"])
            self.assertEqual(enable["EN"] == enable["ENO"], render is render_lad)

    def test_numeric_names_are_escaped_in_svg(self):
        """Кавычки и разметка в имени остаются обычными данными подсветки."""
        net = network('L "A&B<one>".x; T #v; NOP 0;')
        root = ElementTree.fromstring(render_fbd(net.circuits, 1))
        value = root.find('.//{*}g[@class="data-port"]').get("data-value")
        self.assertEqual(value, '"A&B<one>".x')

    def test_instance_call_and_binding(self):
        catalog = Catalog()
        catalog.add_source("FB8", 'FUNCTION_BLOCK "Test"\nVAR_INPUT\n  Flag : BOOL;\nEND_VAR\n'
                                 'VAR_OUTPUT\n  Out : INT;\nEND_VAR\nBEGIN\n')
        catalog.add_source("DB2", 'DATA_BLOCK "Example"\n"Test"\nBEGIN\n')
        code = ('NETWORK\nA #run; = L 9.1; BLD 103;\nCALL "Test", "Example" (\n'
                'Flag := L  9.1,\nOut := "Example".Out);\nNOP 0;')
        self.assertEqual(parse_awl(code).networks[0].status, Status.AMBIGUOUS)
        net = parse_awl(code, catalog=catalog).networks[0]
        call = net.circuits[0].call
        self.assertEqual((call.block_id, call.db_id), ("FB8", "DB2"))
        self.assertEqual([(p.direction, p.value) for p in call.pins], [("IN", "#run"), ("OUT", '"Example".Out')])
        self.assertEqual(net.calls[0].pins[0].value, "L  9.1")
        for bad in (code.replace("103", "102"), code.replace("L  9.1", "L  8.0")):
            self.assertFalse(parse_awl(bad, catalog=catalog).networks[0].circuits)

    def test_pointer_and_direct_number(self):
        catalog = Catalog()
        catalog.add_source("FC20", 'FUNCTION "Copy" : VOID\nVAR_INPUT\nFrom : ANY;\nEND_VAR\n'
                                   'VAR_OUTPUT\nTo : INT;\nEND_VAR\nBEGIN\n')
        src = 'NETWORK\nCALL FC 20 (\nFrom := P#DB1.DBX 4.0 WORD 2,\nTo := "x,y".Dest\n); NOP 0;'
        call = parse_awl(src, catalog=catalog).networks[0].circuits[0].call
        self.assertEqual([p.value for p in call.pins], ["P#DB1.DBX 4.0 WORD 2", '"x,y".Dest'])
        self.assertEqual(call.pins[-1].direction, "OUT")

    def test_jump_skips_call_when_rlo_true(self):
        for op, value in [("A", "0"), ("AN", "1")]:
            net = network(f'// CALL FC 9;\n{op} #test; JC end; CALL FC 2; end: NOP 0;')
            self.assertFalse(net.circuits)
            call, = net.calls
            self.assertIn("#test = " + value, call.guard)
            self.assertEqual(call.block_id, "FC2")
        self.assertIn("Пропуск", network("JU fin; CALL FC 2; fin: NOP 0;").calls[0].guard)
        self.assertEqual(network("UC FC 3;").circuits[0].call.opcode, "UC")

    def test_comment_lookup_uses_db_name(self):
        catalog = Catalog()
        catalog.add_source("DB6", 'DATA_BLOCK "T"\nSTRUCT\n  DB5_X : BOOL; // <tag>\nEND_STRUCT;\nBEGIN\n')
        block = parse_awl('NETWORK\nA "T".DB5_X; = #x;', catalog=catalog)
        self.assertEqual(block.networks[0].symbols, (('"T".DB5_X', 'DB6 · <tag>'),))


class ContractTests(unittest.TestCase):
    """Сохранность входа и отказ всей сети при недостатке информации."""

    def test_boundaries_and_comments(self):
        first = 'NETWORK\r\nTITLE =Тест\r\n// NETWORK\r\nA "a;//b"; = #y; // O #z;\r\n\r\n'
        second = "NETWORK\nTITLE =\nA #a\n= #b\n"
        block = parse_awl("FUNCTION FC 1 : VOID\r\nBEGIN\r\n" + first + second + "END_FUNCTION")
        self.assertEqual([(n.number, n.start_line, n.end_line, n.awl) for n in block.networks],
                         [(1, 3, 7, first), (2, 8, 11, second)])
        self.assertEqual(block.networks[0].title, "Тест")
        self.assertEqual(block.networks[0].instructions[0].operand, '"a;//b"')
        self.assertEqual(block.networks[1].instructions[-1].line, 11)

    def test_failure_is_local_but_discards_partial_output(self):
        model = parse_awl("NETWORK\nA #x; = #y;\nA(; X #bad; ); S #z;\nNETWORK\nO #q; = #y;")
        fail, ok = model.networks
        self.assertEqual((fail.status, fail.circuits, ok.status), (Status.UNSUPPORTED, (), Status.RESTORED))
        self.assertIn("X (стр. 3)", fail.diagnostics[0])

    def test_missing_data(self):
        """Отсутствие кода оставляем гипотезой о разделителе, без фиктивной схемы."""
        for code in ("// пусто", "A #a;", "A(; AN #x; = #q;", "A #x; O; = #q;", "= #y;", "A; = #y;"):
            with self.subTest(code=code):
                net = network(code)
                self.assertEqual((net.status, net.circuits), (Status.AMBIGUOUS, ()))
                self.assertTrue(net.diagnostics)

    def test_call_parameters_are_not_instructions(self):
        """Семантика CALL неизвестна даже при полностью прочитанном списке параметров."""
        net = network('CALL "X" (\n Input := #a,\n Output := #b);\nL #b; T #c;')
        self.assertEqual(net.status, Status.UNSUPPORTED)
        self.assertEqual([i.opcode for i in net.instructions], ["CALL", "L", "T"])

    def test_one_block_required(self):
        for text in ("", "BEGIN\nEND_FUNCTION", "NETWORK\nEND_FUNCTION\nNETWORK\n"):
            with self.assertRaises(ValueError):
                parse_awl(text)

    def test_escape_all_awl_fields(self):
        block = parse_awl('TITLE =</title><script>bad()</script>\nNETWORK\nTITLE =<img onerror=x>\n'
                          'A "<svg>&"; = #ok;\nNETWORK\n<iframe> #bad;')
        ElementTree.fromstring(render_lad(block.networks[0].circuits, 1))
