"""Claude Code plugin glue (v3 U14).

The plugin in `plugins/nightlane/` wires the same hooks as `nightlane init`, but through
`scripts/nightlane-hook <sub>` → `nightlane plugin-hook <sub>`. A user may have both: hooks from `nightlane init`
in a settings.json, plus the plugin. A hook firing twice would count a cycle twice, so `plugin-hook` steps aside
for every hook that a settings file already wires. `nightlane init` stays the source of truth when it was run.

Like every hook, `plugin-hook` always exits 0.
"""
import json
import os
import sys

PLUGIN_NAME = 'nightlane'


def project_dir(env=None):
    env = os.environ if env is None else env
    return env.get('CLAUDE_PROJECT_DIR') or os.getcwd()


def settings_wired(cwd):
    """{sub: True} for every nightlane hook already wired in the project, local or user settings."""
    from nightlane import doctor, init
    out = {}
    for _scope, path in doctor.settings_files(cwd):
        try:
            with open(path) as f:
                s = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(s, dict):
            for sub, yes in init.wired(s).items():
                if yes:
                    out[sub] = True
    return out


def plugin_enabled(settings):
    """True when a settings dict enables `nightlane@<any marketplace>` (Claude Code's `enabledPlugins`)."""
    ep = settings.get('enabledPlugins') if isinstance(settings, dict) else None
    if not isinstance(ep, dict):
        return False
    return any(k.split('@', 1)[0] == PLUGIN_NAME and v for k, v in ep.items() if isinstance(k, str))


def hook(argv, cwd=None):
    from nightlane import init
    sub = ' '.join(argv).strip()
    known = {s for _ev, _m, s, _t in init.HOOKS}
    if sub not in known:
        print(f'nightlane plugin-hook: unknown hook {sub!r}', file=sys.stderr)
        return 0
    try:
        if settings_wired(cwd or project_dir()).get(sub):
            return 0  # `nightlane init` already wired this one; don't fire it twice
        if sub == 'supervisor ensure':
            from nightlane import supervisor
            supervisor.cli(['ensure'])
            return 0
        from nightlane import core
        rc = core.cli([sub])  # same call as `nightlane hook-…`, so stdout decisions and the exit code match
        return rc if isinstance(rc, int) else 0
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 0
    except Exception as e:  # a hook must never break the session
        print(f'nightlane plugin-hook error: {e}', file=sys.stderr)
    return 0
