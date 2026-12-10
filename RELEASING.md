# Releasing nightlane

Versions follow [Semantic Versioning](https://semver.org/) and [PEP 440](https://peps.python.org/pep-0440/).
A version number on PyPI is permanent: it can be yanked but never deleted or reused. So a release is a decision
the maintainer makes, not a step a script or an agent takes.

## Rules

- **One version, set at release time.** Between releases `main` carries the next version with `.dev0`
  (`3.1.0.dev0`). The release commit drops `.dev0` and nothing else. `tests/test_release_version.py` checks that
  `nightlane/__init__.py`, the plugin manifests and the herdr manifest agree.
- **Pick the number from what changed since the last release:**
  patch (`3.0.1` → `3.0.2`) for bug fixes only; minor (`3.0.x` → `3.1.0`) for new features that keep old goal files,
  commands and flags working; major (`3.x` → `4.0.0`) only for a change that breaks them, named in the CHANGELOG.
- **Changes land on `main` through short-lived branches** (one feature or fix each), merged with the full test suite
  green. No long-running integration branches.
- **CHANGELOG first.** New entries go under `## Unreleased` as they land. The release renames it to
  `## vX.Y.Z — YYYY-MM-DD`. Entries describe what a user sees; no private repo names or local paths.
- **Tags are releases.** Only `vX.Y.Z` tags, made on the release commit on `main`, after PyPI has the same version.
  The one exception is the major tag (`v3`), which the GitHub Action's docs tell users to pin (`uses: …@v3`): it
  always points at the newest `v3.Y.Z` release. No other moving tags, no tags for internal milestones.
- **Release candidates go to TestPyPI**, not PyPI.
- **Releases go through `scripts/release.sh`, and only through it.** The maintainer, or the maintainer's own agent
  session with the maintainer's standing approval, runs it for a patch or minor release once fixes have collected and
  `nightlane selfcheck` is clean. A major release is the maintainer's decision each time. nightlane lanes never
  release, and nobody runs `twine upload`, `git tag` or `git push` for a release by hand.

## The script

`scripts/release.sh X.Y.Z` does the checklist below in order and stops at the first failure: `prepare` (candidate
worktree from `origin/main` plus the integration branch's committed public files, version, CHANGELOG cut, private-word
check, `release_check.sh`, full suite, the `.dev0` follow-up), then `publish` (PyPI upload first; only then the tag,
`main`, the major tag, the GitHub release, and the integration branch synced). `scripts/release.sh prepare X.Y.Z`
alone sends nothing anywhere. The comment at the top of the script has the details.

## Checklist

1. `main` is up to date; `python3 -m unittest discover -s tests -p 'test_*.py'` passes.
2. Version: drop `.dev0` in the four files above; rename `## Unreleased` in CHANGELOG.md; commit
   `release: vX.Y.Z`.
3. Build: `rm -rf build dist && python3 -m build`; `python3 -m twine check dist/*`.
4. Test the built wheel in a clean place: a fresh venv (or `pipx install dist/*.whl` with a temporary `PIPX_HOME`
   and `HOME`), then `nightlane --version`, `nightlane demo --fast --no-open`, and one real
   `nightlane "<task>" --dry-run` on a fresh clone of a small public repo.
5. Optional: `twine upload --repository testpypi dist/*` and install from TestPyPI.
6. Maintainer: `twine upload dist/*`, `git tag vX.Y.Z`, `git push origin main vX.Y.Z`, GitHub release from the
   CHANGELOG section. Then move the major tag: `git tag -f vX vX.Y.Z && git push -f origin vX`.
7. Next commit on `main`: bump to the next `.dev0` and add an empty `## Unreleased`.
