"""Claude Code now wraps pasted text as `\\n\\n<pasted_content id="…">\\nNIGHTLANE SUMMARY …`, so the
prompt hook's `startswith(SUMMARY_PREFIX/RESUME_PREFIX)` missed it: no ack, no summary_at, the typer pasted the
summary again and again (one lane: 6 times, 10:22–10:42) and the tab was never closable."""
import json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w  # noqa: E402
from nightlane import core  # noqa: E402

CORE = os.path.join(ROOT, 'nightlane', 'core.py')


def wrap(text, pid='a1b2c3'):
    return f'\n\n<pasted_content id="{pid}">\n{text}\n</pasted_content>'


class PromptKind(unittest.TestCase):
    def test_plain_prefixes(self):
        self.assertEqual(core.prompt_kind('NIGHTLANE SUMMARY — done'), core.SUMMARY_PREFIX)
        self.assertEqual(core.prompt_kind('NIGHTLANE RESUME cycle 2/6'), core.RESUME_PREFIX)

    def test_pasted_wrapper_is_stripped(self):
        self.assertEqual(core.prompt_kind(wrap('NIGHTLANE SUMMARY — done')), core.SUMMARY_PREFIX)
        self.assertEqual(core.prompt_kind(wrap('NIGHTLANE RESUME cycle 2/6')), core.RESUME_PREFIX)
        self.assertEqual(core.prompt_kind('  \n<pasted_content>NIGHTLANE RESUME x'), core.RESUME_PREFIX)

    def test_owner_text_that_only_mentions_the_words_does_not_match(self):
        for p in ('why did NIGHTLANE SUMMARY arrive 6 times?', 'look at this:' + wrap('NIGHTLANE RESUME cycle 2'),
                  wrap('log line: NIGHTLANE SUMMARY'), '', '<pasted_content id="x">\nhello'):
            self.assertIsNone(core.prompt_kind(p), p)

    def test_only_one_wrapper_is_stripped(self):
        self.assertIsNone(core.prompt_kind(wrap(wrap('NIGHTLANE SUMMARY x'))))


class WrappedPromptHook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('NIGHTLANE_', 'CMUX_', 'TMUX', 'HERDR_'))}
        self.env.update(HOME=self.tmp, NIGHTLANE_STATE_DIR=self.tmp, NIGHTLANE_DASHBOARD_DIR=self.tmp,
                        NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NO_NOTIFY='1', NIGHTLANE_NO_CAFFEINATE='1', NIGHTLANE_SUP_NO_DAEMON='1',
                        CMUX_BUNDLED_CLI_PATH=os.path.join(self.tmp, 'no-cmux'), CMUX_SURFACE_ID='S1')
        self.goal = os.path.join(self.tmp, 'NIGHTLANE-x.md'); _w(self.goal, '# goal\n- [ ] U1 a\n')

    def put(self, status, **kv):
        st = {'status': status, 'goal': self.goal, 'progress': self.goal[:-3] + '-PROGRESS.md', 'cycle': 3,
              'max_cycles': 6, 'max_agents': 3, 'deadline': '2026-12-01T23:00:00', 'spawn': 'S1:3:x:1', 'ack': None, 'summary_at': None}
        st.update(kv)
        _w(os.path.join(self.tmp, 'S1.json'), json.dumps(st))

    def prompt(self, text):
        r = subprocess.run([sys.executable, CORE, 'hook-prompt'], input=json.dumps({'prompt': text}), env=self.env,
                           capture_output=True, text=True, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def state(self):
        return json.loads(_r(os.path.join(self.tmp, 'S1.json')))

    def test_wrapped_summary_sets_summary_at_and_ack(self):
        self.put('finished', finished_reason='all units ticked')
        self.prompt(wrap('NIGHTLANE SUMMARY — nightlane finished (all units ticked, 3 cycles).'))
        st = self.state()
        self.assertTrue(st.get('summary_at'))
        self.assertEqual(st.get('ack'), 'S1:3:finished')
        self.assertFalse(st.get('human_at'))

    def test_wrapped_resume_acks_and_recovers_a_stall(self):
        self.put('stalled')
        out = self.prompt(wrap('NIGHTLANE RESUME cycle 3/6 — goal: x'))
        st = self.state()
        self.assertEqual(st['status'], 'running')
        self.assertEqual(st.get('ack'), 'S1:3:running')
        self.assertIn('resume prompt reached', _r(os.path.join(self.tmp, 'S1.log')))
        self.assertIn('additionalContext', out)  # the cycle rules still ride along

    def test_owner_prompt_mentioning_the_words_is_not_a_summary(self):
        self.put('finished', finished_reason='all units ticked')
        self.prompt('why did the NIGHTLANE SUMMARY prompt arrive 6 times?')
        st = self.state()
        self.assertIsNone(st.get('summary_at'))
        self.assertIsNone(st.get('ack'))


if __name__ == '__main__':
    unittest.main()
