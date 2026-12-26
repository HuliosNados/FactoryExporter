"""Build a self-contained synthetic portable ZIP pack for trying Factory Exporter without Siemens.

Generates ``samples/DemoLine_01_PortablePack.zip`` using the real coordinator export
protocol (``coordinator.pack_transfer.export_packs``), containing strictly synthetic data:
- STEP 7 Classic PLC project (``DemoLine_01_PLC``) with hardware rack, networks,
  symbol table, and AWL blocks that render LAD/FBD diagrams (OB1, FB20, FC10, DB10).
- Siemens STARTER drive project (``DemoLine_01_Drive_G120C``) with two RAW versions
  (v01 and v02) so users can inspect the 1-screen Drive Passport and Semantic Diff.
- WinCC flexible 2008 HMI panel (``DemoLine_01_HMI_MP277``) with positioned screens,
  PLC/internal tags, discrete alarms, text lists, and VBScript.
- Searchable 2-page PDF electrical schematic (``DemoLine_01_Circuit.pdf``).
- System Pack (``Demo Line 01 — Conveyor & Drive``) linking all components together.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from struct import pack
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'desktop') not in sys.path:
    sys.path.insert(0, str(ROOT / 'desktop'))

from coordinator.classic_legacy import legacy_request
from coordinator.contracts import STARTER_PROJECT_PROFILE
from coordinator.files import atomic_json, digest
from coordinator.pack_catalog import initialise
from coordinator.pack_documents import Documents
from coordinator.pack_transfer import export_packs, inspect_archive
from coordinator.starter_export import parse_starter_xml_export, publish_starter_artifacts
from coordinator.winccflex_catalog import export_panel
from coordinator.winccflex_export import SUMMARY as WINCCFLEX_SUMMARY_SCHEMA


# --- Deterministic synthetic IDs (strictly synthetic namespace, never real assets) ---
PLC_PACK_ID = '00000000-0000-4000-8000-000000000101'
DRIVE_PACK_ID = '00000000-0000-4000-8000-000000000102'
HMI_PACK_ID = '00000000-0000-4000-8000-000000000103'
PLC_VER_ID = '00000000-0000-4000-8000-000000001101'
DRIVE_VER1_ID = '00000000-0000-4000-8000-000000001201'
DRIVE_VER2_ID = '00000000-0000-4000-8000-000000001202'
HMI_VER_ID = '00000000-0000-4000-8000-000000001301'
SYSTEM_ID = '00000000-0000-4000-8000-000000002001'


def _write_csv(path: Path, rows: list[dict], fieldnames: list[str] | None = None, *, encoding: str = 'utf-8-sig') -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = fieldnames or (list(rows[0].keys()) if rows else [])
    with path.open('w', encoding=encoding, newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def _build_pdf_bytes() -> bytes:
    """Create a valid 2-page PDF schematic with vector boxes and searchable labels."""
    def page_stream(lines: list[tuple[int, int, int, str]], boxes: list[tuple[int, int, int, int]]) -> bytes:
        ops = ['0.8 w', '0.15 0.35 0.45 RG']
        for x, y, w, h in boxes:
            ops.append(f'{x} {y} {w} {h} re S')
        ops.append('0 0 0 rg')
        for x, y, size, text in lines:
            safe = text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
            ops.append(f'BT /F1 {size} Tf {x} {y} Td ({safe}) Tj ET')
        return '\n'.join(ops).encode('ascii')

    p1 = page_stream(
        [
            (40, 760, 16, 'DEMO LINE 01 - ELECTRICAL & AUTOMATION OVERVIEW (SHEET 1/2)'),
            (40, 738, 10, 'Synthetic training schematic for Factory Exporter offline search & PDF viewer'),
            (55, 650, 12, 'PLC: CPU 315-2 PN/DP (6ES7 315-2EH14-0AB0)'),
            (55, 630, 10, 'I0.0  Motor_M1_Start   |  I0.1  Motor_M1_Stop (NC)'),
            (55, 614, 10, 'I0.2  Safety_OK        |  I0.3  Overload_M1_OK'),
            (55, 598, 10, 'Q1.0  Motor_M1_Run     |  Q1.1  Line_Ready_Lamp'),
            (55, 582, 10, 'DB10.DBW0  SpeedRef_rpm  ->  PQW256 (PROFINET PZD2)'),
            (55, 480, 12, 'DRIVE: SINAMICS G120C PN 4.0 kW (6SL3210-1KE18-8UF1)'),
            (55, 460, 10, 'Motor_M1: 400 V / 50 Hz / 4.0 kW / 8.4 A / 1450 rpm'),
            (55, 444, 10, 'Telegram 352 (p922=352) | Ramp-up p1120 = 8.0 s | Ramp-down p1121 = 4.5 s'),
            (55, 428, 10, 'BICO: p840 = r2090.0 (STW1.0 ON/OFF1) | p1070 = r2050[1] (Speed setpoint)'),
            (55, 320, 12, 'HMI: SIMATIC MP 277 10" Touch (WinCC flexible 2008)'),
            (55, 300, 10, 'Screens: 01_Main_Conveyor, 02_Drive_Diagnostics'),
            (55, 284, 10, 'Tags: Motor_M1_Start, Motor_M1_Run, Drive_SpeedRef_rpm, Line_Fault_Active'),
        ],
        [(40, 565, 515, 110), (40, 412, 515, 92), (40, 268, 515, 76)],
    )
    p2 = page_stream(
        [
            (40, 760, 16, 'DEMO LINE 01 - INTERLOCK & SIGNAL CROSS-REFERENCE (SHEET 2/2)'),
            (40, 738, 10, 'Signal path example: PDF Schematic -> PLC OB1/FB20 -> HMI Screen -> G120C Drive'),
            (55, 650, 11, '1. Operator presses Start on HMI Screen 01_Main_Conveyor -> SetBit(Motor_M1_Start)'),
            (55, 630, 11, '2. PLC FC10 ConveyorInterlock verifies Safety_OK (I0.2) and Overload_M1_OK (I0.3)'),
            (55, 610, 11, '3. PLC FB20 MotorStarter sets Q1.0 (Motor_M1_Run) and writes SpeedRef_rpm to PQW256'),
            (55, 590, 11, '4. SINAMICS G120C accelerates Motor_M1 using ramp p1120 (8.0 s) and reports ZSW1'),
            (55, 550, 10, 'Note: Synthetic training document. No real plant assets or live PLC connections.'),
        ],
        [(40, 575, 515, 105)],
    )

    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        b'<< /Length ' + str(len(p1)).encode() + b' >>\nstream\n' + p1 + b'\nendstream',
        b'<< /Length ' + str(len(p2)).encode() + b' >>\nstream\n' + p2 + b'\nendstream',
    ]
    data = b'%PDF-1.4\n'
    offsets = [0]
    for idx, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f'{idx} 0 obj\n'.encode() + obj + b'\nendobj\n'
    xref = len(data)
    data += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode()
    data += b''.join(f'{off:010d} 00000 n \n'.encode() for off in offsets[1:])
    data += f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    return data


def _build_classic_payload(stage: Path) -> tuple[list[dict], Path, str]:
    """Create a complete synthetic STEP 7 Classic export + receipt for portable_classic."""
    from pathlib import PureWindowsPath
    out = stage / 'classic_export'
    # Use clean synthetic virtual paths (never host user directories) for portable receipt mapping.
    v_dest = PureWindowsPath(r'D:\SyntheticDemo\Out')
    v_out = v_dest / 'DemoLine_01_Classic'
    v_src = PureWindowsPath(r'D:\SyntheticDemo\Projects\DemoLine_01.s7p')
    prog_rel = 'source/controllers/cpu_315/programs/s7_program'
    prog_dir = out / prog_rel
    v_prog = v_out / PureWindowsPath(prog_rel)
    blocks_dir = prog_dir / 'blocks'
    blocks_dir.mkdir(parents=True, exist_ok=True)

    awl_blocks = {
        'OB1': (
            'ORGANIZATION_BLOCK OB 1\n'
            'TITLE =Main Conveyor Cycle\n'
            'VAR_TEMP\n'
            '  OB1_EV_CLASS : BYTE;\n'
            '  RunPermissive : BOOL;\n'
            '  FaultActive : BOOL;\n'
            'END_VAR\n'
            'BEGIN\n'
            'NETWORK\n'
            'TITLE =Safety Interlock & Permissive\n'
            '      A     "Safety_OK";\n'
            '      A     "Overload_M1_OK";\n'
            '      AN    "Drive_Fault";\n'
            '      =     #RunPermissive;\n'
            'NETWORK\n'
            'TITLE =Motor M1 Start/Stop Control (FB20 Call)\n'
            '      CALL  "MotorStarter" (\n'
            '           StartCmd     := "Motor_M1_Start",\n'
            '           StopNC       := "Motor_M1_Stop",\n'
            '           Permissive   := #RunPermissive,\n'
            '           RunOut       := "Motor_M1_Run",\n'
            '           FaultLatched := #FaultActive);\n'
            '      NOP   0;\n'
            'NETWORK\n'
            'TITLE =Conveyor Ready Lamp & HMI Status\n'
            '      A     #RunPermissive;\n'
            '      AN    #FaultActive;\n'
            '      =     "Line_Ready_Lamp";\n'
            '      =     "LineState".ConveyorReady;\n'
            'NETWORK\n'
            'TITLE =Transfer Speed Setpoint to SINAMICS G120C (PQW 256)\n'
            '      L     "LineState".SpeedRef_rpm;\n'
            '      T     PQW  256;\n'
            '      NOP   0;\n'
            'END_ORGANIZATION_BLOCK\n'
        ),
        'FB20': (
            'FUNCTION_BLOCK "MotorStarter"\n'
            'TITLE =Motor M1 Latching Starter\n'
            'VAR_INPUT\n'
            '  StartCmd : BOOL; // Operator Start Command\n'
            '  StopNC : BOOL; // Normally-Closed Stop Pushbutton\n'
            '  Permissive : BOOL; // Safety & Overload Permissive\n'
            'END_VAR\n'
            'VAR_OUTPUT\n'
            '  RunOut : BOOL; // Contactor / Drive Run Command\n'
            '  FaultLatched : BOOL; // Latched Interlock Fault\n'
            'END_VAR\n'
            'BEGIN\n'
            'NETWORK\n'
            'TITLE =Start/Stop Seal-In Circuit\n'
            '      O     #StartCmd\n'
            '      O     #RunOut\n'
            '      A     #StopNC\n'
            '      A     #Permissive\n'
            '      =     #RunOut\n'
            'NETWORK\n'
            'TITLE =Interlock Fault Detection\n'
            '      A     #StartCmd\n'
            '      AN    #Permissive\n'
            '      =     #FaultLatched\n'
            'END_FUNCTION_BLOCK\n'
        ),
        'FC10': (
            'FUNCTION "ConveyorInterlock" : VOID\n'
            'TITLE =Conveyor Guard & Speed Supervision\n'
            'VAR_INPUT\n'
            '  GateClosed : BOOL; // Guard Switch Closed\n'
            '  EStopOK : BOOL; // E-Stop Relay Healthy\n'
            '  ActualRpm : INT; // Feedback Speed (rpm)\n'
            '  MaxRpm : INT; // Overspeed Limit (rpm)\n'
            'END_VAR\n'
            'VAR_OUTPUT\n'
            '  InterlockOK : BOOL; // Line Interlock Healthy\n'
            '  OverspeedAlarm : BOOL; // Speed Exceeded Limit\n'
            'END_VAR\n'
            'BEGIN\n'
            'NETWORK\n'
            'TITLE =Guard and Emergency Stop Check\n'
            '      A     #GateClosed\n'
            '      A     #EStopOK\n'
            '      =     #InterlockOK\n'
            'NETWORK\n'
            'TITLE =Overspeed Threshold Comparison\n'
            '      L     #ActualRpm\n'
            '      L     #MaxRpm\n'
            '      >=I\n'
            '      =     #OverspeedAlarm\n'
            'END_FUNCTION\n'
        ),
        'DB10': (
            'DATA_BLOCK "LineState"\n'
            'TITLE =Demo Line 01 Shared Process Data\n'
            'STRUCT\n'
            '  SpeedRef_rpm : INT := 1200; // Drive Speed Setpoint (rpm)\n'
            '  MotorCurrent_A : INT := 72; // Motor M1 Current (0.1 A)\n'
            '  ConveyorReady : BOOL := FALSE; // Line Permissive Ready\n'
            '  AutoMode : BOOL := TRUE; // Automatic Cycle Enabled\n'
            '  FaultCode : WORD := W#16#0; // Active Diagnostic Code\n'
            'END_STRUCT;\n'
            'BEGIN\n'
            'END_DATA_BLOCK\n'
        ),
    }

    block_symbols = {
        'OB1': 'Main_Cycle',
        'FB20': 'MotorStarter',
        'FC10': 'ConveyorInterlock',
        'DB10': 'LineState',
    }

    status_rows = []
    for name, src in awl_blocks.items():
        path = blocks_dir / f'{name}.awl'
        path.write_text(src, encoding='utf-8')
        status_rows.append({
            'ControllerId': 'cpu_315',
            'ProgramInstanceId': 's7_program',
            'Program': 'S7 Program',
            'Block': name,
            'BlockSymbol': block_symbols[name],
            'Status': 'OK_INDIVIDUAL',
            'Bytes': path.stat().st_size,
            'File': str(v_prog / 'blocks' / f'{name}.awl'),
        })

    _write_csv(out / 'BLOCK_EXPORT_STATUS.csv', status_rows, encoding='utf-16')
    _write_csv(out / 'STEP7_PROGRAM_INSTANCES.csv', [{
        'ControllerId': 'cpu_315',
        'ProgramInstanceId': 's7_program',
        'ProgramName': 'S7 Program',
        'ControllerDisplay': 'CPU 315-2 PN/DP',
        'StationName': 'Station_Line01',
        'SourceDirectory': str(v_prog),
        'IdentityStatus': 'PROVEN',
        'ModulePresent': 'True',
        'ModuleReadStatus': 'PRESENT',
        'SymbolFile': str(v_prog / 'SYMBOL_TABLE.asc'),
    }], encoding='utf-16')

    symbols = [
        ('Motor_M1_Start', 'I 0.0', 'E 0.0', 'BOOL', 'Conveyor M1 Start Command'),
        ('Motor_M1_Stop', 'I 0.1', 'E 0.1', 'BOOL', 'Conveyor M1 Stop Pushbutton (NC)'),
        ('Safety_OK', 'I 0.2', 'E 0.2', 'BOOL', 'Safety Relay & Guard Interlock OK'),
        ('Overload_M1_OK', 'I 0.3', 'E 0.3', 'BOOL', 'Thermal Overload Relay Healthy'),
        ('Drive_Fault', 'I 0.4', 'E 0.4', 'BOOL', 'SINAMICS G120C Fault Feedback'),
        ('Motor_M1_Run', 'Q 1.0', 'A 1.0', 'BOOL', 'Motor M1 Contactor / Drive Run'),
        ('Line_Ready_Lamp', 'Q 1.1', 'A 1.1', 'BOOL', 'Operator Panel Ready Indicator'),
        ('MotorStarter', 'FB 20', 'FB 20', 'FB 20', 'Motor M1 Latching Starter'),
        ('ConveyorInterlock', 'FC 10', 'FC 10', 'FC 10', 'Conveyor Guard & Speed Supervision'),
        ('LineState', 'DB 10', 'DB 10', 'DB 10', 'Demo Line 01 Shared Process Data'),
    ]
    asc_lines = [f'126,{sym:24}{iec:12}{dtype:10}{comment}\n' for sym, iec, _, dtype, comment in symbols]
    (prog_dir / 'SYMBOL_TABLE.asc').write_text(''.join(asc_lines), encoding='utf-16')

    sym_csv = _write_csv(
        out / 'stored_symbols/10001/SYMBOLS.csv',
        [
            {'symbol': sym, 'address_iec': iec, 'address_local': loc, 'data_type': dtype, 'comment': comment}
            for sym, iec, loc, dtype, comment in symbols
        ],
        encoding='utf-16',
    )
    atomic_json(out / 'STEP7_STORED_SYMBOLS.json', {
        'schema': 'factory-classic-stored-symbols-v1',
        'scope': 'PROJECT_SYMBOL_TABLES',
        'entries': [{
            'table_id': '10001',
            'parent_id': '100',
            'state': 'EXPORTED',
            'name': 'DemoLine_01_Symbols',
            'csv': 'stored_symbols/10001/SYMBOLS.csv',
            'csv_sha256': digest(sym_csv),
            'rows': len(symbols),
        }],
    })

    _write_csv(out / 'derived/CROSS_REFERENCE_DERIVED.csv', [
        {'Block': 'OB1', 'ReferenceType': 'SYMBOL', 'Reference': 'Motor_M1_Start', 'ResolvedAddress': 'I0.0', 'SourceFile': r'controllers\cpu_315\programs\s7_program\blocks\OB1.awl'},
        {'Block': 'OB1', 'ReferenceType': 'SYMBOL', 'Reference': 'Motor_M1_Run', 'ResolvedAddress': 'Q1.0', 'SourceFile': r'controllers\cpu_315\programs\s7_program\blocks\OB1.awl'},
        {'Block': 'OB1', 'ReferenceType': 'SYMBOL', 'Reference': 'LineState.SpeedRef_rpm', 'ResolvedAddress': 'DB10.DBW0', 'SourceFile': r'controllers\cpu_315\programs\s7_program\blocks\OB1.awl'},
        {'Block': 'OB1', 'ReferenceType': 'ABSOLUTE', 'Reference': 'PQW 256', 'ResolvedAddress': 'PQW256', 'SourceFile': r'controllers\cpu_315\programs\s7_program\blocks\OB1.awl'},
        {'Block': 'FC10', 'ReferenceType': 'SYMBOL', 'Reference': 'Safety_OK', 'ResolvedAddress': 'I0.2', 'SourceFile': r'controllers\cpu_315\programs\s7_program\blocks\FC10.awl'},
    ], encoding='utf-16')
    _write_csv(out / 'derived/PROGRAM_STRUCTURE.csv', [
        {'Caller': 'OB1', 'TargetRaw': 'FB 20', 'Target': 'FB20', 'SourceFile': r'controllers\cpu_315\programs\s7_program\blocks\OB1.awl'},
        {'Caller': 'OB1', 'TargetRaw': 'FC 10', 'Target': 'FC10', 'SourceFile': r'controllers\cpu_315\programs\s7_program\blocks\OB1.awl'},
    ], encoding='utf-16')

    pn_port = {'id': 20, 'type': 2364799, 'name': 'PN-IO', 'kind': 'HARDWARE_OBJECT', 'domain': 's7hkdmax'}
    cpu = {
        'id': 2, 'type': 1315001, 'name': 'CPU 315-2 PN/DP', 'kind': 'HARDWARE_OBJECT',
        'submodules': [pn_port], 'domain': 's7hkcomx', 'module_slot': 2,
        'catalog_order_number': '6ES7 315-2EH14-0AB0',
    }
    di_mod = {
        'id': 5, 'type': 1315002, 'name': 'DI 16xDC24V', 'kind': 'HARDWARE_OBJECT',
        'domain': 's7hkcomx', 'module_slot': 4, 'catalog_order_number': '6ES7 321-1BH02-0AA0',
    }
    do_mod = {
        'id': 6, 'type': 1315002, 'name': 'DO 16xDC24V/0.5A', 'kind': 'HARDWARE_OBJECT',
        'domain': 's7hkcomx', 'module_slot': 5, 'catalog_order_number': '6ES7 322-1BH01-0AA0',
    }
    ai_mod = {
        'id': 7, 'type': 1315002, 'name': 'AI 8x12Bit', 'kind': 'HARDWARE_OBJECT',
        'domain': 's7hkcomx', 'module_slot': 6, 'catalog_order_number': '6ES7 331-7KF02-0AB0',
    }
    station = {'id': 3, 'type': 1314969, 'domain': 's7hstatx', 'kind': 'STATION', 'name': 'Station_Line01', 'station_family': 'S7-300'}
    rack = {'id': 4, 'type': 1314992, 'domain': 's7hss30x', 'kind': 'HARDWARE_OBJECT', 'name': 'Rack 0'}
    pn_sys = {'id': 30, 'type': 1316787, 'domain': 's7hssiox', 'kind': 'PROFINET_IO_SYSTEM', 'name': 'PROFINET-IO-System (100)', 'unit_type': 1314969, 'unit_id': 3}
    pn_drive = {'id': 31, 'type': 19799129, 'domain': 'u7tdevcx', 'kind': 'RELATED_PROJECT_OBJECT', 'name': 'Conveyor_G120C', 'catalog_order_number': '6SL3210-1KE18-8UF1', 'unit_type': 1316787, 'unit_id': 30}
    et200 = {'id': 32, 'type': 1314988, 'domain': 's7hslntx', 'kind': 'PROFINET_DEVICE', 'name': 'ET200M_Conveyor_IO'}

    def rel(rid: int, src: dict, dst: dict) -> dict:
        return {'relation_id': rid, 'source': [src['type'], src['id']], 'target': [dst['type'], dst['id']], 'resolution': 'EXACT'}

    atomic_json(out / 'STEP7_HARDWARE_NETWORK.json', {
        'schema': 'factory-classic-hardware-v1',
        'scope': 'SAVED_OFFLINE_METADATA',
        'complete': True,
        'objects': [cpu, pn_port, di_mod, do_mod, ai_mod, station, rack, pn_sys, pn_drive, et200],
        'network_systems': [pn_sys],
        'relations': [
            rel(1315877, station, pn_sys), rel(1315876, pn_sys, station),
            rel(1315834, pn_sys, pn_port), rel(1315835, pn_port, pn_sys),
            rel(1315880, pn_sys, pn_drive),
        ],
        'device_memberships': [
            {'device': [1314988, 32], 'system': [1316787, 30], 'domain': 's7hslntx', 'resolution': 'EXACT'},
            {'device': [19799129, 31], 'system': [1316787, 30], 'domain': 'u7tdevcx', 'resolution': 'EXACT'},
        ],
        'station_hardware': [{
            'station': station,
            'racks': [{'rack': rack, 'modules': [cpu, di_mod, do_mod, ai_mod]}],
        }],
        'netpro_subnets': [{'type': 'ETHERNET', 'name': 'Industrial_Ethernet_01', 'default_name': 'Ethernet(1)', 'name_offset': 10}],
    })
    started = '2026-12-20T09:00:00+00:00'
    atomic_json(out / 'STEP7_EXPORT_COMPLETE.json', {
        'RunId': 'demo-classic-v01',
        'RunStartedUtc': started,
        'ProjectPath': str(v_src),
        'ExpectedUserBlocks': len(awl_blocks),
        'BlocksOk': len(awl_blocks),
        'BlocksProtected': 0,
        'BlocksFailed': 0,
    })

    refs = []
    raw_files = []
    for path in sorted(out.rglob('*')):
        if not path.is_file():
            continue
        rel_path = path.relative_to(out).as_posix()
        v_member = str(v_out / PureWindowsPath(rel_path))
        file_sha = digest(path)
        file_bytes = path.stat().st_size
        raw_files.append({'path': v_member, 'sha256': file_sha, 'bytes': file_bytes})
        refs.append({
            'relative_path': rel_path,
            'original_member': v_member,
            'source': path,
            'sha256': file_sha,
            'bytes': file_bytes,
        })

    dummy_src_dir = stage / 'src_dummy'
    dummy_dest_dir = stage / 'dest_dummy'
    dummy_src_dir.mkdir(parents=True, exist_ok=True)
    dummy_dest_dir.mkdir(parents=True, exist_ok=True)
    dummy_s7p = dummy_src_dir / 'DemoLine_01.s7p'
    dummy_s7p.write_bytes(b'synthetic-demo-s7p')
    request = legacy_request(
        {'path': str(dummy_s7p), 'metadata': {'classic_route': 'LEGACY_ORIGINAL', 'com_log_path': str(dummy_s7p)}},
        destination=str(dummy_dest_dir),
        mode='incremental',
    )
    request['request_id'] = PLC_VER_ID
    request['source']['path'] = str(v_src)
    if 'com_log_path' in request['source']:
        request['source']['com_log_path'] = str(v_src)
    request['delivery']['destination'] = str(v_dest)
    receipt_path = stage / 'classic_receipt.json'
    atomic_json(receipt_path, {
        'schema': 'factory-job-receipt-v2',
        'job_id': PLC_VER_ID,
        'execution_kind': 'NATIVE',
        'request': request,
        'audit': {'kind': 'NATIVE', 'verified': True},
        'result': {
            'schema': 'factory-classic-legacy-result-v1',
            'direct_output': True,
            'source_unchanged': True,
            'cleanup_proven': True,
            'source_mode': 'ORIGINAL',
            'source_path': str(v_src),
            'output_path': str(v_out),
            'run_id': 'demo-classic-v01',
            'run_started_utc': started,
            'exported': len(awl_blocks),
            'remaining': 0,
            'protected': 0,
            'raw_files': raw_files,
        },
    })
    receipt_sha = digest(receipt_path)
    refs.append({
        'relative_path': 'RECEIPT.json',
        'original_member': 'RECEIPT.json',
        'source': receipt_path,
        'sha256': receipt_sha,
        'bytes': receipt_path.stat().st_size,
    })
    return refs, receipt_path, receipt_sha


def _build_starter_payload(stage: Path, ver_tag: str, *, ramp_up: str, ramp_down: str, max_rpm: str, current_lim: str) -> list[dict]:
    """Create a complete synthetic STARTER SINAMICS G120C RAW payload."""
    xml_root = stage / f'starter_xml_{ver_tag}'
    do_dir = xml_root / '01_Conveyor_G120C' / 'Control_Unit'
    do_dir.mkdir(parents=True, exist_ok=True)

    symbols_xml = f'''<?xml version="1.0" encoding="utf-8"?>
<ISymbol>
  <Symbol Name="r18[0]"><Value Type="VT_UI4" Value="4701300"/><ESSymbolDescr><VarInitDefVal Type="VT_UI4" Value="4701300"/></ESSymbolDescr></Symbol>
  <Symbol Name="r206[0]"><Value Type="VT_R4" Value="4.0"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="4.0"/></ESSymbolDescr></Symbol>
  <Symbol Name="r207[0]"><Value Type="VT_R4" Value="10.2"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="10.2"/></ESSymbolDescr></Symbol>
  <Symbol Name="p300[0]"><Value Type="VT_UI4" Value="1"/><ESSymbolDescr><VarInitDefVal Type="VT_UI4" Value="1"/></ESSymbolDescr></Symbol>
  <Symbol Name="p304[0]"><Value Type="VT_R4" Value="400.0"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="400.0"/></ESSymbolDescr></Symbol>
  <Symbol Name="p305[0]"><Value Type="VT_R4" Value="8.4"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="8.4"/></ESSymbolDescr></Symbol>
  <Symbol Name="p307[0]"><Value Type="VT_R4" Value="4.0"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="4.0"/></ESSymbolDescr></Symbol>
  <Symbol Name="p310[0]"><Value Type="VT_R4" Value="50.0"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="50.0"/></ESSymbolDescr></Symbol>
  <Symbol Name="p311[0]"><Value Type="VT_R4" Value="1450.0"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="1450.0"/></ESSymbolDescr></Symbol>
  <Symbol Name="p640[0]"><Value Type="VT_R4" Value="{current_lim}"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="12.0"/></ESSymbolDescr></Symbol>
  <Symbol Name="p731[0]"><Value Type="VT_UI4" Value="3407874"/><ESSymbolDescr><VarInitDefVal Type="VT_UI4" Value="3407874"/></ESSymbolDescr></Symbol>
  <Symbol Name="p732[0]"><Value Type="VT_UI4" Value="3407875"/><ESSymbolDescr><VarInitDefVal Type="VT_UI4" Value="3407875"/></ESSymbolDescr></Symbol>
  <Symbol Name="p840[0]"><Value Type="VT_UI4" Value="136970240"/><ESSymbolDescr><VarInitDefVal Type="VT_UI4" Value="0"/></ESSymbolDescr></Symbol>
  <Symbol Name="p922[0]"><Value Type="VT_UI4" Value="352"/><ESSymbolDescr><VarInitDefVal Type="VT_UI4" Value="1"/></ESSymbolDescr></Symbol>
  <Symbol Name="p1070[0]"><Value Type="VT_UI4" Value="134348801"/><ESSymbolDescr><VarInitDefVal Type="VT_UI4" Value="0"/></ESSymbolDescr></Symbol>
  <Symbol Name="p1082[0]"><Value Type="VT_R4" Value="{max_rpm}"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="1500.0"/></ESSymbolDescr></Symbol>
  <Symbol Name="p1120[0]"><Value Type="VT_R4" Value="{ramp_up}"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="10.0"/></ESSymbolDescr></Symbol>
  <Symbol Name="p1121[0]"><Value Type="VT_R4" Value="{ramp_down}"/><ESSymbolDescr><VarInitDefVal Type="VT_R4" Value="10.0"/></ESSymbolDescr></Symbol>
  <Symbol Name="p1300[0]"><Value Type="VT_UI4" Value="20"/><ESSymbolDescr><VarInitDefVal Type="VT_UI4" Value="0"/></ESSymbolDescr></Symbol>
</ISymbol>
'''
    topo_xml = '''<?xml version="1.0" encoding="utf-8"?>
<Topology>
  <Component Name="Conveyor_G120C" Type="SINAMICS G120C PN 4.0 kW" OrderNumber="6SL3210-1KE18-8UF1"/>
</Topology>
'''
    (do_dir / 'ISymbol.xml').write_text(symbols_xml, encoding='utf-8')
    (xml_root / '01_Conveyor_G120C' / 'ISATopologyNavigate.xml').write_text(topo_xml, encoding='utf-8')

    com_meta = {
        'devices': [{
            'device_name': 'Conveyor_G120C',
            'device_folder': '01_Conveyor_G120C',
            'type_name': 'SINAMICS G120C PN',
            'external_type_name': '6SL3210-1KE18-8UF1',
            'bus_address': '192.168.0.21',
            'xml_files_expected': 2,
            'drive_objects': [{
                'name': 'Control_Unit',
                'parameters': [
                    {'number': 840, 'index': 0, 'name': 'p840[0]', 'read_only': False, 'act_value': '2090:0 (r2090.0)', 'init_value': '0', 'comment': 'BI: ON / OFF1', 'dimension': '', 'reason': 'bico'},
                    {'number': 1070, 'index': 0, 'name': 'p1070[0]', 'read_only': False, 'act_value': '2050:1 (r2050[1])', 'init_value': '0', 'comment': 'CI: Main setpoint', 'dimension': '', 'reason': 'bico'},
                    {'number': 731, 'index': 0, 'name': 'p731[0]', 'read_only': False, 'act_value': '52:2 (r52.2)', 'init_value': '52:2', 'comment': 'BI: CU signal source for terminal DO 0 (Running)', 'dimension': '', 'reason': 'bico'},
                    {'number': 732, 'index': 0, 'name': 'p732[0]', 'read_only': False, 'act_value': '52:3 (r52.3)', 'init_value': '52:3', 'comment': 'BI: CU signal source for terminal DO 1 (Fault)', 'dimension': '', 'reason': 'bico'},
                    {'number': 1120, 'index': 0, 'name': 'p1120[0]', 'read_only': False, 'act_value': ramp_up, 'init_value': '10.0', 'comment': 'Ramp-function generator ramp-up time', 'dimension': 's', 'reason': 'changed'},
                    {'number': 1121, 'index': 0, 'name': 'p1121[0]', 'read_only': False, 'act_value': ramp_down, 'init_value': '10.0', 'comment': 'Ramp-function generator ramp-down time', 'dimension': 's', 'reason': 'changed'},
                    {'number': 1082, 'index': 0, 'name': 'p1082[0]', 'read_only': False, 'act_value': max_rpm, 'init_value': '1500.0', 'comment': 'Maximum speed', 'dimension': 'rpm', 'reason': 'changed'},
                    {'number': 640, 'index': 0, 'name': 'p640[0]', 'read_only': False, 'act_value': current_lim, 'init_value': '12.0', 'comment': 'Current limit', 'dimension': 'A', 'reason': 'changed'},
                ],
            }],
        }],
    }
    parsed = parse_starter_xml_export(xml_root, com_enrichment=com_meta)
    ws = stage / f'starter_ws_{ver_tag}'
    ws.mkdir(parents=True, exist_ok=True)
    job_id = DRIVE_VER1_ID if ver_tag == 'v01' else DRIVE_VER2_ID
    out_dir = ws / 'state/jobs/starter' / job_id
    published = publish_starter_artifacts(
        out_dir, ws, parsed,
        worker_status={'ok': True, 'starter_version': '5.4'},
        provenance={'source_unchanged': True},
        xml_root=xml_root,
    )
    refs = []
    for entry in published:
        rel_full = entry['path']
        src = ws / rel_full
        refs.append({
            'relative_path': rel_full,
            'source': src,
            'sha256': entry['sha256'],
            'bytes': entry['bytes'],
        })
    return refs


def _build_winccflex_payload(stage: Path) -> list[dict]:
    """Create a complete synthetic WinCC flexible 2008 export via the real export_panel."""
    def i32(n: int) -> bytes:
        return pack('<i', n)

    def lstr(s: str) -> bytes:
        raw = s.encode('utf-8')
        n, prefix = len(raw), bytearray()
        while n >= 128:
            prefix.append((n & 127) | 128)
            n >>= 7
        return bytes(prefix) + bytes([n]) + raw

    def txt(s: str) -> bytes:
        return b'\x0e' + lstr(s)

    def frame(pairs: list[tuple[str, bytes]], marker: int = 5) -> str:
        body = lstr('Start') + bytes([marker]) + i32(len(pairs))
        body += b''.join(txt(k) + v for k, v in pairs)
        return (i32(16 + len(body)) + bytes(12) + body + lstr('TypeInfo')).hex()

    def uid(n: int) -> str:
        return str(UUID(int=0xDE000000 + n))

    def basic(n: int, parent: int | None, name: str, code: int) -> dict:
        return dict(SessionId=-1, ObjId=uid(n), ObjName=name, ObjTypeCode=code,
                    ParentId=uid(parent) if parent else None, Deleted=False, Destroyed=False, Prototype=False)

    def obj(n: int, **fields) -> dict:
        return dict(FkColSessionId=-1, Id=uid(n), **fields)

    def ref_text(text_id_num: int) -> bytes:
        return b'\x13' + i32(103) + UUID(int=0xDE000000 + text_id_num).bytes_le

    def text_row(n: int, en: str, ru: str) -> dict:
        return obj(n, Language0=ru, TextHashtable=frame([
            ('en-US', txt(f'<text>{en}</text>')),
            ('ru-RU', txt(f'<text>{ru}</text>')),
        ], 17))

    q = {f'Q{i:02}': [] for i in range(1, 23)}
    q['Q01'] = [dict(DeviceType='Siemens.Simatic.Hmi.Utah.DeviceProxy_MP277_10_Touch_V2')]
    q['Q02'] = [dict(Language='en-US', Name='English (United States)'), dict(Language='ru-RU', Name='Russian (Russia)')]
    q['Q06'] = [
        text_row(201, 'DEMO LINE 01 - CONVEYOR CONTROL', 'ЛИНИЯ 01 - УПРАВЛЕНИЕ КОНВЕЙЕРОМ'),
        text_row(202, 'START MOTOR M1', 'ПУСК ДВИГАТЕЛЯ M1'),
        text_row(203, 'STOP MOTOR M1', 'СТОП ДВИГАТЕЛЯ M1'),
        text_row(204, 'Speed Setpoint (rpm)', 'Уставка скорости (об/мин)'),
        text_row(205, 'Motor M1 Current (A)', 'Ток двигателя M1 (А)'),
        text_row(206, 'Drive Diagnostics', 'Диагностика привода'),
        text_row(207, 'Motor M1 thermal overload trip', 'Перегрузка двигателя M1'),
        text_row(208, 'Emergency stop circuit active', 'Активен аварийный стоп E-Stop'),
        text_row(209, 'SINAMICS G120C PROFINET fault', 'Авария связи с приводом G120C'),
        text_row(210, 'Stopped', 'Остановлен'),
        text_row(211, 'Manual', 'Ручной'),
        text_row(212, 'Automatic', 'Автоматический'),
        text_row(213, 'Fault', 'Авария'),
        text_row(214, 'Back to Main', 'На главный экран'),
    ]
    q['Q07'] = [dict(Id=uid(50), ObjName='PLC_S7_315_PN', Driver='SIMATIC S7 300/400', Parameter='IP=192.168.0.10 Rack=0 Slot=2')]
    q['Q08'] = [
        dict(TagId=uid(61), ObjName='Motor_M1_Start', ConnectionId=uid(50), connectionName='PLC_S7_315_PN', Address='I 0.0', dataType='Bool'),
        dict(TagId=uid(62), ObjName='Motor_M1_Run', ConnectionId=uid(50), connectionName='PLC_S7_315_PN', Address='Q 1.0', dataType='Bool'),
        dict(TagId=uid(63), ObjName='Drive_SpeedRef_rpm', ConnectionId=uid(50), connectionName='PLC_S7_315_PN', Address='DB 10 DBW 0', dataType='Int'),
        dict(TagId=uid(64), ObjName='Motor_M1_Current_A', ConnectionId=uid(50), connectionName='PLC_S7_315_PN', Address='DB 10 DBW 2', dataType='Int'),
        dict(TagId=uid(65), ObjName='Line_Fault_Active', ConnectionId=uid(50), connectionName='PLC_S7_315_PN', Address='I 0.4', dataType='Bool'),
        dict(TagId=uid(66), ObjName='HMI_EstimatedThroughput', dataType='Real.Internal'),
    ]
    q['Q11'] = [
        obj(71, MessageNumber=101, ObjName='Alarm_Overload', DefaultTextId=uid(207), TriggerTagId=uid(65), TriggerBit=0),
        obj(72, MessageNumber=102, ObjName='Alarm_EStop', DefaultTextId=uid(208), TriggerTagId=uid(65), TriggerBit=1),
        obj(73, MessageNumber=103, ObjName='Alarm_DriveComm', DefaultTextId=uid(209), TriggerTagId=uid(65), TriggerBit=2),
    ]
    q['Q13'] = [
        dict(Id=uid(80), ObjName='ConveyorModeList', rangeId=uid(81), RangeFrom='0', RangeTo='0', ListRange='Decimal', kind='text', textId=uid(210)),
        dict(Id=uid(80), ObjName='ConveyorModeList', rangeId=uid(82), RangeFrom='1', RangeTo='1', ListRange='Decimal', kind='text', textId=uid(211)),
        dict(Id=uid(80), ObjName='ConveyorModeList', rangeId=uid(83), RangeFrom='2', RangeTo='2', ListRange='Decimal', kind='text', textId=uid(212)),
        dict(Id=uid(80), ObjName='ConveyorModeList', rangeId=uid(84), RangeFrom='3', RangeTo='3', ListRange='Decimal', kind='text', textId=uid(213)),
    ]
    q['Q14'] = [dict(
        Id=uid(90), ObjName='CalcLineThroughput', ScriptType='Sub',
        body=(
            "' Synthetic VBScript example for Demo Line 01\n"
            "Sub CalcLineThroughput()\n"
            "  If SmartTags(\"Motor_M1_Run\") Then\n"
            "    SmartTags(\"HMI_EstimatedThroughput\") = SmartTags(\"Drive_SpeedRef_rpm\") * 0.042\n"
            "  Else\n"
            "    SmartTags(\"HMI_EstimatedThroughput\") = 0.0\n"
            "  End If\n"
            "End Sub\n"
        ),
    )]
    q['Q15'] = [
        obj(1, ObjName='01_Main_Conveyor', Number=1, ByteBlob=frame([])),
        obj(2, ObjName='02_Drive_Diagnostics', Number=2, ByteBlob=frame([])),
    ]
    q['Q16'] = [
        obj(11, ObjName='Title_Banner', HmiSubType='TextField', ParentId=uid(1), screenId=uid(1), Layer=0, LocationX=24, LocationY=18, SizeX=592, SizeY=44,
            ByteBlob=frame([('Text', ref_text(201))])),
        obj(12, ObjName='Btn_Start_M1', HmiSubType='Button', ParentId=uid(1), screenId=uid(1), Layer=0, LocationX=36, LocationY=96, SizeX=220, SizeY=64,
            ByteBlob=frame([('TextOn', ref_text(202))])),
        obj(13, ObjName='Btn_Stop_M1', HmiSubType='Button', ParentId=uid(1), screenId=uid(1), Layer=0, LocationX=284, LocationY=96, SizeX=220, SizeY=64,
            ByteBlob=frame([('TextOn', ref_text(203))])),
        obj(14, ObjName='IO_SpeedRef', HmiSubType='IOField', ParentId=uid(1), screenId=uid(1), Layer=0, LocationX=36, LocationY=196, SizeX=260, SizeY=48,
            ByteBlob=frame([('Text', ref_text(204))])),
        obj(15, ObjName='IO_MotorCurrent', HmiSubType='IOField', ParentId=uid(1), screenId=uid(1), Layer=0, LocationX=330, LocationY=196, SizeX=260, SizeY=48,
            ByteBlob=frame([('Text', ref_text(205))])),
        obj(16, ObjName='Btn_DriveDiag', HmiSubType='Button', ParentId=uid(1), screenId=uid(1), Layer=0, LocationX=36, LocationY=282, SizeX=260, SizeY=52,
            ByteBlob=frame([('TextOn', ref_text(206))])),
        obj(21, ObjName='Diag_Header', HmiSubType='TextField', ParentId=uid(2), screenId=uid(2), Layer=0, LocationX=24, LocationY=18, SizeX=592, SizeY=44,
            ByteBlob=frame([('Text', ref_text(206))])),
        obj(22, ObjName='Diag_Current', HmiSubType='IOField', ParentId=uid(2), screenId=uid(2), Layer=0, LocationX=36, LocationY=100, SizeX=260, SizeY=48,
            ByteBlob=frame([('Text', ref_text(205))])),
        obj(23, ObjName='Btn_BackMain', HmiSubType='Button', ParentId=uid(2), screenId=uid(2), Layer=0, LocationX=36, LocationY=282, SizeX=220, SizeY=52,
            ByteBlob=frame([('TextOn', ref_text(214))])),
    ]
    q['Q17'] = [
        obj(101, ownerId=uid(12), HmiSubType='Siemens.Simatic.Hmi.Utah.Dynamics.EventScript',
            ByteBlob=frame([('ParentProperties', b'\x12' + i32(1) + txt('OnButtonDown'))])),
        obj(102, ownerId=uid(13), HmiSubType='Siemens.Simatic.Hmi.Utah.Dynamics.EventScript',
            ByteBlob=frame([('ParentProperties', b'\x12' + i32(1) + txt('OnButtonDown'))])),
        obj(103, ownerId=uid(16), HmiSubType='Siemens.Simatic.Hmi.Utah.Dynamics.EventScript',
            ByteBlob=frame([('ParentProperties', b'\x12' + i32(1) + txt('OnButtonDown'))])),
    ]
    q['Q18'] = [
        dict(dynamicId=uid(101), entryId=uid(111), callPos=0, FunctionId=uid(121), functionName='SetBit', HmiObjectValueId=uid(61)),
        dict(dynamicId=uid(102), entryId=uid(112), callPos=0, FunctionId=uid(122), functionName='ResetBit', HmiObjectValueId=uid(61)),
        dict(dynamicId=uid(103), entryId=uid(113), callPos=0, FunctionId=uid(123), functionName='ActivateScreen', HmiObjectValueId=uid(2)),
    ]
    q['Q19'] = [
        basic(1, None, '01_Main_Conveyor', 101), basic(2, None, '02_Drive_Diagnostics', 101),
        basic(11, 1, 'Title_Banner', 102), basic(12, 1, 'Btn_Start_M1', 102), basic(13, 1, 'Btn_Stop_M1', 102),
        basic(14, 1, 'IO_SpeedRef', 102), basic(15, 1, 'IO_MotorCurrent', 102), basic(16, 1, 'Btn_DriveDiag', 102),
        basic(21, 2, 'Diag_Header', 102), basic(22, 2, 'Diag_Current', 102), basic(23, 2, 'Btn_BackMain', 102),
        basic(61, None, 'Motor_M1_Start', 108), basic(62, None, 'Motor_M1_Run', 108),
        basic(63, None, 'Drive_SpeedRef_rpm', 108), basic(64, None, 'Motor_M1_Current_A', 108),
        basic(65, None, 'Line_Fault_Active', 108), basic(66, None, 'HMI_EstimatedThroughput', 108),
        basic(121, None, 'SetBit', 107), basic(122, None, 'ResetBit', 107), basic(123, None, 'ActivateScreen', 107),
        *[basic(tid, None, f'Text_{tid}', 103) for tid in range(201, 215)],
    ]

    job_dir = stage / 'winccflex_out' / 'state/jobs/winccflex' / HMI_VER_ID
    panel_dir = job_dir / 'panels/mp277_panel'
    panel_result = export_panel(
        q,
        dict(slug='mp277_panel', station='MP277_Line01', profile='MP277_10_Touch', errors=[]),
        dict(expected_items=len(q['Q16']), sessions=[-1], attach_mode='ATTACH'),
        panel_dir,
    )
    summary = {
        'schema': WINCCFLEX_SUMMARY_SCHEMA,
        'panels': [panel_result],
        'counts': panel_result['counts'],
        'parse_completeness': panel_result['parse_completeness'],
    }
    atomic_json(job_dir / 'WINCCFLEX_SUMMARY.json', summary)
    atomic_json(job_dir / 'WINCCFLEX_EXPORT_STATUS.json', {
        'schema': 'factory-winccflex-status-v1',
        'parse_completeness': panel_result['parse_completeness'],
        'parse_errors': [],
        'remaining': [],
        'known_limitations': [],
    })

    refs = []
    root_ws = stage / 'winccflex_out'
    for path in sorted(job_dir.rglob('*')):
        if not path.is_file():
            continue
        refs.append({
            'relative_path': path.relative_to(root_ws).as_posix(),
            'source': path,
            'sha256': digest(path),
            'bytes': path.stat().st_size,
        })
    return refs


def build_demo_pack(destination: Path, *, overwrite: bool = False) -> dict:
    """Build and verify the synthetic Demo Line 01 portable ZIP pack."""
    destination = Path(destination).resolve()
    if destination.exists():
        if not overwrite:
            raise FileExistsError(destination)
        destination.unlink()
    destination.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        catalog = initialise(stage / 'Library')
        payloads: dict[str, list[dict]] = {}

        # 1. STEP 7 Classic PLC (with receipt pinned for portable_classic)
        plc = catalog.register_project(
            'DemoLine_01_PLC', 'STEP7_CLASSIC',
            {'synthetic_demo': 'demoline-01-plc'},
            project_pack_id=PLC_PACK_ID,
        )
        plc_refs, plc_receipt_path, plc_receipt_sha = _build_classic_payload(stage)
        plc_v = catalog.add_version(
            plc['project_pack_id'], plc_receipt_sha, {'kind': 'synthetic_demo'},
            '2026-12-20T09:00:00Z', sum(r['bytes'] for r in plc_refs),
            'VERIFIED', 'COMPLETE', version_id=PLC_VER_ID,
            metadata={
                'receipt_reference': {'path': 'RECEIPT.json', 'sha256': plc_receipt_sha},
                'legacy_source': {'exact_version': 'STEP 7 Classic (Synthetic Demo)'},
            },
        )
        payloads[plc_v['version_id']] = plc_refs

        # 2. Siemens STARTER Drive (2 versions so Semantic Diff works immediately!)
        drive = catalog.register_project(
            'DemoLine_01_Drive_G120C', 'STARTER',
            {'synthetic_demo': 'demoline-01-drive', 'profile': STARTER_PROJECT_PROFILE},
            project_pack_id=DRIVE_PACK_ID,
        )
        drive_v1_refs = _build_starter_payload(stage, 'v01', ramp_up='5.0', ramp_down='4.0', max_rpm='1500.0', current_lim='12.0')
        drive_v1_hash = hashlib.sha256(json.dumps([r['sha256'] for r in drive_v1_refs]).encode()).hexdigest()
        dv1 = catalog.add_version(
            drive['project_pack_id'], drive_v1_hash, {'kind': 'synthetic_demo'},
            '2026-12-10T08:30:00Z', sum(r['bytes'] for r in drive_v1_refs),
            'VERIFIED', 'COMPLETE', version_id=DRIVE_VER1_ID,
        )
        payloads[dv1['version_id']] = drive_v1_refs

        drive_v2_refs = _build_starter_payload(stage, 'v02', ramp_up='8.0', ramp_down='4.5', max_rpm='1480.0', current_lim='12.6')
        drive_v2_hash = hashlib.sha256(json.dumps([r['sha256'] for r in drive_v2_refs]).encode()).hexdigest()
        dv2 = catalog.add_version(
            drive['project_pack_id'], drive_v2_hash, {'kind': 'synthetic_demo'},
            '2026-12-20T11:15:00Z', sum(r['bytes'] for r in drive_v2_refs),
            'VERIFIED', 'COMPLETE', version_id=DRIVE_VER2_ID,
        )
        payloads[dv2['version_id']] = drive_v2_refs
        catalog.set_primary_version(drive['project_pack_id'], dv2['version_id'])

        # 3. WinCC flexible 2008 HMI Panel
        hmi = catalog.register_project(
            'DemoLine_01_HMI_MP277', 'WINCC_FLEXIBLE',
            {'synthetic_demo': 'demoline-01-hmi'},
            project_pack_id=HMI_PACK_ID,
        )
        hmi_refs = _build_winccflex_payload(stage)
        hmi_hash = hashlib.sha256(json.dumps([r['sha256'] for r in hmi_refs]).encode()).hexdigest()
        hv = catalog.add_version(
            hmi['project_pack_id'], hmi_hash, {'kind': 'synthetic_demo'},
            '2026-12-20T10:30:00Z', sum(r['bytes'] for r in hmi_refs),
            'VERIFIED', 'COMPLETE', version_id=HMI_VER_ID,
        )
        payloads[hv['version_id']] = hmi_refs

        # 4. System Pack + Searchable PDF Schematic
        system = catalog.create_system(
            'Demo Line 01 — Conveyor & Drive',
            [plc['project_pack_id'], drive['project_pack_id'], hmi['project_pack_id']],
        )
        pdf_path = stage / 'DemoLine_01_Circuit.pdf'
        pdf_path.write_bytes(_build_pdf_bytes())
        docs = Documents(catalog)
        rev = docs.import_pdf(
            pdf_path,
            display_name='DemoLine_01_Circuit.pdf',
            project_ids=[plc['project_pack_id']],
            system_ids=[system['system_id']],
        )
        docs.set_primary_revision(plc['project_pack_id'], rev['document_id'], rev['revision_id'])
        docs.set_primary_revision(None, rev['document_id'], rev['revision_id'], system_id=system['system_id'])

        report = export_packs(
            catalog,
            destination,
            [plc['project_pack_id'], drive['project_pack_id'], hmi['project_pack_id']],
            version_ids='all',
            system_ids=[system['system_id']],
            include_raw=True,
            include_documents=True,
            resolver=lambda version: payloads[version['version_id']],
        )
        inspection = inspect_archive(destination)
        if not inspection.get('verified'):
            raise RuntimeError('DEMO_PACK_VERIFICATION_FAILED')
        return {
            'path': str(destination),
            'bytes': destination.stat().st_size,
            'archive_sha256': inspection['archive_sha256'],
            'projects': len(inspection['manifest']['projects']),
            'systems': len(inspection['manifest'].get('systems', [])),
            'documents': len(inspection['manifest'].get('documents', [])),
            'versions': sum(len(p['versions']) for p in inspection['manifest']['projects']),
            'warnings': report.get('warnings', []),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--output',
        type=Path,
        default=ROOT / 'samples/DemoLine_01_PortablePack.zip',
        help='Output portable ZIP path',
    )
    parser.add_argument('--overwrite', action='store_true', help='Replace existing demo archive')
    args = parser.parse_args()
    summary = build_demo_pack(args.output, overwrite=args.overwrite)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
