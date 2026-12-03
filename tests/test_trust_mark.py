"""Wave 6 trust U1: `trust.mark_trusted` tells Claude Code a folder is trusted, touching nothing else.

Every test uses a temp HOME and CLAUDE_CONFIG_DIR; the real ~/.claude.json is never read or written.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, shutil, stat, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from nightlane import trust  # noqa: E402


class Mark(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home'); os.makedirs(self.home)
        self.cfg = os.path.join(self.tmp, 'cfg'); os.makedirs(self.cfg)
        self.repo = os.path.join(self.tmp, 'code', 'repo-wave6'); os.makedirs(self.repo)
        p = mock.patch.dict(os.environ, HOME=self.home, CLAUDE_CONFIG_DIR=self.cfg)
        p.start(); self.addCleanup(p.stop)
        self.file = os.path.join(self.cfg, '.claude.json')
        self.bak = self.file + '.nightlane-bak'

    def write(self, data):
        with open(self.file, 'w', encoding='utf-8') as f:
            json.dump(data, f)

    def read(self):
        with open(self.file, encoding='utf-8') as f:
            return json.load(f)

    def raw(self):
        with open(self.file, 'rb') as f:
            return f.read()

    def test_sets_the_key_and_keeps_everything_else(self):
        other = os.path.join(self.tmp, 'other')
        before = {'numStartups': 7, 'userID': 'abc', 'oauthAccount': {'x': [1, 2, {'y': None}]}, 'name': 'çğü',
                  'projects': {other: {'hasTrustDialogAccepted': False, 'allowedTools': ['Bash'], 'mcpServers': {}},
                               self.repo: {'allowedTools': ['Read'], 'lastCost': 1.5}}}
        self.write(before)
        changed, msg = trust.mark_trusted(self.repo)
        self.assertTrue(changed, msg)
        after = self.read()
        self.assertIs(after['projects'][self.repo]['hasTrustDialogAccepted'], True)
        expected = json.loads(json.dumps(before))
        expected['projects'][self.repo]['hasTrustDialogAccepted'] = True
        self.assertEqual(after, expected)
        self.assertTrue(trust.trusted(self.repo))

    def test_creates_the_project_entry_when_missing(self):
        self.write({'numStartups': 1, 'projects': {}})
        changed, _ = trust.mark_trusted(self.repo)
        self.assertTrue(changed)
        self.assertEqual(self.read()['projects'], {self.repo: {'hasTrustDialogAccepted': True}})

    def test_creates_projects_when_the_file_has_none(self):
        self.write({'numStartups': 1})
        self.assertTrue(trust.mark_trusted(self.repo)[0])
        self.assertEqual(self.read(), {'numStartups': 1, 'projects': {self.repo: {'hasTrustDialogAccepted': True}}})

    def test_uses_the_real_path_of_a_symlink(self):
        link = os.path.join(self.tmp, 'link')
        os.symlink(self.repo, link)
        self.write({'projects': {}})
        self.assertTrue(trust.mark_trusted(link)[0])
        self.assertEqual(list(self.read()['projects']), [self.repo])

    def test_backup_holds_the_old_bytes(self):
        self.write({'projects': {}, 'keep': 1})
        old = self.raw()
        trust.mark_trusted(self.repo)
        with open(self.bak, 'rb') as f:
            self.assertEqual(f.read(), old)

    def test_keeps_the_file_mode_and_leaves_no_temp_files(self):
        self.write({'projects': {}})
        os.chmod(self.file, 0o600)
        trust.mark_trusted(self.repo)
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(self.cfg)), ['.claude.json', '.claude.json.nightlane-bak'])

    def test_missing_file_changes_nothing(self):
        changed, msg = trust.mark_trusted(self.repo)
        self.assertFalse(changed)
        self.assertIn(self.file, msg)
        self.assertEqual(os.listdir(self.cfg), [])

    def test_broken_json_changes_nothing(self):
        for body in (b'{not json', b'[1, 2]', b'{"projects": [1]}'):
            with open(self.file, 'wb') as f:
                f.write(body)
            changed, msg = trust.mark_trusted(self.repo)
            self.assertFalse(changed, body)
            self.assertTrue(msg)
            self.assertEqual(self.raw(), body)
            self.assertFalse(os.path.exists(self.bak))

    def test_a_non_object_project_entry_is_left_alone(self):
        self.write({'projects': {self.repo: 'odd'}})
        old = self.raw()
        changed, _ = trust.mark_trusted(self.repo)
        self.assertFalse(changed)
        self.assertEqual(self.raw(), old)

    def test_second_call_changes_nothing(self):
        self.write({'projects': {}})
        self.assertTrue(trust.mark_trusted(self.repo)[0])
        after_first = self.raw()
        os.remove(self.bak)
        changed, msg = trust.mark_trusted(self.repo)
        self.assertFalse(changed)
        self.assertIn('already', msg)
        self.assertEqual(self.raw(), after_first)
        self.assertFalse(os.path.exists(self.bak))

    def test_a_trusted_parent_means_no_write(self):
        self.write({'projects': {os.path.join(self.tmp, 'code'): {'hasTrustDialogAccepted': True}}})
        old = self.raw()
        changed, msg = trust.mark_trusted(self.repo)
        self.assertFalse(changed)
        self.assertIn('already', msg)
        self.assertEqual(self.raw(), old)
        self.assertFalse(os.path.exists(self.bak))

    def test_explicit_env_picks_the_file(self):
        other = os.path.join(self.tmp, 'cfg2'); os.makedirs(other)
        with open(os.path.join(other, '.claude.json'), 'w') as f:
            json.dump({'projects': {}}, f)
        self.write({'projects': {}})
        self.assertTrue(trust.mark_trusted(self.repo, {'CLAUDE_CONFIG_DIR': other})[0])
        self.assertEqual(self.read(), {'projects': {}})
        self.assertTrue(trust.trusted(self.repo, {'CLAUDE_CONFIG_DIR': other}))

    def test_write_failure_leaves_the_old_file(self):
        self.write({'projects': {}})
        old = self.raw()
        with mock.patch.object(trust.os, 'replace', side_effect=OSError('disk full')):
            changed, msg = trust.mark_trusted(self.repo)
        self.assertFalse(changed)
        self.assertIn('disk full', msg)
        self.assertEqual(self.raw(), old)
        self.assertEqual(sorted(os.listdir(self.cfg)), ['.claude.json', '.claude.json.nightlane-bak'])


if __name__ == '__main__':
    unittest.main()
