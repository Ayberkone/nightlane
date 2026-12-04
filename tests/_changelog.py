"""The CHANGELOG as tests read it, before and after a release cut.

Between releases new entries sit under `## Unreleased` and may start with an internal work id (`**W130: …`). The
release cut (RELEASING.md) renames that section to `## vX.Y.Z — date` and strips the ids, because a user can't read
them. Tests that check "this lane's CHANGELOG line exists" go through here so they hold on both sides of the cut.
"""
import re

ID_HEAD = re.compile(r'^W\d+(?:[–/]W\d+)*: ')
BARE_ID = re.compile(r'^W\d+$')
EMPTY_UNRELEASED = re.compile(r'\n## Unreleased\s*(?=\n## )')


def _cut(text):
    """Right after the post-release bump, `## Unreleased` is still empty: read the file as at the cut."""
    return EMPTY_UNRELEASED.sub('', text, count=1)


def newest(text):
    """The newest section's body: `## Unreleased`, or right after a cut the newest `## vX.Y.Z`."""
    text = _cut(text)
    body = text.split('\n## ', 1)[1]
    body = body.split('\n', 1)[1] if '\n' in body else ''
    return body.split('\n## ', 1)[0]


def _has_release(text):
    return re.search(r'^## v\d', text, re.M) is not None


def current(text):
    """What a lane's CHANGELOG test reads: `## Unreleased` before the first cut; once a release exists, every section
    (Unreleased and released), since a lane's lines may sit under Unreleased or in any release cut since."""
    text = _cut(text)
    if not _has_release(text):
        return newest(text)
    return text.split('\n## ', 1)[1]


def released(text):
    """True once a release has been cut: a lane's lines may then sit in a version section with their ids stripped,
    even when newer entries already fill `## Unreleased` above it."""
    return _has_release(text)


def has(text, needle):
    """`needle` is in the newest section; after a cut an id is gone, so `W130: finished …` looks for `Finished …`
    and a bare `W130` is not looked for. After a cut the entry may sit in any released section (a later patch
    release puts its own section on top, and new entries go under Unreleased above it), so every section is searched."""
    if needle in newest(_cut(text)):
        return True
    if not _has_release(text):
        return False
    section = current(text)
    if BARE_ID.match(needle):
        return True
    if ID_HEAD.match(needle):
        rest = ID_HEAD.sub('', needle)
        return rest[:1].upper() + rest[1:] in section
    return needle in section
