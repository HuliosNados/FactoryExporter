import unittest
from factory_desktop.ui.module_visual import module_visual

class ModuleVisualTests(unittest.TestCase):
    def node(self,name,fields=()):return {'name':name,'preview':{'fields':fields}}
    def test_explicit_input_output_counts(self):
        for name,expected in [('DI32xDC24V',('DI',32)),('16 DI DC24V',('DI',16)),('DO32xDC24V/0.5A',('DO',32)),('AI4',('AI',4)),('AO 8',('AO',8))]:
            with self.subTest(name=name):self.assertEqual(module_visual(self.node(name)).channels,(expected,))
    def test_combined_io(self):self.assertEqual(module_visual(self.node('DI8/DO8')).channels,(('DI',8),('DO',8)))
    def test_voltage_not_count(self):self.assertEqual(module_visual(self.node('DI DC24V')).channels,(('DI',None),))
    def test_spaced_voltage_not_count(self):self.assertEqual(module_visual(self.node('DI 24 V')).channels,(('DI',None),))
    def test_conflicting_designations(self):self.assertEqual(module_visual(self.node('DI32/DI16',[('ChannelCount','16')])).channels,(('DI',None),))
    def test_article_not_count(self):self.assertEqual(module_visual(self.node('Unknown 6ES7321',[('Артикул','6ES7321')])).kind,'unknown')
    def test_explicit_field(self):self.assertEqual(module_visual(self.node('DI',[('ChannelCount','16')])).channels,(('DI',16),))
    def test_conflicting_count(self):self.assertEqual(module_visual(self.node('DI32',[('ChannelCount','16')])).channels,(('DI',None),))
    def test_power(self):self.assertEqual(module_visual(self.node('PM-E DC24V')).kind,'power')
    def test_cpu_interfaces(self):
        result=module_visual(self.node('IM154-8F PN/DP CPU'))
        self.assertEqual(result.kind,'cpu');self.assertEqual(result.interfaces,('PN / Ethernet','DP / PROFIBUS'))
    def test_network_not_invented(self):
        result=module_visual(self.node('CP343-1'));self.assertEqual(result.kind,'network');self.assertFalse(result.interfaces)
    def test_explicit_network(self):self.assertEqual(module_visual(self.node('CP Ethernet')).interfaces,('PN / Ethernet',))
    def test_no_data(self):self.assertEqual(module_visual({}).kind,'unknown')

class FailSafeModuleVisualTests(unittest.TestCase):
    def node(self,name='',fields=()):return {'name':name,'preview':{'fields':fields}}
    def test_s7_1200_fail_safe_di_and_dq(self):
        di=module_visual(self.node('SM 1226 F-DI 16 x 24V DC'))
        dq=module_visual(self.node('SM 1226 F-DQ 4 x 24V DC'))
        self.assertTrue(di.safety);self.assertEqual(di.channels,(('DI',16),));self.assertEqual(di.label,'F-DI')
        self.assertTrue(dq.safety);self.assertEqual(dq.channels,(('DO',4),));self.assertEqual(dq.label,'F-DO')
    def test_et200sp_from_exact_order_number(self):
        for order,kind,n in [
            ('6ES7 136-6BA01-0CA0','DI',8),('6ES7 136-6DC00-0CA0','DO',8),
            ('6ES7 226-6BA32-0XB0','DI',16),('6ES7 226-6DA32-0XB0','DO',4),
        ]:
            with self.subTest(order=order):
                v=module_visual(self.node('Unknown',[('Артикул',order)]))
                self.assertTrue(v.safety);self.assertEqual(v.channels,((kind,n),))
                self.assertEqual(v.safety_evidence,'Каталожный артикул Siemens')
    def test_safety_family_and_f_cpu(self):
        self.assertTrue(module_visual(self.node('SM 326; DI 24 x DC 24V')).safety)
        self.assertTrue(module_visual(self.node('CPU 1516F-3 PN/DP')).safety)
        self.assertTrue(module_visual(self.node('IM154-8F PN/DP CPU')).safety)
    def test_f_relay_and_f_power(self):
        v=module_visual(self.node('SM 1226 F-RQ 2 x Relay'))
        self.assertTrue(v.safety);self.assertEqual(v.kind,'relay');self.assertEqual(v.channels,(('RQ',2),))
        v=module_visual(self.node('F-PM-E 24VDC/8A PPM ST'))
        self.assertTrue(v.safety);self.assertEqual(v.kind,'power')
    def test_do_not_color_by_arbitrary_f_in_name(self):
        for name in ('PROFIBUS CP 341','IM 365','CPU 317 PN/DP','DI32xDC24V','F160411_','FAN 24V'):
            with self.subTest(name=name):self.assertFalse(module_visual(self.node(name)).safety)
    def test_voltage_is_not_a_channel_number_for_f_io(self):
        self.assertEqual(module_visual(self.node('F-DI DC24V')).channels,(('DI',None),))
        self.assertEqual(module_visual(self.node('F-DQ DC24V')).channels,(('DO',None),))
    def test_no_automatic_safety_from_profisafe_transport(self):
        self.assertFalse(module_visual(self.node('CP Ethernet',[('Protocol','PROFIsafe')])).safety)
