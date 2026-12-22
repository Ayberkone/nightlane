"""The tests themselves stay clean — no file opened without being closed (the ~2,200 ResourceWarnings
U12 found), CI keeps it that way, and the u7 backoff test leaves the supervisor module globals as it found them."""
import ast, glob, os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _rj, _w, _wj  # noqa: E402


def leaks(src):
    """→ [(line, snippet)] for open(...) whose file object is never bound or closed:
    open(p).read()/.write()/.readlines(), json.load(open(p)), json.dump(x, open(p, 'w')), `for x in open(p)`."""
    out = []

    def is_open(n):
        return isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'open'

    for n in ast.walk(ast.parse(src)):
        hit = None
        if isinstance(n, ast.Attribute) and is_open(n.value) and n.attr in ('read', 'write', 'readlines', 'readline'):
            hit = n
        elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ('load', 'dump')
              and any(is_open(a) for a in n.args)):
            hit = n
        elif isinstance(n, (ast.For, ast.comprehension)) and is_open(n.iter):
            hit = n.iter
        if hit is not None:
            out.append((hit.lineno, ast.get_source_segment(src, hit)))
    return out


class NoUnclosedFiles(unittest.TestCase):
    def test_detector_catches_each_pattern_and_spares_with_blocks(self):
        bad = ("open(p).read()\nopen(p, 'w').write(s)\njson.load(open(p))\njson.dump(d, open(p, 'w'))\n"
               "for x in open(p): pass\n[l for l in open(p)]\nplistlib.load(open(p, 'rb'))\n")
        self.assertEqual(sorted(ln for ln, _ in leaks(bad)), [1, 2, 3, 4, 5, 6, 7])
        good = "with open(p) as f:\n    f.read()\njson.load(f)\nS = '''open(p).read()'''\n"
        self.assertEqual(leaks(good), [])

    def test_no_test_file_leaks_a_file_object(self):
        found = []
        for p in sorted(glob.glob(os.path.join(HERE, '*.py'))):
            found += [f'{os.path.basename(p)}:{ln}: {seg}' for ln, seg in leaks(_r(p))]
        self.assertEqual(found, [], 'use `with open(...)` or tests/_fsutil.py:\n' + '\n'.join(found))

    def test_fsutil_round_trips(self):
        d = tempfile.mkdtemp(); p = os.path.join(d, 'x')
        self.assertEqual(_w(p, 'a'), 1); _w(p, 'b\n', 'a')
        self.assertEqual(_r(p), 'ab\n')
        _wj(p, {'k': [1]}, indent=1)
        self.assertEqual(_rj(p), {'k': [1]})
        self.assertIn('\n', _r(p))


class CiKeepsItClean(unittest.TestCase):
    def test_ci_runs_with_resourcewarning_as_error_and_greps_the_log(self):
        ci = _r(os.path.join(ROOT, '.github', 'workflows', 'ci.yml'))
        self.assertIn("-W error::ResourceWarning -m unittest discover -s tests -p 'test_*.py'", ci)
        self.assertIn('grep -n ResourceWarning test.log', ci)
        self.assertIn('set -o pipefail', ci)


if __name__ == '__main__':
    unittest.main()
