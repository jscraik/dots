import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('check_source', ROOT / 'scripts/check-source.py')
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class HomeCopyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ('codex/instructions', 'codex/model-catalogs', 'codex/rules', 'codex/templates/rules', 'home/dot_codex', 'home/.chezmoitemplates'):
            shutil.copytree(ROOT / name, self.root / name)
        for name in ('codex/AGENTS.md', 'codex/config.toml'):
            shutil.copy(ROOT / name, self.root / name)
        for name, path in (('ROOT', self.root), ('TEMPLATES', self.root / 'codex/templates')):
            patch = mock.patch.object(MODULE, name, path)
            patch.start()
            self.addCleanup(patch.stop)

    def assert_drift(self, name):
        with self.assertRaisesRegex(SystemExit, 'Codex copies differ: .*' + name):
            MODULE.check_home_copies()

    def test_reviewed_copies_match(self):
        MODULE.check_home_copies()

    def test_edit_to_one_copy_is_rejected(self):
        for name in ('codex/AGENTS.md', 'home/dot_codex/instructions/tooling.md',
                     'home/dot_codex/rules/default.rules.tmpl',
                     'codex/rules/workflow-guardrails.md', 'home/dot_codex/rules/workflow-guardrails.md'):
            with self.subTest(name=name):
                path = self.root / name
                before = path.read_bytes()
                path.write_bytes(before + b'changed')
                self.assert_drift(path.name)
                path.write_bytes(before)

    def test_file_missing_from_either_copy_is_rejected(self):
        (self.root / 'codex/instructions/new.md').write_text('new')
        self.assert_drift('new.md')
        (self.root / 'codex/instructions/new.md').rename(self.root / 'home/dot_codex/instructions/new.md')
        self.assert_drift('new.md')

    def test_extra_or_missing_rule_is_rejected(self):
        extra = self.root / 'home/dot_codex/rules/additional.rules'
        extra.write_text('extra')
        self.assert_drift('additional.rules')
        extra.unlink()
        (self.root / 'home/dot_codex/rules/guard.rules').unlink()
        self.assert_drift('guard.rules')

    def test_unreviewed_setting_difference_is_rejected(self):
        path = self.root / MODULE.HOME_CONFIG
        text = path.read_text()
        for changed in (text + '\n[extra]\nkey = 1\n', text + '\n[empty]\n',
                        text.replace('enabled = false', 'enabled = true', 1),
                        text.replace('enabled = false', 'enabled = 0', 1)):
            with self.subTest():
                path.write_text(changed)
                self.assert_drift('codex-config.toml')


if __name__ == '__main__':
    unittest.main()
