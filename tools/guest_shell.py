#!/usr/bin/env python3
"""Run commands in the guest BusyBox shell over an existing run's serial socket.

Start the VM with the opt-in serial socket first:

    python3 -m zf_qemu run --config <config> --option serial-socket=on
    # or set ZF_SERIAL_SOCKET=1 for CLI / WebUI sessions

Then attach with:

    python3 tools/guest_shell.py --run <run-dir> 'uname -a' 'ls /'

The tool only connects to <run>/uart.sock (a Unix socket created by QEMU's
chardev backend inside the run directory).  It does not start QEMU, read or
write guest memory, or use QMP.
"""
import argparse
import os
from pathlib import Path
import select
import socket
import stat
import sys
import time


def at_prompt(data):
    tail = bytes(data[-16:])
    return tail.endswith(b'# ') or tail.endswith(b'\n#')


def read_chunk(sock, timeout):
    ready, _, _ = select.select([sock], [], [], max(0.0, timeout))
    if not ready:
        return b''
    try:
        return sock.recv(65536)
    except (BlockingIOError, InterruptedError):
        return b''


def drain_socket(sock, quiet=0.05, limit=0.4):
    deadline = time.monotonic() + limit
    last = time.monotonic()
    while time.monotonic() < deadline:
        chunk = read_chunk(sock, quiet)
        if chunk:
            last = time.monotonic()
        elif time.monotonic() - last >= quiet:
            return


def wait_for_shell(sock, timeout):
    """Send one newline and wait for a clean BusyBox prompt."""
    if timeout <= 0:
        return True, b''
    start = time.monotonic()
    deadline = start + timeout
    sock.sendall(b'\n')
    data = bytearray()
    last_data = time.monotonic()
    saw_prompt = False
    confirmed = False
    while time.monotonic() < deadline:
        chunk = read_chunk(sock, min(0.1, max(0.0, deadline - time.monotonic())))
        if chunk:
            data.extend(chunk)
            last_data = time.monotonic()
        if at_prompt(data):
            drain_socket(sock, 0.05, 0.2)
            return True, bytes(data)
        if b'# ' in data:
            saw_prompt = True
        quiet = time.monotonic() - last_data
        if saw_prompt and not confirmed and quiet >= 0.3:
            # The boot prompt was followed by kernel printk; nudge once for a
            # clean prompt line at the end of the stream.
            sock.sendall(b'\n')
            confirmed = True
            last_data = time.monotonic()
        elif (not saw_prompt and not confirmed and quiet >= 2.0
              and time.monotonic() - start >= 2.0):
            sock.sendall(b'\n')
            confirmed = True
            last_data = time.monotonic()
        elif confirmed and saw_prompt and quiet >= 1.0:
            # Another nudge if the single confirmation prompt was also mixed
            # with kernel output, but never more than once per second.
            sock.sendall(b'\n')
            last_data = time.monotonic()
    return False, bytes(data)


def run_command(sock, command, timeout):
    drain_socket(sock)
    sock.sendall(command.encode('utf-8') + b'\n')
    data = bytearray()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        chunk = read_chunk(sock, min(0.2, max(0.0, deadline - time.monotonic())))
        if not chunk:
            if at_prompt(data):
                break
            continue
        data.extend(chunk)
        if at_prompt(data):
            break
    return bytes(data), at_prompt(data)


def main():
    parser = argparse.ArgumentParser(
        description='Attach to a running Zf QEMU serial socket and run guest shell commands.')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--run', type=Path, help='run directory containing uart.sock')
    group.add_argument('--socket', type=Path, help='path to the QEMU serial Unix socket')
    parser.add_argument('commands', nargs='+', help='commands to send to the guest shell')
    parser.add_argument('--timeout', type=float, default=10.0,
                        help='seconds to wait for each command prompt (default 10)')
    parser.add_argument('--wait', type=float, default=60.0,
                        help='seconds to wait for the shell prompt after connecting (default 60; 0 skips)')
    parser.add_argument('--connect-wait', type=float, default=10.0,
                        help='seconds to wait for the socket to exist (default 10)')
    args = parser.parse_args()
    if args.timeout <= 0 or args.wait < 0 or args.connect_wait < 0:
        parser.error('timeouts must be positive (wait may be 0)')
    path = (args.socket if args.socket is not None else args.run / 'uart.sock')
    try:
        path = Path(path)
        deadline = time.monotonic() + args.connect_wait
        while True:
            try:
                mode = path.stat().st_mode
            except OSError:
                if time.monotonic() >= deadline:
                    raise SystemExit(
                        f'serial socket not found: {path} (start QEMU with --option serial-socket=on '
                        'or ZF_SERIAL_SOCKET=1)')
                time.sleep(0.1)
                continue
            if not stat.S_ISSOCK(mode):
                raise SystemExit(f'not a Unix socket: {path}')
            break
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(str(path))
        except OSError as exc:
            raise SystemExit(f'cannot connect to serial socket {path}: {exc}')
        try:
            ok, boot_data = wait_for_shell(sock, args.wait)
            if not ok:
                preview = boot_data[-500:].decode('utf-8', 'replace').replace('\r', '')
                raise SystemExit(f'timed out waiting for shell prompt on {path}; tail: {preview!r}')
            failed = False
            for command in args.commands:
                raw, got_prompt = run_command(sock, command, args.timeout)
                text = raw.decode('utf-8', 'replace').replace('\r\n', '\n').replace('\r', '\n')
                sys.stdout.write(text)
                if not text.endswith('\n'):
                    sys.stdout.write('\n')
                sys.stdout.flush()
                if not got_prompt:
                    print(f'guest_shell: timed out waiting for prompt after: {command}', file=sys.stderr)
                    failed = True
                    break
            raise SystemExit(2 if failed else 0)
        finally:
            sock.close()
    except KeyboardInterrupt:
        raise SystemExit(130)
    except OSError as exc:
        raise SystemExit(str(exc))


if __name__ == '__main__':
    main()
