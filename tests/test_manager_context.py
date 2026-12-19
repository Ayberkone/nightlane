"""A manager tab gets /cleared while its lanes run: its context never piles up to 300K.

19 Dec: a manager tab sat at ~300K tokens. Every reply ended "NOT safe to /clear — <lane> in flight; this tab gets its
finish/land notes", so tidy_manager (clears only after a `Safe` verdict) and wake_manager (clears before an event only
after `Safe`) never cleared it, and every lane event added more. That reason is wrong by design: lane state lives on
disk and every SUPERVISOR EVENT is self-contained. A manager that never writes a verdict was never cleared either.

Now: (a) the wake prompt asks for the verdict line and says a running lane, a note still to come or a pending land is
no reason; (b) a manager idle MGR_IDLE s at a context ≥ MGR_CTX gets ONE prompt (per session) to write what is only in
its chat to its own plan and end "Safe to /clear"; (c) its `Safe` answer is cleared after a short grace, not another
MGR_IDLE; (d) a `NOT safe` answer is left alone (one log line with its reason) until the context grew another
MGR_CTX_STEP; (e) below the threshold nothing changes; (f) `supervisor status` shows each manager's context.

Two throwaway git repos (each manager has its own plan file), a fake backend, a fake clock, fake transcripts. No real
tab is read or typed into, nothing sleeps."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import io, json, os, shutil, subprocess, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

from nightlane import backends, core, supervisor  # noqa: E402
from nightlane.backends.fake import FakeBackend  # noqa: E402

T0 = 1_800_000_000  # fixed fake clock
RULE = '─' * 40
WHY = 'the owner said 40 EUR a seat in this chat, not yet in the plan'
LANE_WHY = 'lane x in flight; this tab gets its finish/land notes'


def screen(reply, draft=''):
    """A manager tab at its prompt: the end of its last reply, then the prompt box (empty, or holding a draft)."""
    return f'{reply}\n{RULE}\n> {draft}\n{RULE}\n'


NOT_SAFE = screen(f'two lanes run.\nNOT safe to /clear — {LANE_WHY}')
NO_VERDICT = screen('two lanes run, nothing to start.')
SAFE_AFTER = screen('wrote the open items to the plan.\nSafe to /clear')
NOT_SAFE_AGAIN = screen(f'wrote the rest to the plan.\nNOT safe to /clear — {WHY}')
DRAFTED = screen(f'two lanes run.\nNOT safe to /clear — {LANE_WHY}', draft='half typed note to the manager')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, check=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                                   GIT_COMMITTER_EMAIL='t@t')).stdout.strip()


def turn(tokens, sidechain=False):
    """One assistant transcript entry whose usage adds up to `tokens` of context."""
    return {'type': 'assistant', 'isSidechain': sidechain,
            'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'ok'}],
                        'usage': {'input_tokens': 5, 'cache_creation_input_tokens': 1995,
                                  'cache_read_input_tokens': tokens - 2000, 'output_tokens': 300}}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'state'); sup = os.path.join(self.state, 'supervisor'); os.makedirs(sup)
        envp = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=self.state, NIGHTLANE_SUP_NO_DAEMON='1',
                               NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_LANG='en', NIGHTLANE_NO_NOTIFY='1')
        envp.start(); self.addCleanup(envp.stop)
        self.fake = FakeBackend(screens={'TA': NOT_SAFE, 'TB': NO_VERDICT}, ready={'TA': 'idle', 'TB': 'idle'},
                                agents={'TA': 'agent', 'TB': 'agent'})
        backends.use(self.fake)
        self.addCleanup(backends.use, None)
        for p in (mock.patch.object(core, 'STATE_DIR', self.state), mock.patch.object(supervisor, 'SUP_DIR', sup),
                  mock.patch.object(supervisor, 'QUEUE', os.path.join(sup, 'queue.json')),
                  mock.patch.object(supervisor, 'MEM', os.path.join(sup, 'mem.json')),
                  mock.patch.object(supervisor, 'PID', os.path.join(sup, 'pid')),
                  mock.patch.object(supervisor, 'HEARTBEAT', os.path.join(sup, 'heartbeat.json')),
                  mock.patch.object(supervisor, 'LOG', os.path.join(sup, 'log')),
                  mock.patch.object(supervisor, 'MGR_IDLE', 900), mock.patch.object(supervisor, 'CLEAR_WAIT', 0),
                  mock.patch.object(supervisor, 'MGR_NUDGE', 10**9),
                  mock.patch.object(core, 'notify', lambda *a, **k: None),
                  mock.patch.object(supervisor.ap, 'notify', lambda *a, **k: None)):
            p.start(); self.addCleanup(p.stop)
        self.repos, self.plans = {}, {}
        for k in ('a', 'b'):
            r = os.path.join(self.tmp, f'repo-{k}'); os.makedirs(os.path.join(r, 'docs', 'private'))
            git(r, 'init', '-q', '-b', 'main')
            _fsutil._w(os.path.join(r, 'README.md'), f'# project {k}\n')
            git(r, 'add', '-A'); git(r, 'commit', '-qm', 'init')
            self.repos[k] = r
            self.plans[k] = os.path.join(r, 'docs', 'private', f'PLAN-{k}.md')
            _fsutil._w(self.plans[k], f'# plan {k}\n')
        # TB registered last (the legacy single `manager_surface`); TA is only in `managers`
        self.q = {'manager_surface': 'TB', 'handoff': self.plans['b'],
                  'managers': {self.repos['a']: {'surface': 'TA', 'handoff': self.plans['a']},
                               self.repos['b']: {'surface': 'TB', 'handoff': self.plans['b']}}}
        _fsutil._wj(supervisor.QUEUE, self.q)
        self.mem = {}
        self.context('TA', 212_000)
        self.context('TB', 40_000)

    # --- fakes -----------------------------------------------------------------------------------------------------
    def context(self, tab, tokens, session='s1', grow=False):
        """Tab `tab`'s session transcript (as the hooks record it): its last main-thread turn holds `tokens` of
        context; a side-chain turn after it is far bigger and must not count. `grow` appends to the transcript."""
        path = os.path.join(self.tmp, f'{tab}-{session}.jsonl')
        lines = [{'type': 'user', 'message': {'role': 'user', 'content': 'go'}}, turn(tokens),
                 turn(900_000, sidechain=True)]
        with open(path, 'a' if grow else 'w') as f:
            f.write(''.join(json.dumps(x) + '\n' for x in lines))
        sp = core.tab_session_path(tab)
        os.makedirs(os.path.dirname(sp), exist_ok=True)
        _fsutil._wj(sp, {'session': session, 'transcript': path, 'prompted': False})
        return path

    def tick(self, k):
        """One supervisor round at T0 + 60·k; its memory goes through JSON, as the run loop saves and reloads it."""
        at = T0 + 60 * k
        with mock.patch('time.time', return_value=at):
            supervisor.tidy_manager(self.q, self.mem, at)
        self.mem = json.loads(json.dumps(self.mem))

    def run_ticks(self, ks):
        for k in ks:
            self.tick(k)

    def pastes(self, tab='TA'):
        return [c[2] for c in self.fake.calls if c[0] == 'paste' and c[1] == tab]

    def clears(self, tab='TA'):
        return [c for c in self.fake.calls if c[0] == 'send_text' and c[1] == tab and c[2] == '/clear']

    def log(self):
        return _fsutil._r(supervisor.LOG).splitlines() if os.path.exists(supervisor.LOG) else []

    def prompted_at(self, ks):
        """Run ticks `ks`; the tick at which the first context prompt went into TA (None: never)."""
        for k in ks:
            self.tick(k)
            if self.pastes():
                return k
        return None


class Reader(Base):
    """core.transcript_context: the last main-thread assistant turn's input + cache-creation + cache-read tokens."""
    def test_sums_the_last_main_thread_turn_and_skips_side_chains(self):
        self.assertEqual(core.transcript_context(self.context('TA', 212_000)), 212_000)

    def test_a_missing_or_turnless_transcript_is_none(self):
        self.assertIsNone(core.transcript_context(os.path.join(self.tmp, 'gone.jsonl')))
        p = os.path.join(self.tmp, 'empty.jsonl')
        _fsutil._w(p, json.dumps({'type': 'user', 'message': {'role': 'user', 'content': 'hi'}}) + '\n')
        self.assertIsNone(core.transcript_context(p))

    def test_reads_only_the_tail_of_a_big_transcript(self):
        p = self.context('TA', 120_000)
        with open(p, 'a') as f:  # several MiB of old turns, then the last one
            for _ in range(4000):
                f.write(json.dumps({'type': 'user', 'message': {'role': 'user', 'content': 'x' * 1000}}) + '\n')
            f.write(json.dumps(turn(187_000)) + '\n')
        self.assertGreater(os.path.getsize(p), 3 * 1024 * 1024)
        real = open
        sizes = []

        class Spy:
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

            def read(self, n=-1):
                data = self.f.read(n)
                sizes.append(len(data))
                return data

            def __getattr__(self, name):
                return getattr(self.f, name)

        def spy_open(path, *a, **k):
            f = real(path, *a, **k)
            return Spy(f) if path == p else f
        with mock.patch('builtins.open', spy_open):
            self.assertEqual(core.transcript_context(p), 187_000)
        self.assertLess(sum(sizes), 3 * 1024 * 1024, 'the whole transcript was read')


