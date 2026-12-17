"""The tab that ran `nightlane run` hears how its lane ended.

10 Dec: an agent tab launched a lane with `nightlane run`, said "running" and went quiet. The lane finished 1.5 h
later, the manager tab landed it and the lane's own tab closed itself — and the tab the owner was watching, the one
that launched it, still said "done 10:14" two hours after the land. Finish and land news went only to the manager.

`run`, started from inside a terminal tab, passes that tab to the lane (NIGHTLANE_LAUNCHER, JSON: backend, tab,
socket); `start` keeps it as `launched_from` in the lane state. The supervisor then types ONE note into that tab when
the lane finishes and one when it lands (`nightlane land`, or its branch merged into its base). The tab must be an
idle agent with an empty prompt — never a shell, never mid-turn, never over a draft. Gone, a shell, or busy for
WAIT s → the owner's notify channels get it instead. A launcher that is a manager tab hears nothing more here: the
manager is already woken for both.
"""
import json
import os
import shlex

ENV = 'NIGHTLANE_LAUNCHER'
KEEP = 3 * 86400  # a lane finished longer ago than this is history: no land note
PREFIX = 'NIGHTLANE NOTE'


def from_env(env=None):
    """{backend, tab, socket} of the terminal tab this process runs in, or None outside one."""
    env = os.environ if env is None else env
    if env.get('CMUX_SURFACE_ID'):
        return {'backend': 'cmux', 'tab': env['CMUX_SURFACE_ID'], 'socket': None}
    if env.get('HERDR_ENV') == '1' and env.get('HERDR_PANE_ID'):
        from nightlane.backends.herdr import socket_from_env
        return {'backend': 'herdr', 'tab': env['HERDR_PANE_ID'], 'socket': socket_from_env()}
    if env.get('TMUX') and env.get('TMUX_PANE'):
        from nightlane.backends.tmux import socket_from_env
        return {'backend': 'tmux', 'tab': env['TMUX_PANE'], 'socket': socket_from_env(env)}
    return None


def export(env=None):
    """' NIGHTLANE_LAUNCHER=<json>' for the lane tab's export line, '' outside a tab."""
    me = from_env(env)
    return f' {ENV}={shlex.quote(json.dumps(me, separators=(",", ":")))}' if me else ''


def record(st, env=None):
    """`start`: keep the launching tab (from NIGHTLANE_LAUNCHER) in the lane state; the lane's own tab is not one."""
    env = os.environ if env is None else env
    try:
        me = json.loads(env.get(ENV) or 'null')
    except ValueError:
        return
    if isinstance(me, dict) and me.get('tab') and me.get('backend'):
        st['launched_from'] = {k: me.get(k) for k in ('backend', 'tab', 'socket')}


def _landed(st):
    from nightlane import handoff
    from nightlane.land import landed_text
    why = landed_text(st)
    if not why:
        gone = handoff.gone(st) or ''
        why = gone if gone.startswith('branch merged') else ''
    return why


def _end_text(st, name):
    from nightlane import core, decide, handoff
    from nightlane import supervisor as sup
    done, total = core.units_count(st.get('goal'))
    units = f', {done}/{total} units ticked' if total else ''
    # s63: once landed, its questions are history ("landed with U3 open"), so the note does not ask them
    qs = '' if decide.landed(st) else sup.owner_questions(sup.goal_facts(st.get('goal')))
    return (f"the lane you started from this tab with `nightlane run`, {name}, finished at "
            f"{str(st.get('finished_at') or '')[11:16]} ({decide.current_reason(st) or '?'}{units})."
            + (f' It asks the owner: {qs}.' if qs else '')
            + handoff.pointer(st) + ' The manager tab reviews and lands it.')


def news(s, st, m, q, at):
    """The note this lane's launcher has not heard yet ([keys], text), or None."""
    from nightlane import supervisor as sup
    lf = st.get('launched_from')
    fin = st.get('finished_at')
    if (not isinstance(lf, dict) or not lf.get('tab') or lf['tab'] == s or sup.is_manager(q, lf['tab'])
            or st.get('status') != 'finished' or not fin or st.get('finished_reason') == 'stopped by command'):
        return None
    try:
        age = at - sup.ts(fin)
    except (TypeError, ValueError):
        return None
    told = m.get('launcher_told') or []
    name = os.path.basename(str(st.get('goal')))
    keys, parts = [], []
    if f'end:{fin}' not in told and sup.SETTLE <= age < sup.RECENT:
        keys.append(f'end:{fin}')
        parts.append(_end_text(st, name))
    if f'land:{fin}' not in told and age < KEEP and (keys or f'end:{fin}' in told):
        why = _landed(st)
        if why:
            keys.append(f'land:{fin}')
            parts.append(f'{name} has {why}.' if why.startswith('landed') else f'{name} landed: {why}.')
    if not keys:
        return None
    return keys, (f"{PREFIX} (news, not a task) — " + ' '.join(parts)
                  + ' Tell the owner this in one or two plain lines; do not land, restart or change anything for it.')


def _backend(lf):
    from nightlane import backends
    return backends.for_lane({'backend': lf.get('backend'), 'backend_socket': lf.get('socket')})


def deliver(b, tab, text):
    """'typed' | 'wait' (busy, a dialog, a draft, cannot read) | 'gone' (no tab, or only a shell in it)."""
    from nightlane import backends
    state = b.agent_state(tab)
    if state in ('gone', 'shell') or b.tab_exists(tab) is False:
        return 'gone'
    if b.readiness(tab) != 'idle':
        return 'wait'
    if backends.unsent(b, tab) is not False:  # the prompt suggestion is no draft
        return 'wait'
    return 'typed' if b.paste(tab, text) else 'wait'


def tend(s, st, m, q, at, backend=None, notify=None, wait=None):
    """Supervisor tick, per lane: the launcher's due note typed, or (gone / busy WAIT s) sent to the owner."""
    from nightlane import core as ap
    from nightlane import supervisor as sup
    from nightlane.i18n import t
    got = news(s, st, m, q, at)
    if not got:
        m.pop('launcher_wait', None)
        return None
    keys, text = got
    lf = st['launched_from']
    wait = sup._num('NIGHTLANE_SUP_LAUNCHER_WAIT', 900) if wait is None else wait
    first = m.setdefault('launcher_wait', at)
    r = deliver(backend or _backend(lf), lf['tab'], text)
    if r == 'wait' and at - first < wait:
        return r
    if r != 'typed':
        why = 'its tab is gone or is a shell' if r == 'gone' else f'its tab stayed busy {int(wait // 60)} min'
        sup.slog(f"launcher note for {os.path.basename(str(st.get('goal')))} sent to the owner instead ({why})")
        (notify or (lambda x: ap.notify(t('sup.prefix', text=x))))(text.split(' — ', 1)[-1])
    else:
        sup.slog(f"launcher tab {lf['tab']} told: {', '.join(k.split(':')[0] for k in keys)} of "
                 f"{os.path.basename(str(st.get('goal')))}")
    told = m.setdefault('launcher_told', [])
    told.extend(k for k in keys if k not in told)
    del told[:-20]
    m.pop('launcher_wait', None)
    return r


def run_line(env=None):
    """What `run` says about it: the launching tab knows where the result will show."""
    me = from_env(env)
    return (f'  news:   this tab ({me["tab"]}) gets a note when the lane finishes and when it lands'
            if me else '')
