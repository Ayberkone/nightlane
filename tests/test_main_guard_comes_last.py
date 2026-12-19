"""A test module's `if __name__ == '__main__': unittest.main()` is its last statement.

A TestCase defined below the guard runs under `python3 -m unittest`, but never in a direct
`python3 tests/test_x.py` run: unittest.main() has already run and exited before Python reaches it.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import ast  # noqa: E402
import glob  # noqa: E402
import os  # noqa: E402
import unittest  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def _is_main_guard(node):
    return (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name) and node.test.left.id == '__name__'
            and any(isinstance(c, ast.Constant) and c.value == '__main__' for c in node.test.comparators))


def late_statements(src):
    """Line numbers of the top-level statements that come after the first `__main__` guard."""
    body = ast.parse(src).body
    for i, node in enumerate(body):
        if _is_main_guard(node):
            return [n.lineno for n in body[i + 1:]]
    return []


class MainGuardComesLast(unittest.TestCase):

    def test_the_check_sees_a_class_after_the_guard(self):
        src = ("import unittest\n\nclass A(unittest.TestCase):\n    pass\n\n"
               "if __name__ == '__main__':\n    unittest.main()\n\n\nclass B(unittest.TestCase):\n    pass\n")
        self.assertEqual(late_statements(src), [10])
        self.assertEqual(late_statements(src.split('\n\n\nclass B')[0] + '\n'), [])

    def test_every_test_module_ends_with_its_guard(self):
        late = {}
        for path in sorted(glob.glob(os.path.join(HERE, 'test_*.py'))):
            with open(path, encoding='utf-8') as f:
                lines = late_statements(f.read())
            if lines:
                late[os.path.basename(path)] = lines
        self.assertEqual(late, {}, 'move these statements above the `__main__` guard (line numbers)')


if __name__ == '__main__':
    unittest.main()