class WakeAsksForTheVerdict(Base):
    """(a) every SUPERVISOR EVENT asks for the verdict line and says lane state is no reason to keep the chat."""
    def test_the_wake_prompt_asks_for_the_verdict_and_says_a_running_lane_is_no_reason(self):
        self.fake.screens['TA'] = NO_VERDICT  # no `Safe`: the wake clears nothing first
        with mock.patch('time.time', return_value=T0):
            self.assertTrue(supervisor.wake_manager('TA', 'lane x finished.', dict(self.q, handoff=self.plans['a'])))
        p = self.pastes()
        self.assertEqual(len(p), 1, self.fake.calls)
        for words in ('Safe to /clear', 'NOT safe to /clear —', 'only in this chat', 'running lane', 'no reason',
                      'self-contained'):
            self.assertIn(words, p[0])


class OnePromptPerSession(Base):
    """(b) idle ≥ MGR_IDLE at a context ≥ MGR_CTX after a `NOT safe` (or no) verdict → ONE prompt, its own plan."""
    def test_a_big_idle_manager_gets_one_prompt_naming_its_size_and_its_own_plan(self):
        k = self.prompted_at(range(40))
        self.assertIsNotNone(k, self.fake.calls)
        self.assertGreaterEqual(60 * k, 900, 'prompted before the tab sat MGR_IDLE s unchanged')
        self.run_ticks(range(k + 1, k + 40))  # the same session: never again
        p = self.pastes()
        self.assertEqual(len(p), 1, p)
        self.assertIn('212K', p[0])
        self.assertIn(self.plans['a'], p[0])
        self.assertNotIn(self.plans['b'], p[0])
        self.assertIn('Safe to /clear', p[0])
        self.assertEqual(self.pastes('TB'), [], 'TB is small: nothing for it')
        self.assertEqual(self.clears(), [], 'a NOT safe verdict is never cleared by nightlane')

    def test_a_manager_that_never_writes_a_verdict_is_asked_too(self):
        self.fake.screens['TA'] = NO_VERDICT
        self.assertIsNotNone(self.prompted_at(range(40)), self.fake.calls)

    def test_the_legacy_manager_with_no_plan_of_its_own_is_never_told_another_projects_plan(self):
        self.q['managers'][self.repos['b']]['handoff'] = None
        self.q['handoff'] = self.plans['a']  # whichever project registered last
        self.context('TA', 40_000)
        self.context('TB', 230_000)
        self.run_ticks(range(40))
        p = self.pastes('TB')
        self.assertEqual(len(p), 1, self.fake.calls)
        self.assertNotIn(self.plans['a'], p[0])
        self.assertIn('230K', p[0])

    def test_the_episode_is_kept_by_session_so_a_restart_does_not_ask_again(self):
        k = self.prompted_at(range(40))
        self.assertIsNotNone(k)
        kept = json.dumps(self.mem) + ''.join(
            _fsutil._r(os.path.join(supervisor.SUP_DIR, f)) for f in os.listdir(supervisor.SUP_DIR) if f.endswith('.json'))
        self.assertIn('s1', kept, 'the episode (its session id) must live in the supervisor memory or state')

    def test_a_new_session_after_a_clear_is_a_new_episode(self):
        k = self.prompted_at(range(40))
        self.context('TA', 260_000, session='s2')  # the owner cleared it by hand; the new chat grew big again
        self.fake.screens['TA'] = NOT_SAFE.replace('two lanes', 'three lanes')
        self.run_ticks(range(k + 1, k + 40))
        self.assertEqual(len(self.pastes()), 2, self.fake.calls)

    def test_not_typed_over_a_draft(self):
        self.fake.screens['TA'] = DRAFTED
        self.run_ticks(range(40))
        self.assertEqual(self.fake.sent(), [], 'typed into the owner\'s draft')

    def test_not_typed_into_a_running_reply(self):
        self.fake.ready['TA'] = 'busy'
        self.run_ticks(range(40))
        self.assertEqual(self.pastes(), [])

    def test_not_typed_into_a_shell(self):
        self.fake.agents['TA'] = 'shell'
        self.run_ticks(range(40))
        self.assertEqual(self.pastes(), [])

    def test_off_disables_it(self):
        with mock.patch.object(supervisor, 'MGR_CTX', 0):
            self.run_ticks(range(40))
        self.assertEqual(self.pastes(), [])


