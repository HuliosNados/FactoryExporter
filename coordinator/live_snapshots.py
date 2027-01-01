"""Stage L0: Immutable offline PLC diagnostic snapshots (``factory-live-snapshot-v1``) and time-series importer.

Architectural guarantees (BACKUPS_LIVE_MCP_ROADMAP_RU.md §5 & Acceptance L01/L02):
- 100% OFFLINE: zero network I/O, zero PLC sockets, zero STEP 7 dependency.
- Immutable snapshot directories:
  ``LiveSnapshots/<controller_id>/snapshots/<snapshot_id>/manifest.json``
  with atomic ``LiveSnapshots/<controller_id>/latest.json`` pointer.
- Explicit ``ControllerBinding`` hierarchy:
  ``project_pack_id -> station_id -> program_instance_id -> controller_id``
  plus hardware identity (``model``, ``serial_number``, ``station_name``, ``rack``, ``slot``, ``program_name``).
  IP/subnet alone is never accepted as proof of identity.
- Separate recording of ``source`` (``LIVE | IMPORT | REPLAY | SYNTHETIC``), PC UTC clock,
  CPU clock, per-area coverage, raw SHA-256 hashes, and decoder version.
- Strict separation of **bank corruption** (SHA-256 mismatch / missing bank / parse error)
  vs **sequence/time gaps** (``SEQUENCE_GAP`` / ``CORRUPTED_BANK_GAP`` / ``TIME_GAP``).
  Gaps are NEVER interpolated — series are split into disjoint contiguous segments.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import uuid
from typing import Any

from .files import atomic_json, digest, no_links, read_json, within
from . import szl_decoder

SCHEMA = 'factory-live-snapshot-v1'
LATEST_SCHEMA = 'factory-live-latest-v1'
VALID_SOURCES = frozenset(('LIVE', 'IMPORT', 'REPLAY', 'SYNTHETIC'))
VALID_COVERAGE = frozenset(('COMPLETE', 'PARTIAL', 'ABSENT', 'CORRUPTED'))
DEFAULT_BANK_SIZE = 250

_SAFE_ID_RE = re.compile(r'^[A-Za-z0-9._-]{1,80}$')


class LiveSnapshotError(ValueError):
    """Raised when an offline live snapshot violates schema, path, or integrity rules."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _safe_controller_id(raw: str) -> str:
    clean = re.sub(r'[^A-Za-z0-9._-]+', '_', str(raw or '').strip()).strip('._-')
    if not clean:
        raise LiveSnapshotError('CONTROLLER_ID_REQUIRED')
    return clean[:80]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_controller_binding(binding: dict | None) -> dict[str, Any]:
    """Validate and normalize explicit ``ControllerBinding`` metadata.

    IP/subnet alone never upgrades binding status to ``BOUND_EXPLICIT``.
    """
    src = dict(binding or {})
    controller_id = _safe_controller_id(src.get('controller_id') or src.get('name') or 'controller_offline')
    project_pack_id = str(src.get('project_pack_id') or '').strip()
    station_id = str(src.get('station_id') or '').strip()
    program_instance_id = str(src.get('program_instance_id') or '').strip()
    model = str(src.get('model') or '').strip()
    serial_number = str(src.get('serial_number') or '').strip()
    station_name = str(src.get('station_name') or '').strip()
    program_name = str(src.get('program_name') or '').strip()
    rack = src.get('rack')
    slot = src.get('slot')
    ip_hint = str(src.get('ip_hint') or '').strip()

    has_hierarchy = bool(project_pack_id and station_id and program_instance_id and controller_id)
    has_identity = bool(model and (serial_number or (rack is not None and slot is not None)))
    if has_hierarchy and has_identity:
        status = 'BOUND_EXPLICIT'
    elif has_identity:
        status = 'IDENTITY_ONLY'
    else:
        status = 'UNBOUND'

    return {
        'controller_id': controller_id,
        'project_pack_id': project_pack_id,
        'station_id': station_id,
        'program_instance_id': program_instance_id,
        'model': model,
        'serial_number': serial_number,
        'station_name': station_name,
        'rack': int(rack) if rack is not None and str(rack).strip() != '' else None,
        'slot': int(slot) if slot is not None and str(slot).strip() != '' else None,
        'program_name': program_name,
        'ip_hint': ip_hint,
        'binding_status': status,
    }


def snapshots_root(store_root: str | Path) -> Path:
    root = no_links(Path(store_root).resolve())
    return within(root, 'LiveSnapshots')


