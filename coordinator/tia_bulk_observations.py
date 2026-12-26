"""Strict observation-to-snapshot projection for bulk TIA native journals.

Bulk runs may observe ``INVENTORIED_ONLY`` and later a single final status
(for example ``EXPORTED``, ``EXPORT_FAILED``, or ``UNSUPPORTED``) for the same
``object_id``. Only one identity-stable, monotonic transition is permitted:
any identity field mutation, duplicate final observation, or malformed record
fails closed with ``ValueError``.
"""
import json

FIELDS = (
    'descriptor_id',
    'object_id',
    'native_type',
    'native_path',
    'parent_id',
    'station_id',
    'controller_or_hmi_id',
    'program_instance_id',
    'role',
    'name',
)


def project(lines):
    """Project raw JSONL bulk observation lines into canonical per-object records.

    Parameters
    ----------
    lines : iterable of str
        Raw lines read from ``bulk_object_observations.jsonl``.

    Returns
    -------
    tuple[list[dict], list[dict]]
        ``(objects, transitions)`` preserving insertion order of first seen
        object IDs and recording each ``INVENTORIED_ONLY`` -> final transition.

    Raises
    ------
    ValueError
        ``BULK_OBSERVATION_IDENTITY_CHANGED:<oid>`` if any field in ``FIELDS``
        differs across observations of the same ``object_id``, or
        ``BULK_TWO_FINAL_OBSERVATIONS:<oid>`` if two final observations occur.
    """
    objects = {}
    seen = {}
    transitions = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        row = json.loads(line)
        oid = row['object_id']
        if oid in objects:
            old = objects[oid]
            if any(old.get(field) != row.get(field) for field in FIELDS):
                raise ValueError('BULK_OBSERVATION_IDENTITY_CHANGED:' + oid)
            # Duplicate discovery reads may differ in incidental properties, never identity.
            old_final = old.get('status') != 'INVENTORIED_ONLY' or bool(old.get('raw_exports'))
            final = row.get('status') != 'INVENTORIED_ONLY' or bool(row.get('raw_exports'))
            if old_final and final:
                raise ValueError('BULK_TWO_FINAL_OBSERVATIONS:' + oid)
            if old_final and not final:
                continue
            transitions.append(dict(
                object_id=oid,
                from_line=seen[oid],
                to_line=number,
                from_status=old.get('status'),
                to_status=row.get('status'),
            ))
        objects[oid] = row
        seen[oid] = number
    return list(objects.values()), transitions