class SafeAnswerIsCleared(Base):
    """(c) after the context prompt, a `Safe` answer is cleared after a short grace, not another MGR_IDLE."""
    def test_safe_after_the_prompt_is_cleared_within_a_couple_of_minutes(self):
        k = self.prompted_at(range(40))
        self.assertIsNotNone(k)
        self.fake.screens['TA'] = SAFE_AFTER  # the manager wrote its chat-only items to the plan
        for j in range(k + 1, k + 4):
            self.tick(j)
        self.assertEqual(len(self.clears()), 1, self.fake.calls)

    def test_the_grace_still_needs_an_idle_tab_with_an_empty_prompt(self):
        k = self.prompted_at(range(40))
        self.fake.screens['TA'] = screen('wrote the open items to the plan.\nSafe to /clear', draft='wait')
        self.run_ticks(range(k + 1, k + 10))
        self.assertEqual(self.clears(), [])


class NotSafeAnswerIsLeftAlone(Base):
    """(d) a manager that answers `NOT safe` again keeps its chat: one log line with its reason, asked again only once
    its context has grown another MGR_CTX_STEP."""
    def test_not_safe_again_is_left_alone_with_one_log_line(self):
        k = self.prompted_at(range(40))
        self.assertIsNotNone(k)
        self.fake.screens['TA'] = NOT_SAFE_AGAIN
        self.run_ticks(range(k + 1, k + 60))
        self.assertEqual(self.clears(), [])
        self.assertEqual(len(self.pastes()), 1)
        said = [ln for ln in self.log() if WHY in ln]
        self.assertEqual(len(said), 1, self.log())
        self.assertIn('TA', said[0])

    def test_asked_again_only_after_another_step_of_growth(self):
        k = self.prompted_at(range(40))
        self.fake.screens['TA'] = NOT_SAFE_AGAIN
        self.run_ticks(range(k + 1, k + 30))
        self.context('TA', 240_000, grow=True)  # +28K: under the step
        self.fake.screens['TA'] = NOT_SAFE_AGAIN.replace('the rest', 'more')
        self.run_ticks(range(k + 30, k + 60))
        self.assertEqual(len(self.pastes()), 1, 'asked again before the context grew another step')
        self.context('TA', 263_000, grow=True)  # +51K since the prompt
        self.fake.screens['TA'] = NOT_SAFE_AGAIN.replace('the rest', 'all of it')
        self.run_ticks(range(k + 60, k + 90))
        p = self.pastes()
        self.assertEqual(len(p), 2, self.fake.calls)
        self.assertIn('263K', p[1])


