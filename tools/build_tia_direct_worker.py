"""Build the separately installed direct TIA worker from the current versioned sources."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from coordinator.tia_worker_build import WORKER_SOURCES, build_direct_worker
from coordinator.tia_xml_attempts import instrument_worker

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'native/KT4_BULK_FIRST_0.2_CONTINUATION'
OUT = ROOT / 'dependencies/TIA_DIRECT_ALL'
SOURCES = {
    'TiaWorker.cs': 'worker_source_sha256',
    'BulkFirst.cs': 'bulk_source_sha256',
    'LegacyV13Acceptance.cs': 'legacy_source_sha256',
}


def original_source(text):
    """Instrument the versioned worker; its source owns path/open-mode contracts."""
    return instrument_worker(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--output',
        type=Path,
        default=OUT,
        help='New worker package directory; existing workers are never replaced',
    )
    args = parser.parse_args()
    output = args.output.resolve()
    build_direct_worker(output, package_root=ROOT, allow_existing_valid=False)
    print(output / 'BUILD.json')


if __name__ == '__main__':
    main()
