"""The headless backend — no terminal at all.

`nightlane headless <goal.md> [--for 8h | --until HH:MM] [--max-cycles N] [--model M]` runs the lane in the
foreground: every cycle is a fresh `claude -p <resume prompt> --output-format json` process (a fresh process is a
natural `/clear`), so it works on a Linux server, in CI, Docker or cron. The contract is the same as a tab lane:
the same goal + PROGRESS files, the same `NIGHTLANE: CONTINUE|DONE` marker, the same git-verified cycle facts
(`record_cycle`), the same no-progress breaker, deadline and cycle budget, and the same state JSON, so `status`,
`report`, the dashboard and the supervisor's breaker all see the lane.

What the runner does instead of the hooks:
- marker + progress check: the Stop hook's checks run here on the JSON `result`. A cycle that did not touch the
  progress file gets ONE follow-up turn in the same session (`--resume <session_id>`) asking for the entry.
- tokens + cost: from the JSON `usage` / `total_cost_usd` (no transcript parsing). `--max-tokens` / `--max-cost`
  stop the lane between cycles once it spent that much (`budget cap reached: …`), with a notification.
- usage limits: a limit reply (`You've hit your … limit · resets 3am`, `usage limit reached|<epoch>`) parks the lane
  until the reset (+ a little jitter, never past the deadline) and then re-runs the SAME cycle. A spend / billing /
  auth error blocks the lane (`nightlane resume` lifts it).
- fallback agent: with `--fallback-agent codex|gemini`, a usage limit does not park the lane. The SAME cycle
  re-runs on the fallback adapter (same goal + PROGRESS contract, its own `--fallback-model`), and so do the next
  ones, until the main agent's reset time; then the lane switches back. A limit on the fallback too parks the lane
  until the sooner reset; a fallback that is blocked (auth, billing) is switched off for the run and the lane waits
  out the main limit. Every cycle records the agent (and model) that ran it. A `model:<name>` tag on the next ready
  unit's line overrides `--model` for that cycle (main agent only).
- crashes / bad JSON: retried a few times with a wait, then the lane is marked stalled and the runner exits 1.
- owner control from any shell: `NIGHTLANE_LANE=<lane> nightlane pause|unpause|stop|status`. Stop also ends the
  running agent process.

The agent process gets `NIGHTLANE_LANE=<lane>` and `NIGHTLANE_HEADLESS=1`, so hooks wired in the repo still find
the lane (the subagent cap works, the prompt hook stamps the cycle start) while the Stop hook stays out of the way.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import random
import re
import shlex
import signal
import subprocess
import sys
import threading
import time

from nightlane import agents, core, decide, goalfile, handoff, review, rules

PREFIX = 'headless-'
DEFAULT_TIMEOUT = 2 * 3600  # one cycle may not run longer than this (NIGHTLANE_HEADLESS_TIMEOUT, seconds)
RETRIES = 3
SLEEP = time.sleep  # tests inject a fake clock
POLL = 5            # how often a running cycle checks for `stop`
PAUSE_POLL = 30
NUDGE = ("Nightlane: the progress file {progress} was not updated this cycle. Append the dated entry (what was done, "
         "commits, what is next), then end again with the NIGHTLANE line.")


def _num(name, default):
    try:
        return float(core._cfg(name, default))
    except (TypeError, ValueError):
        return default


def jitter():
    """(lo, hi) seconds added after a usage-limit reset. NIGHTLANE_LIMIT_JITTER="lo,hi" (default 30,120)."""
    try:
        lo, hi = (float(x) for x in str(core._cfg('NIGHTLANE_LIMIT_JITTER', '30,120')).split(','))
        if 0 <= lo <= hi:
            return lo, hi
    except (TypeError, ValueError):
        pass
    return 30.0, 120.0


def lane_id(goal):
    """A stable lane id per goal file: `headless-<slug>-<hash6>`."""
    slug = re.sub(r'[^a-z0-9]+', '-', os.path.splitext(os.path.basename(goal))[0].lower()).strip('-')[:30] or 'lane'
    return f"{PREFIX}{slug}-{hashlib.sha1(os.path.abspath(goal).encode()).hexdigest()[:6]}"


def agent_cmd(st):
    """Claude Code's argv for one cycle, without the prompt (kept for callers from before U16)."""
    argv = agents.Claude().base(st) + ['-p', '--output-format', 'json']
    if st.get('model'):
        argv += ['--model', st['model']]
    if st.get('permission_mode'):
        argv += ['--permission-mode', st['permission_mode']]
    return argv


def adapter(st):
    return agents.get(st.get('agent'))


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def hb_path(s):
    """The runner's own heartbeat file. A touch (mtime) instead of a state save, so the runner can beat
    every few seconds (during a cycle, a limit wait, a pause) without racing the hooks that write the state JSON."""
    return os.path.join(core.STATE_DIR, f'{s}.runner.hb')


def touch(s):
    try:
        os.makedirs(core.STATE_DIR, exist_ok=True)
        with open(hb_path(s), 'a'):
            pass
        os.utime(hb_path(s), None)
    except OSError:
        pass


def last_beat(st, s=None):
    """The newest sign of life of a lane: the state's `heartbeat` (hooks, cycle start/end) or the runner's file."""
    hb = st.get('heartbeat') if isinstance(st.get('heartbeat'), (int, float)) else 0
    try:
        hb = max(hb, os.path.getmtime(hb_path(s or st.get('surface') or '')))
    except OSError:
        pass
    return hb


def cmdline(pid):
    """The command line of a pid via `ps` (macOS + Linux procps), or None when it can't be read. `-ww`: procps cuts
    the line at $COLUMNS even into a pipe, and a runner's `-m nightlane headless` past that cut read as pid reuse."""
    try:
        r = subprocess.run(['ps', '-ww', '-p', str(int(pid)), '-o', 'command='], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError, TypeError, ValueError):
        return None
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def looks_like_runner(cmd):
    """`python -m nightlane headless …`, `nightlane headless …` or `nightlane run …` (not the supervisor)."""
    return bool(cmd) and re.search(r'\bnightlane\s+(headless|run)\b', cmd) is not None


def stale_after():
    """A beat older than this is stale even with a live pid: 2 × the watchdog grace (NIGHTLANE_SUP_WATCHDOG_GRACE)."""
    return 2 * _num('NIGHTLANE_SUP_WATCHDOG_GRACE', 120)