def _parse_numeric_or_bool(raw_val: Any) -> float | int | bool | None:
    if raw_val is None:
        return None
    if isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, (int, float)):
        return raw_val
    txt = str(raw_val).strip()
    if txt == '' or txt.lower() in ('none', 'null', 'nan', 'na', '—'):
        return None
    low = txt.lower()
    if low in ('true', 'on', 'high'):
        return True
    if low in ('false', 'off', 'low'):
        return False
    try:
        if '.' not in txt and 'e' not in low:
            return int(txt)
        return float(txt)
    except ValueError as exc:
        raise LiveSnapshotError(f'INVALID_SAMPLE_VALUE: {txt!r}') from exc


def _parse_timestamp_ms(raw_ts: Any, fallback_idx: int) -> tuple[float, str | None]:
    if raw_ts is None or str(raw_ts).strip() == '':
        return float(fallback_idx * 100), None
    if isinstance(raw_ts, (int, float)):
        return float(raw_ts), None
    txt = str(raw_ts).strip()
    try:
        return float(txt), None
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(txt.replace('Z', '+00:00'))
        return dt.timestamp() * 1000.0, txt
    except ValueError as exc:
        raise LiveSnapshotError(f'INVALID_TIMESTAMP: {txt!r}') from exc


def parse_timeseries_records(file_path: str | Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse offline CSV or JSONL time-series recordings without interpolating missing entries.

    Returns ``(signals_meta, samples)`` where each sample has ``seq`` (int), ``t_ms`` (float),
    optional ``utc`` (str | None), and ``values`` (dict[str, bool | int | float | None]).
    """
    path = no_links(Path(file_path).resolve())
    if not path.is_file():
        raise LiveSnapshotError(f'TIMESERIES_FILE_NOT_FOUND: {path}')
    suffix = path.suffix.lower()
    samples: list[dict[str, Any]] = []
    signal_types: dict[str, str] = {}

    if suffix == '.csv':
        text = path.read_text(encoding='utf-8-sig')
        reader = csv.DictReader(text.splitlines())
        if not reader.fieldnames:
            raise LiveSnapshotError('EMPTY_CSV_HEADER')
        fields = [f.strip() for f in reader.fieldnames if f and f.strip()]
        reserved = {'seq', 'sequence', 't_ms', 'time_ms', 'timestamp', 'utc', 'time'}
        sig_cols = [f for f in fields if f.lower() not in reserved]
        if not sig_cols:
            raise LiveSnapshotError('NO_SIGNAL_COLUMNS_IN_CSV')
        for idx, row in enumerate(reader, 1):
            norm = {str(k).strip().lower(): v for k, v in row.items() if k is not None}
            raw_seq = norm.get('seq') if norm.get('seq') not in (None, '') else norm.get('sequence')
            seq = int(str(raw_seq).strip()) if raw_seq not in (None, '') else idx
            raw_t = (
                norm.get('t_ms')
                or norm.get('time_ms')
                or norm.get('timestamp')
                or norm.get('utc')
                or norm.get('time')
            )
            t_ms, utc_str = _parse_timestamp_ms(raw_t, seq)
            values: dict[str, Any] = {}
            for col in sig_cols:
                val = _parse_numeric_or_bool(row.get(col))
                values[col] = val
                if isinstance(val, bool):
                    signal_types.setdefault(col, 'BOOL')
                elif isinstance(val, (int, float)):
                    signal_types[col] = 'ANALOG'
            samples.append({'seq': seq, 't_ms': t_ms, 'utc': utc_str, 'values': values})
    elif suffix in ('.jsonl', '.ndjson'):
        raw_lines = path.read_text(encoding='utf-8-sig').splitlines()
        for idx, line in enumerate(raw_lines, 1):
            clean = line.strip()
            if not clean:
                continue
            try:
                rec = json.loads(clean)
            except ValueError as exc:
                raise LiveSnapshotError(f'JSONL_PARSE_ERROR: line {idx}') from exc
            if not isinstance(rec, dict):
                raise LiveSnapshotError(f'JSONL_RECORD_NOT_OBJECT: line {idx}')
            seq = int(rec.get('seq', idx))
            raw_t = rec.get('t_ms', rec.get('time_ms', rec.get('timestamp', rec.get('utc'))))
            t_ms, utc_str = _parse_timestamp_ms(raw_t, seq)
            raw_vals = rec.get('values') if isinstance(rec.get('values'), dict) else {
                k: v for k, v in rec.items() if k not in ('seq', 't_ms', 'time_ms', 'timestamp', 'utc')
            }
            values = {}
            for col, raw_v in raw_vals.items():
                val = _parse_numeric_or_bool(raw_v)
                values[str(col)] = val
                if isinstance(val, bool):
                    signal_types.setdefault(str(col), 'BOOL')
                elif isinstance(val, (int, float)):
                    signal_types[str(col)] = 'ANALOG'
            samples.append({'seq': seq, 't_ms': t_ms, 'utc': utc_str, 'values': values})
    else:
        raise LiveSnapshotError(f'UNSUPPORTED_TIMESERIES_FORMAT: {suffix}')

    signals_meta = [
        {'name': name, 'kind': signal_types.get(name, 'ANALOG')}
        for name in sorted(signal_types)
    ]
    return signals_meta, samples


def create_live_snapshot(
    store_root: str | Path,
    binding: dict,
    *,
    source: str = 'IMPORT',
    label: str = '',
    pc_utc: str | None = None,
    cpu_clock: str | None = None,
    samples: list[dict[str, Any]] | None = None,
    signals: list[dict[str, Any]] | None = None,
    bank_size: int = DEFAULT_BANK_SIZE,
    szl_payload: bytes | None = None,
    szl_framing: str = 'AUTO',
    source_files: list[dict[str, Any]] | None = None,
    notes: str = '',
    update_latest: bool = True,
) -> dict[str, Any]:
    """Create an immutable, SHA-256 verified ``factory-live-snapshot-v1`` snapshot directory."""
    src_kind = str(source or 'IMPORT').upper()
    if src_kind not in VALID_SOURCES:
        raise LiveSnapshotError(f'INVALID_SOURCE_KIND: {source}')

    norm_binding = normalize_controller_binding(binding)
    controller_id = norm_binding['controller_id']
    snapshot_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
    base = snapshots_root(store_root)
    ctrl_dir = within(base, controller_id)
    snaps_dir = within(ctrl_dir, 'snapshots')
    snaps_dir.mkdir(parents=True, exist_ok=True)

    staging_dir = within(snaps_dir, f'.staging_{uuid.uuid4().hex[:12]}')
    final_dir = within(snaps_dir, snapshot_id)
    staging_dir.mkdir(parents=True, exist_ok=False)

    try:
        # 1) Write chunked immutable time-series banks (pinned by SHA-256 + seq bounds)
        banks_meta: list[dict[str, Any]] = []
        sig_meta = list(signals or [])
        sample_list = list(samples or [])
        if sample_list:
            if not sig_meta:
                inferred: dict[str, str] = {}
                for s in sample_list:
                    for k, v in (s.get('values') or {}).items():
                        if isinstance(v, bool):
                            inferred.setdefault(k, 'BOOL')
                        elif isinstance(v, (int, float)):
                            inferred[k] = 'ANALOG'
                sig_meta = [{'name': k, 'kind': inferred.get(k, 'ANALOG')} for k in sorted(inferred)]

            banks_dir = within(staging_dir, 'banks')
            banks_dir.mkdir(parents=True, exist_ok=True)
            chunk_n = max(1, int(bank_size))
            for b_idx in range(0, len(sample_list), chunk_n):
                chunk = sample_list[b_idx:b_idx + chunk_n]
                bank_num = (b_idx // chunk_n) + 1
                bank_id = f'bank_{bank_num:04d}'
                rel_path = f'banks/{bank_id}.jsonl'
                lines = [json.dumps(rec, ensure_ascii=False, separators=(',', ':')) for rec in chunk]
                raw_bytes = ('\n'.join(lines) + '\n').encode('utf-8')
                target = within(staging_dir, rel_path)
                target.write_bytes(raw_bytes)
                seqs = [int(r['seq']) for r in chunk]
                ts_vals = [float(r['t_ms']) for r in chunk]
                banks_meta.append({
                    'bank_id': bank_id,
                    'relative_path': rel_path,
                    'sha256': _sha256_bytes(raw_bytes),
                    'bytes': len(raw_bytes),
                    'sample_count': len(chunk),
                    'seq_start': min(seqs),
                    'seq_end': max(seqs),
                    't_start_ms': min(ts_vals),
                    't_end_ms': max(ts_vals),
                })

        # 2) Write raw SZL xyA0 payload + strict decoded artifact
        szl_meta: dict[str, Any] | None = None
        szl_coverage = 'ABSENT'
        if szl_payload is not None:
            raw_szl = bytes(szl_payload)
            szl_bin_rel = 'szl_xya0.bin'
            within(staging_dir, szl_bin_rel).write_bytes(raw_szl)
            decoded = szl_decoder.decode_szl_xya0(raw_szl, framing=szl_framing)
            szl_json_rel = 'szl_decoded.json'
            decoded_bytes = (json.dumps(decoded, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
            within(staging_dir, szl_json_rel).write_bytes(decoded_bytes)
            szl_meta = {
                'raw_relative_path': szl_bin_rel,
                'raw_sha256': _sha256_bytes(raw_szl),
                'raw_bytes': len(raw_szl),
                'decoded_relative_path': szl_json_rel,
                'decoded_sha256': _sha256_bytes(decoded_bytes),
                'framing': decoded['header']['framing'],
                'decoder_version': decoded['decoder_version'],
                'integrity': decoded['integrity'],
                'declared_count': decoded['declared_count'],
                'decoded_count': decoded['decoded_count'],
                'unknown_event_count': decoded['unknown_event_count'],
                'corrupted_timestamp_count': decoded['corrupted_timestamp_count'],
            }
            if decoded['integrity'] == 'COMPLETE':
                szl_coverage = 'COMPLETE'
            elif decoded['integrity'] == 'TRUNCATED':
                szl_coverage = 'PARTIAL'
            else:
                szl_coverage = 'CORRUPTED'

        # 3) Assess initial timeseries gap/coverage status without mutating samples
        ts_coverage = 'ABSENT'
        ts_gap_count = 0
        if banks_meta:
            prev_seq: int | None = None
            for rec in sample_list:
                cur_seq = int(rec['seq'])
                if prev_seq is not None and cur_seq != prev_seq + 1:
                    ts_gap_count += 1
                prev_seq = cur_seq
            ts_coverage = 'PARTIAL' if ts_gap_count > 0 else 'COMPLETE'

        cpu_cov = 'COMPLETE' if norm_binding['binding_status'] == 'BOUND_EXPLICIT' else (
            'PARTIAL' if norm_binding['binding_status'] == 'IDENTITY_ONLY' else 'ABSENT'
        )

        manifest = {
            'schema': SCHEMA,
            'snapshot_id': snapshot_id,
            'controller_id': controller_id,
            'label': str(label or norm_binding.get('station_name') or controller_id),
            'source': src_kind,
            'pc_utc': str(pc_utc or _utc_now()),
            'cpu_clock': str(cpu_clock) if cpu_clock else None,
            'decoder_version': szl_decoder.SZL_DECODER_VERSION,
            'binding': norm_binding,
            'coverage': {
                'cpu_identity': cpu_cov,
                'timeseries': ts_coverage,
                'szl_diag_buffer': szl_coverage,
            },
            'timeseries': {
                'signals': sig_meta,
                'total_samples': len(sample_list),
                'gap_count': ts_gap_count,
                'banks': banks_meta,
            } if banks_meta else None,
            'szl_diag_buffer': szl_meta,
            'source_files': list(source_files or ()),
            'notes': str(notes or ''),
        }
        atomic_json(within(staging_dir, 'manifest.json'), manifest)

        # Atomic publish (never overwrites an existing snapshot directory)
        staging_dir.rename(final_dir)
    except BaseException:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    if update_latest:
        latest_doc = {
            'schema': LATEST_SCHEMA,
            'controller_id': controller_id,
            'snapshot_id': snapshot_id,
            'pc_utc': manifest['pc_utc'],
            'source': src_kind,
            'manifest_sha256': digest(within(final_dir, 'manifest.json')),
        }
        atomic_json(within(ctrl_dir, 'latest.json'), latest_doc)

    return {
        'snapshot_id': snapshot_id,
        'controller_id': controller_id,
        'snapshot_dir': str(final_dir),
        'manifest': manifest,
    }


def inspect_live_snapshot(snapshot_dir: str | Path) -> dict[str, Any]:
    """Read, SHA-256 verify, and analyze an immutable ``factory-live-snapshot-v1`` snapshot.

    Separates **bank corruption** from **sequence/time gaps** cleanly (Acceptance L01)
    and re-decodes raw SZL bytes strictly (Acceptance L02). Never interpolates across gaps.
    """
    sdir = no_links(Path(snapshot_dir).resolve())
    mpath = within(sdir, 'manifest.json')
    if not mpath.is_file():
        raise LiveSnapshotError(f'SNAPSHOT_MANIFEST_MISSING: {sdir}')
    manifest = read_json(mpath)
    if manifest.get('schema') != SCHEMA:
        raise LiveSnapshotError(f"INVALID_SNAPSHOT_SCHEMA: {manifest.get('schema')}")

    ts_report = _load_verified_timeseries(sdir, manifest.get('timeseries'))
    szl_report = _load_verified_szl(sdir, manifest.get('szl_diag_buffer'))

    issues: list[dict[str, Any]] = []
    issues.extend(ts_report['corruption_issues'])
    issues.extend(szl_report['integrity_issues'])

    return {
        'snapshot_id': manifest['snapshot_id'],
        'controller_id': manifest['controller_id'],
        'snapshot_dir': str(sdir),
        'manifest': manifest,
        'timeseries': ts_report,
        'szl': szl_report,
        'has_corruption': bool(ts_report['corrupted_banks'] or szl_report['integrity_issues'] or (
            szl_report['decoded'] is not None and szl_report['decoded']['integrity'] in ('HEADER_DEFECT', 'CORRUPTED')
        )),
        'has_gaps': bool(ts_report['gaps']),
        'issues': issues,
    }


def _load_verified_timeseries(sdir: Path, ts_meta: dict | None) -> dict[str, Any]:
    if not ts_meta or not ts_meta.get('banks'):
        return {
            'available': False,
            'integrity': 'ABSENT',
            'signals': [],
            'banks_total': 0,
            'banks_valid': 0,
            'corrupted_banks': [],
            'corruption_issues': [],
            'gaps': [],
            'samples': [],
            'segments': [],
        }

    signals = list(ts_meta.get('signals') or ())
    banks = list(ts_meta.get('banks') or ())
    corrupted_banks: list[dict[str, Any]] = []
    corruption_issues: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    samples: list[dict[str, Any]] = []
    segments: list[list[dict[str, Any]]] = []
    cur_segment: list[dict[str, Any]] = []

    banks_valid = 0
    prev_sample: dict[str, Any] | None = None
    last_corrupted_bank: dict[str, Any] | None = None

    def _flush_segment():
        nonlocal cur_segment
        if cur_segment:
            segments.append(cur_segment)
            cur_segment = []

    for bank in banks:
        bank_id = str(bank.get('bank_id') or '')
        rel_path = str(bank.get('relative_path') or '')
        expected_sha = str(bank.get('sha256') or '')
        bpath = within(sdir, rel_path)

        corrupt_reason = None
        actual_sha = None
        parsed_rows: list[dict[str, Any]] = []

        if not bpath.is_file():
            corrupt_reason = 'MISSING_BANK'
        else:
            raw_bytes = bpath.read_bytes()
            actual_sha = _sha256_bytes(raw_bytes)
            if actual_sha != expected_sha:
                corrupt_reason = 'SHA256_MISMATCH'
            else:
                try:
                    for ln, line in enumerate(raw_bytes.decode('utf-8').splitlines(), 1):
                        clean = line.strip()
                        if not clean:
                            continue
                        obj = json.loads(clean)
                        if not isinstance(obj, dict) or 'seq' not in obj or 'values' not in obj:
                            raise ValueError(f'line {ln}')
                        parsed_rows.append({
                            'seq': int(obj['seq']),
                            't_ms': float(obj['t_ms']),
                            'utc': obj.get('utc'),
                            'values': dict(obj['values']),
                            'bank_id': bank_id,
                        })
                except (UnicodeDecodeError, ValueError, TypeError):
                    corrupt_reason = 'PARSE_ERROR'

        if corrupt_reason is not None:
            _flush_segment()
            entry = {
                'bank_id': bank_id,
                'relative_path': rel_path,
                'reason': corrupt_reason,
                'expected_sha256': expected_sha,
                'actual_sha256': actual_sha,
                'seq_start': bank.get('seq_start'),
                'seq_end': bank.get('seq_end'),
                't_start_ms': bank.get('t_start_ms'),
                't_end_ms': bank.get('t_end_ms'),
            }
            corrupted_banks.append(entry)
            corruption_issues.append({
                'code': 'BANK_CORRUPTED',
                'bank_id': bank_id,
                'reason': corrupt_reason,
                'message': (
                    f'Повреждён банк {bank_id} ({corrupt_reason}; '
                    f'диапазон seq {bank.get("seq_start")}..{bank.get("seq_end")}).'
                ),
            })
            last_corrupted_bank = entry
            continue

        banks_valid += 1
        for rec in parsed_rows:
            if last_corrupted_bank is not None:
                # Bank corruption caused a break — record separately from ordinary sequence gaps.
                gaps.append({
                    'kind': 'CORRUPTED_BANK_GAP',
                    'bank_id': last_corrupted_bank['bank_id'],
                    'after_seq': prev_sample['seq'] if prev_sample else None,
                    'before_seq': rec['seq'],
                    'missing_count': (rec['seq'] - prev_sample['seq'] - 1) if prev_sample else None,
                    'after_t_ms': prev_sample['t_ms'] if prev_sample else last_corrupted_bank.get('t_start_ms'),
                    'before_t_ms': rec['t_ms'],
                })
                last_corrupted_bank = None
            elif prev_sample is not None:
                delta_seq = rec['seq'] - prev_sample['seq']
                if delta_seq != 1:
                    _flush_segment()
                    gaps.append({
                        'kind': 'SEQUENCE_GAP' if delta_seq > 1 else 'SEQUENCE_ORDER_DEFECT',
                        'bank_id': bank_id,
                        'after_seq': prev_sample['seq'],
                        'before_seq': rec['seq'],
                        'missing_count': max(0, delta_seq - 1),
                        'after_t_ms': prev_sample['t_ms'],
                        'before_t_ms': rec['t_ms'],
                    })
            cur_segment.append(rec)
            samples.append(rec)
            prev_sample = rec

    _flush_segment()
    if last_corrupted_bank is not None:
        gaps.append({
            'kind': 'CORRUPTED_BANK_GAP',
            'bank_id': last_corrupted_bank['bank_id'],
            'after_seq': prev_sample['seq'] if prev_sample else None,
            'before_seq': None,
            'missing_count': None,
            'after_t_ms': prev_sample['t_ms'] if prev_sample else last_corrupted_bank.get('t_start_ms'),
            'before_t_ms': last_corrupted_bank.get('t_end_ms'),
        })

    if corrupted_banks:
        integrity = 'CORRUPTED'
    elif gaps:
        integrity = 'PARTIAL_WITH_GAPS'
    else:
        integrity = 'COMPLETE'

    return {
        'available': True,
        'integrity': integrity,
        'signals': signals,
        'banks_total': len(banks),
        'banks_valid': banks_valid,
        'corrupted_banks': corrupted_banks,
        'corruption_issues': corruption_issues,
        'gaps': gaps,
        'samples': samples,
        'segments': segments,
    }


def _load_verified_szl(sdir: Path, szl_meta: dict | None) -> dict[str, Any]:
    if not szl_meta:
        return {
            'available': False,
            'integrity': 'ABSENT',
            'integrity_issues': [],
            'decoded': None,
        }
    rel = str(szl_meta.get('raw_relative_path') or 'szl_xya0.bin')
    expected_sha = str(szl_meta.get('raw_sha256') or '')
    bpath = within(sdir, rel)
    issues: list[dict[str, Any]] = []

    if not bpath.is_file():
        issues.append({'code': 'SZL_RAW_MISSING', 'message': f'Отсутствует сырой файл SZL: {rel}'})
        return {
            'available': False,
            'integrity': 'CORRUPTED',
            'integrity_issues': issues,
            'decoded': None,
        }

    raw_bytes = bpath.read_bytes()
    actual_sha = _sha256_bytes(raw_bytes)
    if expected_sha and actual_sha != expected_sha:
        issues.append({
            'code': 'SZL_RAW_SHA256_MISMATCH',
            'message': 'Контрольная сумма сырого буфера SZL не совпадает с манифестом.',
            'expected_sha256': expected_sha,
            'actual_sha256': actual_sha,
        })

    framing = str(szl_meta.get('framing') or 'AUTO')
    decoded = szl_decoder.decode_szl_xya0(raw_bytes, framing=framing)
    effective_integrity = 'CORRUPTED' if issues else decoded['integrity']
    return {
        'available': True,
        'integrity': effective_integrity,
        'integrity_issues': issues,
        'decoded': decoded,
    }


def import_offline_recording(
    store_root: str | Path,
    *,
    timeseries_path: str | Path | None = None,
    szl_path: str | Path | None = None,
    binding: dict | None = None,
    label: str = '',
    source: str = 'IMPORT',
    cpu_clock: str | None = None,
    bank_size: int = DEFAULT_BANK_SIZE,
    szl_framing: str = 'AUTO',
    notes: str = '',
) -> dict[str, Any]:
    """Import offline CSV/JSONL time-series and/or raw SZL ``xyA0`` binary file into an immutable snapshot."""
    if timeseries_path is None and szl_path is None:
        raise LiveSnapshotError('IMPORT_INPUT_REQUIRED')

    signals: list[dict[str, Any]] = []
    samples: list[dict[str, Any]] = []
    szl_bytes: bytes | None = None
    src_files: list[dict[str, Any]] = []

    if timeseries_path is not None:
        tpath = no_links(Path(timeseries_path).resolve())
        signals, samples = parse_timeseries_records(tpath)
        src_files.append({
            'role': 'timeseries',
            'name': tpath.name,
            'bytes': tpath.stat().st_size,
            'sha256': digest(tpath),
        })

    if szl_path is not None:
        spath = no_links(Path(szl_path).resolve())
        if not spath.is_file():
            raise LiveSnapshotError(f'SZL_FILE_NOT_FOUND: {spath}')
        raw = spath.read_bytes()
        if spath.suffix.lower() in ('.hex', '.txt'):
            cleaned = re.sub(r'[^0-9A-Fa-f]', '', raw.decode('utf-8-sig'))
            if len(cleaned) % 2 != 0:
                raise LiveSnapshotError('SZL_HEX_ODD_LENGTH')
            szl_bytes = bytes.fromhex(cleaned)
        else:
            szl_bytes = raw
        src_files.append({
            'role': 'szl_diag_buffer',
            'name': spath.name,
            'bytes': len(raw),
            'sha256': _sha256_bytes(raw),
        })

    eff_binding = dict(binding or {})
    if not eff_binding.get('controller_id'):
        stem = Path(timeseries_path or szl_path).stem
        eff_binding['controller_id'] = _safe_controller_id(stem)

    return create_live_snapshot(
        store_root,
        eff_binding,
        source=source,
        label=label or eff_binding['controller_id'],
        cpu_clock=cpu_clock,
        samples=samples,
        signals=signals,
        bank_size=bank_size,
        szl_payload=szl_bytes,
        szl_framing=szl_framing,
        source_files=src_files,
        notes=notes,
    )


def import_snapshot_folder(
    store_root: str | Path,
    external_snapshot_dir: str | Path,
    *,
    allow_corrupted: bool = True,
) -> dict[str, Any]:
    """Import an existing offline ``factory-live-snapshot-v1`` directory into ``LiveSnapshots/``.

    Preserves exact raw bytes (including any damaged banks when ``allow_corrupted=True`` for
    forensic diagnosis) and returns the full verified inspection report.
    """
    src = no_links(Path(external_snapshot_dir).resolve())
    report = inspect_live_snapshot(src)
    if report['has_corruption'] and not allow_corrupted:
        raise LiveSnapshotError('IMPORTED_SNAPSHOT_CORRUPTED')

    manifest = report['manifest']
    controller_id = _safe_controller_id(manifest['controller_id'])
    snapshot_id = str(manifest['snapshot_id'])
    if not _SAFE_ID_RE.match(snapshot_id):
        raise LiveSnapshotError(f'INVALID_SNAPSHOT_ID: {snapshot_id}')

    base = snapshots_root(store_root)
    ctrl_dir = within(base, controller_id)
    snaps_dir = within(ctrl_dir, 'snapshots')
    snaps_dir.mkdir(parents=True, exist_ok=True)

    dest = within(snaps_dir, snapshot_id)
    if dest.exists():
        # Never overwrite an existing immutable snapshot; assign a unique copy ID while preserving manifest bytes.
        dest = within(snaps_dir, f'{snapshot_id}_imp_{uuid.uuid4().hex[:6]}')

    staging = within(snaps_dir, f'.staging_{uuid.uuid4().hex[:12]}')
    try:
        shutil.copytree(src, staging, symlinks=False)
        staging.rename(dest)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise

    latest_doc = {
        'schema': LATEST_SCHEMA,
        'controller_id': controller_id,
        'snapshot_id': dest.name,
        'pc_utc': manifest.get('pc_utc') or _utc_now(),
        'source': manifest.get('source') or 'IMPORT',
        'manifest_sha256': digest(within(dest, 'manifest.json')),
    }
    atomic_json(within(ctrl_dir, 'latest.json'), latest_doc)
    return inspect_live_snapshot(dest)


def list_live_snapshots(store_root: str | Path) -> list[dict[str, Any]]:
    """List all stored offline snapshots sorted newest-first without modifying disk."""
    base = snapshots_root(store_root)
    if not base.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for ctrl_dir in sorted(base.iterdir()):
        if not ctrl_dir.is_dir() or ctrl_dir.name.startswith('.'):
            continue
        snaps_dir = ctrl_dir / 'snapshots'
        if not snaps_dir.is_dir():
            continue
        for sdir in sorted(snaps_dir.iterdir()):
            if not sdir.is_dir() or sdir.name.startswith('.'):
                continue
            mpath = sdir / 'manifest.json'
            if not mpath.is_file():
                continue
            try:
                manifest = read_json(mpath)
                if manifest.get('schema') != SCHEMA:
                    continue
            except (OSError, ValueError):
                continue
            items.append({
                'snapshot_id': manifest.get('snapshot_id') or sdir.name,
                'folder_name': sdir.name,
                'controller_id': manifest.get('controller_id') or ctrl_dir.name,
                'label': manifest.get('label') or ctrl_dir.name,
                'source': manifest.get('source') or 'IMPORT',
                'pc_utc': manifest.get('pc_utc') or '',
                'cpu_clock': manifest.get('cpu_clock'),
                'binding': manifest.get('binding') or {},
                'coverage': manifest.get('coverage') or {},
                'snapshot_dir': str(sdir),
            })
    items.sort(key=lambda r: (str(r.get('pc_utc') or ''), str(r.get('snapshot_id') or '')), reverse=True)
    return items


def create_synthetic_demo_snapshot(store_root: str | Path) -> dict[str, Any]:
    """Create a clearly marked ``SYNTHETIC`` offline demonstration snapshot (time-series + SZL xyA0)."""
    import math

    samples: list[dict[str, Any]] = []
    # 60 samples with an explicit uninterpolated sequence gap (seq 26..30 missing!)
    for seq in range(1, 66):
        if 26 <= seq <= 30:
            continue
        t_ms = float(seq * 200)
        motor_on = 5 <= seq <= 55
        fault = 36 <= seq <= 44
        speed = 0.0 if not motor_on else (1450.0 + 35.0 * math.sin(seq * 0.35) if not fault else 420.0)
        temp = 38.0 + 0.18 * seq + (4.5 if fault else 0.0)
        samples.append({
            'seq': seq,
            't_ms': t_ms,
            'utc': None,
            'values': {
                'Motor_Run (Q0.0)': motor_on,
                'Drive_Fault (I0.4)': fault,
                'Speed_RPM (DB10.DBD4)': round(speed, 1),
                'Temp_C (PIW256)': round(temp, 1),
            },
        })

    szl_records = [
        szl_decoder.encode_szl_record(
            0x4302, info1=0x0001, info2=0x00000000, info3=0x00000000,
            timestamp_bytes=szl_decoder.encode_s7_bcd_timestamp(2026, 12, 30, 8, 0, 1, 120, 4),
        ),
        szl_decoder.encode_szl_record(
            0x3942, info1=0x0052, info2=0x00000100, info3=0x00000001,
            timestamp_bytes=szl_decoder.encode_s7_bcd_timestamp(2026, 12, 30, 8, 12, 44, 505, 4),
        ),
        szl_decoder.encode_szl_record(
            0x2942, info1=0x007A, info2=0x00000100, info3=0x00000002,
            timestamp_bytes=szl_decoder.encode_s7_bcd_timestamp(2026, 12, 30, 8, 12, 45, 10, 4),
        ),
        szl_decoder.encode_szl_record(
            0x3842, info1=0x0052, info2=0x00000100, info3=0x00000000,
            timestamp_bytes=szl_decoder.encode_s7_bcd_timestamp(2026, 12, 30, 8, 13, 12, 880, 4),
        ),
        szl_decoder.encode_szl_record(
            0x9F11, info1=0x0000, info2=0x00000007, info3=0x00000000,
            timestamp_bytes=szl_decoder.encode_s7_bcd_timestamp(2026, 12, 30, 8, 14, 0, 0, 4),
        ),
    ]
    szl_raw = szl_decoder.encode_szl_xya0_buffer(szl_records, szl_id=0x00A0, index=0x0000)

    return create_live_snapshot(
        store_root,
        {
            'controller_id': 'SYNTH_CPU315_DEMO',
            'project_pack_id': 'demo-pack-synthetic',
            'station_id': 'SIMATIC_300_Station_1',
            'program_instance_id': 'S7_Program_1',
            'model': 'CPU 315-2 PN/DP (synthetic)',
            'serial_number': 'SYNTH-0001',
            'station_name': 'Учебный стенд (синтетика)',
            'rack': 0,
            'slot': 2,
            'program_name': 'S7 Program(1)',
        },
        source='SYNTHETIC',
        label='Учебный снимок ПЛК (синтетика L0)',
        cpu_clock='2026-12-30T08:14:00Z',
        samples=samples,
        bank_size=25,
        szl_payload=szl_raw,
        notes='Синтетический офлайн-снимок для проверки графиков, разрывов нумерации и декодера SZL xyA0.',
    )
