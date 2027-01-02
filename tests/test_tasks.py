"""Firmware-free checks for the read-only task-table tool (tools/tasks.py)."""
import importlib.util
import json
from pathlib import Path
import socket
import struct
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('tasks', ROOT / 'tools' / 'tasks.py')
tasks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tasks)


def put_tcb(kernel, index, tinib, status, queue=(0, 0)):
    off = tasks.TCB_STRIDE * index - 0  # kernel window starts at TCB_BASE
    struct.pack_into('<QQQQ', kernel, off, queue[0], queue[1], tinib, status)


def put_object(objects, addr, tid, name, entry=0x40800000, priority=30, stack=4096, core=1):
    off = addr - tasks.OBJECTS_BASE
    struct.pack_into('<QQIII', objects, off, tid, entry, priority, stack, core)
    objects[off + tasks.OBJECT_NAME:off + tasks.OBJECT_BYTES] = name + b'\0' * (51 - len(name))


def fixture():
    kernel = bytearray(tasks.KERNEL_BYTES)
    objects = bytearray(tasks.OBJECTS_BYTES)
    tinib0 = tasks.TCB_BASE + 0x10000
    tinib1 = tinib0 + 72
    tinib2 = tinib0 + 144
    put_tcb(kernel, 0, tinib0, 0x10112, (0xa04ba0000, 0xa04ba0000))
    put_tcb(kernel, 5, tinib1, 0x1D1D2A, (0xa04ba0010, 0xa04ba0018))
    put_tcb(kernel, 9, tinib2, 0x9092A, (0xa04ba0020, 0xa04ba0028))
    for tinib, obj in ((tinib0, 0xa02f95360), (tinib1, 0xa04c00000), (tinib2, 0xa02f953e0)):
        struct.pack_into('<Q', kernel, tinib - tasks.TCB_BASE + tasks.TINIB_OBJECT, obj)
    put_object(objects, 0xa02f95360, 2, b'SCALL1')
    put_object(objects, 0xa02f953e0, 11, b'EYEDEV', entry=0x40c00264, priority=30, core=1)
    # object for slot 5 lies outside both regions -> unresolved
    regions = [tasks.Region(tasks.KERNEL_BASE, bytes(kernel)),
               tasks.Region(tasks.OBJECTS_BASE, bytes(objects))]
    return regions


def write_fixture(directory):
    kernel = bytearray(tasks.KERNEL_BYTES)
    objects = bytearray(tasks.OBJECTS_BYTES)
    tinib0 = tasks.TCB_BASE + 0x10000
    struct.pack_into('<Q', kernel, 16, 0)
    # slot 0
    struct.pack_into('<QQQQ', kernel, 0, 0xa04ba0000, 0xa04ba0000, tinib0, 0x10112)
    struct.pack_into('<Q', kernel, tinib0 - tasks.TCB_BASE + 8, 0xa02f95360)
    put_object(objects, 0xa02f95360, 2, b'SCALL1')
    # slot 1 points outside the kernel window
    off = tasks.TCB_STRIDE
    struct.pack_into('<QQQQ', kernel, off, 0, 0, 0x1234, 0x2A)
    kernel_path = directory / 'kernel.snapshot'
    objects_path = directory / 'objects.snapshot'
    kernel_path.write_bytes(bytes(kernel))
    objects_path.write_bytes(bytes(objects))
    return kernel_path, objects_path


