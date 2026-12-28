"""Bundled read-only STEP 7 Classic v1 NativeReader runtime (Subsystems 01..12).

Upstream status: ACCEPTED_CLASSIC_V1_PRIMARY (commit 4e4a749).
Pure Python stdlib; zero Siemens binaries, zero research/valid dependencies.
"""
from .pack.classic_v1 import (
    ClassicV1Reader,
    FROZEN_BASELINE,
    PROFILE_ID,
    READER_STATUS,
    SCHEMA_ID,
    SCHEMA_VERSION,
    PackError,
    ReadOptions,
    read_block,
    read_folder,
    read_project,
)

UPSTREAM_COMMIT = "4e4a749"
