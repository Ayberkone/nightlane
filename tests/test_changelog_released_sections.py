"""A released CHANGELOG section never gains an entry: new entries go under `## Unreleased`.

23 Dec: a lane wrote its entry under Unreleased next to one that the 3.7.4 cut then renamed `## v3.7.4` on the
integration branch. The land merged cleanly and kept the lane's line beside its neighbour, inside v3.7.4, so 3.7.5
found nothing under Unreleased and the change was missing from every release note. A released section may be reworded
later (3.0.0's rename, 3.1.1's wording), so the check is the entry count, not the text: never more entries than the
section had at its tag. A clone without tags (CI's shallow checkout) has nothing to compare and skips.
"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402  the sandbox first; scaled() for git's wait
import os  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import unittest  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HEAD = re.compile(r'^## (v\d+\.\d+\.\d+)\b')


def entries(text):
    """{version: number of top-level `- ` entries} of every released section of a CHANGELOG text."""
    out, cur = {}, None
    for line in text.splitlines():
        if line.startswith('## '):
            m = HEAD.match(line)
            cur = m.group(1) if m else None
            if cur:
                out[cur] = 0
        elif cur and line.startswith('- '):
            out[cur] += 1
    return out


def git(*args):
    return subprocess.run(['git', '-C', ROOT, *args], capture_output=True, text=True, timeout=_fsutil.scaled(60))


class ReleasedSectionsGainNoEntry(unittest.TestCase):
    def test_entries_counts_top_level_entries_per_released_section(self):
        text = ('# Changelog\n\n## Unreleased\n\n- new\n\n## v1.2.0 — 2026-01-02\n\n- a\n  - sub\n- b\n\n'
                '## v1.1.0 — 2026-01-01\n\n- c\n')
        self.assertEqual(entries(text), {'v1.2.0': 2, 'v1.1.0': 1})

    def test_no_released_section_has_more_entries_than_at_its_tag(self):
        r = git('tag', '-l', 'v*')
        tags = set(r.stdout.split()) if r.returncode == 0 else set()
        if not tags:
            self.skipTest('no release tags in this clone')
        with open(os.path.join(ROOT, 'CHANGELOG.md'), encoding='utf-8') as f:
            here = entries(f.read())
        grown = []
        for version, n in here.items():
            if version not in tags:
                continue  # the candidate of a release in progress, or a clone without that tag
            then = git('show', f'{version}:CHANGELOG.md')
            if then.returncode != 0:
                continue
            was = entries(then.stdout).get(version)
            if was is not None and n > was:
                grown.append(f'{version}: {n} entries, {was} at its tag')
        self.assertEqual(grown, [], 'a released section gained an entry (a land put it beside a line the release '
                                    'cut renamed?): move the new entry under ## Unreleased')


if __name__ == '__main__':
    unittest.main()