class BelowTheThreshold(Base):
    """(e) under MGR_CTX nothing changes from today."""
    def test_a_small_manager_is_never_prompted(self):
        self.context('TA', 100_000)
        self.run_ticks(range(60))
        self.assertEqual(self.fake.sent(), [])

    def test_the_legacy_safe_clear_still_waits_the_full_idle_time(self):
        self.q = {'manager_surface': 'TB'}
        self.fake.screens['TB'] = SAFE_AFTER
        first = None
        for k in range(30):
            self.tick(k)
            if first is None and self.clears('TB'):
                first = k
        self.assertIsNotNone(first, self.fake.calls)
        self.assertGreaterEqual(60 * first, 900)
        self.assertEqual(self.pastes('TB'), [])


class Status(Base):
    """(f) `supervisor status` shows each manager's context and why it was not cleared."""
    def status(self):
        out = io.StringIO()
        with redirect_stdout(out):
            supervisor.cli(['status'])
        return out.getvalue().splitlines()

    def test_status_shows_the_context_and_the_not_safe_reason(self):
        self.fake.screens['TA'] = NOT_SAFE_AGAIN
        lines = [ln for ln in self.status() if 'manager TA: context' in ln]
        self.assertEqual(len(lines), 1, self.status())
        self.assertIn('212K', lines[0])
        self.assertIn(f'NOT safe: {WHY}', lines[0])

    def test_nothing_when_the_transcript_cannot_be_read(self):
        os.remove(_fsutil._rj(core.tab_session_path('TB'))['transcript'])
        lines = self.status()
        self.assertEqual([ln for ln in lines if 'manager TB: context' in ln], [], lines)
        self.assertEqual(len([ln for ln in lines if 'manager TA: context' in ln]), 1, lines)


if __name__ == '__main__':
    unittest.main()
