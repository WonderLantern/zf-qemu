"""Offline FAT32 card reader and WebUI lifecycle/card contracts."""
import base64
from contextlib import contextmanager
import json
from pathlib import Path
import struct
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from zf_qemu import gui_server, sd_export
from zf_qemu.media import create_card


@contextmanager
def idle_guard_stub():
    yield


def fake_config(directory):
    return types.SimpleNamespace(state_dir=Path(directory), media_dir=Path(directory),
                                 qemu_img=Path('/bin/true'), idle_guard=idle_guard_stub)


def _dirent(short_name, attr, cluster, size):
    entry = bytearray(32)
    entry[0:11] = short_name
    entry[11] = attr
    struct.pack_into('<H', entry, 20, cluster >> 16)
    struct.pack_into('<H', entry, 26, cluster & 0xffff)
    struct.pack_into('<I', entry, 28, size)
    return bytes(entry)


def make_captures_card(path, captures):
    create_card(path)
    with path.open('r+b') as card:
        base = 2048 * 512
        card.seek(base)
        boot = card.read(512)
        spc = boot[13]
        reserved, fats = struct.unpack_from('<H', boot, 14)[0], boot[16]
        fat_sectors = struct.unpack_from('<I', boot, 36)[0]
        cluster_bytes = 512 * spc
        fat_base = base + reserved * 512
        data_base = base + (reserved + fats * fat_sectors) * 512

        def set_fat(cluster, value):
            for copy in range(fats):
                card.seek(fat_base + copy * fat_sectors * 512 + cluster * 4)
                card.write(struct.pack('<I', value))

        next_cluster = 3
        dcim_cluster = next_cluster
        set_fat(dcim_cluster, 0x0FFFFFFF)
        next_cluster += 1
        directory = bytearray()
        for name, payload in captures:
            stem, _, ext = name.upper().rpartition('.')
            short = (stem[:8].ljust(8) + ext[:3].ljust(3)).encode('ascii')
            cluster = next_cluster
            next_cluster += 1
            set_fat(cluster, 0x0FFFFFFF)
            card.seek(data_base + (cluster - 2) * cluster_bytes)
            card.write(payload)
            directory += _dirent(short, 0x20, cluster, len(payload))
        card.seek(data_base + (dcim_cluster - 2) * cluster_bytes)
        card.write(bytes(directory))
        card.seek(data_base)
        card.write(_dirent(b'DCIM       ', 0x10, dcim_cluster, 0))


class CardExportTests(unittest.TestCase):
    def test_fat32_list_read_and_export(self):
        jpg = b'\xff\xd8synthetic-jpeg'
        mov = b'synthetic-mov'
        with tempfile.TemporaryDirectory() as directory:
            card = Path(directory) / 'sd.raw'
            make_captures_card(card, [('DSC_0001.JPG', jpg), ('DSC_0002.MOV', mov)])
            rows = sd_export.list_captures(card)
            self.assertEqual([row['path'] for row in rows],
                             ['DCIM/DSC_0001.JPG', 'DCIM/DSC_0002.MOV'])
            self.assertEqual([row['size'] for row in rows], [len(jpg), len(mov)])
            name, data = sd_export.read_capture(card, 'dcim/dsc_0001.jpg')
            self.assertEqual(name, 'DSC_0001.JPG')
            self.assertEqual(data, jpg)
            output = Path(directory) / 'export'
            output.mkdir()
            report = sd_export.export(card, output)
            self.assertEqual(report['jpg_count'], 1)
            self.assertEqual(report['mov_count'], 1)
            self.assertEqual((output / 'DCIM' / 'DSC_0001.JPG').read_bytes(), jpg)
            digest = report['files'][0]['sha256']
            self.assertEqual(len(digest), 64)
            for bad in ('DCIM/../secret', '/etc/passwd', 'OTHER/FILE.JPG', 'DCIM/../../x'):
                with self.assertRaises(ValueError):
                    sd_export.check_relative(bad)
            with self.assertRaisesRegex(ValueError, 'unknown card file'):
                sd_export.read_capture(card, 'DCIM/MISSING.JPG')

    def test_fat32_list_reports_kind_and_pairing(self):
        with tempfile.TemporaryDirectory() as directory:
            card = Path(directory) / 'sd.raw'
            make_captures_card(card, [('DSC_0001.JPG', b'j'), ('DSC_0001.NEF', b'n'),
                                       ('DSC_0002.MOV', b'm')])
            rows = {row['path']: row for row in sd_export.list_captures(card)}
            self.assertEqual(rows['DCIM/DSC_0001.JPG']['kind'], 'jpg')
            self.assertEqual(rows['DCIM/DSC_0001.NEF']['kind'], 'nef')
            self.assertTrue(rows['DCIM/DSC_0001.JPG']['paired'])
            self.assertTrue(rows['DCIM/DSC_0001.NEF']['paired'])
            self.assertEqual(rows['DCIM/DSC_0002.MOV']['kind'], 'mov')
            self.assertFalse(rows['DCIM/DSC_0002.MOV']['paired'])
            exported = {row['path']: (row['kind'], row['paired'])
                        for row in sd_export.export(card)['files']}
            self.assertEqual({path: (row['kind'], row['paired']) for path, row in rows.items()},
                             exported)


