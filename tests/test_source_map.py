"""Tests for the T18 source-map generator prototype (tmp only)."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools' / 'source_map.py'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


def make_git_repo(path, files):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(['git', '-C', str(path), 'init', '-q'], check=True)
    subprocess.run(['git', '-C', str(path), 'config', 'user.email', 'test@example.invalid'], check=True)
    subprocess.run(['git', '-C', str(path), 'config', 'user.name', 'Test'], check=True)
    for rel, data in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    subprocess.run(['git', '-C', str(path), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(path), 'commit', '-qm', 'init'], check=True)
    return git(path, 'rev-parse', 'HEAD')


class SourceMapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.upstream = self.root / 'upstream'
        self.donor = self.root / 'donor'
        self.repo = self.root / 'repo'
        make_git_repo(self.upstream, {
            'hw/arm/up_mod.c': b'line1\nline2\n',
            'hw/arm/up_same.c': b'same\n',
        })
        self.donor_head = make_git_repo(self.donor, {
            'hw/arm/donor_same.c': b'donor exact\n',
            'hw/arm/donor_mod.c': b'donor original\n',
        })
        overlay = {
            'hw/arm/up_mod.c': b'line1\nLINE2\nline3\n',
            'hw/arm/up_same.c': b'same\n',
            'hw/arm/donor_same.c': b'donor exact\n',
            'hw/arm/donor_mod.c': b'local modified\n',
            'hw/arm/unknown_new.c': b'unknown content\n',
        }
        for rel, data in overlay.items():
            target = self.repo / 'qemu' / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        manifest = {
            'upstream': 'https://example.invalid/qemu.git',
            'version': '1.0-test',
            'revision': git(self.upstream, 'rev-parse', 'HEAD'),
            'files': {
                'hw/arm/up_mod.c': {'upstream_sha256': sha(b'line1\nline2\n')},
                'hw/arm/up_same.c': {'upstream_sha256': sha(b'same\n')},
                'hw/arm/donor_same.c': {},
                'hw/arm/donor_mod.c': {},
                'hw/arm/unknown_new.c': {},
            },
        }
        (self.repo / 'qemu' / 'source-manifest.json').write_text(
            json.dumps(manifest, indent=2), encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def run_tool(self, *extra, output=None):
        output = output or (self.root / 'out' / 'source-map.json')
        cmd = [sys.executable, '-B', str(TOOL), '--repo', str(self.repo), '--output', str(output), *extra]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30), output

    def test_provenance_states_and_summary(self):
        result, output = self.run_tool(
            '--upstream-git', str(self.upstream),
            '--donor', 'z63-tiny=' + str(self.donor),
            '--donor-url', 'z63-tiny=https://example.invalid/z63.git')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(output.read_text(encoding='utf-8'))
        files = report['files']
        self.assertEqual(report['upstream']['revision'], git(self.upstream, 'rev-parse', 'HEAD'))
        self.assertEqual(report['donors_checked'][0]['name'], 'z63-tiny')
        self.assertEqual(report['donors_checked'][0]['repo'], 'https://example.invalid/z63.git')
        self.assertEqual(report['donors_checked'][0]['revision'], self.donor_head)
        up_mod = files['hw/arm/up_mod.c']
        self.assertEqual(up_mod['upstream']['state'], 'modified')
        self.assertTrue(up_mod['upstream']['base_blob_verified'])
        self.assertEqual(up_mod['origin'], 'undetermined')
        self.assertIn('origin undetermined', up_mod['note'])
        self.assertEqual(up_mod['upstream']['diff']['insertions'], 2)
        self.assertEqual(up_mod['upstream']['diff']['deletions'], 1)
        up_same = files['hw/arm/up_same.c']
        self.assertEqual(up_same['upstream']['state'], 'identical')
        self.assertEqual(up_same['origin'], 'undetermined')
        donor_same = files['hw/arm/donor_same.c']
        self.assertEqual(donor_same['donor_matches']['z63-tiny']['match'], 'identical')
        self.assertEqual(donor_same['origin'], 'undetermined')
        self.assertIn('origin undetermined', donor_same['note'])
        donor_mod = files['hw/arm/donor_mod.c']
        self.assertEqual(donor_mod['donor_matches']['z63-tiny']['match'], 'modified')
        self.assertEqual(donor_mod['origin'], 'undetermined')
        self.assertIn('content differs', donor_mod['note'])
        unknown = files['hw/arm/unknown_new.c']
        self.assertEqual(unknown['donor_matches']['z63-tiny']['match'], 'absent')
        self.assertEqual(unknown['origin'], 'undetermined')
        self.assertIn('not present', unknown['note'])
        summary = report['summary']
        self.assertEqual(summary['total_files'], 5)
        self.assertEqual(summary['upstream']['identical'], 1)
        self.assertEqual(summary['upstream']['modified'], 1)
        self.assertEqual(summary['upstream']['new'], 3)
        self.assertEqual(summary['upstream']['base_blob_verified'], 2)
        self.assertEqual(summary['donor_matches']['z63-tiny'], {'identical': 1, 'modified': 1, 'absent': 3})
        self.assertEqual(summary['origins'], {'undetermined': 5})
        self.assertIn('origin_policy', report)
        text = output.read_text(encoding='utf-8')
        self.assertNotIn(str(self.root), text)
        self.assertNotIn('/home/', text)
        self.assertTrue(any(x['commit'] == 'unknown' for x in report['documented_attributions']))
        attrs = report['documented_attributions']
        self.assertTrue(any(x['attribution_kind'] == 'documented_file_adaptation' and
                            x['file_level_mapping'] is True for x in attrs))
        self.assertTrue(any(x['attribution_kind'] == 'design_reference' and
                            x['file_level_mapping'] is False and
                            any('gui_server.py' in f for f in x['files']) for x in attrs))

    def test_without_upstream_git_marks_unverified(self):
        result, output = self.run_tool()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(output.read_text(encoding='utf-8'))
        up_mod = report['files']['hw/arm/up_mod.c']
        self.assertEqual(up_mod['upstream']['state'], 'modified')
        self.assertFalse(up_mod['upstream']['base_blob_verified'])
        self.assertNotIn('diff', up_mod['upstream'])
        self.assertIn('not independently verified', up_mod['note'])
        self.assertEqual(report['summary']['upstream']['base_blob_verified'], 0)
        self.assertEqual(report['summary']['donor_matches'], {})
        self.assertEqual(report['files']['hw/arm/donor_same.c']['origin'], 'undetermined')
        self.assertEqual(report['files']['hw/arm/donor_same.c']['donor_matches'], {})

    def test_cli_errors(self):
        missing = self.root / 'missing'
        cmd = [sys.executable, '-B', str(TOOL), '--repo', str(missing),
               '--output', str(self.root / 'x.json')]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        bad = subprocess.run([sys.executable, '-B', str(TOOL), '--repo', str(self.repo),
                              '--donor', 'badspec', '--output', str(self.root / 'x.json')],
                             capture_output=True, text=True, timeout=30)
        self.assertNotEqual(bad.returncode, 0)
        (self.repo / 'qemu' / 'hw' / 'arm' / 'up_same.c').unlink()
        result, _ = self.run_tool()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing overlay file', result.stderr)

    def test_safety_gate(self):
        source = TOOL.read_text(encoding='utf-8')
        for forbidden in ('qemu-system', 'urllib', 'socket', 'requests', 'idasql',
                          'nikon-z63', 'nikon-zf'):
            self.assertNotIn(forbidden, source, forbidden)
        self.assertEqual(re.findall(r'0[xX][0-9a-fA-F]{5,}', source), [])
        self.assertIn("'git'", source)
        self.assertIn('origin undetermined', source)
        self.assertIn('origin_policy', source)
        self.assertIn('commit', source)
        self.assertIn('documented_attributions', source)
        self.assertIn('documented_file_adaptation', source)
        self.assertIn('design_reference', source)


if __name__ == '__main__':
    unittest.main()