class ParseTests(unittest.TestCase):
    def test_parses_tcb_tinib_and_object_fields(self):
        report = tasks.parse_tasks(fixture())
        self.assertTrue(report['heuristic'])
        self.assertEqual(report['slots_scanned'], 256)
        self.assertEqual(len(report['rows']), 3)
        self.assertEqual(report['resolved'], 2)
        self.assertEqual(report['unresolved'], 1)
        self.assertEqual(report['invalid_objects'], [])
        first, second, third = report['rows']
        self.assertEqual(first['index'], 0)
        self.assertEqual(first['tcb'], '0xa04b7ef00')
        self.assertEqual(first['tinib'], hex(tasks.TCB_BASE + 0x10000))
        self.assertEqual(first['object'], '0xa02f95360')
        self.assertEqual(first['status'], '0x10112')
        self.assertEqual(first['queue'], ['0xa04ba0000', '0xa04ba0000'])
        self.assertEqual(first['name'], 'SCALL1')
        self.assertEqual(first['id'], 2)
        self.assertEqual(first['entry'], '0x40800000')
        self.assertEqual(first['priority'], 30)
        self.assertEqual(first['stack'], 4096)
        self.assertEqual(first['core'], 1)
        self.assertNotIn('name', second)
        self.assertEqual(second['id'] if 'id' in second else None, None)
        self.assertEqual(third['name'], 'EYEDEV')
        self.assertEqual(third['id'], 11)
        self.assertEqual(third['entry'], '0x40c00264')
        self.assertEqual(len(report['skipped_slots']), 253)
        self.assertEqual(report['skipped_slots'][0]['index'], 1)
        self.assertEqual(report['skipped_slots'][0]['reason'], 'tinib_outside_regions')

    def test_invalid_object_is_reported_not_marked_resolved(self):
        regions = fixture()
        kernel = bytearray(regions[0].data)
        objects = bytearray(regions[1].data)
        put_object(objects, 0xa02f95360, 99, b'BAD-ID')
        changed = [tasks.Region(tasks.KERNEL_BASE, bytes(kernel)),
                   tasks.Region(tasks.OBJECTS_BASE, bytes(objects))]
        report = tasks.parse_tasks(changed)
        self.assertEqual(report['resolved'], 1)
        self.assertEqual(len(report['invalid_objects']), 1)
        error = report['invalid_objects'][0]
        self.assertEqual(error['index'], 0)
        self.assertEqual(error['object'], '0xa02f95360')
        self.assertTrue(any('index+2' in message for message in error['errors']))

    def test_short_kernel_window_skips_missing_slots(self):
        regions = [tasks.Region(tasks.TCB_BASE, bytes(tasks.TCB_STRIDE * 2))]
        report = tasks.parse_tasks(regions, count=4)
        self.assertEqual(report['rows'], [])
        self.assertEqual(len(report['skipped_slots']), 4)
        self.assertEqual(report['skipped_slots'][0]['reason'], 'tinib_outside_regions')
        self.assertEqual(report['skipped_slots'][2]['reason'], 'tcb_outside_regions')


