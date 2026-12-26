"""Bounded read-only preview of selected artifacts. No parser or application launch."""
from __future__ import annotations

import codecs
import hashlib
import os
import re
import sqlite3
from pathlib import Path
import stat
from factory_desktop.workers.cancellation import check_cancelled

MAX_PREVIEW_BYTES = 262144
MAX_SELECTED_BYTES = 64*1024*1024
from factory_desktop.paths import APPLICATION_ROOT as APPLICATION_ROOT
# The source projects live outside this artifact workspace and are not preview roots.
APPROVED_ARTIFACT_ROOTS = (APPLICATION_ROOT, APPLICATION_ROOT.parent)
TEXT_EXTENSIONS = frozenset({".vbs", ".xml", ".aml", ".json", ".txt", ".csv", ".tsv", ".log", ".scl", ".awl", ".stl", ".udt", ".db", ".ini", ".yaml", ".yml"})


def readable_artifact_path(value: object) -> Path:
    """Resolve a selected artifact and reject traversal/reparse escapes from approved roots."""
    if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
        raise ValueError("RAW path is missing")
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("RAW path must be absolute")
    path = path.resolve()
    if not any(path.is_relative_to(root.resolve()) for root in APPROVED_ARTIFACT_ROOTS):
        raise PermissionError("RAW path is outside approved artifact roots")
    return path


