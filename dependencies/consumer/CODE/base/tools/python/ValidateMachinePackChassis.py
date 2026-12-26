#!/usr/bin/env python3
"""Compatibility launcher for the complete offline regression suite."""
from pathlib import Path
import sys
import unittest

if __name__ == '__main__':
    root = Path(__file__).resolve().parents[2]
    suite = unittest.defaultTestLoader.discover(str(root/'tests'), pattern='test_*.py')
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
