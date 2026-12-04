"""The GitHub Action wrapper around `nightlane verify` (v3 U22).

`action.yml` at the repo root runs `python3 -m nightlane.gha` from the checked-out action (no install step).
Inputs come in as `AP_*` environment variables (mapped in the action, never interpolated into the shell):

    AP_GOAL              the goal file; empty: found like a goal-less `nightlane verify` (easy-verify U4)
    AP_REPO              the repo to audit (default: the repo that holds the goal file)
    AP_RUN_VERIFY        'true' re-runs each ticked unit's `verify:` command on this checkout (default false)
    AP_FAIL_ON_CLAIMED   'true' (default) fails the step when any tick is only claimed
    AP_TIMEOUT           seconds per verify command (default 300)
    AP_AT_COMMIT         'true' runs each verify command at the unit's own commit in a temp worktree (v3 U34;
                         needs AP_RUN_VERIFY)
    AP_UNIT_AGE          'true' also dates each tick by the commit that added its unit line (v3 U34)
    AP_STRICT            'true' fails the step when any tick is suspicious or only claimed, whatever
                         AP_FAIL_ON_CLAIMED says (default false)

It writes the Markdown table to `$GITHUB_STEP_SUMMARY`, the same Markdown to `$RUNNER_TEMP/nightlane-verify.md`,
the step outputs (`ok`, `verified`, `claimed`, `open`, `suspicious`, `shallow`, `comment`, `comment-file`,
`json-file`) to `$GITHUB_OUTPUT`, and a `::warning` annotation per claimed or suspicious tick.

Exit: 0 proven (or claimed with fail-on-claimed false) · 1 claimed (with strict: or suspicious) · 2 bad input /
unreadable goal.
Python 3 stdlib only.
"""
import json
import os
import sys
import tempfile
import uuid

from nightlane import verify

TRUE = ('1', 'true', 'yes', 'on')
FALSE = ('0', 'false', 'no', 'off', '')


def _bool(env, name, default):
    v = env.get(name, '').strip().lower()
    if v in TRUE:
        return True
    if v in FALSE:
        return default if v == '' else False
    raise ValueError(f'{name.replace("AP_", "").lower().replace("_", "-")} must be true or false, got {v!r}')


def _esc_data(s):
    """GitHub workflow-command message escaping."""
    return str(s).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


def _esc_prop(s):
    return _esc_data(s).replace(':', '%3A').replace(',', '%2C')


def write_output(path, name, value):
    """Append one step output, multiline-safe (`name<<DELIM … DELIM`)."""
    value = str(value)
    with open(path, 'a', encoding='utf-8') as f:
        if '\n' in value:
            delim = f'NIGHTLANE_{uuid.uuid4().hex}'
            f.write(f'{name}<<{delim}\n{value}\n{delim}\n')
        else:
            f.write(f'{name}={value}\n')


def _append(path, text):
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(text if text.endswith('\n') else text + '\n')


