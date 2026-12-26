"""Offline English SINAMICS parameter catalog, BICO decoder, and drive passport helpers.

Provides clean, self-contained engineering metadata for Siemens SINAMICS drives
(G120 / G120C / G120D / S120 / G130 / G150 / DCM) without depending on external
Siemens CHM/ACX runtime files:
- Original English STARTER parameter descriptions, default units, and categories
  for ~350+ core SINAMICS parameters (``p*`` and ``r*``).
- Exact SINAMICS packed ``VT_UI4`` BICO comparison (``1`` == ``65536``,
  ``param:bit`` == ``(param << 16) | bit``) to eliminate false-positive
  "changed" flags and trivial constant-1 BICO noise.
- Human-readable decoding of standard BICO sources (DI/DO/AI/AO, ZSW1/ZSW2,
  PROFIdrive STW1/STW2/PZD, actual speed/current/torque) and common enums
  (``p1300``, ``p922``, ``p300``, ``p601``, ``p1215``, ``p100``, ``r2``).
- Safe firmware/IP formatting and XML device header parsing (``OutputTypeName``,
  ``Package``, ``BusAddress``).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

# Category constants aligned with Siemens STARTER engineering tree sections.
CAT_HARDWARE = 'hardware_motor'
CAT_CONTROL = 'control_limits'
CAT_IO_BICO = 'io_bico'
CAT_COMM = 'comm_pzd'
CAT_DIAG = 'diagnostics'
CAT_SAFETY = 'safety'
CAT_OTHER = 'expert'

STARTER_INDEX_ARTIFACTS = {
    'drive_params.csv': 'DriveParameters',
    'bico_links.csv': 'BICO',
    'topology.json': 'Topology',
    'starter_summary.json': 'Summary',
    'starter_export_status.json': 'ExportStatus',
    'isymbol.xml': 'DriveParameters',
    'isatopologynavigate.xml': 'Topology',
}


def starter_index_artifact(hit):
    """Identify a STARTER member and its type from index IDs or member provenance."""
    provenance = hit.get('provenance') or {}
    for candidate in (hit.get('logical_object_id'), provenance.get('member'),
                      hit.get('object_id'), provenance.get('relative_path')):
        member = str(candidate or '').replace('\\', '/')
        parts = member.casefold().split('/')
        if artifact_type := STARTER_INDEX_ARTIFACTS.get(parts[-1]):
            return member, artifact_type
        if 'starter' in parts[:-1]:
            return member, 'Artifact'
    return None


# Core SINAMICS parameter dictionary: base_key ('p1120', 'r2', ...) -> (English name, unit, category)
# Original Siemens STARTER English terminology.
SINAMICS_PARAM_CATALOG: dict[str, tuple[str, str, str]] = {
    # --- Operating display, access, commissioning & identification (0..199) ---
    'r2': ('Drive operating display', '', CAT_DIAG),
    'p3': ('Access level', '', CAT_HARDWARE),
    'p4': ('Parameter filter', '', CAT_HARDWARE),
    'p10': ('Drive commissioning parameter filter', '', CAT_HARDWARE),
    'p14': ('Simulation mode', '', CAT_DIAG),
    'p15': ('Macro drive unit', '', CAT_HARDWARE),
    'r18': ('Control Unit firmware version', '', CAT_HARDWARE),
    'r20': ('Speed setpoint smoothed', 'rpm', CAT_DIAG),
    'r21': ('Actual speed smoothed', 'rpm', CAT_DIAG),
    'r22': ('Actual speed rpm smoothed', 'rpm', CAT_DIAG),
    'r24': ('Output frequency smoothed', 'Hz', CAT_DIAG),
    'r25': ('Output voltage smoothed', 'Vrms', CAT_DIAG),
    'r26': ('DC link voltage smoothed', 'V', CAT_DIAG),
    'r27': ('Absolute actual current smoothed', 'Arms', CAT_DIAG),
    'r29': ('Current actual value field-generating', 'Arms', CAT_DIAG),
    'r30': ('Current actual value torque-generating', 'Arms', CAT_DIAG),
    'r31': ('Actual torque smoothed', 'Nm', CAT_DIAG),
    'r32': ('Active power actual value smoothed', 'kW', CAT_DIAG),
    'r34': ('Motor utilization thermal', '%', CAT_DIAG),
    'r35': ('Motor temperature', '°C', CAT_DIAG),
    'r36': ('Power unit overload I2t', '%', CAT_DIAG),
    'r37': ('Power unit temperatures', '°C', CAT_DIAG),
    'r39': ('Energy balance', 'kWh', CAT_DIAG),
    'r46': ('CO/BO: Missing enable signals', '', CAT_DIAG),
    'r50': ('CO/BO: Active command data set (CDS)', '', CAT_CONTROL),
    'r51': ('CO/BO: Active drive data set (DDS)', '', CAT_CONTROL),
    'r52': ('CO/BO: Status word 1 (ZSW1)', '', CAT_IO_BICO),
    'r53': ('CO/BO: Status word 2 (ZSW2)', '', CAT_IO_BICO),
    'r54': ('CO/BO: Control word 1 (STW1)', '', CAT_IO_BICO),
    'r55': ('CO/BO: Control word 2 (STW2)', '', CAT_IO_BICO),
    'r56': ('CO/BO: Status word closed-loop control', '', CAT_DIAG),
    'r61': ('Actual speed unsmoothed', 'rpm', CAT_DIAG),
    'r63': ('Actual speed value', 'rpm', CAT_DIAG),
    'r66': ('Output frequency', 'Hz', CAT_DIAG),
    'r68': ('Absolute current actual value', 'Arms', CAT_DIAG),
    'r70': ('Actual DC link voltage', 'V', CAT_DIAG),
    'r72': ('Output voltage', 'Vrms', CAT_DIAG),
    'r80': ('Torque actual value', 'Nm', CAT_DIAG),
    'p97': ('Select drive object type', '', CAT_HARDWARE),
    'p100': ('IEC/NEMA motor standards', '', CAT_HARDWARE),
    'p105': ('Activate/deactivate drive object', '', CAT_HARDWARE),
    'p107': ('Drive object type', '', CAT_HARDWARE),
    'p108': ('Drive object function module', '', CAT_HARDWARE),
    'p112': ('Sampling times default setting', '', CAT_CONTROL),
    'p115': ('Sampling times for internal control loops', 'us', CAT_CONTROL),
    'p121': ('Power unit component number', '', CAT_HARDWARE),
    'p131': ('Power unit connection', '', CAT_HARDWARE),
    'p141': ('Encoder 1 component number', '', CAT_HARDWARE),
    'p142': ('Encoder 2 component number', '', CAT_HARDWARE),
    'p170': ('Number of Command Data Sets (CDS)', '', CAT_CONTROL),
    'p180': ('Number of Drive Data Sets (DDS)', '', CAT_CONTROL),
    'p186': ('Motor Data Sets (MDS) number', '', CAT_HARDWARE),
    'p187': ('Encoder 1 Encoder Data Set number', '', CAT_HARDWARE),
    'p188': ('Encoder 2 Encoder Data Set number', '', CAT_HARDWARE),

    # --- Power unit / hardware ratings (200..299) ---
    'r200': ('Power unit code number actual', '', CAT_HARDWARE),
    'p201': ('Power unit code number', '', CAT_HARDWARE),
    'r203': ('Power unit type actual', '', CAT_HARDWARE),
    'r204': ('Power unit hardware properties', '', CAT_HARDWARE),
    'p205': ('Power unit application', '', CAT_HARDWARE),
    'r206': ('Rated power unit power', 'kW', CAT_HARDWARE),
    'r207': ('Rated power unit current', 'Arms', CAT_HARDWARE),
    'r208': ('Rated power unit line supply voltage', 'Vrms', CAT_HARDWARE),
    'r209': ('Power unit maximum current', 'Arms', CAT_HARDWARE),
    'p210': ('Drive unit line supply voltage', 'Vrms', CAT_HARDWARE),
    'p212': ('Power unit line supply frequency', 'Hz', CAT_HARDWARE),
    'p219': ('Braking resistor braking power', 'kW', CAT_HARDWARE),
    'p230': ('Drive filter type motor side', '', CAT_HARDWARE),
    'p233': ('Power unit motor reactor', 'mH', CAT_HARDWARE),
    'p290': ('Power unit overload response', '', CAT_CONTROL),

    # --- Motor nameplate and equivalent circuit (300..399) ---
    'p300': ('Motor type selection', '', CAT_HARDWARE),
    'p301': ('Motor code number selection', '', CAT_HARDWARE),
    'p302': ('Parallel-connected motors number', '', CAT_HARDWARE),
    'p304': ('Rated motor voltage', 'Vrms', CAT_HARDWARE),
    'p305': ('Rated motor current', 'Arms', CAT_HARDWARE),
    'p306': ('Number of motors connected in parallel', '', CAT_HARDWARE),
    'p307': ('Rated motor power', 'kW', CAT_HARDWARE),
    'p308': ('Rated motor power factor', '', CAT_HARDWARE),
    'p309': ('Rated motor efficiency', '%', CAT_HARDWARE),
    'p310': ('Rated motor frequency', 'Hz', CAT_HARDWARE),
    'p311': ('Rated motor speed', 'rpm', CAT_HARDWARE),
    'p312': ('Rated motor torque', 'Nm', CAT_HARDWARE),
    'r313': ('Motor pole pair number actual', '', CAT_HARDWARE),
    'p314': ('Motor pole pair number', '', CAT_HARDWARE),
    'p316': ('Motor torque constant', 'Nm/A', CAT_HARDWARE),
    'p318': ('Motor stall current', 'Arms', CAT_HARDWARE),
    'p320': ('Motor rated magnetizing current / short-circuit current', 'Arms', CAT_HARDWARE),
    'p322': ('Maximum motor speed', 'rpm', CAT_HARDWARE),
    'p323': ('Maximum motor current', 'Arms', CAT_HARDWARE),
    'p326': ('Motor stall torque correction factor', '%', CAT_HARDWARE),
    'p335': ('Motor cooling type', '', CAT_HARDWARE),
    'p340': ('Automatic calculation motor/control parameters', '', CAT_HARDWARE),
    'p341': ('Motor moment of inertia', 'kg*m2', CAT_HARDWARE),
    'p342': ('Ratio between the total and motor moment of inertia', '', CAT_CONTROL),
    'p350': ('Motor stator resistance cold', 'Ohm', CAT_HARDWARE),
    'p354': ('Motor rotor resistance cold', 'Ohm', CAT_HARDWARE),
    'p356': ('Motor stator leakage inductance', 'mH', CAT_HARDWARE),
    'p358': ('Motor rotor leakage inductance', 'mH', CAT_HARDWARE),
    'p360': ('Motor magnetizing inductance', 'mH', CAT_HARDWARE),

    # --- Encoder configuration (400..499) ---
    'p400': ('Encoder type selection', '', CAT_HARDWARE),
    'p404': ('Encoder configuration effective', '', CAT_HARDWARE),
    'p405': ('Square-wave encoder track A/B', '', CAT_HARDWARE),
    'p407': ('Linear encoder grid division', 'nm', CAT_HARDWARE),
    'p408': ('Rotary encoder pulse number', '', CAT_HARDWARE),
    'p410': ('Encoder inversion actual value', '', CAT_HARDWARE),
    'p418': ('Fine resolution Gx_XIST1 (in bits)', '', CAT_HARDWARE),
    'p419': ('Fine resolution absolute value Gx_XIST2 (in bits)', '', CAT_HARDWARE),
    'p421': ('Absolute encoder rotary multiturn resolution', '', CAT_HARDWARE),
    'p423': ('Absolute encoder linear resolution', '', CAT_HARDWARE),
    'p425': ('Rotary encoder zero marks', '', CAT_HARDWARE),
    'p431': ('Commutation angle offset', 'deg', CAT_HARDWARE),
    'p432': ('Gear factor encoder numerator', '', CAT_HARDWARE),
    'p433': ('Gear factor encoder denominator', '', CAT_HARDWARE),
    'r482': ('Encoder position actual value Gn_XIST1', '', CAT_DIAG),
    'r483': ('Encoder position actual value Gn_XIST2', '', CAT_DIAG),

    # --- Thermal monitoring & current limits (600..699) ---
    'p601': ('Motor temperature sensor type', '', CAT_HARDWARE),
    'p604': ('Mot_temp_mod 2/sensor alarm threshold', '°C', CAT_CONTROL),
    'p605': ('Mot_temp_mod 1/2/sensor threshold and temperature value', '°C', CAT_CONTROL),
    'p610': ('Motor overtemperature response', '', CAT_CONTROL),
    'p611': ('I2t motor model thermal time constant', 's', CAT_CONTROL),
    'p612': ('Mot_temp_mod activation', '', CAT_CONTROL),
    'p625': ('Motor ambient temperature during commissioning', '°C', CAT_HARDWARE),
    'p640': ('Current limit', 'Arms', CAT_CONTROL),
    'p641': ('CI: Current limit variable', '', CAT_IO_BICO),

    # --- Terminals DI / DO / AI / AO (700..799) ---
    'p700': ('Selection of command source (legacy)', '', CAT_IO_BICO),
    'p701': ('Function of digital input 0', '', CAT_IO_BICO),
    'p702': ('Function of digital input 1', '', CAT_IO_BICO),
    'p703': ('Function of digital input 2', '', CAT_IO_BICO),
    'p704': ('Function of digital input 3', '', CAT_IO_BICO),
    'r721': ('CO/BO: CU digital inputs status', '', CAT_IO_BICO),
    'r722': ('CO/BO: CU digital inputs status', '', CAT_IO_BICO),
    'p724': ('CU digital inputs debounce time', 'ms', CAT_IO_BICO),
    'p725': ('CU PNP/NPN digital inputs', '', CAT_IO_BICO),
    'p728': ('CU set input or output (DI/DO)', '', CAT_IO_BICO),
    'p730': ('BI: CU signal source for terminal DO 0', '', CAT_IO_BICO),
    'p731': ('BI: CU signal source for terminal DO 1', '', CAT_IO_BICO),
    'p732': ('BI: CU signal source for terminal DO 2', '', CAT_IO_BICO),
    'p733': ('BI: CU signal source for terminal DO 3', '', CAT_IO_BICO),
    'r747': ('CO/BO: CU digital outputs status', '', CAT_IO_BICO),
    'p748': ('CU invert digital outputs', '', CAT_IO_BICO),
    'r751': ('BO: CU analog inputs status', '', CAT_IO_BICO),
    'r752': ('CU analog inputs actual input voltage/current', 'V/mA', CAT_IO_BICO),
    'p753': ('CU analog inputs smoothing time constant', 'ms', CAT_IO_BICO),
    'r755': ('CO: CU analog inputs actual value in percent', '%', CAT_IO_BICO),
    'p756': ('CU analog inputs type', '', CAT_IO_BICO),
    'p757': ('CU analog inputs characteristic value x1', 'V/mA', CAT_IO_BICO),
    'p758': ('CU analog inputs characteristic value y1', '%', CAT_IO_BICO),
    'p759': ('CU analog inputs characteristic value x2', 'V/mA', CAT_IO_BICO),
    'p760': ('CU analog inputs characteristic value y2', '%', CAT_IO_BICO),
    'p761': ('CU analog inputs wire breakage monitoring response threshold', 'V/mA', CAT_IO_BICO),
    'p771': ('CI: CU analog outputs signal source', '', CAT_IO_BICO),
    'p773': ('CU analog outputs smoothing time constant', 'ms', CAT_IO_BICO),
    'r774': ('CO: CU analog outputs actual output voltage/current', 'V/mA', CAT_IO_BICO),
    'p776': ('CU analog outputs type', '', CAT_IO_BICO),
    'p777': ('CU analog outputs characteristic value x1', '%', CAT_IO_BICO),
    'p778': ('CU analog outputs characteristic value y1', 'V/mA', CAT_IO_BICO),
    'p779': ('CU analog outputs characteristic value x2', '%', CAT_IO_BICO),
    'p780': ('CU analog outputs characteristic value y2', 'V/mA', CAT_IO_BICO),

    # --- Command sources & control enables (800..899) ---
    'p806': ('BI: Inhibit master control', '', CAT_IO_BICO),
    'p810': ('BI: Command data set selection CDS bit 0', '', CAT_IO_BICO),
    'p811': ('BI: Command data set selection CDS bit 1', '', CAT_IO_BICO),
    'p820': ('BI: Drive data set selection DDS bit 0', '', CAT_IO_BICO),
    'p821': ('BI: Drive data set selection DDS bit 1', '', CAT_IO_BICO),
    'p840': ('BI: ON / OFF (OFF1)', '', CAT_IO_BICO),
    'p842': ('BI: ON reverse / OFF1', '', CAT_IO_BICO),
    'p844': ('BI: No coast-down / coast-down (OFF2) signal source 1', '', CAT_IO_BICO),
    'p845': ('BI: No coast-down / coast-down (OFF2) signal source 2', '', CAT_IO_BICO),
    'p848': ('BI: No Quick Stop / Quick Stop (OFF3) signal source 1', '', CAT_IO_BICO),
    'p849': ('BI: No Quick Stop / Quick Stop (OFF3) signal source 2', '', CAT_IO_BICO),
    'p852': ('BI: Enable operation / inhibit operation', '', CAT_IO_BICO),
    'p854': ('BI: Control by PLC / no control by PLC', '', CAT_IO_BICO),
    'p855': ('BI: Unconditionally release holding brake', '', CAT_IO_BICO),
    'p856': ('BI: Speed controller enable', '', CAT_IO_BICO),
    'p858': ('BI: Unconditionally close holding brake', '', CAT_IO_BICO),
    'p860': ('BI: Line contactor feedback signal', '', CAT_IO_BICO),
    'p864': ('BI: Infeed operation', '', CAT_IO_BICO),
    'r899': ('CO/BO: Status word sequence control', '', CAT_DIAG),

    # --- PROFIdrive / Fieldbus / Fault buffer (900..999) ---
    'p918': ('PROFIBUS address', '', CAT_COMM),
    'p922': ('PROFIdrive PZD telegram selection', '', CAT_COMM),
    'p925': ('Number of controller sign-of-life failures which can be tolerated', '', CAT_COMM),
    'r944': ('Counter for fault buffer changes', '', CAT_DIAG),
    'r945': ('Fault code', '', CAT_DIAG),
    'r947': ('Fault number', '', CAT_DIAG),
    'r949': ('Fault value', '', CAT_DIAG),
    'r963': ('PROFIBUS baud rate', '', CAT_COMM),
    'r964': ('Firmware version / Device identification', '', CAT_HARDWARE),
    'r965': ('PROFIdrive profile number', '', CAT_COMM),
    'r967': ('PROFIdrive Control word 1 (STW1)', '', CAT_COMM),
    'r968': ('PROFIdrive Status word 1 (ZSW1)', '', CAT_COMM),
    'p970': ('Reset drive parameters', '', CAT_HARDWARE),
    'p971': ('Save drive object parameters', '', CAT_HARDWARE),
    'p976': ('Load device parameter settings', '', CAT_HARDWARE),
    'p977': ('Save all parameters', '', CAT_HARDWARE),
    'p978': ('List of drive objects', '', CAT_COMM),

    # --- Setpoint channel, fixed speeds, jog, RFG (1000..1199) ---
    'p1000': ('Selection of frequency setpoint (legacy)', '', CAT_CONTROL),
    'p1001': ('CO: Fixed speed setpoint 1', 'rpm', CAT_CONTROL),
    'p1002': ('CO: Fixed speed setpoint 2', 'rpm', CAT_CONTROL),
    'p1003': ('CO: Fixed speed setpoint 3', 'rpm', CAT_CONTROL),
    'p1004': ('CO: Fixed speed setpoint 4', 'rpm', CAT_CONTROL),
    'p1005': ('CO: Fixed speed setpoint 5', 'rpm', CAT_CONTROL),
    'p1006': ('CO: Fixed speed setpoint 6', 'rpm', CAT_CONTROL),
    'p1007': ('CO: Fixed speed setpoint 7', 'rpm', CAT_CONTROL),
    'p1020': ('BI: Fixed speed setpoint selection bit 0', '', CAT_IO_BICO),
    'p1021': ('BI: Fixed speed setpoint selection bit 1', '', CAT_IO_BICO),
    'p1022': ('BI: Fixed speed setpoint selection bit 2', '', CAT_IO_BICO),
    'p1023': ('BI: Fixed speed setpoint selection bit 3', '', CAT_IO_BICO),
    'p1035': ('BI: Motorized potentiometer setpoint raise', '', CAT_IO_BICO),
    'p1036': ('BI: Motorized potentiometer setpoint lower', '', CAT_IO_BICO),
    'p1051': ('CI: Speed limit RFG positive direction of rotation', '', CAT_IO_BICO),
    'p1052': ('CI: Speed limit RFG negative direction of rotation', '', CAT_IO_BICO),
    'p1055': ('BI: Jog bit 0', '', CAT_IO_BICO),
    'p1056': ('BI: Jog bit 1', '', CAT_IO_BICO),
    'p1058': ('Jog 1 speed setpoint', 'rpm', CAT_CONTROL),
    'p1059': ('Jog 2 speed setpoint', 'rpm', CAT_CONTROL),
    'p1060': ('Jog ramp-up time', 's', CAT_CONTROL),
    'p1061': ('Jog ramp-down time', 's', CAT_CONTROL),
    'p1070': ('CI: Main setpoint', '', CAT_IO_BICO),
    'p1071': ('CI: Main setpoint scaling', '', CAT_IO_BICO),
    'p1075': ('CI: Supplementary setpoint', '', CAT_IO_BICO),
    'p1076': ('CI: Supplementary setpoint scaling', '', CAT_IO_BICO),
    'p1080': ('Minimum speed', 'rpm', CAT_CONTROL),
    'p1082': ('Maximum speed', 'rpm', CAT_CONTROL),
    'p1083': ('CO: Speed limit in positive direction of rotation', 'rpm', CAT_CONTROL),
    'p1085': ('CI: Speed limit in positive direction of rotation', '', CAT_IO_BICO),
    'p1086': ('CO: Speed limit in negative direction of rotation', 'rpm', CAT_CONTROL),
    'p1088': ('CI: Speed limit in negative direction of rotation', '', CAT_IO_BICO),
    'p1091': ('Skip speed 1', 'rpm', CAT_CONTROL),
    'p1110': ('BI: Inhibit negative direction', '', CAT_IO_BICO),
    'p1111': ('BI: Inhibit positive direction', '', CAT_IO_BICO),
    'p1113': ('BI: Setpoint inversion', '', CAT_IO_BICO),
    'p1115': ('Ramp-function generator selection', '', CAT_CONTROL),
    'p1120': ('Ramp-function generator ramp-up time', 's', CAT_CONTROL),
    'p1121': ('Ramp-function generator ramp-down time', 's', CAT_CONTROL),
    'p1130': ('Ramp-function generator initial rounding-off time', 's', CAT_CONTROL),
    'p1131': ('Ramp-function generator final rounding-off time', 's', CAT_CONTROL),
    'p1135': ('OFF3 ramp-down time', 's', CAT_CONTROL),
    'p1140': ('BI: Enable ramp-function generator / inhibit RFG', '', CAT_IO_BICO),
    'p1141': ('BI: Continue ramp-function generator / freeze RFG', '', CAT_IO_BICO),
    'p1142': ('BI: Enable setpoint / inhibit setpoint', '', CAT_IO_BICO),

    # --- Flying restart, holding brake, DC braking, V/f & Vector control (1200..1899) ---
    'p1200': ('Flying restart operating mode', '', CAT_CONTROL),
    'p1210': ('Automatic restart mode', '', CAT_CONTROL),
    'p1215': ('Motor holding brake configuration', '', CAT_HARDWARE),
    'p1216': ('Motor holding brake opening time', 'ms', CAT_CONTROL),
    'p1217': ('Motor holding brake closing time', 'ms', CAT_CONTROL),
    'p1226': ('Threshold for zero speed detection', 'rpm', CAT_CONTROL),
    'p1230': ('BI: DC braking activation', '', CAT_IO_BICO),
    'p1232': ('DC braking braking current', 'Arms', CAT_CONTROL),
    'p1233': ('DC braking time', 's', CAT_CONTROL),
    'p1240': ('Vdc controller or Vdc monitoring configuration', '', CAT_CONTROL),
    'p1254': ('Vdc_max controller automatic ON level sensing', '', CAT_CONTROL),
    'p1280': ('Vdc controller configuration (V/f)', '', CAT_CONTROL),
    'p1300': ('Open-loop/closed-loop control operating mode', '', CAT_CONTROL),
    'p1310': ('Starting current (voltage boost) permanent', '%', CAT_CONTROL),
    'p1311': ('Starting current (voltage boost) when accelerating', '%', CAT_CONTROL),
    'p1312': ('Starting current (voltage boost) when starting', '%', CAT_CONTROL),
    'p1335': ('Slip compensation scaling', '%', CAT_CONTROL),
    'p1400': ('Speed control configuration', '', CAT_CONTROL),
    'p1441': ('Actual speed smoothing time', 'ms', CAT_CONTROL),
    'p1460': ('Speed controller P gain', 'Nms/rad', CAT_CONTROL),
    'p1462': ('Speed controller integral time', 'ms', CAT_CONTROL),
    'p1470': ('Speed controller encoderless operation P gain', '', CAT_CONTROL),
    'p1472': ('Speed controller encoderless operation integral time', 'ms', CAT_CONTROL),
    'p1496': ('Acceleration precontrol scaling', '%', CAT_CONTROL),
    'p1500': ('Torque setpoint selection', '', CAT_CONTROL),
    'p1501': ('BI: Change over between speed/torque control', '', CAT_IO_BICO),
    'p1503': ('CI: Torque setpoint', '', CAT_IO_BICO),
    'p1520': ('CO: Torque limit upper', 'Nm', CAT_CONTROL),
    'p1521': ('CO: Torque limit lower', 'Nm', CAT_CONTROL),
    'p1522': ('CI: Torque limit upper', '', CAT_IO_BICO),
    'p1523': ('CI: Torque limit lower', '', CAT_IO_BICO),
    'p1530': ('Power limit motoring', 'kW', CAT_CONTROL),
    'p1531': ('Power limit regenerative', 'kW', CAT_CONTROL),
    'p1715': ('Current controller P gain', 'V/A', CAT_CONTROL),
    'p1717': ('Current controller integral time', 'ms', CAT_CONTROL),
    'p1800': ('Pulse frequency setpoint', 'kHz', CAT_CONTROL),
    'p1900': ('Motor data identification and rotating measurement', '', CAT_HARDWARE),
    'p1910': ('Motor data identification selection', '', CAT_HARDWARE),
    'p1960': ('Rotating measurement selection', '', CAT_HARDWARE),

    # --- Reference values, PROFIdrive PZD, alarms/faults (2000..2299) ---
    'p2000': ('Reference speed reference frequency', 'rpm', CAT_COMM),
    'p2001': ('Reference voltage', 'V', CAT_COMM),
    'p2002': ('Reference current', 'Arms', CAT_COMM),
    'p2003': ('Reference torque', 'Nm', CAT_COMM),
    'p2004': ('Reference power', 'kW', CAT_COMM),
    'p2010': ('USS / MODBUS baud rate', '', CAT_COMM),
    'p2020': ('Fieldbus interface baud rate', '', CAT_COMM),
    'p2021': ('Fieldbus interface address', '', CAT_COMM),
    'p2030': ('Fieldbus interface protocol selection', '', CAT_COMM),
    'p2040': ('Fieldbus interface monitoring time', 'ms', CAT_COMM),
    'p2047': ('PROFIBUS additional monitoring time', 'ms', CAT_COMM),
    'r2050': ('CO: PROFIdrive PZD receive word', '', CAT_COMM),
    'p2051': ('CI: PROFIdrive PZD send word', '', CAT_COMM),
    'p2061': ('CI: PROFIdrive PZD send double word', '', CAT_COMM),
    'r2060': ('CO: PROFIdrive PZD receive double word', '', CAT_COMM),
    'p2079': ('PROFIdrive PZD telegram selection extended', '', CAT_COMM),
    'p2080': ('BI: Binector-connector converter status word 1', '', CAT_COMM),
    'p2081': ('BI: Binector-connector converter status word 2', '', CAT_COMM),
    'r2090': ('BO: PROFIdrive PZD1 receive bit-serial (STW1)', '', CAT_COMM),
    'r2091': ('BO: PROFIdrive PZD2 receive bit-serial (STW2)', '', CAT_COMM),
    'r2092': ('BO: PROFIdrive PZD3 receive bit-serial', '', CAT_COMM),
    'r2093': ('BO: PROFIdrive PZD4 receive bit-serial', '', CAT_COMM),
    'p2098': ('PROFIdrive invert PZD bit-serial', '', CAT_COMM),
    'p2103': ('BI: 1. Acknowledge faults', '', CAT_IO_BICO),
    'p2104': ('BI: 2. Acknowledge faults', '', CAT_IO_BICO),
    'p2106': ('BI: External fault 1', '', CAT_IO_BICO),
    'p2107': ('BI: External fault 2', '', CAT_IO_BICO),
    'p2108': ('BI: External fault 3', '', CAT_IO_BICO),
    'p2112': ('BI: External alarm 1', '', CAT_IO_BICO),
    'p2120': ('Indication counter', '', CAT_DIAG),
    'r2122': ('Alarm code', '', CAT_DIAG),
    'r2131': ('CO: Actual fault code', '', CAT_DIAG),
    'r2132': ('CO: Actual alarm code', '', CAT_DIAG),
    'p2153': ('Speed actual value filter time constant', 'ms', CAT_CONTROL),
    'p2155': ('Speed threshold 2', 'rpm', CAT_CONTROL),
    'p2161': ('Speed threshold 3', 'rpm', CAT_CONTROL),
    'p2175': ('Motor blocked speed threshold', 'rpm', CAT_CONTROL),
    'p2177': ('Motor blocked delay time', 's', CAT_CONTROL),
    'p2178': ('Motor pulled out / stalled delay time', 's', CAT_CONTROL),
    'p2181': ('Belt failure detection mode', '', CAT_CONTROL),

    # --- Technology controller (PID) & EPOS (2200..2699) ---
    'p2200': ('BI: Technology controller enable', '', CAT_CONTROL),
    'p2253': ('CI: Technology controller setpoint 1', '', CAT_IO_BICO),
    'p2264': ('CI: Technology controller actual value', '', CAT_IO_BICO),
    'p2280': ('Technology controller proportional gain', '', CAT_CONTROL),
    'p2285': ('Technology controller integral time', 's', CAT_CONTROL),
    'p2504': ('LR motor revolutions', '', CAT_CONTROL),
    'p2505': ('LR load revolutions', '', CAT_CONTROL),
    'p2506': ('LR LU per load revolution', 'LU', CAT_CONTROL),
    'p2571': ('EPOS maximum velocity', '1000 LU/min', CAT_CONTROL),
    'p2572': ('EPOS maximum acceleration', '1000 LU/s2', CAT_CONTROL),
    'p2573': ('EPOS maximum deceleration', '1000 LU/s2', CAT_CONTROL),

    # --- Drive-CLiQ / Topology / PROFINET / Safety Integrated (7800..9999) ---
    'r7800': ('DRIVE-CLiQ component number', '', CAT_DIAG),
    'r7801': ('DRIVE-CLiQ component type', '', CAT_DIAG),
    'r7844': ('DRIVE-CLiQ component firmware version', '', CAT_DIAG),
    'p8920': ('PN Name of Station', '', CAT_COMM),
    'p8921': ('PN IP Address of Station', '', CAT_COMM),
    'p8922': ('PN Default Gateway of Station', '', CAT_COMM),
    'p8923': ('PN Subnet Mask of Station', '', CAT_COMM),
    'p8924': ('PN DHCP Mode', '', CAT_COMM),
    'p8925': ('PN Interfaces configuration', '', CAT_COMM),
    'p9501': ('SI Motion enable safety functions (Control Unit)', '', CAT_SAFETY),
    'p9601': ('SI enable functions integrated in the drive (Control Unit)', '', CAT_SAFETY),
    'p9602': ('SI enable safe brake control (Control Unit)', '', CAT_SAFETY),
    'p9610': ('SI PROFIsafe address (Control Unit)', '', CAT_SAFETY),
    'p9611': ('SI PROFIsafe telegram selection (Control Unit)', '', CAT_SAFETY),
    'p9650': ('SI F-DI changeover tolerance time (Control Unit)', 'ms', CAT_SAFETY),
    'p9651': ('SI STO/SBC/SS1 debounce time (Control Unit)', 'ms', CAT_SAFETY),
    'p9652': ('SI Safe Stop 1 delay time (Control Unit)', 'ms', CAT_SAFETY),
    'p9906': ('Topology comparison comparison stage of all components', '', CAT_HARDWARE),
    'p9910': ('Topology DRIVE-CLiQ topology', '', CAT_HARDWARE),
}

# Standard SINAMICS enum decoders (used as fallback when XML lacked COM EnumValueText).
_ENUM_DECODERS: dict[str, dict[str, str]] = {
    'p100': {
        '0': 'IEC motor (50 Hz, SI units)',
        '1': 'NEMA motor (60 Hz, US units)',
        '2': 'NEMA motor (60 Hz, SI units)',
    },
    'p300': {
        '0': 'No motor',
        '1': 'Induction motor (rotating)',
        '2': 'Synchronous motor (rotating)',
        '6': 'Reluctance motor',
        '10': '1LA7 / 1LE1 standard induction motor',
        '17': '1LA9 induction motor',
        '19': '1LG4 induction motor',
        '20': '1LG6 induction motor',
        '100': '1LE1 induction motor',
        '200': '1PH7 induction motor',
        '201': '1PH8 induction motor',
        '300': '1FT6 synchronous motor',
        '301': '1FK7 synchronous motor',
        '302': '1FT7 synchronous motor',
        '304': '1FK2 synchronous motor',
    },
    'p601': {
        '0': 'No sensor',
        '1': 'PTC alarm & timer',
        '2': 'KTY84',
        '6': 'PT1000',
    },
    'p922': {
        '1': 'Standard telegram 1 (PZD-2/2)',
        '2': 'Standard telegram 2 (PZD-4/4)',
        '3': 'Standard telegram 3 (PZD-5/9)',
        '4': 'Standard telegram 4 (PZD-6/14)',
        '20': 'Standard telegram 20 (PZD-2/6)',
        '102': 'SIEMENS telegram 102 (PZD-6/10)',
        '105': 'SIEMENS telegram 105 (PZD-10/10)',
        '110': 'SIEMENS telegram 110 (PZD-12/7)',
        '111': 'SIEMENS telegram 111 (PZD-12/12)',
        '350': 'SIEMENS telegram 350 (PZD-4/4)',
        '352': 'SIEMENS telegram 352 (PZD-6/6)',
        '353': 'SIEMENS telegram 353 (PZD-2/2 + PKW)',
        '354': 'SIEMENS telegram 354 (PZD-6/6 + PKW)',
        '370': 'SIEMENS telegram 370 (Infeed PZD-1/1)',
        '390': 'SIEMENS telegram 390 (CU PZD-2/2)',
        '391': 'SIEMENS telegram 391 (CU PZD-3/7)',
        '999': 'Free telegram configuration with BICO',
    },
    'p1215': {
        '0': 'No motor holding brake',
        '1': 'Motor holding brake same as sequence control',
        '2': 'Motor holding brake always open',
        '3': 'Motor holding brake same as sequence control, connection via BICO',
    },
    'p1300': {
        '0': 'V/f control with linear characteristic',
        '1': 'V/f control with linear characteristic and FCC',
        '2': 'V/f control with parabolic characteristic',
        '3': 'V/f control with parameterizable characteristic',
        '4': 'V/f control with linear characteristic and ECO',
        '5': 'V/f control for drives requiring precise frequency (textiles)',
        '6': 'V/f control for drives requiring precise frequency and FCC',
        '7': 'V/f control with parabolic characteristic and ECO',
        '19': 'V/f control with independent voltage setpoint',
        '20': 'Speed control (encoderless, SLVC)',
        '21': 'Speed control (with encoder, VC)',
        '22': 'Torque control (encoderless)',
        '23': 'Torque control (with encoder)',
    },
    'r2': {
        '0': 'Operation - everything enabled',
        '10': 'Operation - ready for switching on',
        '12': 'Commissioning mode active',
        '31': 'Switching on inhibited',
        '41': 'Switching on inhibited - missing ON/OFF1',
        '42': 'Switching on inhibited - missing OFF2',
        '43': 'Switching on inhibited - missing OFF3',
        '45': 'Fault active',
    },
}

# Standard SINAMICS BICO source descriptions: (base_param_num, bit_or_index_or_None) -> English label
_BICO_BIT_LABELS: dict[tuple[int, int], str] = {
    (52, 0): 'ZSW1.0 Ready for switching on',
    (52, 1): 'ZSW1.1 Ready for operation',
    (52, 2): 'ZSW1.2 Operation enabled',
    (52, 3): 'ZSW1.3 Fault present',
    (52, 4): 'ZSW1.4 Coast down (OFF2) inactive',
    (52, 5): 'ZSW1.5 Quick stop (OFF3) inactive',
    (52, 6): 'ZSW1.6 Switching on inhibited',
    (52, 7): 'ZSW1.7 Alarm present',
    (52, 8): 'ZSW1.8 Speed setpoint/actual within tolerance',
    (52, 9): 'ZSW1.9 Control requested (PLC)',
    (52, 10): 'ZSW1.10 Comparison speed reached',
    (52, 11): 'ZSW1.11 Torque/current limit not reached',
    (52, 12): 'ZSW1.12 Open holding brake',
    (52, 13): 'ZSW1.13 No motor overtemperature alarm',
    (52, 14): 'ZSW1.14 Motor rotates forwards',
    (52, 15): 'ZSW1.15 No power unit thermal overload',
    (53, 0): 'ZSW2.0 DC braking active',
    (53, 2): 'ZSW2.2 Actual speed > p2155',
    (53, 6): 'ZSW2.6 Speed actual >= comparison',
    (2090, 0): 'PROFIdrive PZD1.0 (STW1.0 ON/OFF1)',
    (2090, 1): 'PROFIdrive PZD1.1 (STW1.1 OFF2)',
    (2090, 2): 'PROFIdrive PZD1.2 (STW1.2 OFF3)',
    (2090, 3): 'PROFIdrive PZD1.3 (STW1.3 Enable operation)',
    (2090, 4): 'PROFIdrive PZD1.4 (STW1.4 Enable RFG)',
    (2090, 5): 'PROFIdrive PZD1.5 (STW1.5 Continue RFG)',
    (2090, 6): 'PROFIdrive PZD1.6 (STW1.6 Enable setpoint)',
    (2090, 7): 'PROFIdrive PZD1.7 (STW1.7 Acknowledge fault)',
    (2090, 8): 'PROFIdrive PZD1.8 (STW1.8 Jog 1)',
    (2090, 9): 'PROFIdrive PZD1.9 (STW1.9 Jog 2)',
    (2090, 10): 'PROFIdrive PZD1.10 (STW1.10 Control by PLC)',
    (2090, 11): 'PROFIdrive PZD1.11 (STW1.11 Invert setpoint)',
    (2090, 13): 'PROFIdrive PZD1.13 (STW1.13 MOP raise)',
    (2090, 14): 'PROFIdrive PZD1.14 (STW1.14 MOP lower)',
    (2090, 15): 'PROFIdrive PZD1.15 (STW1.15 CDS bit 0)',
}

_BICO_PARAM_LABELS: dict[int, str] = {
    20: 'Speed setpoint smoothed (r20)',
    21: 'Actual speed smoothed (r21)',
    24: 'Output frequency smoothed (r24)',
    25: 'Output voltage smoothed (r25)',
    26: 'DC link voltage smoothed (r26)',
    27: 'Actual current smoothed (r27)',
    31: 'Actual torque smoothed (r31)',
    32: 'Active power smoothed (r32)',
    63: 'Actual speed value (r63)',
    68: 'Actual current (r68)',
    80: 'Actual torque (r80)',
    722: 'CU Digital Input',
    723: 'CU Digital Input (inverted)',
    755: 'CU Analog Input',
    1024: 'Fixed speed setpoint effective (r1024)',
    1050: 'Motorized potentiometer setpoint (r1050)',
    1083: 'Positive speed limit (p1083)',
    1086: 'Negative speed limit (p1086)',
    2050: 'PROFIdrive PZD receive word',
    2060: 'PROFIdrive PZD receive double word',
    2089: 'PROFIdrive Send status word (r2089)',
    2090: 'PROFIdrive PZD1 bit (STW1)',
    2091: 'PROFIdrive PZD2 bit (STW2)',
    2092: 'PROFIdrive PZD3 bit',
    2093: 'PROFIdrive PZD4 bit',
    2294: 'Technology controller output (r2294)',
}

_PARAM_BASE_RE = re.compile(r'^([pr])(\d+)(?:\[(\d+)\])?$', re.I)
_BICO_PAIR_RE = re.compile(r'^(?:[pr])?(\d+)(?::(\d+)(?::.*)?)?$')


def param_base_key(param_label: str) -> str:
    """Return normalized lowercase base parameter name (e.g. ``'p1120[0]' -> 'p1120'``)."""
    text = str(param_label or '').strip()
    m = _PARAM_BASE_RE.match(text)
    if not m:
        return text.split('[', 1)[0].strip().lower()
    return f'{m.group(1).lower()}{int(m.group(2))}'


def is_readonly_param(param_label: str) -> bool:
    """Return True if parameter is a SINAMICS read-only ``r*`` display/diagnostic parameter."""
    return str(param_label or '').strip().lower().startswith('r')


def lookup_param_info(param_label: str) -> tuple[str, str, str]:
    """Look up ``(english_name, unit, category)`` in the offline SINAMICS catalog."""
    base = param_base_key(param_label)
    entry = SINAMICS_PARAM_CATALOG.get(base)
    if entry is not None:
        return entry
    return ('', '', _infer_category(base))


def _infer_category(base_key: str) -> str:
    """Infer a STARTER tree category from the numeric SINAMICS parameter range."""
    m = _PARAM_BASE_RE.match(base_key)
    if not m:
        return CAT_OTHER
    num = int(m.group(2))
    if 100 <= num <= 499 or num in (18, 601, 964, 1215, 9906, 9910):
        return CAT_HARDWARE
    if 700 <= num <= 899:
        return CAT_IO_BICO
    if 900 <= num <= 939 or 2000 <= num <= 2099 or 8900 <= num <= 8999:
        return CAT_COMM
    if 9500 <= num <= 9899:
        return CAT_SAFETY
    if 600 <= num <= 699 or 1000 <= num <= 1999 or 2150 <= num <= 2699:
        return CAT_CONTROL
    return CAT_DIAG if base_key.startswith('r') else CAT_OTHER


def enrich_param_description(param_label: str, existing_name: str = '', existing_unit: str = '') -> tuple[str, str]:
    """Return ``(description, unit)`` keeping COM text and filling blanks from the catalog."""
    clean_name = str(existing_name or '').strip()
    clean_unit = str(existing_unit or '').strip()
    base = param_base_key(param_label)
    # Treat raw placeholder names like "p1135[0]" or "r206" as missing descriptions.
    is_placeholder = (
        not clean_name
        or clean_name.lower() == str(param_label or '').strip().lower()
        or param_base_key(clean_name) == base
    )
    cat_name, cat_unit, _ = lookup_param_info(param_label)
    final_name = cat_name if (is_placeholder and cat_name) else (clean_name or cat_name or str(param_label or ''))
    final_unit = clean_unit or cat_unit
    return final_name, final_unit


def format_enum_value(param_label: str, raw_value: str) -> str:
    """Append human-readable English enum label when ``raw_value`` is a bare integer code."""
    text = str(raw_value or '').strip()
    if not text or '(' in text:
        return text
    base = param_base_key(param_label)
    table = _ENUM_DECODERS.get(base)
    if not table:
        return text
    key = text.split('.', 1)[0] if text.replace('.', '', 1).isdigit() else text
    label = table.get(key)
    return f'{text} ({label})' if label else text


def parse_bico_packed_int(raw_value: str) -> tuple[int, int] | None:
    """Decode SINAMICS packed ``VT_UI4`` BICO value ``(param_num << 16) | bit_or_idx``."""
    text = str(raw_value or '').strip()
    if not text.isdigit():
        return None
    val = int(text)
    if val == 0:
        return (0, 0)
    if val == 65536:
        return (1, 0)
    if val >= 65536:
        return (val >> 16, val & 0xFFFF)
    return (val, 0)


def parse_bico_target(target_text: str) -> tuple[int, int] | None:
    """Parse a COM-formatted BICO target like ``'722:0:.'``, ``'1'``, or packed ``'47316992'``."""
    text = str(target_text or '').strip()
    if not text:
        return None
    if text in ('0', '1'):
        return (int(text), 0)
    # Strip trailing parenthetical comment if present, e.g. "2090:0 (r2090.0)"
    head = text.split(' ', 1)[0].strip()
    m = _BICO_PAIR_RE.match(head)
    if m:
        num = int(m.group(1))
        sub = int(m.group(2)) if m.group(2) is not None else 0
        if m.group(2) is None and num >= 65536:
            return (num >> 16, num & 0xFFFF)
        return (num, sub)
    return None


def bico_values_equivalent(actual_val: str, default_val: str, raw_xml_val: str = '') -> bool:
    """Return True when a COM BICO string and XML packed ``VarInitDefVal`` represent the same link.

    Eliminates false-positive diffs such as COM ``'1'`` vs XML ``'65536'`` (constant 1)
    or COM ``'722:0:.'`` vs XML ``'47316992'`` (``722 << 16``).
    """
    if str(actual_val or '').strip() == str(default_val or '').strip():
        return True
    if raw_xml_val and str(raw_xml_val).strip() == str(default_val or '').strip():
        return True
    a_pair = parse_bico_target(actual_val)
    d_pair = parse_bico_packed_int(default_val) or parse_bico_target(default_val)
    if a_pair is not None and d_pair is not None and a_pair == d_pair:
        return True
    return False


def is_trivial_bico_target(target_text: str, raw_xml_val: str = '') -> bool:
    """Return True for constant ``0`` / ``1`` BICO links (factory constant enables)."""
    pair = parse_bico_target(target_text) or parse_bico_packed_int(raw_xml_val)
    if pair is None:
        return False
    return pair[0] in (0, 1) and pair[1] == 0


def describe_bico_source(target_text: str, raw_xml_val: str = '') -> str:
    """Return a clean human-readable English description of a SINAMICS BICO source.

    Examples:
    - ``'722:0:.'`` -> ``'r722.0 — CU Digital Input DI 0'``
    - ``'755:0:.'`` -> ``'r755[0] — CU Analog Input AI 0'``
    - ``'52:3:.'``  -> ``'r52.3 — ZSW1.3 Fault present'``
    - ``'2090:0:.'`` -> ``'r2090.0 — PROFIdrive PZD1.0 (STW1.0 ON/OFF1)'``
    - ``'1'``       -> ``'Constant 1 (always active)'``
    """
    pair = parse_bico_target(target_text) or parse_bico_packed_int(raw_xml_val)
    if pair is None:
        return str(target_text or '').strip()
    num, sub = pair
    if num == 0 and sub == 0:
        return '0 (not connected)'
    if num == 1 and sub == 0:
        return '1 (constant HIGH)'
    exact = _BICO_BIT_LABELS.get((num, sub))
    if exact:
        return f'r{num}.{sub} — {exact}'
    if num == 722:
        return f'r722.{sub} — CU Digital Input DI {sub}'
    if num == 723:
        return f'r723.{sub} — CU Digital Input DI {sub} (inverted)'
    if num == 755:
        return f'r755[{sub}] — CU Analog Input AI {sub}'
    if num == 2050:
        return f'r2050[{sub}] — PROFIdrive PZD{sub + 1} receive word'
    if num == 2060:
        return f'r2060[{sub}] — PROFIdrive PZD{sub + 1} receive double word'
    base_label = _BICO_PARAM_LABELS.get(num)
    if base_label:
        suffix = f'.{sub}' if sub else ''
        return f'r{num}{suffix} — {base_label}'
    # Fall back to general parameter catalog (r* then p*).
    for prefix in ('r', 'p'):
        entry = SINAMICS_PARAM_CATALOG.get(f'{prefix}{num}')
        if entry:
            suffix = f'[{sub}]' if sub else ''
            return f'{prefix}{num}{suffix} — {entry[0]}'
    return f'r{num}:{sub}' if sub else f'r{num}'


def format_firmware_version(raw_value: str) -> str:
    """Format SINAMICS firmware integer (e.g. ``'4602102'`` -> ``'V4.60.21.02'``)."""
    text = str(raw_value or '').strip().split('.', 1)[0]
    if not text or text == '0':
        return ''
    if not text.isdigit():
        return str(raw_value or '').strip()
    if len(text) == 7:
        return f'V{text[0]}.{text[1:3]}.{text[3:5]}.{text[5:7]}'
    if len(text) == 6:
        return f'V{text[0]}.{text[1:3]}.{text[3:5]}.{text[5]}'
    return text


def format_ipv4_from_indexed(indexed_values: dict[int, str]) -> str:
    """Assemble an IPv4 string from indexed SINAMICS parameters (e.g. ``p8921[0..3]``)."""
    octets = []
    for idx in range(4):
        raw = str(indexed_values.get(idx, '')).strip().split('.', 1)[0]
        if not raw.isdigit():
            return ''
        num = int(raw)
        if not 0 <= num <= 255:
            return ''
        octets.append(str(num))
    ip = '.'.join(octets)
    return '' if ip == '0.0.0.0' else ip


def decode_ascii_param_array(indexed_values: dict[int, str]) -> str:
    """Decode ASCII byte arrays such as PROFINET Station Name ``p8920[0..239]``."""
    chars = []
    for idx in sorted(indexed_values):
        raw = str(indexed_values[idx] or '').strip().split('.', 1)[0]
        if not raw.isdigit():
            continue
        code = int(raw)
        if code == 0 or code == 255:
            break
        if 32 <= code <= 126:
            chars.append(chr(code))
    return ''.join(chars).strip()


def starter_parse_completeness(document: dict) -> str:
    """Read STARTER coverage from a summary, result or audit, including legacy documents.

    Concrete errors and gaps take precedence over a contradictory complete state.
    Older documents without parse evidence carry unknown coverage.
    """
    state = document.get('parse_completeness')
    if state == 'FAILED':
        return state
    if (document.get('parse_errors') or document.get('parse_errors_count', 0)
            or document.get('xml_files_corrupt') or document.get('xml_files_unsupported')
            or document.get('devices_completeness') == 'PARTIAL' or document.get('remaining')):
        return 'PARTIAL'
    return state if state in ('COMPLETE', 'PARTIAL') else 'UNKNOWN'


def parse_starter_device_xml_metadata(xml_bytes: bytes | ET.Element) -> dict[str, Any]:
    """Extract hardware header metadata from STARTER ``XML_<Device>.xml`` export files.

    Captures ``output_type_name`` (e.g. ``'SINAMICS CUG120C V4.6'``), ``package``
    (e.g. ``'SSP Sinamics G120 V4.6'``), ``type_name``, ``bus_address``, and
    ``device_class`` without launching Siemens tools. The coordinator supplies a
    validated element. RAW previews can supply bytes and get no fields for malformed XML.
    """
    info: dict[str, Any] = {}
    try:
        root = xml_bytes if isinstance(xml_bytes, ET.Element) else ET.fromstring(xml_bytes)
    except (ET.ParseError, LookupError, ValueError):
        return info
    tag = root.tag.rsplit('}', 1)[-1]
    if tag != 'Device':
        return info
    attrs = root.attrib or {}
    if attrs.get('OutputTypeName'):
        info['output_type_name'] = attrs['OutputTypeName'].strip()
    if attrs.get('Package'):
        info['package'] = attrs['Package'].strip()
    if attrs.get('TypeName'):
        info['type_name'] = attrs['TypeName'].strip()
    if attrs.get('DeviceClass'):
        info['device_class'] = attrs['DeviceClass'].strip()
    for child in root:
        ctag = child.tag.rsplit('}', 1)[-1]
        if ctag == 'BusAddress' and child.attrib.get('Value'):
            info['bus_address'] = child.attrib['Value'].strip()
            break
    return info