class SessionExtraTests(unittest.TestCase):
    def make_session(self, directory):
        config = fake_config(directory)
        with patch.object(gui_server, 'CONFIG', config):
            session = gui_server.Session()
        session.proc = Mock()
        session.proc.poll.return_value = None
        session.qmp = Mock(return_value={'running': True, 'status': 'running'})
        return session

    def test_pause_resume_and_snapshot_state(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self.make_session(directory)
            self.assertEqual(session.pause(), {'accepted': True, 'paused': True})
            self.assertEqual(session.qmp.call_args.args, ('stop',))
            snapshot = session.snapshot()
            self.assertEqual(snapshot['status'], {'running': False, 'status': 'paused'})
            self.assertTrue(snapshot['paused'])
            session.qmp.reset_mock()
            self.assertEqual(session.resume(), {'accepted': True, 'paused': False})
            self.assertEqual(session.qmp.call_args.args, ('cont',))
            self.assertFalse(session.paused)

    def test_frame_decodes_and_card_requires_stopped_vm(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self.make_session(directory)
            session.cache['lcd'] = base64.b64encode(b'png').decode()
            self.assertEqual(session.frame('lcd'), b'png')
            with self.assertRaisesRegex(ValueError, 'unsupported frame view'):
                session.frame('other')
            with self.assertRaisesRegex(RuntimeError, 'stop the QEMU session'):
                session.card_list('sd')
            session.proc.poll.return_value = 0
            create_card(Path(directory) / 'sd.raw')
            with patch.object(gui_server, 'CONFIG', fake_config(directory)):
                result = session.card_list('sd')
            self.assertEqual(result['target'], 'sd')
            self.assertEqual(result['files'], [])




    def test_touch_control_validates_and_reads_back(self):
        with tempfile.TemporaryDirectory() as directory:
            session = self.make_session(directory)
            session.run = Path(directory)
            session.properties = {'touch'}
            session.qmp = Mock(side_effect=[None, '10:20'])
            result = session.control({'kind': 'touch', 'value': '10:20'})
            self.assertEqual(result, {'accepted': True, 'kind': 'touch', 'property': 'touch', 'value': '10:20', 'readback': '10:20'})
            self.assertEqual(session.qmp.call_args_list[0].args,
                             ('qom-set', {'path': '/machine', 'property': 'touch', 'value': '10:20'}))
            session.qmp = Mock(side_effect=[None, ''])
            lifted = session.control({'kind': 'touch', 'value': 'up'})
            self.assertEqual(lifted['value'], '')
            self.assertEqual(session.qmp.call_args_list[0].args,
                             ('qom-set', {'path': '/machine', 'property': 'touch', 'value': ''}))
            session.qmp = Mock(side_effect=[None, '400:300+600:400'])
            pinch = session.control({'kind': 'touch', 'value': '400:300+600:400'})
            self.assertEqual(pinch['readback'], '400:300+600:400')
            for bad in ('1025:0', '0:683', '10', '10:20+30:40+50:60', 'x:y', 5):
                with self.assertRaises(ValueError):
                    session.control({'kind': 'touch', 'value': bad})


class FakeWebSession:
    def __init__(self):
        self.paused = False

    def snapshot(self):
        return {'status': 'running' if not self.paused else {'running': False, 'status': 'paused'}, 'paused': self.paused}

    def logs(self):
        return 'log'

    def frame(self, view):
        if view not in ('lcd', 'evf'):
            raise ValueError('unsupported frame view')
        return b'PNGDATA'

    def card_list(self, target):
        return {'target': target, 'image': '/tmp/card.raw',
                'files': [{'path': 'DCIM/DSC_0001.JPG', 'size': 3}]}

    def card_download(self, target, relative):
        if relative != 'DCIM/DSC_0001.JPG':
            raise ValueError('unknown card file')
        return 'DSC_0001.JPG', b'abc'

    def pause(self):
        self.paused = True
        return {'accepted': True, 'paused': True}

    def resume(self):
        self.paused = False
        return {'accepted': True, 'paused': False}

    def restart(self):
        return {'accepted': True, 'restarted': True, 'pending': True}


class HandlerExtraTests(unittest.TestCase):
    def test_frame_card_and_lifecycle_endpoints(self):
        from http.server import ThreadingHTTPServer
        from urllib.request import Request, urlopen
        import threading
        fake = FakeWebSession()
        with patch.object(gui_server, 'S', fake), patch.object(gui_server, 'SESSION_TOKEN', 'test-token'):
            server = ThreadingHTTPServer(('127.0.0.1', 0), gui_server.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = 'http://127.0.0.1:%d' % server.server_address[1]
            try:
                with urlopen(base + '/api/frame?view=lcd&download=1') as response:
                    self.assertEqual(response.headers['Content-Type'], 'image/png')
                    self.assertIn('attachment', response.headers['Content-Disposition'])
                    self.assertEqual(response.read(), b'PNGDATA')
                with urlopen(base + '/api/sd/list?target=microsd') as response:
                    payload = json.loads(response.read())
                    self.assertEqual(payload['target'], 'microsd')
                    self.assertEqual(payload['files'][0]['path'], 'DCIM/DSC_0001.JPG')
                with urlopen(base + '/api/sd/file/DCIM/DSC_0001.JPG?target=sd') as response:
                    self.assertEqual(response.headers['Content-Type'], 'image/jpeg')
                    self.assertIn('attachment', response.headers.get('Content-Disposition', ''))
                    self.assertEqual(response.read(), b'abc')
                with urlopen(base + '/api/sd/file/DCIM/DSC_0001.JPG?target=sd&inline=1') as response:
                    self.assertEqual(response.headers['Content-Type'], 'image/jpeg')
                    self.assertNotIn('Content-Disposition', response.headers)
                    self.assertEqual(response.read(), b'abc')
                request = Request(base + '/api/vm/pause', data=b'', method='POST',
                                  headers={'X-Zf-Token': 'test-token'})
                with urlopen(request) as response:
                    self.assertEqual(json.loads(response.read()), {'accepted': True, 'paused': True})
                self.assertTrue(fake.paused)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
