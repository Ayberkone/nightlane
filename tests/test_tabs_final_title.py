"""Finished lane tabs stayed open for hours with a stale `7/8` title.

1. Claude Code's grey suggested next prompt read as "draft in the prompt", so close_finished kept every finished
   tab: lane tabs now start with prompt suggestions off (and recover starts them the same way).
2. keep_titles stops at the finish, so the title kept the last running count: the finish renames it once."""
import json, os, shlex, sys, unittest
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  (clean NIGHTLANE_* env)
from _fsutil import _w  # noqa: E402
from nightlane import core, run  # noqa: E402
from nightlane.backends import cmux_split, cmux_tile  # noqa: E402
import test_tile_tab_titles as u4  # noqa: E402


class SuggestionsOff(unittest.TestCase):
    def test_lane_tab_starts_with_prompt_suggestions_off(self):
        a = SimpleNamespace(agent_cmd='claude', model=None, permission_mode='auto', max_cycles=20)
        orig = run.first_prompt
        run.first_prompt = lambda *x: 'go'
        try:
            cmd = run.tab_command(a, '/r/G.md', 'cmux', '/r', 'main')
        finally:
            run.first_prompt = orig
        self.assertIn('CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false', shlex.split(cmd))

    def test_recover_keeps_it(self):
        rec = core.launch_record('/r', {'CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION': 'false', 'HOME': '/h'})
        self.assertEqual(rec['env'].get('CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION'), 'false')
        self.assertNotIn('HOME', rec['env'])


class FinalTitle(u4.Titles):
    def test_finish_renames_to_the_final_count(self):
        s = self.lane()
        self.paint(s, 7, 8)
        cmux_tile.keep_titles(self.b)
        self.assertEqual(self.cm.title(s), 'mailtester-4 · 7/8')
        self.assertTrue(cmux_tile.final_title(self.b, s, 8, 8))
        self.assertEqual(self.cm.title(s), 'mailtester-4 · 8/8 done')
        for i in cmux_split.lane(s)['ids']:  # finished: keep_titles leaves the final title alone
            _w(os.path.join(self.sd, f'{i}.json'), json.dumps({'status': 'finished'}))
        self.assertEqual(cmux_tile.keep_titles(self.b), [])
        self.assertEqual(self.cm.title(s), 'mailtester-4 · 8/8 done')

    def test_no_units(self):
        s = self.lane()
        self.assertTrue(cmux_tile.final_title(self.b, s, 0, 0))
        self.assertEqual(self.cm.title(s), 'mailtester-4 · done')

    def test_other_tabs_untouched(self):
        self.fake()
        self.assertFalse(cmux_tile.final_title(self.b, 'UUID-MGR', 3, 3))
        self.assertEqual(self.cm.title('UUID-MGR'), 'manager chat')


if __name__ == '__main__':
    unittest.main()