def runner_state(st, s=None, at=None, stale=None):
    """'dead' | 'alive' | 'hung' for a lane's runner.
    - dead: `kill(pid, 0)` fails, or it succeeds but the heartbeat is stale and the pid is not an nightlane runner
      (pid reuse after a reboot: the number now belongs to some other process).
    - alive: the pid exists and the heartbeat is fresh (a live runner beats every few seconds, waits included).
    - hung: the pid exists, its heartbeat is stale, but it still looks like an nightlane runner (an older runner
      that doesn't beat during waits, or a stuck one). Never restarted: that could run two agents on one lane."""
    pid = st.get('runner_pid')
    if not pid_alive(pid):
        return 'dead'
    at = time.time() if at is None else at
    if at - last_beat(st, s) <= (stale_after() if stale is None else stale):
        return 'alive'
    cmd = cmdline(pid)
    return 'hung' if looks_like_runner(cmd) else 'dead'


def respawn_argv(st):
    """The command that continues a lane from its state (the supervisor's runner watchdog). `start` picks a
    live lane up at its cycle and keeps its deadline, so only the per-run flags have to be carried over."""
    from nightlane import SAFE_PATH
    argv = [sys.executable, *SAFE_PATH, '-m', 'nightlane', 'headless', st['goal'], '--max-cycles', str(st.get('max_cycles') or 25),
            '--max-agents', str(st.get('max_agents') or 3)]
    if st.get('cwd'):
        argv += ['--cwd', st['cwd']]
    for k in ('model', 'permission_mode', 'agent', 'agent_cmd', 'fallback_agent', 'fallback_agent_cmd', 'fallback_model'):
        if st.get(k):
            argv += ['--' + k.replace('_', '-'), str(st[k])]
    if st.get('allow_push'):
        argv.append('--allow-push')
    if st.get('via') == 'claude-bg':
        argv.append('--claude-bg')
    if st.get('pr'):
        argv.append('--pr')
    if st.get('max_tokens'):
        argv += ['--max-tokens', str(st['max_tokens'])]
    if st.get('max_cost_usd'):
        argv += ['--max-cost', str(st['max_cost_usd'])]
    if st.get('max_weekly'):
        argv += ['--max-weekly', f"{float(st['max_weekly']):g}"]
    return argv


WANTS_TAB = 'wants_tab'  # lane state: headless only because its tab backend did not answer → {backend, backend_socket, workspace}
WANTS_TAB_ENV = 'NIGHTLANE_WANTS_TAB'  # how `nightlane run` hands that record to the runner it spawns (JSON or null)


def keep_wants_tab(st, env=None):
    """`start`: take the `wants_tab` record `nightlane run` passed (a JSON dict sets it, null drops it); without the
    variable (a supervisor respawn) the lane keeps what it has. The variable is taken out of this process's
    environment, so the agents the runner starts never pass it on."""
    env = os.environ if env is None else env
    raw = env.pop(WANTS_TAB_ENV, None)
    if raw is None:
        return
    try:
        rec = json.loads(raw)
    except ValueError:
        rec = None
    if isinstance(rec, dict) and rec.get('backend'):
        st[WANTS_TAB] = {k: rec.get(k) for k in ('backend', 'backend_socket', 'workspace')}
    else:
        st.pop(WANTS_TAB, None)


def spawn(argv, cwd, lane):
    """Start a runner in its own session, output appended to <state>/<lane>.runner.log → (Popen, log path)."""
    os.makedirs(core.STATE_DIR, exist_ok=True)
    logp = os.path.join(core.STATE_DIR, f'{lane}.runner.log')
    env = dict(os.environ)
    pkg = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env['PYTHONPATH'] = pkg + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    if not os.path.isdir(cwd or ''):
        cwd = None
    with open(logp, 'ab') as log, open(os.devnull, 'rb') as devnull:
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=devnull, stdout=log, stderr=subprocess.STDOUT,
                             start_new_session=True)
    return p, logp


def kill_group(p, sig):
    try:
        os.killpg(p.pid, sig)
    except OSError:
        try:
            p.send_signal(sig)
        except OSError:
            pass


def parse_result(out):
    """Claude Code's `--output-format json` object (the last JSON object line of stdout); None when there is none."""
    return agents.Claude().parse(out)


def unpriced_agents(st):
    """The lane's agents whose output has no price, when the lane has a --max-cost: [] otherwise."""
    if not st.get('max_cost_usd'):
        return []
    out = []
    for name in (st.get('agent') or 'claude', st.get('fallback_agent')):
        ad = agents.ADAPTERS.get(name) if name else None
        if ad is not None and not getattr(ad, 'priced', True) and name not in out:
            out.append(name)
    return out


def usage_of(res):
    """JSON `usage` → the lane's {main, side, messages} shape (headless has no subagent split: all main)."""
    u = res.get('usage') if isinstance(res.get('usage'), dict) else {}
    main = core.zero_usage()
    for k, src in core.USAGE_KEYS:
        v = u.get(src)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            main[k] = int(v)
    turns = res.get('num_turns')
    return {'main': main, 'side': core.zero_usage(), 'messages': int(turns) if isinstance(turns, int) else 0}


def classify(res, rc, ad=None):
    """'ok' | 'limit' | 'blocked' | 'error' for one agent run (`ad`: the agent adapter, default Claude Code)."""
    if res is None:
        return 'error'
    if res.get('_kind'):  # a bg session's runner classified it from the session state already
        return res['_kind']
    ad = ad or agents.get('claude')
    err = str(res.get('error') or '')
    text = core.ANSI_RE.sub('', str(res.get('result') or '') + ' ' + err)
    if ad.limit_in_errors_only:
        text = core.ANSI_RE.sub('', err) if res.get('is_error') or rc not in (0, None) else ''
    if ad.blocked(res) or core.HARD_STOP_RE.search(text) or any(e in text for e in core.BLOCKING_ERRORS):
        return 'blocked'
    if ad.limit(text) or res.get('api_error_status') == 429:
        return 'limit'
    if res.get('is_error') or rc not in (0, None):
        return 'error'
    return 'ok'


