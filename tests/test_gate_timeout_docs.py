"""The gate's "every failure was a timeout" note reads `rules.TIMEOUT_RE`, and docs/reference/cli.md lists the lines
it counts as a timeout. On 21 Dec the suite's own `over the <N>s test time limit` line joined the regex but not the
docs list, so a reader checking why the note was added saw only four patterns. This keeps the two lists the same."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first
import re, unittest  # noqa: E402
from pathlib import Path  # noqa: E402

from nightlane import rules  # noqa: E402

CLI_MD = Path(__file__).resolve().parent.parent / "docs" / "reference" / "cli.md"


def docs_patterns(text):
    """The backticked lines in the rerun paragraph's `all timed out (…)` list, with `<N>` read as a number."""
    m = re.search(r"all timed out \(([^)]*)\)", text)
    if not m:
        return []
    return [p.replace("<N>", "60") for p in re.findall(r"`([^`]+)`", m.group(1))]


class TimeoutDocsMatchRegex(unittest.TestCase):
    def test_every_documented_pattern_is_a_timeout(self):
        pats = docs_patterns(CLI_MD.read_text(encoding="utf-8"))
        self.assertTrue(pats, "docs/reference/cli.md has no `all timed out (…)` list")
        for p in pats:
            self.assertTrue(rules.TIMEOUT_RE.search(p), f"documented but not in TIMEOUT_RE: {p!r}")

    def test_every_regex_branch_is_documented(self):
        pats = docs_patterns(CLI_MD.read_text(encoding="utf-8"))
        for branch in rules.TIMEOUT_RE.pattern.split("|"):
            self.assertTrue(any(re.search(branch, p) for p in pats),
                            f"TIMEOUT_RE branch {branch!r} is not in the docs list")

    def test_the_suite_time_limit_line_is_listed(self):
        self.assertIn("over the 60s test time limit", docs_patterns(CLI_MD.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
