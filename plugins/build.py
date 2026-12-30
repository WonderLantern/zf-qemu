# SPDX-License-Identifier: GPL-2.0-or-later
"""Build the optional read-only trace plugin against the matching QEMU plugin SDK (API v5)."""
import argparse
import os
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def header_candidates(source):
    return [source / 'include' / 'plugins' / 'qemu-plugin.h',
            source / 'include' / 'qemu' / 'qemu-plugin.h']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qemu-source', type=Path, default=ROOT / '.cache' / 'source',
                        help='QEMU source checkout matching the built emulator (default: .cache/source)')
    parser.add_argument('--output', type=Path, default=ROOT / '.cache' / 'zftrace.so',
                        help='new plugin file to create (default: .cache/zftrace.so)')
    args = parser.parse_args()
    source = args.qemu_source.expanduser().resolve()
    header = next((path for path in header_candidates(source) if path.is_file()), None)
    if header is None:
        parser.error('Expected QEMU source including include/qemu/qemu-plugin.h (or include/plugins/qemu-plugin.h)')
    version = None
    for line in header.read_text(encoding='utf-8', errors='replace').splitlines():
        if line.startswith('#define QEMU_PLUGIN_VERSION'):
            version = line.split()[-1]
            break
    if not version or not version.isdigit() or int(version) < 5:
        parser.error('The Zf trace plugin requires QEMU plugin API version 5 or newer')
    output = args.output.expanduser().resolve()
    if output.exists():
        parser.error('Choose a new plugin output file; existing files are never overwritten')
    output.parent.mkdir(parents=True, exist_ok=True)
    flags = ['-dynamiclib', '-undefined', 'dynamic_lookup'] if sys.platform == 'darwin' else ['-shared']
    cflags = shlex.split(subprocess.check_output(['pkg-config', '--cflags', 'glib-2.0'], text=True))
    libs = [] if sys.platform == 'darwin' else shlex.split(subprocess.check_output(['pkg-config', '--libs', 'glib-2.0'], text=True))
    subprocess.run([
        os.environ.get('CC', 'cc'), '-std=c11', '-O2', '-fPIC', '-fvisibility=hidden',
        '-Wall', '-Wextra', '-Werror', *flags, '-I' + str(header.parent), *cflags,
        str(Path(__file__).with_name('zftrace.c')), '-o', str(output), *libs,
    ], check=True)
    print(output)


if __name__ == '__main__':
    main()