class Runner:
    def __init__(self, s, out=None):
        self.s = s
        self.out = out or sys.stdout
        self.ran = self.ran_model = None  # the agent (and model) of the last cycle run

    # ------------------------------------------------------------ which agent
    def on_fallback(self, st):
        fb = st.get('fallback')
        if not (fb and st.get('fallback_agent')):
            return False
        try:
            return core.now() < dt.datetime.fromisoformat(fb['until'])
        except (KeyError, TypeError, ValueError):
            return False

    def view(self, st):
        """(agent name, the lane state as this cycle's agent sees it): the fallback while the main agent's limit
        lasts, else the main agent with the next ready unit's `model:` tag over --model."""
        if self.on_fallback(st):
            return st['fallback_agent'], dict(st, agent=st['fallback_agent'], agent_cmd=st.get('fallback_agent_cmd'),
                                              model=st.get('fallback_model'))
        unit = goalfile.next_unit(goalfile.parse_goal(st.get('goal')))
        return st.get('agent') or 'claude', dict(st, model=(unit or {}).get('model') or st.get('model'))

    def switch_back(self, st):
        """The main agent's limit has reset → the lane leaves the fallback (state saved by the caller)."""
        if st.get('fallback') and not self.on_fallback(st):
            fb = st.pop('fallback')
            main = st.get('agent') or 'claude'
            core.event('limit', st, self.s, f"cleared — back to {main} from {fb.get('agent')}")
            self.say(f"{main}'s limit has reset — cycle {st['cycle']} runs on {main} again")

    def go_fallback(self, st, res):
        """The main agent hit a usage limit: run the cycles on the fallback until its reset. False = no fallback."""
        fb = st.get('fallback_agent')
        if not fb or st.get('fallback_off') or self.ran == fb:
            return False
        text = core.ANSI_RE.sub('', str(res.get('result') or '') + ' ' + str(res.get('error') or '')).strip()
        at, kind = adapter(st).reset(text)
        parsed = at is not None
        at = at or (core.now() + dt.timedelta(seconds=core.LIMIT_FALLBACK_SECS)).replace(microsecond=0)
        at = min(at, dt.datetime.fromisoformat(st['deadline']))
        until = at.isoformat(timespec='seconds')
        st['fallback'] = {'agent': fb, 'until': until, 'kind': kind, 'parsed': parsed, 'raw': text[:300],
                          'since': core.now().isoformat(timespec='seconds')}
        core.save(st, self.s)
        main = st.get('agent') or 'claude'
        core.event('limit', st, self.s, f"{main} {kind} until {until[11:16]}{'' if parsed else ' (fallback)'} "
                                        f"— running on {fb} meanwhile")
        core.notify(core.t('core.limit', goal=os.path.basename(st['goal']), cycle=st['cycle'], kind=kind,
                           at=until[11:16]) + ('' if parsed else core.t('core.limit_guess'))
                    + f'\n→ {fb} runs the cycles until then')
        self.say(f"{main} limit until {until[11:16]} — cycle {st['cycle']} runs on {fb} meanwhile")
        return True

    def fallback_blocked(self, st, res):
        """The fallback needs the owner (auth, billing): switch it off for this run, wait out the main limit."""
        text = core.ANSI_RE.sub('', str(res.get('result') or '') + ' ' + str(res.get('error') or '')).strip()
        fb = st.pop('fallback')
        st['fallback_off'] = text[:200] or 'blocked'
        core.save(st, self.s)
        core.event('attention', st, self.s, f"fallback {fb.get('agent')} blocked, switched off: {text[:200]}")
        core.notify(f"{os.path.basename(st['goal'])}: fallback {fb.get('agent')} blocked ({text[:120]}) — "
                    f"waiting for {st.get('agent') or 'claude'}'s limit instead")
        self.say(f"fallback {fb.get('agent')} is blocked ({text[:120]}) — switched off; waiting out the limit")
        return self.park(st, dt.datetime.fromisoformat(fb['until']), fb.get('kind') or 'usage', fb.get('raw') or '',
                         bool(fb.get('parsed')))

    # ------------------------------------------------------------ plumbing
    def say(self, msg):
        core.log(msg, self.s)
        print(f'[nightlane {self.s}] {msg}', file=self.out, flush=True)

    def load(self):
        return core.load(self.s)

    def env(self, cwd=None):
        e = dict(os.environ, NIGHTLANE_LANE=self.s, NIGHTLANE_HEADLESS='1')
        if cwd:
            from nightlane import worktree
            e = worktree.dep_env(cwd, e)  # the worktree's venv first on PATH
        for k in ('CMUX_SURFACE_ID', 'TMUX_PANE', 'HERDR_PANE_ID'):
            e.pop(k, None)  # the agent must not think it owns a tab
        return e

    def call(self, st, prompt, resume=None, guard=True):
        """Run the agent once → (result dict | None, rc). Ends the process when the lane is stopped meanwhile
        (`guard`; off for the final summary, which runs after the lane finished)."""
        ad = adapter(st)
        argv = ad.argv(st, prompt, core.rules(st, self.s), resume=resume)
        logf = os.path.join(core.STATE_DIR, f'{self.s}.agent.log')
        try:
            with open(logf, 'a') as err:
                # an adapter whose errors arrive on stderr (gemini) gets it piped, then copied into the log
                p = subprocess.Popen(argv, cwd=st.get('cwd') or None, env=self.env(st.get('cwd')), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE if ad.stderr_result else err,
                                     text=True, start_new_session=True)
        except OSError as e:
            self.say(f'agent did not start: {e}')
            return None, None
        self.agent_pid(st, p.pid)  # `nightlane stop` ends it at once through this pid
        try:
            return self._wait(st, p, ad, logf, guard)
        finally:
            self.agent_pid(st, None)

    def agent_pid(self, st, pid):
        """Record (pid) or clear (None) the running agent's pid in the lane state, in memory and on disk. The disk record
        is written only while it is live: a stop that finished it meanwhile is never overwritten (a stale pid left in a
        finished record is harmless: `stop` ends agents of live lanes only)."""
        if pid:
            st['agent_pid'] = pid
        else:
            st.pop('agent_pid', None)
        cur = self.load()
        if cur and cur.get('status') in core.LIVE and cur.get('agent_pid') != pid:
            if pid:
                cur['agent_pid'] = pid
            else:
                cur.pop('agent_pid', None)
            core.save(cur, self.s)

    def _wait(self, st, p, ad, logf, guard):
        timeout = _num('NIGHTLANE_HEADLESS_TIMEOUT', DEFAULT_TIMEOUT)
        t0 = time.time()
        while True:
            try:
                out, errtext = p.communicate(timeout=POLL)
                if not ad.stderr_result:
                    return ad.parse(out), p.returncode
                try:
                    with open(logf, 'a') as f:
                        f.write(errtext or '')
                except OSError:
                    pass
                return ad.parse(out, errtext or ''), p.returncode
            except subprocess.TimeoutExpired:
                touch(self.s)  # alive while the agent works, whatever agent it is (no hooks for codex/gemini)
                cur = self.load() or {}
                stopped = guard and cur.get('status') not in core.LIVE
                if stopped or time.time() - t0 > timeout:
                    why = 'the lane was stopped' if stopped else f'timeout {int(timeout)} s'
                    self.say(f'ending the agent process ({why})')
                    kill_group(p, signal.SIGTERM)  # the whole group: a child (a shell's tool) holds stdout open
                    try:
                        p.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        kill_group(p, signal.SIGKILL)
                        p.communicate()
                    return None, p.returncode

    # ------------------------------------------------------------ one cycle
    def cycle(self, st):
        """Run cycle st['cycle'] once. Returns (kind, result) — kind as in classify()."""
        st['cycle_started'] = time.time()
        st['ack'] = f"{self.s}:{st['cycle']}:{st['status']}"
        st['agents_this_cycle'] = 0
        st['heartbeat'] = int(time.time())
        core.rules_snapshot(st)  # a lane from before the tick checks starts its snapshot here
        core.set_doing(st, f"agent working on cycle {st['cycle']}", 'agent at work')
        core.save(st, self.s)
        core.event('resume', st, self.s, f"headless cycle {st['cycle']}")
        self.switch_back(st)
        name, v = self.view(st)
        self.ran, self.ran_model = name, v.get('model')
        core.save(st, self.s)
        res, rc = self.call(v, core.resume_prompt(st))
        kind = classify(res, rc, adapter(v))
        if kind != 'ok':
            return kind, res
        text = str(res.get('result') or '')
        try:
            written = os.path.getmtime(st['progress']) > st['cycle_started']
        except OSError:
            written = False
        if not written and res.get('session_id') and re.search(r'NIGHTLANE:\s*(CONTINUE|DONE)', text):
            self.say(f"cycle {st['cycle']}: progress file not updated — one follow-up turn")
            res2, rc2 = self.call(v, NUDGE.format(progress=st['progress']), resume=res['session_id'])
            if classify(res2, rc2, adapter(v)) == 'ok':
                res2['_first'] = res
                res = res2
        return 'ok', res

    def account(self, st, res):
        """The Stop hook's bookkeeping for a finished cycle. Returns the marker ('CONTINUE' | 'DONE' | None)."""
        texts = [str(res.get('result') or '')]
        first = res.get('_first')
        if first:
            texts.insert(0, str(first.get('result') or ''))
        marks = re.findall(r'NIGHTLANE:\s*(CONTINUE|DONE)', '\n'.join(texts))
        marker = marks[-1] if marks else None
        if '_marker' in res:  # a bg session's marker, read from its own line of `claude logs`
            marker = res['_marker'] or (first or {}).get('_marker') or None
        core.ensure_repo(st, st.get('cwd'))
        if st.get('repo'):
            st['head_sha'] = core.head_sha(st['repo'])
        core.event('cycle_end', st, self.s, f"{marker or 'no marker'} head={(st.get('head_sha') or '-')[:12]}")
        core.record_cycle(st, marker or 'NONE')
        handoff.write_asks(self.s, st)  # questions for the manager, each once
        usage = usage_of(res)
        cost = res.get('total_cost_usd') or 0
        if first:
            usage = core.add_usage(usage_of(first), usage)
            cost += first.get('total_cost_usd') or 0
        st['cycles'][-1]['tokens'] = usage
        if self.ran:
            st['cycles'][-1]['agent'] = self.ran  # which agent (and model) ran this cycle
            if self.ran_model:
                st['cycles'][-1]['model'] = self.ran_model
            if self.ran == st.get('fallback_agent'):
                st['cycles'][-1]['fallback'] = True
        st['tokens'] = core.add_usage(st.get('tokens'), usage)
        if res.get('total_cost_usd') is None:
            st['cycles'][-1]['unpriced'] = True  # --max-cost can't see this cycle (codex, gemini)
        if isinstance(cost, (int, float)) and cost:
            st['cycles'][-1]['cost_usd'] = round(cost, 4)
            st['cost_usd'] = round((st.get('cost_usd') or 0) + cost, 4)
        st['session_id'] = res.get('session_id')
        if res.get('bg_id'):  # the cycle's background session (`claude attach <id>`)
            st['cycles'][-1]['session'] = res['bg_id']
        st['heartbeat'] = int(time.time())
        core.save(st, self.s)
        return marker

    def check_ticks(self, st, marker):
        """nightlane's own checks of this cycle's ticks (core.check_ticks), beating while they run (Verify-all
        takes minutes). Returns the marker, DONE turned into CONTINUE when a rejected unit left work to do."""
        if not core.rules_pending(st):
            return marker
        label = core.set_ticks_doing(st, self.s)  # minutes of Verify-all must not look like a stuck lane
        self.say(f"cycle {st['cycle']}: checking the ticked units (commit, tests, verify, Verify-all on {label})")
        core.save(st, self.s)
        box = self.beating(lambda: core.check_ticks(st, self.s))
        actions = box.get('result') or []
        if 'error' in box:
            core.log(f"rules: the tick checks crashed ({box['error']!r})", self.s)
        cur = self.load() or {}
        if cur.get('status') in core.LIVE:
            st['status'] = cur['status']
            core.save(st, self.s)
        for a in actions:
            self.say(f"{a['unit']} {a['action']} by nightlane — {a['rule']}: {a['detail']}")
        return core.rules_marker(st, marker, actions)

    def check_label(self, st):
        """`picked tests` | `all tests` — what the tick check's Verify-all will run (read before it runs)."""
        return core.check_label(st, self.s)

    def beating(self, fn):
        """Run `fn` (minutes of checks) in a thread, beating the lane's heartbeat while it runs. {'result'} or
        {'error'}: a crash in the checks never loses the lane."""
        box = {}

        def work():
            try:
                box['result'] = fn()
            except Exception as e:
                box['error'] = e
        th = threading.Thread(target=work, daemon=True)
        th.start()
        while th.is_alive():
            touch(self.s)
            th.join(POLL)
        return box

    def final_check(self, st):
        """A DONE lane whose last full Verify-all is older than its last commit runs the whole suite at that
        commit before it finishes (a picked-only pass is never the final word). Returns 'DONE', or 'CONTINUE' when
        the run found a new failure (the last ticked unit is unticked with the REJECTED(nightlane) note)."""
        try:
            sha = rules.needs_final(st.get('repo'), os.path.join(core.STATE_DIR, f'{self.s}.gate.log'))
        except Exception:
            sha = None
        if not sha:
            return 'DONE'
        self.say(f"cycle {st['cycle']}: DONE — the whole Verify-all at {sha[:7]} first (the last full run is older)")
        core.set_final_doing(st, sha)
        core.save(st, self.s)
        box = self.beating(lambda: rules.final_gate(st, self.s, core.STATE_DIR, head=sha))
        if 'error' in box:
            core.log(f"rules: the final Verify-all crashed ({box['error']!r})", self.s)
            return 'DONE'
        check, actions = box.get('result') or (None, [])
        if not check:
            return 'DONE'
        cur = self.load() or {}
        if cur.get('status') in core.LIVE:
            st['status'] = cur['status']
        core.event('rules', st, self.s, f"final {'passed' if check[0] else 'failed'} — {check[2][:300]}")
        core.log(f'rules: final {check[2]}', self.s)
        core.save(st, self.s)
        if check[0]:
            return 'DONE'
        for a in actions:
            self.say(f"{a['unit']} {a['action']} by nightlane — {a['rule']}: {a['detail']}")
        return 'CONTINUE' if actions else 'DONE'

    def review(self, st):
        """Every unit is ticked → one review round in a fresh agent process (--review-agent / --review-model).
        Returns the marker: 'CONTINUE' when it added R units, else 'DONE'."""
        n = len(review.state(st)['rounds']) + 1
        v = review.view(st)
        name = v.get('agent') or 'claude'
        self.say(f"cycle {st['cycle']}: every unit is ticked — review round {n}/{review.MAX_ROUNDS} by {name}"
                 + (f" ({v['model']})" if v.get('model') else '') + ' in a fresh process')
        core.event('review', st, self.s, f"round {n}: every unit is ticked — a fresh review of the whole diff by {name}")
        core.set_doing(st, f'review round {n} of the whole diff by {name}', f'review round {n}')
        core.save(st, self.s)
        res, rc = self.call(v, review.prompt(st))
        st = self.load() or st
        kind = classify(res, rc, adapter(v))
        usage = usage_of(res) if res else None
        if usage:
            st['tokens'] = core.add_usage(st.get('tokens'), usage)
            cost = (res or {}).get('total_cost_usd')
            if isinstance(cost, (int, float)) and cost:
                st['cost_usd'] = round((st.get('cost_usd') or 0) + cost, 4)
        text = str((res or {}).get('result') or '') if kind == 'ok' else ''
        if kind != 'ok':
            self.say(f"review round {n}: the review run failed ({kind})")
        marker = review.record(st, self.s, text, agent=name)
        core.save(st, self.s)
        row = review.state(st)['rounds'][-1]
        if not row['readable']:  # once more with the format reminder, else the plan's Review unit is worked
            if review.due(st):
                self.say(f"review round {n}: the answer had no FINDING line and no REVIEW: CLEAN — asking once more")
                return self.review(st)
            left = review.state(st).get('fallback')
            if left:
                self.say(f"review round {n}: still no FINDING line and no REVIEW: CLEAN — {', '.join(left)} is worked "
                         f"as a normal unit")
        count = review.count_text(row['must_fix'], row['nits'])
        if row['units']:  # every finding is a unit now, nits too
            self.say(f"review round {n}: {count} → {', '.join(row['units'])} added to the goal")
        elif count:
            self.say(f"review round {n}: {count} still open after {review.MAX_ROUNDS} rounds — recorded for the morning")
        elif row['readable']:
            self.say(f"review round {n}: clean")
        return marker

    # ------------------------------------------------------------ waits
    def wait_limit(self, st, res, ad=None, cap=None):
        """Park the lane until the limit in `res` resets (parsed by `ad`), but no later than `cap`."""
        text = core.ANSI_RE.sub('', str(res.get('result') or '') + ' ' + str(res.get('error') or '')).strip()
        at, kind = (ad or adapter(st)).reset(text)
        parsed = at is not None
        at = at or (core.now() + dt.timedelta(seconds=core.LIMIT_FALLBACK_SECS)).replace(microsecond=0)
        if cap and at > cap:
            at = cap  # the fallback's limit outlasts the main one: the main agent takes over at its reset
        return self.park(st, at, kind, text, parsed)

    def park(self, st, at, kind, text, parsed):
        until = at.isoformat(timespec='seconds')
        st['limit'] = {'until': until, 'kind': kind, 'raw': text[:300], 'parsed': parsed,
                       'since': core.now().isoformat(timespec='seconds')}
        core.set_doing(st, f'waiting for the {kind} limit to reset at {until[11:16]}',
                       f'limit until {until[11:16]}')
        core.save(st, self.s)
        core.event('limit', st, self.s, f"{kind} until {until[11:16]}{'' if parsed else ' (fallback)'}")
        core.notify(core.t('core.limit', goal=os.path.basename(st['goal']), cycle=st['cycle'], kind=kind,
                           at=until[11:16]) + ('' if parsed else core.t('core.limit_guess')))
        deadline = dt.datetime.fromisoformat(st['deadline'])
        if at >= deadline:
            core.finish(st, self.s, f'usage limit until {until[11:16]} runs past the deadline')
            return False
        secs = max(0.0, (at - core.now()).total_seconds()) + random.uniform(*jitter())  # lanes don't stampede
        label = kind if kind in ('session', 'weekly', 'opus', 'sonnet') else 'usage'  # not "legacy limit"
        self.say(f'{label} limit — waiting until {until[11:16]} (+jitter), then re-running cycle {st["cycle"]}')
        if not self.sleep_live(secs):
            return False
        st = self.load()
        st.pop('limit', None)
        core.save(st, self.s)
        core.event('limit', st, self.s, 'cleared (headless wait over)')
        return True

    def sleep_live(self, secs):
        """Sleep in steps while the lane stays live; False when it was stopped meanwhile."""
        end = time.time() + secs
        while True:
            st = self.load()
            if not st or st.get('status') not in core.LIVE + core.HELD:
                return False
            touch(self.s)  # a limit wait or a retry wait is not a dead runner
            left = end - time.time()
            if left <= 0:
                return True
            SLEEP(min(left, PAUSE_POLL))

    def block(self, st, res):
        text = core.ANSI_RE.sub('', str(res.get('result') or ''))[:300]
        core.release_awake(st)
        st['blocked_from'] = st['status']
        st['status'] = 'blocked'
        st['blocked'] = {'error': 'headless', 'raw': text, 'ts': int(time.time())}
        core.save(st, self.s)
        core.event('attention', st, self.s, f'blocked: {text[:200]}')
        core.notify(core.t('core.blocked', goal=os.path.basename(st['goal']), cycle=st['cycle'], err='account')
                    + f'\n{text[:200]}')
        self.say(f'BLOCKED: {text[:200]}')

    def summarize(self, st):
        res, rc = self.call(self.view(st)[1], core.summary_prompt(st), guard=False)
        text = str((res or {}).get('result') or '').strip()
        if not text:
            return
        path = os.path.join(core.STATE_DIR, f'{self.s}.summary.md')
        with open(path, 'w') as f:
            f.write(text + '\n')
        print(f'\n{text}\n\n(summary saved to {path})', file=self.out, flush=True)

    # ------------------------------------------------------------ the loop
    def run(self):
        failures = 0
        while True:
            st = self.load()
            if not st:
                return 1
            if st['status'] == 'paused':
                touch(self.s)
                SLEEP(PAUSE_POLL)
                continue
            if st['status'] in core.HELD:
                self.say(f"lane is {st['status']} — `NIGHTLANE_LANE={self.s} nightlane resume` lifts it")
                return 1
            if st['status'] not in ('running', 'stalled'):
                self.say(f"lane {st['status']}: {st.get('finished_reason') or ''}".rstrip())
                return 0
            why = core.budget_left(st)
            if why:
                core.finish(st, self.s, why)
                if not why.startswith(core.NO_SUMMARY):  # a spend cap means no extra summary run
                    self.summarize(self.load())
                return 0
            if st.get('move_back'):  # the supervisor moves this lane back into a tab: leave at the cycle boundary
                st['move_back_ready'] = int(time.time())
                core.save(st, self.s)  # still running: the tab takes the lane over, nothing reads it as finished
                self.say(f"moving back into a tab before cycle {st['cycle']} — the runner leaves, the tab goes on")
                return 0
            self.say(f"cycle {st['cycle']}/{st['max_cycles']} — {os.path.basename(st['goal'])}")
            kind, res = self.cycle(st)
            st = self.load()
            if not st or st.get('status') not in core.LIVE:
                continue  # stopped/blocked from outside while the agent ran → the top of the loop reports it
            on_fb = bool(st.get('fallback')) and self.ran == st.get('fallback_agent')
            if kind == 'limit':
                if on_fb:  # the fallback is limited too: wait for the sooner reset
                    self.wait_limit(st, res, agents.get(self.ran), dt.datetime.fromisoformat(st['fallback']['until']))
                elif not self.go_fallback(st, res):
                    self.wait_limit(st, res)  # then the top of the loop re-runs the same cycle (or reports the stop)
                continue
            if kind == 'blocked' and on_fb:
                self.fallback_blocked(st, res)
                continue
            if kind == 'blocked':
                self.block(st, res)
                return 1
            if kind == 'error':
                failures += 1
                self.say(f"cycle {st['cycle']}: agent run failed ({failures}/{RETRIES})"
                         + (f": {str(res.get('result'))[:200]}" if res else ''))
                if failures >= RETRIES:
                    core.release_awake(st)
                    st['status'] = 'stalled'
                    core.save(st, self.s)
                    core.event('stall', st, self.s, 'headless agent failed repeatedly')
                    core.notify(core.t('core.gaveup', goal=os.path.basename(st['goal']), cycle=st['cycle']))
                    self.say(f'STALLED — see {os.path.join(core.STATE_DIR, self.s + ".agent.log")}; '
                             f'run the same command again to continue')
                    return 1
                core.set_doing(st, f"waiting to retry cycle {st['cycle']} (agent run failed {failures}/{RETRIES})",
                               'retry wait')
                core.save(st, self.s)
                self.sleep_live(_num('NIGHTLANE_HEADLESS_RETRY_WAIT', 60) * failures)
                continue
            failures = 0
            if st['status'] == 'stalled':
                core.recover(st, self.s, 'a headless cycle finished')
            marker = self.account(st, res)
            st = self.load()
            marker = self.check_ticks(st, marker)
            st = self.load()
            if not st or st.get('status') not in core.LIVE:
                continue
            waiting = decide.end_of_cycle(st, self.s)  # only waiting units left → "needs you: <q>"
            core.save(st, self.s)
            if waiting:
                core.finish(st, self.s, waiting)
                self.summarize(self.load())
                return 0
            if marker in ('DONE', 'CONTINUE') and review.due(st) and not core.budget_left(st):
                marker = self.review(st)
                st = self.load()
                if not st or st.get('status') not in core.LIVE:
                    continue
            # never DONE with a unit open (stand-ins: closed below), nor over owner questions it never asked
            marker = review.hold_done(st, self.s, marker, reply=str(res.get('result') or ''))
            core.save(st, self.s)
            if marker == 'DONE':
                marker = self.final_check(st)
                st = self.load()
                if not st or st.get('status') not in core.LIVE:
                    continue
            if marker == 'DONE':
                review.close_stand_ins(st, self.s)  # after the final full run passed
                core.save(st, self.s)
                core.finish(st, self.s, core.done_reason(st))
                self.summarize(self.load())
                return 0
            why = review.refused_end(st)  # DONE refused twice in a row with nothing new ticked: stop, never as DONE
            if why:
                core.finish(st, self.s, why)
                self.summarize(self.load())
                return 0
            if (st.get('no_progress') or 0) >= core.NO_PROGRESS_LIMIT:
                core.finish(st, self.s, f'no progress in {core.NO_PROGRESS_LIMIT} cycles')
                self.summarize(self.load())
                return 0
            if marker is None:
                self.say(f"cycle {st['cycle']} ended without an NIGHTLANE marker — counting it, moving on")
            st['cycle'] += 1  # paused meanwhile → the top of the loop waits for `unpause`
            core.save(st, self.s)


