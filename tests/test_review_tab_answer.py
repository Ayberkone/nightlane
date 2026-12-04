"""Why a tab reviewer's answer was read as off-format, seen twice on 3 Dec in a real lane's transcripts.

1. The reviewer answered with a proper `FINDING: must-fix` line and `NIGHTLANE: DONE`, but the Stop hook blocked the
   ending because the progress file was not updated this cycle. The review prompt tells the reviewer not to edit
   files, so it answered again in prose ("I haven't written to the PROGRESS file …") and that second reply was the one
   read: off-format. A review cycle is not asked for a progress entry.
2. The review prompt was taken for stalled and a RESUME prompt was typed into the tab. The lane agent worked a normal
   cycle, and its ending ("U5 done … NIGHTLANE: DONE") was read as the review answer, because `review_pending` was
   still set. A RESUME prompt now cancels the pending review round; the review is scheduled again after that cycle.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, sys, time, unittest  # noqa: E401
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane import core, rules  # noqa: E402
import test_review_fresh_round as u4  # noqa: E402  (the module, not its TestCases: they would run here too)

MUST = 'FINDING: must-fix | app.py:1 | x is never checked | a bad x crashes the run'


class Tab(unittest.TestCase):
    """A tab lane: what nightlane types (spawn_next_cycle, faked) and what the Stop hook reads."""

    def setUp(self):
        u4.Tab.setUp(self)
        u4.write(self.goal, '# g\n\n- [ ] U1 first\n- [ ] U2 Review: self-review the whole diff after:U1\n')

    def stop(self, text, sid):
        st = core.load(self.s)
        st['cycle_started'] = time.time() - 30
        core.save(st, self.s)
        out = io.StringIO()
        with mock.patch.object(core, 'spawn_next_cycle') as spawn, mock.patch.object(core, 'finish') as fin, \
                redirect_stdout(out):
            core.hook_stop({'last_assistant_message': text, 'session_id': sid, 'cwd': self.repo})
        return spawn, fin, out.getvalue()

    def prompt(self, text):
        out = io.StringIO()
        with redirect_stdout(out):
            core.hook_prompt({'prompt': text})
        return out.getvalue()

    def to_review(self):
        """U1 done and ticked → the Stop schedules review round 1 (/clear + the review prompt)."""
        u4.write(os.path.join(self.repo, 'app.py'), 'x = 9\n')
        u4.git(self.repo, 'commit', '-qam', 'feat: U1 change')
        sha = u4.git(self.repo, 'rev-parse', '--short=7', 'HEAD')
        u4.write(self.goal, u4.read(self.goal).replace('- [ ] U1 first', f'- [x] U1 first done: {sha}'))
        with open(self.progress, 'a') as f:
            f.write('\n### cycle 1 — U1\nResult: x\n**Next:** none\n')
        with mock.patch.object(rules, 'check_cycle', return_value=[]):
            spawn, fin, _ = self.stop('U1 done\nNIGHTLANE: DONE', 'sess-1')
        p = spawn.call_args[0][2]
        self.assertTrue(p.startswith('NIGHTLANE REVIEW round 1/2'), p[:80])
        self.assertIn('Do NOT edit files', p)
        return p

    def old_progress(self):
        t = time.time() - 3600  # not written this cycle
        os.utime(self.progress, (t, t))

    def review_events(self):
        return [json.loads(x)['detail'] for x in
                u4.read(os.path.join(self.state, f'{self.s}.events.jsonl')).splitlines()
                if json.loads(x)['kind'] == 'review']

    def test_the_review_answer_is_read_even_though_the_progress_file_was_not_touched(self):
        p = self.to_review()
        self.prompt('  <pasted_content id="ab12"> ' + p + ' </pasted_content id="ab12">')  # how a tab receives it
        self.old_progress()
        with mock.patch.object(rules, 'check_cycle', return_value=[]):
            spawn, fin, out = self.stop(f'{MUST}\n\nNIGHTLANE: DONE', 'sess-2')
        self.assertNotIn('"block"', out)  # before: "the progress file … was not updated this cycle"
        self.assertNotIn('progress file', out)
        fin.assert_not_called()
        spawn.assert_called_once()
        self.assertEqual(len(spawn.call_args[0]), 2)  # the normal resume prompt: work on R1
        self.assertIn('- [ ] R1 Review finding: x is never checked (app.py:1)', u4.read(self.goal))
        st = core.load(self.s)
        self.assertEqual([(r['round'], r['readable']) for r in st['review']['rounds']], [(1, True)])

    def test_a_work_cycle_still_needs_its_progress_entry(self):
        with open(self.progress, 'a') as f:
            f.write('x\n')
        self.old_progress()
        spawn, fin, out = self.stop('did some work\nNIGHTLANE: CONTINUE', 'sess-1')
        self.assertIn('"block"', out)
        self.assertIn('was not updated this cycle', out)
        spawn.assert_not_called()

    def test_a_resume_typed_instead_of_the_review_prompt_is_not_read_as_the_review(self):
        self.to_review()
        st = core.load(self.s)
        st['status'] = 'stalled'  # the review prompt was taken for stalled; the manager ran `nightlane resume`
        core.save(st, self.s)
        self.prompt(f'NIGHTLANE RESUME cycle 2/10 — goal: {self.goal} — progress: {self.progress}. Do the next unit.')
        st = core.load(self.s)
        self.assertNotIn('review_pending', st)
        self.assertIn('a RESUME prompt came instead of the review prompt', '\n'.join(self.review_events()))
        # the lane agent works a normal cycle and says DONE: that is not a review answer
        with open(self.progress, 'a') as f:
            f.write('\n### cycle 2\nResult: tidied\n**Next:** none\n')
        with mock.patch.object(rules, 'check_cycle', return_value=[]):
            spawn, fin, _ = self.stop('Tidied the tests. Nothing else to do.\nNIGHTLANE: DONE', 'sess-3')
        fin.assert_not_called()
        st = core.load(self.s)
        self.assertEqual(st['review']['rounds'], [])  # no round was used up by the worker's text
        spawn.assert_called_once()
        p = spawn.call_args[0][2]
        self.assertTrue(p.startswith('NIGHTLANE REVIEW round 1/2'), p[:80])  # the review is asked for again
        self.assertEqual(st['review_pending'], 1)
        # and its real answer is read
        self.prompt(p)
        spawn, fin, _ = self.stop('REVIEW: CLEAN\nNIGHTLANE: DONE', 'sess-4')
        fin.assert_called_once()
        self.assertRegex(u4.read(self.goal), r'(?m)^- \[x\] U2 Review: .* done: [0-9a-f]{7}$')

    def test_the_review_prompt_itself_keeps_the_round_pending(self):
        p = self.to_review()
        self.prompt(p)
        self.assertEqual(core.load(self.s)['review_pending'], 1)


if __name__ == '__main__':
    unittest.main()
