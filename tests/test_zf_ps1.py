"""Static checks and PowerShell smoke tests for the Windows wrapper script."""
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'zf.ps1'


def load_scanner():
    spec = importlib.util.spec_from_file_location('release_scan', ROOT / 'tests' / 'check_release_tree.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ZfPs1Tests(unittest.TestCase):
    def test_script_is_lf_and_has_no_private_path(self):
        data = SCRIPT.read_bytes()
        self.assertNotIn(b'\r\n', data)
        text = data.decode('utf-8')
        self.assertIn('$PSScriptRoot', text)
        self.assertNotRegex(text, r'(?i)\b[a-z]:\\(?:users|nikon-firmware|codexscratch)\\')
        self.assertNotRegex(text, r'/mnt/[a-z]/')
        self.assertNotRegex(text, r'/home/[a-z]')

    def test_actions_match_usage_and_cli_flags(self):
        text = SCRIPT.read_text(encoding='utf-8')
        validate = re.search(r'ValidateSet\(([^)]*)\)', text)
        self.assertIsNotNone(validate)
        actions = re.findall(r"'([a-z]+)'", validate.group(1))
        self.assertEqual(actions, ['build', 'verify', 'plan', 'run', 'web', 'demo', 'help'])
        for action in actions:
            self.assertIn('.\\zf.ps1 ' + action, text)
        for flag in ('--config', '--check-only', '--dry-run', '--port', '--jobs', '--qemu'):
            self.assertIn(flag, text)
        self.assertIn('--cd', text)
        for name in ('ZF_QEMU_CONFIG', '.local\\config.json', 'config.local.json'):
            self.assertIn(name, text)

    def test_release_scanner_allows_the_wrapper(self):
        scanner = load_scanner()
        self.assertIn('zf.ps1', scanner.TOP_LEVEL)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'README.md').write_text('Use local inputs.')
            (root / 'zf.ps1').write_bytes(SCRIPT.read_bytes())
            self.assertEqual(scanner.scan(root), [])

    @unittest.skipUnless(shutil.which('pwsh'), 'PowerShell 7 is not installed')
    def test_help_runs(self):
        result = subprocess.run(
            [shutil.which('pwsh'), '-NoProfile', '-File', str(SCRIPT), 'help'],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Nikon Zf C3.01 QEMU', result.stdout)

    @unittest.skipUnless(os.name == 'nt' and shutil.which('pwsh') and shutil.which('wsl.exe'),
                         'requires Windows, PowerShell 7 and WSL')
    def test_dry_run_prints_command_without_running_it(self):
        result = subprocess.run(
            [shutil.which('pwsh'), '-NoProfile', '-File', str(SCRIPT), 'plan',
             '-Config', '/path/to/local-config.json', '-DryRun'],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('python3 -m zf_qemu run', result.stdout)
        self.assertIn('--check-only', result.stdout)
        self.assertIn('--config /path/to/local-config.json', result.stdout)

    @unittest.skipUnless(os.name == 'nt' and shutil.which('pwsh') and shutil.which('wsl.exe'),
                         'requires Windows, PowerShell 7 and WSL')
    def test_verify_runs_through_wsl_with_repo_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(SCRIPT, root / 'zf.ps1')
            (root / 'tools').mkdir()
            (root / 'tools' / 'check.py').write_text('import os\nprint("CWD=" + os.getcwd())\nprint("FILE=" + os.path.abspath(__file__))\n')
            result = subprocess.run(
                [shutil.which('pwsh'), '-NoProfile', '-File', str(root / 'zf.ps1'), 'verify'],
                cwd=root, capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('CWD=/mnt/', result.stdout)
            self.assertIn('/tools/check.py', result.stdout)


if __name__ == '__main__':
    unittest.main()