class BgRunner(Runner):
    """The same lane loop, but every Claude Code run is a background session (`claude --bg`), so
    nothing is ever typed into a terminal. One fresh session per cycle; the missing-progress nudge and the final
    summary are one more session each (the nudge resumes the cycle's session). The runner polls
    `claude agents --json` every POLL seconds until the session is done, failed, waiting or gone, then reads its
    answer from `claude logs`. A fallback agent (codex, gemini) still runs as a plain process."""

    def call(self, st, prompt, resume=None, guard=True):
        if (st.get('agent') or 'claude') != 'claude':
            return Runner.call(self, st, prompt, resume=resume, guard=guard)
        from nightlane.backends import claude_bg as bg
        cwd = st.get('cwd') or None
        cur = self.load() or {}
        n = cur.get('cycle') or st.get('cycle') or 0
        key = f"{n}:{hashlib.sha1(f'{resume}|{prompt}'.encode()).hexdigest()[:10]}"
        sid = self.adopt(cur, key, cwd)
        if sid:
            self.say(f'cycle {n}: picking up background session {sid}, still open from the runner before')
        else:
            sid, why = bg.dispatch(cwd, prompt, name=bg.session_name(self.s, n), lane=self.s, model=st.get('model'),
                                   resume=resume, system=core.rules(st, self.s))
            if not sid:
                self.say(f'claude --bg did not start a session: {why}')
                return {'result': why or '', 'is_error': True, '_kind': 'error'}, 1
            self.say(f'cycle {n}: background session {sid} — watch it with `{bg.exe()} attach {sid}`')
            core.log(f'claude-bg session {sid} started for cycle {n}', self.s)
            if cur:
                cur['bg_session'] = sid  # U4 shows it
                cur['bg_open'] = {'id': sid, 'key': key}  # a respawned runner picks it up instead of a 2nd session
                core.save(cur, self.s)
        try:
            return self.watch(st, sid, prompt, cwd, guard)
        finally:
            cur = self.load()
            if cur and (cur.get('bg_open') or {}).get('id') == sid:
                cur.pop('bg_open', None)
                core.save(cur, self.s)

    def adopt(self, cur, key, cwd):
        """The session the previous runner started for this very call (same cycle, prompt and resume) while it is
        still working, waiting or done-but-unread → its id; else None (a fresh session is started)."""
        from nightlane.backends import claude_bg as bg
        o = cur.get('bg_open') if isinstance(cur.get('bg_open'), dict) else {}
        if not o.get('id') or o.get('key') != key:
            return None
        return o['id'] if bg.session_state(o['id'], cwd) in ('working', 'waiting', 'done') else None

    def watch(self, st, sid, prompt, cwd, guard):
        """Poll session `sid` until it ends → (result, rc) as Runner.call gives them."""
        from nightlane.backends import claude_bg as bg
        cur = st
        timeout = _num('NIGHTLANE_HEADLESS_TIMEOUT', DEFAULT_TIMEOUT)
        grace = _num('NIGHTLANE_BG_WAIT_GRACE', 600)  # a waiting session gets this long for the owner to answer
        unread_max = max(1, int(_num('NIGHTLANE_BG_UNREAD', 12)))
        waited = waiting = 0.0
        unread = 0
        while True:
            touch(self.s)
            state = bg.session_state(sid, cwd)
            if state is None:
                unread += 1
                if unread >= unread_max:
                    return self.ended(sid, 'error', f'`{bg.exe()} agents --json` did not answer {unread} times')
            else:
                unread = 0
            if state in ('done', 'failed'):
                return self.finished(sid, state, prompt, cwd)
            if state in ('stopped', 'gone'):
                return self.ended(sid, 'error', f'session {sid} is {state} (stopped outside nightlane, or lost)')
            if state == 'waiting':
                text = bg.result_text(bg.logs(sid), prompt)
                if bg.limit_in(text[-600:]):
                    bg.stop(sid)
                    return {'result': text[-600:], 'session_id': sid, '_kind': 'limit'}, 0
                if waiting >= grace:
                    bg.stop(sid)
                    return self.ended(sid, 'error', f'session {sid} waited for input {int(waiting)} s '
                                                    f'(answer it with `{bg.exe()} attach {sid}` next time)')
                if waiting == 0:
                    core.event('attention', cur or st, self.s, f'claude-bg session {sid} is waiting for input — '
                                                              f'`{bg.exe()} attach {sid}`')
            cur = self.load() or {}
            if guard and cur.get('status') not in core.LIVE:
                self.say(f'ending background session {sid} (the lane was stopped)')
                bg.stop(sid)
                return None, None
            if waited >= timeout:
                self.say(f'ending background session {sid} (timeout {int(timeout)} s)')
                bg.stop(sid)
                return None, None
            SLEEP(POLL)
            waited += POLL
            waiting = waiting + POLL if state == 'waiting' else 0.0

    def ended(self, sid, kind, why):
        self.say(why)
        return {'result': why, 'session_id': sid, 'is_error': True, '_kind': kind}, 1

    def finished(self, sid, state, prompt, cwd=None):
        """A done or failed session → its result, classified: a limit or a billing/auth stop near the end of the
        answer wins; otherwise done is 'ok' and failed is 'error'."""
        from nightlane.backends import claude_bg as bg
        raw = bg.logs(sid)
        text = bg.result_text(raw, prompt)
        end = text[-600:]
        kind = 'ok' if state == 'done' else 'error'
        if core.HARD_STOP_RE.search(end) or any(e in end for e in core.BLOCKING_ERRORS):
            kind = 'blocked'
        elif bg.limit_in(end):
            kind = 'limit'
        if raw is None and state == 'done':
            self.say(f'`{bg.exe()} logs {sid}` gave nothing — the cycle counts without a marker')
        row = bg.find(sid, bg.list_sessions(cwd)) or {}
        res = {'result': end if kind in ('limit', 'blocked') else text, '_kind': kind, 'is_error': kind != 'ok',
               '_marker': bg.end_marker(text) or '', 'bg_id': sid,
               'session_id': row.get('sessionId') or sid}  # the full id: what `--resume` wants for the nudge
        return res, 0 if kind == 'ok' else 1


