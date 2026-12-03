"""The CHANGELOG as tests read it, before and after a release cut.

Between releases new entries sit under `## Unreleased` and may start with an internal work id (`**W130: …`). The
release cut (RELEASING.md) renames that section to `## vX.Y.Z — date` and strips the ids, because a user can't read
them. Tests that check "this lane's CHANGELOG line exists" go through here so they hold on both sides of the cut.
"""
import re

ID_HEAD = re.compile(r'^W\d+(?:[–/]W\d+)*: ')
BARE_ID = re.compile(r'^W\d+$')


def newest(text):
    """The newest section's body: `## Unreleased`, or right after a cut the newest `## vX.Y.Z`."""
    body = text.split('\n## ', 1)[1]
    body = body.split('\n', 1)[1] if '\n' in body else ''
    return body.split('\n## ', 1)[0]


def released(text):
    """True right after a release cut: the newest section is a version, not Unreleased."""
    return not text.split('\n## ', 1)[1].startswith('Unreleased')


def has(text, needle):
    """`needle` is in the newest section; after a cut an id is gone, so `W130: finished …` looks for `Finished …`
    and a bare `W130` is not looked for."""
    section = newest(text)
    if not released(text):
        return needle in section
    if BARE_ID.match(needle):
        return True
    if ID_HEAD.match(needle):
        rest = ID_HEAD.sub('', needle)
        return rest[:1].upper() + rest[1:] in section
    return needle in section