def _signature(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _classic_source(path: Path, data: bytes) -> bool:
    """Recognize a bounded, single STEP 7 source envelope without trusting the extension alone."""
    if (path.suffix.lower() not in {'.awl', '.stl'} or len(data) > 2 * 1024 * 1024
            or data.startswith(codecs.BOM_UTF8)):
        return False
    start = re.match(rb'\s*(ORGANIZATION_BLOCK|FUNCTION_BLOCK|FUNCTION|DATA_BLOCK)\s+', data, re.I)
    return bool(start and data.rstrip().rstrip(b';').upper().endswith(b'END_' + start[1].upper()))


def _decode_classic_legacy(data: bytes) -> str | None:
    """Decode a verified complete STEP 7 Classic block in CP1251 or CP1252 strictly.

    AWL syntax and addresses are ASCII; non-ASCII bytes occur in localized titles,
    comments, and symbol names. A run of 3+ Cyrillic letters selects CP1251 (matching
    raw_artifacts._asc_rows without false hits on Western European text); otherwise
    CP1252 is decoded strictly so opaque/corrupt bytes still fail as binary.
    """
    cyrillic = data.decode("cp1251", errors="replace")
    encoding = "cp1251" if re.search(r"[А-Яа-яЁё]{3,}", cyrillic) else "cp1252"
    try:
        return data.decode(encoding, errors="strict")
    except UnicodeDecodeError:
        return None


def preview_raw(raw: dict, limit: int = MAX_PREVIEW_BYTES, *, workspace=None, expanded=False) -> dict:
    """Read a bounded preview on a worker thread. Binary bytes are never decoded.

    Non-UTF-8 bytes are decoded only for a verified complete STEP 7 Classic
    source envelope (CP1251/CP1252), reusing the same verified bytes.
    """
    result = {"text": "", "truncated": False, "binary": False, "size": 0, "path": ""}
    selected_version = None
    try:
        if not isinstance(raw, dict):
            raise TypeError("RAW record must be a dictionary")
        result["path"] = str(raw.get("path") or "")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("Preview limit must be a non-negative integer")
        limit = min(limit, MAX_SELECTED_BYTES if expanded is True else MAX_PREVIEW_BYTES)
        check_cancelled()
        metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        classic_pin=expected_size=None
        if metadata.get('index_library_root'):
            if workspace is None:raise ValueError('Для просмотра источника требуется рабочая папка.')
            from .index_sources import verify_source_record
            path,classic_pin,expected_size=verify_source_record(raw,workspace)
        elif metadata.get('legacy_library_root'):
            from .pack_workspace import verify_legacy_member
            selected_version = metadata['legacy_library_root'], metadata['legacy_version_id']
            path,classic_pin,expected_size=verify_legacy_member(raw,workspace)
        elif metadata.get('pack_library_root'):
            from .pack_payloads import verify_portable_member
            selected_version = metadata['pack_library_root'], metadata['pack_version_id']
            path,classic_pin,expected_size=verify_portable_member(raw)
        elif workspace is not None and metadata.get('classic_receipt_job_id'):
            from .classic_history import verify_preview_member
            path,classic_pin,expected_size=verify_preview_member(workspace,raw)
        elif workspace is not None and metadata.get('tia_job_id'):
            from .tia_raw import verify_preview_member
            path,classic_pin,expected_size=verify_preview_member(workspace,raw)
        else:
            path = readable_artifact_path(raw.get("path"))
        result["path"] = str(path)
        before = path.stat()
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("RAW path is not a regular file")
        if classic_pin and before.st_size!=expected_size:
            raise ValueError('Размер файла изменился после предыдущей выгрузки')
        result["size"] = before.st_size
        result["truncated"] = before.st_size > limit
        reference = metadata.get("raw_reference") if isinstance(metadata.get("raw_reference"), dict) else {}
        media = str(raw.get("media_type") or metadata.get("media_type") or reference.get("media_type") or "").lower().split(";", 1)[0].strip()
        authenticated = str(raw.get("trust", "")).upper() in {"ACCEPTED_SEALED", "VERIFIED"} and str(metadata.get("evidence_status", "")).upper() == "VERIFIED"
        media_is_text = media.startswith("text/") or media in {"application/xml", "application/json"} or media.endswith("+xml")
        suffixless_text = not path.suffix and authenticated and media_is_text
        if path.suffix.lower() not in TEXT_EXTENSIONS and not suffixless_text:
            result["binary"] = True
            return result
        check_cancelled()
        with path.open("rb") as handle:
            if _signature(os.fstat(handle.fileno())) != _signature(before):
                raise OSError("RAW changed before preview")
            if classic_pin:
                # Display the prefix from the SAME pass whose full bytes were
                # hashed, not a second read after validation (which could race).
                hasher=hashlib.sha256();parts=[];retained=0
                while True:
                    check_cancelled();chunk=handle.read(1024*1024)
                    if not chunk:break
                    hasher.update(chunk)
                    if retained<limit:
                        part=chunk[:limit-retained];parts.append(part);retained+=len(part)
                if hasher.hexdigest()!=classic_pin:
                    raise ValueError('Содержимое файла изменилось после предыдущей выгрузки')
                data=b''.join(parts)
            else:data=handle.read(limit)
            check_cancelled()
            check_cancelled()
            if _signature(os.fstat(handle.fileno())) != _signature(before):
                raise OSError("RAW changed during preview")
        if _signature(path.stat()) != _signature(before):
            raise OSError("RAW changed during preview")
        # BOMs explicitly identify text encodings. Opaque or invalid data is not guessed.
        encoding = "utf-8-sig"
        # Classic sometimes puts an ASCII page eject at the end of a // comment.
        # It is neither a line separator in the editor nor a reason to drop a block.
        page_comment = (b"\x0c" in data and not result["truncated"] and _classic_source(path, data)
                        and b"\x0c" not in re.sub(rb"//\x0c(?=\r?\n)", b"//", data))
        controls = (9, 10, 12, 13) if page_comment else (9, 10, 13)
        if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
            encoding = "utf-32"
        elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-16"
        elif b"\x00" in data or any(byte < 32 and byte not in controls for byte in data):
            result["binary"] = True
            return result
        try:
            decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
            text = decoder.decode(data, final=not result["truncated"])
        except UnicodeDecodeError:
            result["binary"] = True
            if encoding != "utf-8-sig" or result["truncated"] or not _classic_source(path, data):
                return result
            decoded = _decode_classic_legacy(data)
            if decoded is None:
                return result
            text = decoded
            result["binary"] = False
        if any(ord(char) < 32 and ord(char) not in controls for char in text):
            result["binary"] = True
            return result
        result["text"] = text
    except InterruptedError:
        raise
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        if selected_version is not None:
            from .pack_workspace import invalidate_version
            invalidate_version(*selected_version)
        result["text"] = ""
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result