def main(env=None, out=sys.stdout):
    env = os.environ if env is None else env
    goal = env.get('AP_GOAL', '').strip()
    try:
        run_v = _bool(env, 'AP_RUN_VERIFY', False)
        fail = _bool(env, 'AP_FAIL_ON_CLAIMED', True)
        at_c = _bool(env, 'AP_AT_COMMIT', False)
        u_age = _bool(env, 'AP_UNIT_AGE', False)
        strict = _bool(env, 'AP_STRICT', False)
        if at_c and not run_v:
            raise ValueError('at-commit needs run-verify: true (it says where the verify commands run)')
        raw_t = env.get('AP_TIMEOUT', '').strip()
        try:
            timeout = max(1, int(float(raw_t))) if raw_t else verify.VERIFY_TIMEOUT
        except ValueError:
            raise ValueError(f'timeout must be a number of seconds, got {raw_t!r}')
    except ValueError as e:
        print(f'::error title=nightlane verify::{_esc_data(e)}', file=out)
        return 2
    ws = env.get('GITHUB_WORKSPACE') or os.getcwd()
    repo = env.get('AP_REPO', '').strip() or None
    if repo and not os.path.isabs(repo):
        repo = os.path.join(ws, repo)
    if goal:
        goal_path = goal if os.path.isabs(goal) else os.path.join(ws, goal)
    else:  # easy-verify U4: an empty `goal:` finds the plan the way `nightlane verify` does with no argument
        from nightlane import i18n
        root = verify._search_root(repo or ws)
        found = verify.find_plans(root)
        if len(found) != 1:
            if found:
                names = ', '.join(os.path.relpath(f, root) for f in found[:3]) + (' …' if len(found) > 3 else '')
                why = i18n.t('gha.found_several', n=len(found), names=names)
            else:
                why = verify.no_plan_line(root)
            print(f'::error title=nightlane verify::{_esc_data(why)}', file=out)
            return 2
        goal_path = found[0]
        print(i18n.t('gha.found_one', path=os.path.relpath(goal_path, root)), file=out)  # U6: no CLI advice in CI
    res = verify.audit(goal_path, repo, run_v, timeout, at_commit=at_c, unit_age=u_age)
    md = verify.render_markdown(res)
    tmp = env.get('RUNNER_TEMP') or tempfile.gettempdir()
    md_file = os.path.join(tmp, 'nightlane-verify.md')
    json_file = os.path.join(tmp, 'nightlane-verify.json')
    try:
        with open(md_file, 'w', encoding='utf-8') as f:
            f.write(md)
        with open(json_file, 'w', encoding='utf-8') as f:
            json.dump(res, f, indent=2, ensure_ascii=False)
    except OSError:
        md_file = json_file = ''
    _append(env.get('GITHUB_STEP_SUMMARY'), md)
    print(verify.render(res), file=out)
    if 'error' in res:
        print(f'::error title=nightlane verify::{_esc_data(res["error"])}', file=out)
        return 2
    s = res['summary']
    outputs = {'ok': str(s['ok']).lower(), 'verified': s['verified'], 'claimed': s['claimed'],
               'open': s['open'], 'suspicious': s['suspicious'], 'shallow': str(bool(res.get('shallow'))).lower(),
               'comment': md, 'comment-file': md_file, 'json-file': json_file}
    if env.get('GITHUB_OUTPUT'):
        for k, v in outputs.items():
            write_output(env['GITHUB_OUTPUT'], k, v)
    rel = os.path.relpath(res['goal'], os.path.abspath(ws))
    if rel.startswith('..'):  # U6: a found plan is a real path; the workspace may sit behind a symlink (/var → /private/var)
        rel = os.path.relpath(os.path.realpath(res['goal']), os.path.realpath(ws))
    if rel.startswith('..'):
        rel = res['goal']
    if res.get('shallow'):
        print(f'::warning title=nightlane verify::{_esc_data("shallow clone: use actions/checkout with fetch-depth: 0, or older shas look unknown")}', file=out)
    for r in res['units']:
        if r['status'] == 'CLAIMED':
            name = r['id'] or verify._short(r['title'])
            print(f'::warning file={_esc_prop(rel)},title={_esc_prop("CLAIMED " + name)}::{_esc_data(r["reason"])}',
                  file=out)
        elif r.get('flags'):
            name = r['id'] or verify._short(r['title'])
            print(f'::warning file={_esc_prop(rel)},title={_esc_prop("suspicious " + name)}::'
                  f'{_esc_data("; ".join(r["flags"]))}', file=out)
    if strict and (s['suspicious'] or not s['ok']):
        why = ', '.join(p for p in (f'{s["claimed"]} only claimed' if s['claimed'] else '',
                                    f'{s["suspicious"]} suspicious ticks' if s['suspicious'] else '') if p)
        print(f'::error title=nightlane verify::{_esc_data("strict: " + why)}', file=out)
        return 1
    return 1 if (fail and not s['ok']) else 0


if __name__ == '__main__':
    sys.exit(main())
