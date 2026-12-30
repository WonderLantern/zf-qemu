#!/usr/bin/env python3
"""Run the source-side checks: unit tests, C contracts and the release scan."""
import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    python = sys.executable
    steps = (
        ('unit tests', [python, '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py']),
        ('C contracts', [python, '-B', 'tests/run_contracts.py']),
        ('release scan', [python, '-B', 'tests/check_release_tree.py', '.']),
    )
    failed = []
    for label, argv in steps:
        print('== ' + label + ': ' + ' '.join(argv), flush=True)
        if subprocess.run(argv, cwd=ROOT).returncode:
            failed.append(label)
    if failed:
        print('FAIL: ' + ', '.join(failed))
        raise SystemExit(1)
    print('PASS: unit tests, C contracts and release scan')


if __name__ == '__main__':
    main()