class DumpTests(unittest.TestCase):
    def test_dump_from_run_uses_qmp_pmemsave_once_and_never_pauses(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / 'run'
            run.mkdir()
            sock_path = run / 'qmp.sock'
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(sock_path))
            server.listen(1)
            commands = []
            data = bytearray(tasks.LIVE_BYTES)
            kernel = bytearray(tasks.KERNEL_BYTES)
            tinib = tasks.TCB_BASE + 0x10000
            struct.pack_into('<QQQQ', kernel, 0, 1, 2, tinib, 0x10112)
            struct.pack_into('<Q', kernel, tinib - tasks.TCB_BASE + 8, 0xa02f95360)
            obj = bytearray(tasks.OBJECTS_BYTES)
            obj_off = 0xa02f95360 - tasks.OBJECTS_BASE
            struct.pack_into('<QQIII', obj, obj_off, 2, 0x40800000, 30, 4096, 1)
            obj[obj_off + 29:obj_off + 36] = b'SCALL1\0'
            data[tasks.TCB_BASE - tasks.LIVE_BASE:tasks.TCB_BASE - tasks.LIVE_BASE + len(kernel)] = kernel
            data[0:len(obj)] = obj

            def serve():
                conn, _ = server.accept()
                conn.settimeout(5)
                stream = conn.makefile('rwb', buffering=0)
                stream.write(b'{"QMP":{"version":{"qemu":{"major":10}}}}\n')
                while True:
                    line = stream.readline()
                    if not line:
                        break
                    request = json.loads(line)
                    commands.append(request)
                    name = request['execute']
                    if name == 'qmp_capabilities':
                        reply = {'return': {}}
                    elif name == 'query-status':
                        reply = {'return': {'status': 'running', 'running': True, 'singlestep': False}}
                    elif name == 'human-monitor-command':
                        line_arg = request['arguments']['command-line']
                        parts = line_arg.split()
                        assert parts[0] == 'pmemsave', line_arg
                        start = int(parts[1], 0)
                        size = int(parts[2])
                        target = Path(parts[3].strip('"'))
                        payload = bytes(data[start - tasks.LIVE_BASE:start - tasks.LIVE_BASE + size])
                        target.write_bytes(payload)
                        reply = {'return': ''}
                    elif name == 'quit':
                        reply = {'return': {}}
                        break
                    else:
                        reply = {'return': {}}
                    stream.write((json.dumps(reply) + '\n').encode())
                conn.close()

            worker = threading.Thread(target=serve, daemon=True)
            worker.start()
            try:
                dumped = tasks.dump_from_run(run, Path(tmp) / 'dump')
            finally:
                server.close()
                worker.join(timeout=5)
            self.assertEqual([c['execute'] for c in commands],
                             ['qmp_capabilities', 'query-status', 'human-monitor-command'])
            self.assertEqual(dumped['dump_bytes'], tasks.LIVE_BYTES)
            self.assertTrue(dumped['vm_running'])
            self.assertFalse(dumped['consistent'])
            self.assertEqual(dumped['vm_status'], 'running')
            self.assertTrue((Path(tmp) / 'dump' / 'task-memory.bin').is_file())
            report = tasks.parse_tasks([dumped['region']])
            self.assertEqual(report['resolved'], 1)
            self.assertEqual(report['rows'][0]['name'], 'SCALL1')
            text = tasks.render_text(report, 'fake label', dumped['dump_dir'])
            self.assertIn('SCALL1', text)
            self.assertIn('dump: %s (contains guest memory; delete after use)' % dumped['dump_dir'], text)

    def test_dump_rejects_pmemsave_error_text_and_wrong_size(self):
        for mode in ('error_text', 'short_file'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp) / 'run'
                run.mkdir()
                sock_path = run / 'qmp.sock'
                server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                server.bind(str(sock_path))
                server.listen(1)

                def serve():
                    conn, _ = server.accept()
                    stream = conn.makefile('rwb', buffering=0)
                    stream.write(b'{"QMP":{}}\n')
                    while True:
                        line = stream.readline()
                        if not line:
                            break
                        request = json.loads(line)
                        name = request['execute']
                        if name == 'qmp_capabilities':
                            reply = {'return': {}}
                        elif name == 'query-status':
                            reply = {'return': {'status': 'paused', 'running': False}}
                        else:
                            target = Path(request['arguments']['command-line'].split(None, 3)[3].strip('"'))
                            if mode == 'error_text':
                                reply = {'return': 'pmemsave: invalid size'}
                            else:
                                target.write_bytes(b'x' * 16)
                                reply = {'return': ''}
                        stream.write((json.dumps(reply) + '\n').encode())
                    conn.close()

                worker = threading.Thread(target=serve, daemon=True)
                worker.start()
                try:
                    with self.assertRaises(RuntimeError):
                        tasks.dump_from_run(run, Path(tmp) / 'dump')
                finally:
                    server.close()
                    worker.join(timeout=5)

    def test_missing_qmp_socket_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                tasks.dump_from_run(Path(tmp))

    def test_cli_offline_json(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kernel, objects = write_fixture(root)
            proc = subprocess.run([sys.executable, '-B', str(ROOT / 'tools' / 'tasks.py'),
                                   '--kernel', str(kernel), '--objects', str(objects), '--json'],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data['resolved'], 1)
            self.assertEqual(data['rows'][0]['name'], 'SCALL1')
            self.assertEqual(data['source']['mode'], 'files')


if __name__ == '__main__':
    unittest.main()
