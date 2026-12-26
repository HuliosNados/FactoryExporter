import unittest
from factory_desktop.ui.hardware_presentation import hardware_projection, hardware_summary


def node(kind,name,children=()):
    return dict(kind=kind,id=name,name=name,children=list(children),preview={'fields':[('Идентификатор',name)]})

class HardwarePresentationTests(unittest.TestCase):
    def test_station_cards_are_actual_stations_not_inferred_devices(self):
        nested=node('module','DP interface')
        cpu=node('controller','CPU 317-2 PN/DP',[nested]);io=node('module','DI32xDC24V')
        rack=node('rack','UR',[cpu,io]);a=node('station','CPU 317 PN/DP',[rack]);b=node('station','CPU-F IM SAFETY Ground')
        unmatched=node('hardware','Без подтверждённой привязки',[node('module','Unknown')])
        preview,children=hardware_projection(node('hardware','Hardware'),[a,b,unmatched],{})
        self.assertEqual(children,[a,b,unmatched]);cards=preview['hardware_stations'];self.assertEqual(len(cards),2)
        self.assertEqual((cards[0]['models'],cards[0]['racks'],cards[0]['modules']),(['CPU 317-2 PN/DP'],1,2));self.assertEqual(cards[1]['models'],[])
        station_preview,tree_children=hardware_projection(a,a['children'],a['preview']);self.assertEqual(tree_children,[]);self.assertIs(station_preview['racks'][0]['children'][0]['children'][0],nested)
        self.assertNotIn('racks',a['preview']);self.assertEqual(len(a['children']),1)
    def test_non_hardware_tree_untouched(self):
        mod=node('module','CP');controller=node('controller','PLC',[mod]);self.assertEqual(hardware_projection(controller,[mod],{}),({},[mod]))
    def test_general_rack_and_unmounted_nodes_preserved(self):
        rack=node('rack','R',[node('module','PS307')]);unassigned=node('device','G120')
        preview,children=hardware_projection(node('station','Station'),[rack,unassigned],{})
        self.assertEqual(preview['racks'],[rack]);self.assertEqual(children,[unassigned]);self.assertEqual(hardware_summary([unassigned]),[])
