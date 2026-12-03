"""Wave 6 W31: verify's text and `--markdown` output in plain words: no "(s)" plurals, and a long commit subject is
cut at a word boundary and ends with "…", not mid-word."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from test_verify import Repo  # noqa: E402
from nightlane import verify  # noqa: E402

LONG = ('feat: U1 the report and verify say what is true in plain words for a first-time user '
        'reading them, without internal terms')


class Plurals(Repo):
    def counted(self, n):
        """An audit with n of every counted thing: alt-notation shas, verify commands run, ticks dated by unit line."""
        shas = [self.commit(f'U{i} work', {f'f{i}.txt': f'{i}\n'}) for i in range(1, n + 1)]
        self.set_goal(''.join(f'- [x] U{i} a. commit {s[:7]}\n' for i, s in enumerate(shas, 1)))
        res = self.audit()
        res['summary'].update(verify_ran=n, unit_age=True, unit_dated=n)
        return res

    def test_one_of_each(self):
        res = self.counted(1)
        for out in (verify.render(res), verify.render_markdown(res)):
            self.assertNotIn('(s)', out)
        md = verify.render_markdown(res)
        self.assertIn('1 sha read from another notation', md)
        self.assertIn('1 `verify:` command run', md)
        self.assertIn('1 tick checked against the commit that added its unit line', md)
        txt = verify.render(res)
        self.assertIn('1 sha read from another notation', txt)
        self.assertIn('1 verify command run', txt)
        self.assertIn('1 tick dated by its unit line', txt)

    def test_two_of_each(self):
        res = self.counted(2)
        for out in (verify.render(res), verify.render_markdown(res)):
            self.assertNotIn('(s)', out)
        md = verify.render_markdown(res)
        self.assertIn('2 shas read from another notation', md)
        self.assertIn('2 `verify:` commands run', md)
        self.assertIn('2 ticks checked against', md)
        txt = verify.render(res)
        self.assertIn('2 shas read from another notation', txt)
        self.assertIn('2 verify commands run', txt)
        self.assertIn('2 ticks dated by', txt)


class LongSubject(Repo):
    def test_cut_at_a_word_boundary(self):
        c = self.commit(LONG, {'a.txt': '1\n'})
        self.set_goal(f'- [x] U1 a. done: {c[:7]}\n')
        res = self.audit()
        line = next(l for l in verify.render(res).splitlines() if 'VERIFIED' in l and 'U1' in l)
        cell = next(l for l in verify.render_markdown(res).splitlines() if l.startswith('| :white_check_mark: | U1'))
        for out, n in ((line, 70), (cell, 60)):
            subject = out.split(c[:7], 1)[1].split('`', 1)[-1].split(' |')[0].strip()
            self.assertTrue(subject.endswith('…'), subject)
            self.assertLessEqual(len(subject), n)
            words = subject[:-1].split()
            self.assertTrue(LONG.startswith(' '.join(words) + ' '), subject)  # whole words only

    def test_short_subject_unchanged(self):
        self.assertEqual(verify.clip('feat: U1 done', 70), 'feat: U1 done')
        self.assertEqual(verify.clip('x' * 70, 70), 'x' * 70)

    def test_clip_rules(self):
        self.assertEqual(verify.clip('one two three', 9), 'one two…')
        self.assertEqual(verify.clip('abcdefghijk', 6), 'abcde…')  # one long word: cut it, still with "…"
        self.assertEqual(verify.clip('fix: a, b c', 8), 'fix: a…')


if __name__ == '__main__':
    unittest.main()
