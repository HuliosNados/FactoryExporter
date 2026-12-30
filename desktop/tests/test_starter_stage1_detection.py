"""Stage 1 synthetic tests for offline STARTER detection, hardware metadata and UI.

All fixtures are generated inside temporary directories using purely synthetic
names and identifiers so no real engineering project or Siemens installation is
required.
"""
import hashlib
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import qt_cleanup
from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QApplication, QDialog

from coordinator import classic_legacy
from coordinator import classic_project_kind
from coordinator.adapters.classic_legacy import LegacyClassicAdapter
from coordinator.classic_hardware import (
    OBJECT_FIELDS,
    catalog_order_numbers,
    export_classic_hardware,
)
from factory_desktop.services.classic_catalog import build_catalog
from coordinator.classic_project_kind import (
    STARTER_DEVICE_OBJTYP,
    STARTER_DO_OBJTYP,
    STARTER_PN_IFACE_OBJTYP,
    STARTER_PROFISAFE_OBJTYP,
    inspect_classic_project,
    is_embedded_u7_mcp,
    is_starter_legacy_mcp,
    is_wincc_mcp,
)
from factory_desktop.services.project_browser import (
    STARTER_LEGACY_MCP_BLOCKER,
    STARTER_STAGE1_BLOCKER,
    classify,
    scan_projects,
)
from factory_desktop.ui import motion
from factory_desktop.ui.projects import _abbreviate_issue, project_environments, project_rows
from factory_desktop.ui.window import MainWindow

_JET_DB_HEADER = b'\x00\x01\x00\x00Standard Jet DB\x00' + b'\x00' * 16
_WINCC_OLE2_HEADER = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\x00' * 24


def _write_dbf(path, columns, records, *, width=36, language_driver=0x03):
    """Write a minimal valid dBASE III table compatible with ``_active_rows``."""
    data = bytearray(32)
    data[0] = 3
    data[29] = language_driver
    struct.pack_into(
        '<IHH', data, 4, len(records), 33 + len(columns) * 32, 1 + width * len(columns)
    )
    for column in columns:
        field = bytearray(32)
        field[:len(column)] = column.encode('ascii')
        field[11] = ord('C')
        field[16] = width
        data.extend(field)
    data.append(13)
    for flag, values in records:
        data.extend(flag.encode('ascii'))
        for value in values:
            encoded = str(value).encode('cp1252')[:width]
            data.extend(encoded.ljust(width, b' '))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _create_plc_station_and_blocks(project_dir, *, station_name='PLC_Station_01', blocks=3):
    """Populate synthetic STEP 7 station and offline block tables."""
    (project_dir / 'Global').mkdir(parents=True, exist_ok=True)
    _write_dbf(
        project_dir / 'hOmSave7/s7hstatx/HOBJECT1.DBF',
        OBJECT_FIELDS,
        [(' ', (1, 1314969, 0, 0, station_name, '', 0, 0, 0))],
    )
    block_rows = [(' ', (f'OB{idx}',)) for idx in range(1, blocks + 1)]
    block_rows.append(('*', ('DELETED',)))
    _write_dbf(
        project_dir / 'ombstx/offline/00000001/BAUSTEIN.DBF',
        ('BLKNAME',),
        block_rows,
    )


def _create_starter_database(project_dir, *, drive_name='DriveCabinet_01', version='470'):
    """Populate synthetic STARTER ``u7/``, ``pvr/``, and ``hOmSave7/u7tdevcx`` files."""
    u7_mcp = project_dir / 'u7/Project.mcp'
    u7_mcp.parent.mkdir(parents=True, exist_ok=True)
    u7_mcp.write_bytes(b'STARTER_MCP_HEADER')
    _write_dbf(
        project_dir / 'pvr/UMCPROJ.DBF',
        ('ID', 'HWTYPE'),
        [(' ', (1, 'SIMOTION MCP'))],
    )
    _write_dbf(
        project_dir / 'pvr/S7RESOFF.DBF',
        ('DRIVENAME', 'DRIVETYPE', 'DRIVEVERS', 'DRIVEPZD'),
        [
            (' ', (drive_name, 'S323', version, '6/6')),
            ('*', ('DeletedDrive', 'S323', '460', '2/2')),
        ],
    )
    _write_dbf(
        project_dir / 'hOmSave7/u7tdevcx/HOBJECT1.DBF',
        OBJECT_FIELDS,
        [
            (' ', (10, STARTER_DEVICE_OBJTYP, 2, 1316787, drive_name, '', 0, 0, 0)),
            (' ', (11, STARTER_PN_IFACE_OBJTYP, 10, STARTER_DEVICE_OBJTYP, 'PN_Interface', '', 0, 0, 0)),
            (' ', (12, STARTER_DO_OBJTYP, 10, STARTER_DEVICE_OBJTYP, 'Control_Unit', '', 0, 0, 0)),
            (' ', (13, STARTER_DO_OBJTYP, 10, STARTER_DEVICE_OBJTYP, 'Axis_01', '', 0, 0, 0)),
            (' ', (14, STARTER_DO_OBJTYP, 10, STARTER_DEVICE_OBJTYP, 'Axis_02', '', 0, 0, 0)),
            (' ', (15, STARTER_PROFISAFE_OBJTYP, 13, STARTER_DO_OBJTYP, 'PROFIsafe', '', 0, 0, 0)),
        ],
    )
    _write_dbf(
        project_dir / 'hOmSave7/u7tdevcx/HATTRIB1.DBF',
        ('IDA', 'ATTRIID', 'ATTFORMAT', 'STRINGVAL'),
        [
            (' ', (10, 4098, 3, '_U7T_PNIO_SINAMICS_S120')),
            (' ', (10, 4098, 3, '_S7H_6SL3_040_1MA01_0Axx_CT')),
            (' ', (10, 4099, 3, 'SINAMICS')),
        ],
    )
    return u7_mcp


def _tree_hashes(root):
    """Return relative-path -> SHA-256 map to prove read-only inspection."""
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob('*'))
        if p.is_file()
    }


