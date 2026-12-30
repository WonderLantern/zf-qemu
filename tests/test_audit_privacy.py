"""Privacy audit checks against temporary Git repositories and the current tree."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_audit():
    spec = importlib.util.spec_from_file_location('audit_privacy', ROOT / 'tools' / 'audit_privacy.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(root, *arguments):
    environment = dict(os.environ, GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.invalid',
                       GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.invalid')
    return subprocess.run(['git', *arguments], cwd=root, check=True, capture_output=True, text=True,
                          env=environment)


class TemporaryRepositoryTests(unittest.TestCase):
    def test_working_tree_and_history_findings_never_echo_the_secret(self):
        module = load_audit()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            git(root, 'init', '-q')
            (root / 'README.md').write_text('clean tree\n')
            git(root, 'add', 'README.md')
            git(root, 'commit', '-q', '-m', 'clean')
            self.assertEqual(module.audit(root)[2], [])
            secret = 'ghp_' + 'a' * 30
            (root / 'leak.txt').write_text('token: ' + secret + '\n')
            (root / 'trace.log').write_text('ordinary text\n')
            git(root, 'add', 'leak.txt', 'trace.log')
            git(root, 'commit', '-q', '-m', 'leak')
            checked, objects, failures = module.audit(root)
            self.assertEqual(checked, 3)
            self.assertEqual(objects, 0)
            categories = [category for _path, category, _line in failures]
            self.assertIn('credential token', categories)
            self.assertIn('private input/output filename', categories)
            self.assertNotIn(secret, repr(failures))
            git(root, 'rm', '-q', 'leak.txt', 'trace.log')
            git(root, 'commit', '-q', '-m', 'remove')
            self.assertEqual(module.audit(root)[2], [])
            checked_history, objects_history, historical = module.audit(root, history=True)
            self.assertEqual(checked_history, 1)
            self.assertGreater(objects_history, 0)
            self.assertTrue(any(category == 'credential token' for _p, category, _l in historical))
            self.assertTrue(any(category == 'private input/output filename' for _p, category, _l in historical))
            self.assertNotIn(secret, repr(historical))

    def test_non_git_directory_fails_loudly(self):
        module = load_audit()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(subprocess.CalledProcessError):
                module.audit(Path(directory))


class RepositoryAuditTests(unittest.TestCase):
    def test_current_tree_is_clean(self):
        if not (ROOT / '.git').exists():
            self.skipTest('not a Git checkout')
        module = load_audit()
        checked, objects, failures = module.audit(ROOT)
        self.assertGreater(checked, 0)
        self.assertEqual(objects, 0)
        self.assertEqual(failures, [])


if __name__ == '__main__':
    unittest.main()
