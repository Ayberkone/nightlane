"""wave6 U3 (W31): the demo's lines show short paths — `~/…` under HOME, only the folder name for a temp dir — and
the full path once, in a "Files are in: …" line at the end."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import demo  # noqa: E402


class ShortName(unittest.TestCase):
    def test_temp_dir_is_its_folder_name(self):
        self.assertEqual(demo.short_name('/var/folders/2t/x/T/nightlane-demo-ab12', home='/Users/me'),
                         'nightlane-demo-ab12')

    def test_under_home_is_tilde(self):
        self.assertEqual(demo.short_name('/Users/me/try/demo', home='/Users/me'), '~/try/demo')

    def test_home_prefix_must_be_a_whole_folder(self):
        self.assertEqual(demo.short_name('/Users/meg/demo', home='/Users/me'), 'demo')

    def test_trailing_slash_ignored(self):
        self.assertEqual(demo.short_name('/tmp/d/', home='/Users/me'), 'd')


class Shorten(unittest.TestCase):
    def test_replaces_the_root_in_any_line(self):
        root = '/var/folders/T/nightlane-demo-ab12'
        text = f'Progress: {root}/repo/NIGHTLANE-demo-PROGRESS.md\n(summary saved to {root}/state/x.summary.md)'
        got = demo.shorten(text, root, home='/Users/me')
        self.assertEqual(got, 'Progress: nightlane-demo-ab12/repo/NIGHTLANE-demo-PROGRESS.md\n'
                              '(summary saved to nightlane-demo-ab12/state/x.summary.md)')
        self.assertNotIn('/var/folders', got)

    def test_real_path_of_the_root_is_also_replaced(self):
        # macOS: /var is a link to /private/var, and a child process may print either
        root = '/var/folders/T/nightlane-demo-ab12'
        got = demo.shorten(f'/private{root}/repo', root, home='/Users/me',
                           real='/private' + root)
        self.assertEqual(got, 'nightlane-demo-ab12/repo')


class CommandLinesStayRunnable(unittest.TestCase):
    # W81: the report's `cd nightlane-demo-…/repo` and `git -C nightlane-demo-…/repo reset` worked from nowhere
    root = '/var/folders/T/nightlane-demo-ab12'

    def test_cd_and_git_c_lines_keep_the_full_path_for_a_temp_dir(self):
        text = (f'  How to try it:\n    cd {self.root}/repo\n'
                f'  Throw it away: git -C {self.root}/repo reset --hard f60ad47\n  files in {self.root}/state')
        got = demo.shorten(text, self.root, home='/Users/me')
        self.assertIn(f'    cd {self.root}/repo', got)
        self.assertIn(f'git -C {self.root}/repo reset', got)
        self.assertIn('  files in nightlane-demo-ab12/state', got)

    def test_real_path_on_a_command_line_is_kept_too(self):
        got = demo.shorten(f'    cd /private{self.root}/repo', self.root, home='/Users/me', real='/private' + self.root)
        self.assertEqual(got, f'    cd /private{self.root}/repo')

    def test_under_home_the_tilde_form_is_runnable_so_it_is_used(self):
        root = '/Users/me/try/demo'
        got = demo.shorten(f'    cd {root}/repo', root, home='/Users/me', real=root)
        self.assertEqual(got, '    cd ~/try/demo/repo')


if __name__ == '__main__':
    unittest.main()