class ClassicProjectKindTests(unittest.TestCase):
    """Offline classification unit tests for ``coordinator.classic_project_kind``."""

    def test_minimal_s7p_skeleton_stays_plc_only_for_backwards_compatibility(self):
        with tempfile.TemporaryDirectory() as folder:
            proj = Path(folder) / 'MinimalPlc'
            (proj / 'Global').mkdir(parents=True)
            (proj / 'ombstx').mkdir(parents=True)
            s7p = proj / 'MinimalPlc.s7p'
            s7p.write_bytes(b's7p-stub')
            info = inspect_classic_project(s7p)
            self.assertEqual(info['kind'], 'PLC_ONLY')
            self.assertFalse(info['has_starter'])
            self.assertFalse(info['has_hw_drives'])
            self.assertFalse(info['legacy_mcp_only'])

    def test_plc_only_project_counts_stations_blocks_and_sources_read_only(self):
        with tempfile.TemporaryDirectory() as folder:
            proj = Path(folder) / 'PurePlc'
            _create_plc_station_and_blocks(proj, station_name='LinePLC_01', blocks=4)
            _write_dbf(
                proj / 's7asrcom/00000001/S7CONTAI.DBF',
                ('NAME', 'FILENAME'),
                [(' ', ('MainSCL', '00000001.SCL')), ('*', ('OldSCL', '00000002.SCL'))],
            )
            s7p = proj / 'PurePlc.s7p'
            s7p.write_bytes(b's7p-stub')
            before = _tree_hashes(proj)

            info = inspect_classic_project(s7p)

            self.assertEqual(info['kind'], 'PLC_ONLY')
            self.assertTrue(info['has_plc'])
            self.assertFalse(info['has_starter'])
            self.assertEqual(info['plc_block_count'], 4)
            self.assertEqual(info['plc_source_count'], 1)
            self.assertEqual(info['plc_stations'][0]['name'], 'LinePLC_01')
            self.assertEqual(info['plc_stations'][0]['station_family'], 'S7-300')
            self.assertEqual(_tree_hashes(proj), before)

    def test_denied_plc_metadata_paths_keep_starter_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _create_starter_database(root)
            descriptor = root / 'Project.s7p'
            descriptor.write_bytes(b'fixture')
            within = classic_project_kind.within
            denied_paths = {'hOmSave7/s7hstatx/HOBJECT1.DBF', 'ombstx/offline', 's7asrcom'}

            def inaccessible(project, relative):
                if relative in denied_paths:
                    raise PermissionError('synthetic access failure')
                return within(project, relative)

            with patch.object(classic_project_kind, 'within', side_effect=inaccessible):
                report = inspect_classic_project(descriptor)

            self.assertEqual(report['kind'], 'UNDETERMINED')
            self.assertTrue(report['has_starter'])
            self.assertIsNone(report['has_plc'])
            self.assertEqual({error['source'] for error in report['errors']}, denied_paths)

    def test_integrated_plc_and_starter_merges_pvr_and_u7tdevcx_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            proj = Path(folder) / 'IntegratedCell'
            _create_plc_station_and_blocks(proj, station_name='CellPLC', blocks=2)
            u7_mcp = _create_starter_database(proj, drive_name='DriveCabinet_01', version='470')
            s7p = proj / 'IntegratedCell.s7p'
            s7p.write_bytes(b's7p-stub')
            before = _tree_hashes(proj)

            info = inspect_classic_project(s7p)

            self.assertEqual(info['kind'], 'PLC_AND_STARTER')
            self.assertTrue(info['has_plc'])
            self.assertTrue(info['has_starter'])
            self.assertFalse(info['has_hw_drives'])
            self.assertEqual(set(info['starter_markers']), {'U7_MCP', 'PVR_UMCPROJ', 'PVR_S7RESOFF', 'U7TDEVCX'})
            self.assertEqual(len(info['starter_drives']), 1)
            drive = info['starter_drives'][0]
            self.assertEqual(drive['name'], 'DriveCabinet_01')
            self.assertEqual(drive['version'], 'V4.7')
            self.assertEqual(drive['order_number'], '6SL3 040-1MA01-0Axx')
            self.assertEqual(drive['drive_objects'], ['Control_Unit', 'Axis_01', 'Axis_02'])
            self.assertTrue(is_embedded_u7_mcp(u7_mcp))
            self.assertEqual(classify(u7_mcp), (None, None))
            self.assertEqual(_tree_hashes(proj), before)

    def test_standalone_starter_s7p_without_plc_or_with_only_deleted_blocks(self):
        with tempfile.TemporaryDirectory() as folder:
            proj = Path(folder) / 'StandaloneDrive'
            (proj / 'Global').mkdir(parents=True)
            _create_starter_database(proj, drive_name='PumpDrive_01', version='523')
            # Even if an empty/deleted BAUSTEIN.DBF exists, it must not count as PLC.
            _write_dbf(
                proj / 'ombstx/offline/00000001/BAUSTEIN.DBF',
                ('BLKNAME',),
                [('*', ('OB1',))],
            )
            s7p = proj / 'StandaloneDrive.s7p'
            s7p.write_bytes(b's7p-stub')

            info = inspect_classic_project(s7p)

            self.assertEqual(info['kind'], 'STARTER_ONLY')
            self.assertFalse(info['has_plc'])
            self.assertTrue(info['has_starter'])
            self.assertFalse(info['legacy_mcp_only'])
            self.assertEqual(info['starter_drives'][0]['version'], 'V5.2.3')

    def test_legacy_standalone_mcp_is_classified_without_s7p_container(self):
        with tempfile.TemporaryDirectory() as folder:
            mcp = Path(folder) / 'LegacyDriveV30.mcp'
            mcp.write_bytes(_JET_DB_HEADER)

            self.assertFalse(is_embedded_u7_mcp(mcp))
            self.assertFalse(is_wincc_mcp(mcp))
            self.assertTrue(is_starter_legacy_mcp(mcp))
            self.assertEqual(classify(mcp), ('STARTER', 'STARTER_LEGACY_MCP'))
            info = inspect_classic_project(mcp)
            self.assertEqual(info['kind'], 'STARTER_ONLY')
            self.assertTrue(info['legacy_mcp_only'])
            self.assertTrue(info['has_starter'])
            self.assertFalse(info['has_plc'])
            self.assertEqual(info['starter_markers'], ['LEGACY_MCP'])

    def test_wincc_and_nested_u7_mcp_files_are_not_classified_as_starter(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            # WinCC Classic OLE2 .mcp alongside GRACS/GraMT folders
            wincc_dir = root / 'WinccScada'
            (wincc_dir / 'GRACS').mkdir(parents=True)
            (wincc_dir / 'GraMT').mkdir(parents=True)
            wincc_mcp = wincc_dir / 'HMI_Station.mcp'
            wincc_mcp.write_bytes(_WINCC_OLE2_HEADER)
            self.assertTrue(is_wincc_mcp(wincc_mcp))
            self.assertFalse(is_starter_legacy_mcp(wincc_mcp))
            self.assertEqual(classify(wincc_mcp), (None, None))
            with self.assertRaisesRegex(ValueError, 'CLASSIC_PROJECT_DESCRIPTOR_REQUIRED'):
                inspect_classic_project(wincc_mcp)

            # WinCC RT Professional compiled .mcp under TIA IM/HMI/...
            tia_hmi_mcp = root / 'TiaProj/IM/HMI/R/0/D/HMI_01/HMI_01.mcp'
            tia_hmi_mcp.parent.mkdir(parents=True)
            tia_hmi_mcp.write_bytes(_WINCC_OLE2_HEADER)
            self.assertTrue(is_wincc_mcp(tia_hmi_mcp))
            self.assertEqual(classify(tia_hmi_mcp), (None, None))

            # Copied u7/project.mcp nested under ombstx/u7/ inside an .s7p container
            plc_dir = root / 'NestedU7Plc'
            _create_plc_station_and_blocks(plc_dir)
            (plc_dir / 'Nested.s7p').write_bytes(b's7p-stub')
            nested_mcp = plc_dir / 'ombstx/u7/project.mcp'
            nested_mcp.parent.mkdir(parents=True)
            nested_mcp.write_bytes(_JET_DB_HEADER)
            self.assertTrue(is_embedded_u7_mcp(nested_mcp))
            self.assertFalse(is_starter_legacy_mcp(nested_mcp))
            self.assertEqual(classify(nested_mcp), (None, None))

            # Arbitrary non-Jet .mcp without STARTER database signature
            unknown_mcp = root / 'Unknown.mcp'
            unknown_mcp.write_bytes(b'not-a-jet-database')
            self.assertFalse(is_starter_legacy_mcp(unknown_mcp))
            self.assertEqual(classify(unknown_mcp), (None, None))
            with self.assertRaisesRegex(ValueError, 'CLASSIC_PROJECT_DESCRIPTOR_REQUIRED'):
                inspect_classic_project(unknown_mcp)

    def test_plc_with_hw_only_drives_detected_from_profinet_and_profibus_domains(self):
        with tempfile.TemporaryDirectory() as folder:
            proj = Path(folder) / 'HwOnlyDrives'
            _create_plc_station_and_blocks(proj, station_name='ConveyorPLC', blocks=1)
            _write_dbf(
                proj / 'hOmSave7/s7hdevnx/HOBJECT1.DBF',
                OBJECT_FIELDS,
                [(' ', (20, 1316803, 1, 1316787, 'SINAMICS G120C_01', '', 0, 0, 0))],
            )
            _write_dbf(
                proj / 'hOmSave7/s7hdevnx/HATTRIB1.DBF',
                ('IDA', 'ATTRIID', 'ATTFORMAT', 'STRINGVAL'),
                [(' ', (20, 4098, 3, '_S7H_6SL3_210_1KE14_3AF2_CT'))],
            )
            s7p = proj / 'HwOnlyDrives.s7p'
            s7p.write_bytes(b's7p-stub')

            info = inspect_classic_project(s7p)

            self.assertEqual(info['kind'], 'PLC_WITH_HW_DRIVES')
            self.assertTrue(info['has_plc'])
            self.assertFalse(info['has_starter'])
            self.assertTrue(info['has_hw_drives'])
            self.assertEqual(len(info['hw_drives']), 1)
            self.assertEqual(info['hw_drives'][0]['name'], 'SINAMICS G120C_01')
            self.assertEqual(info['hw_drives'][0]['order_number'], '6SL3 210-1KE14-3AF2')

    def test_generic_u7tdevcx_row_does_not_false_positive_as_starter(self):
        with tempfile.TemporaryDirectory() as folder:
            proj = Path(folder) / 'GenericRelation'
            _create_plc_station_and_blocks(proj, station_name='Station', blocks=1)
            _write_dbf(
                proj / 'hOmSave7/u7tdevcx/HOBJECT1.DBF',
                OBJECT_FIELDS,
                [(' ', (7, 42, 0, 0, 'Related', '', 0, 0, 0))],
            )
            s7p = proj / 'GenericRelation.s7p'
            s7p.write_bytes(b's7p-stub')

            info = inspect_classic_project(s7p)
            self.assertEqual(info['kind'], 'PLC_ONLY')
            self.assertFalse(info['has_starter'])

    def test_equal_models_and_axes_on_different_io_systems_keep_both_devices(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'project'
            project.mkdir()
            descriptor = project / 'TwoDrives.s7p'
            descriptor.write_bytes(b'fixture')
            _write_dbf(project / 'hOmSave7/u7tdevcx/HOBJECT1.DBF', OBJECT_FIELDS, [
                (' ', (10, STARTER_DEVICE_OBJTYP, 1, 1316787, 'CabinetA 6SL3 040-1MA01-0A00', '', 0, 0, 0)),
                (' ', (11, STARTER_DO_OBJTYP, 10, STARTER_DEVICE_OBJTYP, 'Axis_01', '', 0, 0, 0)),
                (' ', (20, STARTER_DEVICE_OBJTYP, 2, 1316787, 'CabinetB 6SL3 040-1MA01-0A00', '', 0, 0, 0)),
                (' ', (21, STARTER_DO_OBJTYP, 20, STARTER_DEVICE_OBJTYP, 'Axis_01', '', 0, 0, 0)),
            ])

            info = inspect_classic_project(descriptor)

            self.assertEqual([drive['name'].split()[0] for drive in info['starter_drives']], ['CabinetA', 'CabinetB'])
            self.assertEqual([drive['drive_objects'] for drive in info['starter_drives']], [['Axis_01'], ['Axis_01']])
            report = export_classic_hardware(descriptor, root / 'output')
            self.assertEqual([drive['starter_object_id'] for drive in report['starter_hardware']['drives']], [10, 20])

    def test_unmatched_single_rows_do_not_borrow_technical_details(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _create_starter_database(root, drive_name='LogicalDrive')
            descriptor = root / 'TwoRecords.s7p'
            descriptor.write_bytes(b'fixture')
            _write_dbf(root / 'hOmSave7/u7tdevcx/HOBJECT1.DBF', OBJECT_FIELDS, [
                (' ', (20, STARTER_DEVICE_OBJTYP, 2, 1316787, 'OtherDrive 6SL3 040-1MA01-0A00', '', 0, 0, 0)),
            ])

            drives = inspect_classic_project(descriptor)['starter_drives']

            self.assertEqual(len(drives), 2)
            self.assertEqual(drives[0]['name'], 'LogicalDrive')
            self.assertEqual(drives[0]['order_number'], '')
            self.assertEqual(drives[1]['order_number'], '6SL3 040-1MA01-0A00')

    def test_repeated_typed_records_remain_unlinked_without_unique_device_name(self):
        with tempfile.TemporaryDirectory() as folder:
            proj = Path(folder) / 'SharedDeviceCell'
            _create_plc_station_and_blocks(proj, station_name='SafetyPLC', blocks=2)
            _create_starter_database(proj, drive_name='SharedDrive_01', version='470')
            # The summary is repeated, and both controller records have only a catalog label.
            _write_dbf(
                proj / 'pvr/S7RESOFF.DBF',
                ('DRIVENAME', 'DRIVETYPE', 'DRIVEVERS', 'DRIVEPZD'),
                [
                    (' ', ('SharedDrive_01', 'S323', '470', '4')),
                    (' ', ('SharedDrive_01', 'S323', '470', '4')),
                ],
            )
            _write_dbf(
                proj / 'hOmSave7/u7tdevcx/HOBJECT1.DBF',
                OBJECT_FIELDS,
                [
                    (' ', (10, STARTER_DEVICE_OBJTYP, 11, 1316787, '6SL3 040-1MA01-0Axx (CU~', '', 0, 0, 0)),
                    (' ', (12, STARTER_DO_OBJTYP, 10, STARTER_DEVICE_OBJTYP, 'Control_Unit', '', 0, 0, 0)),
                    (' ', (13, STARTER_DO_OBJTYP, 10, STARTER_DEVICE_OBJTYP, 'Axis_01', '', 0, 0, 0)),
                    (' ', (20, STARTER_DEVICE_OBJTYP, 41, 1316787, '6SL3 040-1MA01-0Axx (CU~', '', 0, 0, 0)),
                    (' ', (22, STARTER_DO_OBJTYP, 20, STARTER_DEVICE_OBJTYP, 'Axis_01', '', 0, 0, 0)),
                    (' ', (23, STARTER_DO_OBJTYP, 20, STARTER_DEVICE_OBJTYP, 'Control_Unit', '', 0, 0, 0)),
                ],
            )
            s7p = proj / 'SharedDeviceCell.s7p'
            s7p.write_bytes(b's7p-stub')

            info = inspect_classic_project(s7p)
            self.assertEqual(info['kind'], 'PLC_AND_STARTER')
            summary, first, second = info['starter_drives']
            self.assertEqual(summary['name'], 'SharedDrive_01')
            self.assertEqual(summary['version'], 'V4.7')
            self.assertEqual(summary['order_number'], '')
            self.assertEqual({first['starter_unit_id'], second['starter_unit_id']}, {11, 41})
            for record in (first, second):
                self.assertEqual(record['order_number'], '6SL3 040-1MA01-0Axx')
                self.assertEqual(set(record['drive_objects']), {'Control_Unit', 'Axis_01'})

    def test_rejects_unsupported_extension(self):
        with tempfile.TemporaryDirectory() as folder:
            other = Path(folder) / 'notes.txt'
            other.write_text('not a project', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'CLASSIC_PROJECT_DESCRIPTOR_REQUIRED'):
                inspect_classic_project(other)


class ClassicHardwareStarterTests(unittest.TestCase):
    """Verify ``classic_hardware.py`` STARTER section and broadened drive MLFBs."""

    def test_bridge_fingerprint_changes_with_starter_parser(self):
        original = classic_legacy.legacy_bridge_pin()
        read_digest = classic_legacy.digest

        def changed_parser(path):
            return '0' * 64 if path.name == 'classic_project_kind.py' else read_digest(path)

        with patch.object(classic_legacy, 'digest', side_effect=changed_parser):
            self.assertNotEqual(classic_legacy.legacy_bridge_pin(), original)

    def test_existing_classic_request_blocks_when_source_is_now_standalone_starter(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            source = root / 'source'
            source.mkdir()
            descriptor = source / 'Project.s7p'
            descriptor.write_bytes(b'unchanged descriptor')
            request = classic_legacy.legacy_request(
                {'path': str(descriptor), 'metadata': {'classic_route': 'LEGACY_ORIGINAL',
                                                       'com_log_path': str(descriptor)}},
                destination=root / 'output',
            )
            adapter = LegacyClassicAdapter(root / 'workspace')
            with patch.object(classic_legacy, '_legacy_environment_readiness', return_value=({}, True)):
                self.assertTrue(adapter.preflight(request)['eligible'])
                _create_starter_database(source)
                admission = adapter.preflight(request)

            self.assertFalse(admission['eligible'])
            self.assertTrue(admission['reasons'][0].startswith('CLASSIC_STARTER_ADAPTER_REQUIRED'))
            self.assertEqual(admission['native_calls'], 0)

    def test_export_classic_hardware_adds_starter_section_and_drive_mlfbs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            proj = root / 'project'
            _create_plc_station_and_blocks(proj, station_name='MainPLC', blocks=1)
            _create_starter_database(proj, drive_name='DriveCabinet_01', version='470')
            _write_dbf(
                proj / 'hOmSave7/s7hk40ax/HOBJECT1.DBF',
                OBJECT_FIELDS,
                [
                    (' ', (1, 1314874, 0, 0, 'PowerModule', '', 0, 1, 0)),
                    (' ', (2, 1314875, 0, 0, 'DriveModule', '', 0, 2, 0)),
                ],
            )
            _write_dbf(
                proj / 'hOmSave7/s7hk40ax/HATTRIB1.DBF',
                ('IDA', 'ATTRIID', 'ATTFORMAT', 'STRINGVAL'),
                [
                    (' ', (1, 4098, 3, '_S7H_6ES7_407_0KA00_0AA0_CT')),
                    (' ', (2, 4098, 3, '_S7H_6SL3_040_1MA01_0AA0_CT')),
                ],
            )
            s7p = proj / 'MainPLC.s7p'
            s7p.write_bytes(b's7p-stub')

            report = export_classic_hardware(s7p, root / 'export')

            by_name = {obj['name']: obj for obj in report['objects']}
            self.assertEqual(by_name['PowerModule']['catalog_order_number'], '6ES7 407-0KA00-0AA0')
            self.assertEqual(by_name['DriveModule']['catalog_order_number'], '6SL3 040-1MA01-0AA0')
            # u7tdevcx must remain outside hardware objects/tables when unreferenced by relations.
            self.assertFalse(any(obj['domain'] == 'u7tdevcx' for obj in report['objects']))
            self.assertIn('starter_hardware', report)
            starter = report['starter_hardware']
            self.assertEqual(starter['schema'], 'factory-classic-starter-hardware-v1')
            self.assertEqual(len(starter['drives']), 1)
            self.assertEqual(starter['drives'][0]['name'], 'DriveCabinet_01')
            self.assertEqual(starter['drives'][0]['order_number'], '6SL3 040-1MA01-0Axx')
            self.assertGreaterEqual(len(starter['tables']), 3)
            self.assertTrue(all(len(t['sha256']) == 64 for t in starter['tables']))

    def test_catalog_order_numbers_accepts_drive_prefixes(self):
        catalog = (
            b'[101]\r\nKatEntryName = 6ES7 315-2EH14-0AB0\r\n'
            b'[102]\r\nKatEntryName = 6SL3 040-1MA01-0AA0\r\n'
            b'[103]\r\nKatEntryName = 6SE6 440-2UD22-2BA1\r\n'
        )
        self.assertEqual(
            catalog_order_numbers(catalog),
            {
                101: '6ES7 315-2EH14-0AB0',
                102: '6SL3 040-1MA01-0AA0',
                103: '6SE6 440-2UD22-2BA1',
            },
        )


class ProjectBrowserStarterScanTests(unittest.TestCase):
    """End-to-end local scanning tests via ``scan_projects``."""

    def test_mcp_removed_after_discovery_does_not_break_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            source = root / 'LegacyDrive.mcp'
            source.write_bytes(_JET_DB_HEADER)

            def progress(event):
                if event['phase'] == 'discovering':
                    source.unlink()

            result = scan_projects(root / 'workspace', [source], root / 'output',
                                   capabilities={}, include_raw=False, on_progress=progress)
            self.assertEqual(result['projects'], [])

    def test_failed_plc_tables_preserve_unknown_composition_and_classic_route(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            source = root / 'integrated'
            _create_plc_station_and_blocks(source)
            _create_starter_database(source)
            descriptor = source / 'PartialEvidence.s7p'
            descriptor.write_bytes(b'fixture')
            for table in ('hOmSave7/s7hstatx/HOBJECT1.DBF', 'ombstx/offline/00000001/BAUSTEIN.DBF'):
                (source / table).write_bytes(b'truncated DBF')
            caps = {'classic': {'available': True, 'static_ready': True, 'native_qualified': True}, 'tia': {}}

            (row,) = scan_projects(root / 'workspace', [source], root / 'output',
                                   capabilities=caps, include_raw=False)['projects']

            self.assertEqual(row['family'], 'CLASSIC')
            self.assertTrue(row['ready'])
            metadata = row['metadata']
            self.assertEqual(metadata['classic_kind'], 'UNDETERMINED')
            self.assertIsNone(metadata['has_plc'])
            self.assertTrue(metadata['has_starter'])
            self.assertEqual({error['source'] for error in metadata['classic_inspection_errors']},
                             {'hOmSave7/s7hstatx/HOBJECT1.DBF', 'ombstx/offline/00000001/BAUSTEIN.DBF'})


    def test_scan_projects_classifies_all_five_project_variants_without_mcp_duplication(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / 'ws'
            ws.mkdir()
            src = root / 'sources'
            out = root / 'output'
            out.mkdir()

            # 1. Pure PLC
            p1 = src / '01_PurePlc'
            _create_plc_station_and_blocks(p1, station_name='PLC_A', blocks=2)
            (p1 / 'PurePlc.s7p').write_bytes(b's7p-1')

            # 2. Integrated PLC + STARTER (contains embedded u7/Project.mcp)
            p2 = src / '02_Integrated'
            _create_plc_station_and_blocks(p2, station_name='PLC_B', blocks=3)
            _create_starter_database(p2, drive_name='DriveCabinet_01', version='470')
            (p2 / 'Integrated.s7p').write_bytes(b's7p-2')

            # 3. Standalone modern STARTER .s7p (no ombstx folder at all)
            p3 = src / '03_StandaloneStarter'
            (p3 / 'Global').mkdir(parents=True)
            _create_starter_database(p3, drive_name='StandaloneCU', version='510')
            (p3 / 'StandaloneStarter.s7p').write_bytes(b's7p-3')

            # 4. Legacy standalone STARTER <= V3.0 .mcp (Jet DB)
            p4 = src / '04_LegacyMcp'
            p4.mkdir(parents=True)
            (p4 / 'LegacyDrive.mcp').write_bytes(_JET_DB_HEADER)

            # WinCC SCADA .mcp and nested ombstx/u7/project.mcp must be ignored
            wincc_dir = src / '06_WinccScada'
            (wincc_dir / 'GRACS').mkdir(parents=True)
            (wincc_dir / 'GraMT').mkdir(parents=True)
            (wincc_dir / 'HMI_Station.mcp').write_bytes(_WINCC_OLE2_HEADER)
            nested_u7 = p2 / 'ombstx/u7/project.mcp'
            nested_u7.parent.mkdir(parents=True, exist_ok=True)
            nested_u7.write_bytes(_JET_DB_HEADER)

            # 5. PLC with HW-only drives
            p5 = src / '05_HwDrives'
            _create_plc_station_and_blocks(p5, station_name='PLC_C', blocks=1)
            _write_dbf(
                p5 / 'hOmSave7/s7hslntx/HOBJECT1.DBF',
                OBJECT_FIELDS,
                [(' ', (30, 1314988, 1, 1314971, 'MICROMASTER 440', '', 0, 0, 0))],
            )
            (p5 / 'HwDrives.s7p').write_bytes(b's7p-5')

            caps = {
                'classic': {'available': True, 'static_ready': True, 'native_qualified': True, 'reasons': []},
                'tia': {'portal_available': False, 'apis': {}, 'openness_member': False, 'fixed_workspace': False},
            }
            result = scan_projects(ws, [src], out, capabilities=caps, include_raw=False)
            by_name = {row['name']: row for row in result['projects']}

            # Embedded u7/Project.mcp must NOT appear as a 6th project.
            self.assertEqual(set(by_name.keys()), {
                'PurePlc', 'Integrated', 'StandaloneStarter', 'LegacyDrive', 'HwDrives',
            })

            self.assertEqual(by_name['PurePlc']['family'], 'CLASSIC')
            self.assertEqual(by_name['PurePlc']['metadata']['classic_kind'], 'PLC_ONLY')
            self.assertTrue(by_name['PurePlc']['ready'])

            self.assertEqual(by_name['Integrated']['family'], 'CLASSIC')
            self.assertEqual(by_name['Integrated']['format'], 'STEP7_CLASSIC')
            self.assertEqual(by_name['Integrated']['metadata']['classic_kind'], 'PLC_AND_STARTER')
            self.assertTrue(by_name['Integrated']['metadata']['has_starter'])
            self.assertTrue(by_name['Integrated']['ready'])

            self.assertEqual(by_name['StandaloneStarter']['family'], 'STARTER')
            self.assertEqual(by_name['StandaloneStarter']['format'], 'STARTER')
            self.assertEqual(by_name['StandaloneStarter']['version'], 'STARTER')
            self.assertFalse(by_name['StandaloneStarter']['ready'])
            self.assertNotIn('ombstx', by_name['StandaloneStarter']['issues'])
            self.assertIn('STARTER', by_name['StandaloneStarter']['issues'])

            self.assertEqual(by_name['LegacyDrive']['family'], 'STARTER')
            self.assertEqual(by_name['LegacyDrive']['version'], 'STARTER_LEGACY_MCP')
            self.assertFalse(by_name['LegacyDrive']['ready'])
            self.assertIn(STARTER_LEGACY_MCP_BLOCKER, by_name['LegacyDrive']['issues'])

            self.assertEqual(by_name['HwDrives']['family'], 'CLASSIC')
            self.assertEqual(by_name['HwDrives']['metadata']['classic_kind'], 'PLC_WITH_HW_DRIVES')
            self.assertTrue(by_name['HwDrives']['ready'])


class ProjectsUiStarterStage1Tests(unittest.TestCase):
    """Offscreen Qt verification for Projects filtering, inspector and scope control."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(motion.set_motion_enabled, motion._user_motion_enabled)
        root = Path(temporary.name)
        with patch('factory_desktop.ui.window.APP_ROOT', root / 'application'):
            self.window = MainWindow(root / 'workspace', auto_load=False)
        self.addCleanup(self.window.close)
        self.window.set_animations(False)
        self.window.resize(1120, 740)
        self.window.show_page(1)
        self.window.show()
        self.app.processEvents()

    def _load(self, projects):
        w = self.window
        w.browser_config['sources'] = ['C:/Fixture']
        w.browser_config['destination'] = 'C:/Out'
        w.update_path_controls()
        w.project_model.replace(project_rows(projects))
        w.filter_projects()
        w.update_project_diagnostics()
        self.app.processEvents()

    def _index_for(self, project_id, column=0):
        proxy = self.window.project_proxy
        for row in range(proxy.rowCount()):
            idx = proxy.index(row, column)
            if proxy.record(idx)['id'] == project_id:
                return idx
        raise AssertionError(f'Project not visible: {project_id}')

    def _sample_projects(self):
        return [
            dict(
                id='plc_only', family='CLASSIC', format='STEP7_CLASSIC', version='CLASSIC_INSTALLED',
                path='C:/Fixture/PurePlc.s7p', ready=True,
                metadata={'classic_kind': 'PLC_ONLY', 'has_plc': True, 'has_starter': False},
            ),
            dict(
                id='integrated', family='CLASSIC', format='STEP7_CLASSIC', version='CLASSIC_INSTALLED',
                path='C:/Fixture/Integrated.s7p', ready=True,
                metadata={
                    'classic_kind': 'PLC_AND_STARTER',
                    'has_plc': True,
                    'has_starter': True,
                    'plc_stations': [{'id': 1, 'name': 'MainPLC', 'station_family': 'S7-300'}],
                    'plc_block_count': 12,
                    'starter_drives': [{
                        'name': 'DriveCabinet_01',
                        'version': 'V4.7',
                        'order_number': '6SL3 040-1MA01-0Axx',
                        'drive_objects': ['Control_Unit', 'Axis_01', 'Axis_02'],
                    }],
                },
            ),
            dict(
                id='starter_s7p', family='STARTER', format='STARTER', version='STARTER',
                path='C:/Fixture/StandaloneDrive.s7p', ready=False, issues=STARTER_STAGE1_BLOCKER,
                metadata={
                    'classic_kind': 'STARTER_ONLY',
                    'legacy_mcp_only': False,
                    'has_plc': False,
                    'has_starter': True,
                    'starter_drives': [{'name': 'PumpDrive_01', 'version': 'V5.2', 'order_number': '', 'drive_objects': []}],
                },
            ),
            dict(
                id='starter_mcp', family='STARTER', format='STARTER', version='STARTER_LEGACY_MCP',
                path='C:/Fixture/LegacyDrive.mcp', ready=False, issues=STARTER_LEGACY_MCP_BLOCKER,
                metadata={
                    'classic_kind': 'STARTER_ONLY',
                    'legacy_mcp_only': True,
                    'has_plc': False,
                    'has_starter': True,
                },
            ),
            dict(
                id='hw_drives', family='CLASSIC', format='STEP7_CLASSIC', version='CLASSIC_INSTALLED',
                path='C:/Fixture/HwDrives.s7p', ready=True,
                metadata={
                    'classic_kind': 'PLC_WITH_HW_DRIVES',
                    'has_plc': True,
                    'has_starter': False,
                    'has_hw_drives': True,
                    'plc_stations': [{'id': 1, 'name': 'LinePLC', 'station_family': 'S7-300'}],
                    'hw_drives': [{'name': 'SINAMICS G120C', 'order_number': '6SL3 210-1KE14-3AF2'}],
                },
            ),
        ]

    def test_com_projection_keeps_composition_and_cannot_queue_standalone_starter(self):
        w = self.window
        root = w.workspace.parent.resolve()
        source = root / 'sources'
        output = root / 'output'
        com_rows = []
        for index, name in enumerate(('Integrated', 'Standalone'), 1):
            project = source / name
            _create_starter_database(project)
            if name == 'Integrated':
                _create_plc_station_and_blocks(project)
            descriptor = project / (name + '.s7p')
            descriptor.write_bytes(b'fixture')
            com_rows.append({'Index': index, 'Name': name, 'LogPath': str(descriptor)})
        from coordinator.settings import set_classic_engine
        set_classic_engine(w.workspace, 'com_legacy')
        w.browser_config.update(sources=[str(source)], destination=str(output))
        w._classic_raw_rows = com_rows
        catalog = build_catalog(w.workspace, com_rows, output, sources=[source])
        catalog_rows = {row['name']: row for row in catalog['projects']}
        self.assertEqual(catalog_rows['Integrated']['metadata']['classic_kind'], 'PLC_AND_STARTER')
        self.assertEqual(catalog_rows['Standalone']['family'], 'STARTER')
        self.assertFalse(catalog_rows['Standalone']['ready'])
        self.assertNotIn('classic_route', catalog_rows['Standalone']['metadata'])

        capabilities = {'classic': {'available': True, 'static_ready': True, 'native_qualified': True}, 'tia': {}}
        snapshot = scan_projects(w.workspace, [source], output, capabilities=capabilities, include_raw=False)
        snapshot.update(_classic_projection=catalog, _classic_source_rows=com_rows)
        w.apply_snapshot(snapshot)

        self.assertEqual(len(w.project_model.rows), 2)
        rows = {row['display_name']: row for row in w.project_model.rows}
        self.assertEqual(project_environments(rows['Integrated.s7p']), ('Simatic Manager', 'STARTER'))
        self.assertEqual(rows['Integrated.s7p']['metadata']['classic_route'], 'LEGACY_ORIGINAL')
        self.assertEqual(project_environments(rows['Standalone.s7p']), ('STARTER',))
        self.assertFalse(rows['Standalone.s7p']['ready'])
        # A manual COM refresh reads composition again even if the cached file scan is older.
        _create_plc_station_and_blocks(source / 'Standalone')
        refreshed = build_catalog(w.workspace, com_rows, output, sources=[source])
        w.classic_catalog_ready((com_rows, refreshed), revision=w._browser_revision)

        updated = next(row for row in w.project_model.rows if row['display_name'] == 'Standalone.s7p')
        self.assertEqual(project_environments(updated), ('Simatic Manager', 'STARTER'))
        self.assertTrue(updated['ready'])

    def test_add_project_dialog_lists_starter_files_in_siemens_filter(self):
        with patch('factory_desktop.ui.sources_v05.QFileDialog.getOpenFileName', return_value=('', '')) as picker:
            self.window.choose_project_source_file()
        siemens_filter = picker.call_args.args[3].split(';;', 1)[0].split()
        self.assertIn('*.mcp', siemens_filter)
        self.assertIn('*.MCP', siemens_filter)

    def test_inspector_discloses_unknown_plc_composition(self):
        row = dict(self._sample_projects()[1])
        row['metadata'] = {
            'classic_kind': 'UNDETERMINED', 'has_plc': None, 'has_starter': True,
            'classic_inspection_errors': [{'source': 'HOBJECT1.DBF', 'reason': 'CLASSIC_STORED_SOURCE_DBF_HEADER'}],
        }
        w = self.window
        self._load([row])
        w.project_inspector_toggle.click()
        w.project_table.setCurrentIndex(self._index_for(row['id'], 1))
        self.app.processEvents()

        text = w.project_inspector.details_text()
        self.assertIn('Состав проекта не удалось определить', text)
        self.assertIn('Наличие ПЛК требует проверки', text)
        self.assertIn('HOBJECT1.DBF', text)
        self.assertNotIn('без ПЛК', text)

    def test_environment_filter_labels_and_dual_membership_for_integrated_starter(self):
        w = self.window
        self._load(self._sample_projects())
        by_id = {row['id']: row for row in w.project_model.rows}
        self.assertEqual(by_id['integrated']['environment_label'], 'Simatic Manager + STARTER')
        self.assertEqual(project_environments(by_id['integrated']), ('Simatic Manager', 'STARTER'))
        self.assertEqual(by_id['starter_s7p']['environment_label'], 'STARTER')
        self.assertEqual(by_id['starter_mcp']['environment_label'], 'STARTER (≤ V3.0 .mcp)')
        self.assertEqual(_abbreviate_issue(STARTER_STAGE1_BLOCKER), 'Нет адаптера STARTER')
        self.assertEqual(_abbreviate_issue(STARTER_LEGACY_MCP_BLOCKER), 'Устаревший STARTER (.mcp)')

        w.environment_filter.setCurrentText('Simatic Manager')
        self.app.processEvents()
        self.assertEqual(
            {row['id'] for row in w.project_proxy.visible_projects()},
            {'plc_only', 'integrated', 'hw_drives'},
        )

        # Check the integrated project under Simatic Manager, then switch to STARTER:
        # because it belongs to both environments, its selection must stay checked.
        self.assertTrue(
            w.project_proxy.setData(
                self._index_for('integrated', 0),
                Qt.CheckState.Checked,
                Qt.ItemDataRole.CheckStateRole,
            )
        )
        self.app.processEvents()
        w.environment_filter.setCurrentText('STARTER')
        self.app.processEvents()
        self.assertEqual(
            {row['id'] for row in w.project_proxy.visible_projects()},
            {'integrated', 'starter_s7p', 'starter_mcp'},
        )
        self.assertEqual([row['id'] for row in w.project_model.checked_projects()], ['integrated'])

    def test_project_inspector_shows_composition_card_for_drive_project_kinds(self):
        w = self.window
        self._load(self._sample_projects())
        w.project_inspector_toggle.click()
        self.app.processEvents()

        cases = [
            ('integrated', ('Состав проекта', 'MainPLC (S7-300)', 'Записи о приводах STARTER (1):', 'DriveCabinet_01 (V4.7)', 'DO: 3')),
            ('starter_s7p', ('Состав проекта', 'Автономный проект приводов STARTER (.s7p)', 'PumpDrive_01 (V5.2)')),
            ('starter_mcp', ('Состав проекта', '≤ V3.0, формат .mcp')),
            ('hw_drives', ('Состав проекта', 'HW Config (GSD/GSDML)', 'SINAMICS G120C')),
        ]
        for project_id, expected_fragments in cases:
            with self.subTest(project_id=project_id):
                w.project_table.setCurrentIndex(self._index_for(project_id, 1))
                self.app.processEvents()
                text = w.project_inspector.details_text()
                for fragment in expected_fragments:
                    self.assertIn(fragment, text)

        # Ordinary PLC_ONLY project must NOT display an unnecessary composition card.
        w.project_table.setCurrentIndex(self._index_for('plc_only', 1))
        self.app.processEvents()
        self.assertNotIn('Состав проекта', w.project_inspector.details_text())

    def test_starter_scope_control_stability_fit_and_stage1_queue_guard(self):
        w = self.window
        w.local_catalog = True
        projects = self._sample_projects()
        plc_only = next(project for project in projects if project['id'] == 'plc_only')
        plc_only['metadata']['classic_route'] = 'LEGACY_ORIGINAL'
        integrated = next(project for project in projects if project['id'] == 'integrated')
        integrated['metadata'].update(classic_route='LEGACY_ORIGINAL', starter_ready=False,
                                      starter_issues='Нажмите «Проверить среду STARTER»')
        self._load(projects)

        self.assertTrue(w.starter_scope.isVisible())
        self.assertFalse(w.starter_scope.isEnabled())
        baseline = (
            w.clear_project_selection_button.geometry(),
            w.classic_mode.geometry(),
            w.starter_scope.geometry(),
            w.export_selected_button.geometry(),
        )

        # Selecting PLC_ONLY enables classic_mode but keeps starter_scope disabled.
        w.project_proxy.setData(self._index_for('plc_only', 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        self.app.processEvents()
        self.assertTrue(w.classic_mode.isEnabled())
        self.assertFalse(w.starter_scope.isEnabled())
        self.assertEqual(
            (w.clear_project_selection_button.geometry(), w.classic_mode.geometry(),
             w.starter_scope.geometry(), w.export_selected_button.geometry()),
            baseline,
        )

        # Selecting integrated PLC_AND_STARTER enables starter_scope without moving any button.
        w.project_proxy.setData(self._index_for('integrated', 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        self.app.processEvents()
        self.assertTrue(w.starter_scope.isEnabled())
        self.assertEqual(
            (w.clear_project_selection_button.geometry(), w.classic_mode.geometry(),
             w.starter_scope.geometry(), w.export_selected_button.geometry()),
            baseline,
        )

        # Verify bottom action controls fit without overlap at both sizes and all themes.
        for theme in ('dark', 'light', 'hybrid'):
            w.set_theme(theme)
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    w.resize(width, height)
                    self.app.processEvents()
                    controls = (
                        w.clear_project_selection_button,
                        w.classic_mode,
                        w.starter_scope,
                        w.export_selected_button,
                    )
                    bounds = [QRect(c.mapTo(w, c.rect().topLeft()), c.size()) for c in controls]
                    for rect in bounds:
                        self.assertTrue(w.rect().contains(rect))
                    self.assertTrue(all(left.right() < right.left() for left, right in zip(bounds, bounds[1:])))

        # Guard: choosing 'starter_only' when STARTER environment is not verified refuses cleanly.
        w.project_model.clear_checked()
        w.project_proxy.setData(self._index_for('integrated', 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        self.app.processEvents()
        w.starter_scope.setCurrentIndex(w.starter_scope.findData('starter_only'))
        with (patch('factory_desktop.ui.window.NotReadyProjectsDialog') as dialog,
              patch.object(w.tasks, 'start') as start):
            dialog.return_value.exec.return_value = QDialog.DialogCode.Rejected
            w.queue_projects(w.selected_projects())
            dialog.assert_called_once()
            self.assertIn('STARTER', dialog.call_args.args[1][0]['issues'])
            start.assert_not_called()

        # Choosing 'plc_only' queues the STEP 7 Classic part with starter_scope stamped.
        w.starter_scope.setCurrentIndex(w.starter_scope.findData('plc_only'))
        with (
            patch('factory_desktop.services.operator_jobs.add_projects', return_value={'ok': True}) as add_mock,
            patch.object(w.tasks, 'start') as start,
        ):
            w.queue_projects(w.selected_projects())
            start.assert_called_once()
            work_fn = start.call_args.args[0]
            work_fn()
            add_mock.assert_called_once()
            queued_projects = add_mock.call_args.args[1]
            self.assertEqual(queued_projects[0]['metadata']['starter_scope'], 'plc_only')


if __name__ == '__main__':
    unittest.main()