def runner_for(st, s, out=None):
    """The lane's runner class: claude-bg lanes (`--claude-bg`) poll background sessions."""
    return (BgRunner if st.get('via') == 'claude-bg' else Runner)(s, out)


def start(a, out=None):
    goal = os.path.abspath(a.goal)
    why = agents.fallback_error(a)
    if why:
        print(why, file=sys.stderr)
        return 2
    if not os.path.isfile(goal):  # a folder is not a goal: a runner would call the agent every cycle for nothing
        print(f'goal file missing: {goal}', file=sys.stderr)
        return 2
    if not (goalfile.parse_goal(goal) or {}).get('total'):
        print(f'no units in {goal}: a unit line looks like - [ ] U1 <what>', file=sys.stderr)
        return 2
    s = lane_id(goal)
    hit = core.lane_in_the_way(goal, os.path.abspath(a.cwd or os.getcwd()), me=s)
    if hit:
        print(core.lane_in_the_way_text(hit), file=sys.stderr)
        return 2
    old = core.load(s)
    if old and old.get('status') in core.LIVE + core.HELD:
        if old.get('runner_pid') != os.getpid() and runner_state(old, s) != 'dead':
            print(f"already running: {goal} (cycle {old['cycle']}, pid {old['runner_pid']}) — "
                  f"`NIGHTLANE_LANE={s} nightlane stop` first", file=sys.stderr)
            return 1
        st = old  # the runner died (reboot, ctrl-c): pick the lane up where it was
        st.pop('interrupted', None)
        if st['status'] in ('stalled',) + core.HELD:
            st['status'] = 'running'
            for k in ('blocked', 'blocked_from', 'quarantined'):
                st.pop(k, None)
        msg = f"continuing lane {s} at cycle {st['cycle']}"
        base_line = ''
    else:
        if a.for_ is not None:
            secs = core.duration_secs(a.for_)
            if not secs:
                print(f'--for wants a duration like 6h, 90m or 1h30m (got {a.for_!r})', file=sys.stderr)
                return 2
            deadline = (core.now() + dt.timedelta(seconds=secs)).replace(microsecond=0)
        else:
            deadline = core.deadline_from(a.until or core.DEFAULT_UNTIL)
        progress = re.sub(r'\.md$', '', goal) + '-PROGRESS.md'
        if not os.path.exists(progress):
            with open(progress, 'w') as f:
                f.write(f'# Nightlane progress — {os.path.basename(goal)}\n\n')
        cwd = os.path.abspath(a.cwd or os.getcwd())
        repo = core.repo_root(cwd)
        st = {'status': 'running', 'goal': goal, 'progress': progress, 'cycle': 1, 'max_cycles': a.max_cycles,
              'max_agents': a.max_agents, 'agents_this_cycle': 0, 'started': core.now().isoformat(timespec='seconds'),
              'deadline': deadline.isoformat(timespec='seconds'), 'surface': s, 'workspace': None,
              'backend': 'headless', 'cwd': cwd, 'repo': repo, 'cycle_started': time.time(),
              'start_sha': core.head_sha(repo) if repo else None, 'start_units': core.units_done(goal),
              'start_next': core.progress_next(progress)}
        st['window'] = int((deadline - core.now()).total_seconds())  # a revive past the deadline gets this span again
        core.record_branch(st)
        carried = core.carry_lane_start(st, core.lane_for_goal(goal))  # before save(): the newest is the earlier run
        from nightlane import baseline  # only a new lane; a continued one keeps the baseline it has
        base_line = baseline.begin(st, s, core.STATE_DIR, no_flag=getattr(a, 'no_baseline', False))
        msg = f"lane {s} until {st['deadline'][11:16]}, ≤{a.max_cycles} cycles"
        core.event('start', st, s, f"{os.path.basename(goal)} headless until {st['deadline'][11:16]} "
                                   f"repo={repo or '-'} sha={(st['start_sha'] or '-')[:12]}")
        if carried:
            core.log(f'the lane started at {carried[:12]} in an earlier run on this branch: its commits since are its '
                     f'own', s)
    for k in ('model', 'permission_mode', 'agent_cmd', 'agent', 'allow_push', 'pr', 'fallback_agent', 'fallback_agent_cmd',
              'fallback_model'):
        v = getattr(a, k, None)
        if v:
            st[k] = v
    if getattr(a, 'claude_bg', False):  # kept on a continued lane, so a respawn stays bg
        st['via'] = 'claude-bg'
    review.remember_args(st, a)
    if getattr(a, 'fallback_agent', None):
        st.pop('fallback_off', None)  # a new command with a fallback gives it another chance
    if getattr(a, 'max_tokens', None) or getattr(a, 'max_cost', None) or 'max_tokens' not in st and 'max_cost_usd' not in st:
        core.set_caps(st, a)  # flags win; a continued lane keeps its caps unless new flags are given
    core.note_base(st)  # where the goal's Base: branch stood when this lane started (kept when continuing)
    from nightlane import launcher
    launcher.record(st)  # the tab that ran `nightlane run` hears how this lane ends
    keep_wants_tab(st)  # headless only because the tab backend did not answer: the supervisor brings it into a tab
    st['runner_pid'] = os.getpid()
    st['heartbeat'] = int(time.time())
    touch(s)
    core.keep_awake(st)
    core.save(st, s)
    core.log(f"START headless goal={goal} until={st['deadline']} cycles={st['max_cycles']} "
             f"model={st.get('model') or '-'}", s)
    if st.get('fallback_agent'):
        msg += f", fallback agent {st['fallback_agent']} during usage limits"
    blind = unpriced_agents(st)
    if blind:
        msg += (f". Note: {' and '.join(blind)} report{'s' if len(blind) == 1 else ''} no price, so --max-cost "
                f"doesn't count {'its' if len(blind) == 1 else 'their'} cycles; add --max-tokens to cap them")
    print(f'nightlane headless: {msg}{core.caps_text(st)}. Progress: {st["progress"]}\n'
          f'control it from any shell: NIGHTLANE_LANE={s} nightlane status|pause|unpause|stop', file=out or sys.stdout)
    if base_line:
        print(base_line, file=out or sys.stdout)
    news = core.base_news(st)  # the continued lane's base moved under the files it changed
    if news:
        print(news, file=out or sys.stdout)
    try:
        return runner_for(st, s, out).run()
    except KeyboardInterrupt:
        cur = core.load(s)
        if cur:
            core.release_awake(cur)
            cur['interrupted'] = int(time.time())  # the owner stopped it on purpose → no watchdog restart
            core.save(cur, s)
        core.log('runner interrupted (ctrl-c) — run the same command again to continue', s)
        print(f'\ninterrupted — run the same command again to continue lane {s}', file=out or sys.stdout)
        return 130


def cli(argv, out=None):
    p = core.Parser(prog='nightlane headless',
                                description='Run a lane with no terminal: one `claude -p` process per cycle.')
    core.add_limit_args(p)
    p.add_argument('--model', default=None, help='passed to the agent as --model')
    p.add_argument('--permission-mode', default=None,
                   help='passed to the agent as --permission-mode (e.g. auto or acceptEdits; bypassPermissions in a sandbox)')
    p.add_argument('--agent', choices=agents.NAMES, default=None,
                   help='the agent CLI: claude (default), codex (`codex exec --json`) or gemini '
                        '(`gemini --output-format json`)')
    p.add_argument('--agent-cmd', default=None,
                   help='the agent command (default: the --agent binary, or NIGHTLANE_AGENT_CMD / '
                        'NIGHTLANE_CODEX_CMD / NIGHTLANE_GEMINI_CMD)')
    p.add_argument('--cwd', default=None, help='the repo to work in (default: the current directory)')
    p.add_argument('--allow-push', action='store_true',
                   help='let the lane `git push` (the hook-bash guard blocks it; claude only, needs the hooks wired)')
    p.add_argument('--pr', action='store_true',
                   help='open a draft PR at the end (ready to merge or partial): nightlane pushes, not the agent')
    p.add_argument('--claude-bg', action='store_true',
                   help='experimental: run every cycle as a Claude Code background session (`claude --bg`)')
    p.add_argument('--no-baseline', action='store_true',
                   help="don't run the goal's Verify-all once at the start to learn which tests already fail")
    core.add_budget_args(p)
    agents.add_fallback_args(p)
    review.add_args(p)
    a = p.parse_args(argv)
    if sys.stdin.isatty():  # typed in a tab (not the detached runner `run` spawns, nor a respawn)
        from nightlane import run
        run.adopt_manager(out or sys.stdout, lane_id(a.goal))
    return start(a, out)
