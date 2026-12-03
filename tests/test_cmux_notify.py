"""W46 U1: cmux notifications — the argv nightlane posts and the JSON shapes cmux build 113 answered with."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
from nightlane.backends import cmux_notify as cn  # noqa: E402

# Real output, 30 Nov 2026, cmux build 113 (`notify --json` then `list-notifications --json` on a throwaway workspace).
POST_OUT = '''{
  "id" : "7C07EB49-FB47-41AB-901F-B6173B032DF1",
  "surface_id" : "B31A75E7-2523-4627-8DA9-8530F05D4ED8",
  "workspace_id" : "C03A1351-C796-45DE-8231-D3680CCB0AC5"
}
'''
LIST_OUT = '''[
  {
    "body" : "probe question, ignore",
    "created_at" : "2026-11-30T11:55:48Z",
    "id" : "7C07EB49-FB47-41AB-901F-B6173B032DF1",
    "is_read" : false,
    "subtitle" : "u1",
    "surface_id" : "B31A75E7-2523-4627-8DA9-8530F05D4ED8",
    "tab_title" : "nl-probe-u1",
    "title" : "nightlane \\u00b7 probe",
    "workspace_id" : "C03A1351-C796-45DE-8231-D3680CCB0AC5"
  },
  {
    "body" : "Claude is waiting for your input",
    "created_at" : "2026-11-30T11:48:49Z",
    "id" : "A3DE002F-55A8-4E0D-AA65-762CF832D042",
    "is_read" : true,
    "subtitle" : "Waiting",
    "surface_id" : "76BE28B1-279E-4F19-BABA-AC195B01B0BA",
    "tab_title" : "other tab",
    "title" : "Claude Code",
    "workspace_id" : "081047B6-4864-455E-AB97-6851DC4F50EF"
  }
]
'''
DENIED = 'Error: ERROR: Access denied - only processes started inside cmux can connect\n'
SURFACE = 'B31A75E7-2523-4627-8DA9-8530F05D4ED8'


def proc(rc=0, out='', err=''):
    return subprocess.CompletedProcess([], rc, out, err)


class PostArgv(unittest.TestCase):
    def test_surface_title_subtitle_body_json(self):
        argv = cn.post_argv(SURFACE, 'nightlane · demo', 'notify', 'Which colour?\nRed or blue?')
        self.assertEqual(argv, ['notify', '--surface', SURFACE, '--title', 'nightlane · demo', '--subtitle', 'notify',
                                '--body', 'Which colour?\nRed or blue?', '--json'])

    def test_reply_and_quiet_flags(self):
        argv = cn.post_argv(SURFACE, 't', '', 'b', reply=True, desktop=False)
        self.assertIn('--reply', argv)
        self.assertEqual(argv[argv.index('--desktop') + 1], 'false')
        self.assertNotIn('--subtitle', argv)  # empty subtitle is left out, not sent as ""


class ParseShapes(unittest.TestCase):
    def test_post_answer_gives_the_id(self):
        self.assertEqual(cn.parse_post(POST_OUT), '7C07EB49-FB47-41AB-901F-B6173B032DF1')

    def test_post_answer_not_json_gives_none(self):
        self.assertIsNone(cn.parse_post('OK notification:1'))
        self.assertIsNone(cn.parse_post(''))

    def test_list_answer_keeps_every_field(self):
        rows = cn.parse_list(LIST_OUT)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['title'], 'nightlane · probe')
        self.assertFalse(rows[0]['is_read'])
        self.assertEqual(rows[0]['surface_id'], SURFACE)

    def test_list_filters_one_surface(self):
        rows = cn.parse_list(LIST_OUT, surface=SURFACE)
        self.assertEqual([r['id'] for r in rows], ['7C07EB49-FB47-41AB-901F-B6173B032DF1'])

    def test_list_answer_has_no_reply_text(self):
        # cmux types an inline reply into the tab and stores nothing: no row carries the owner's words.
        for row in cn.parse_list(LIST_OUT):
            self.assertFalse({'reply', 'reply_text', 'user_text', 'response'} & set(row))
        self.assertFalse(cn.REPLY_READ_BACK)

    def test_list_answer_garbage_gives_empty(self):
        self.assertEqual(cn.parse_list('not json'), [])
        self.assertEqual(cn.parse_list('{"id": "x"}'), [])
        self.assertEqual(cn.parse_list('[1, "x", {"id": "y"}]'), [{'id': 'y'}])


class Probe(unittest.TestCase):
    def test_probe_lists_rows_for_the_surface(self):
        calls = []

        def run(*args, timeout=None):
            calls.append(args)
            return proc(out=LIST_OUT)
        ok, rows = cn.probe(run, surface=SURFACE)
        self.assertTrue(ok)
        self.assertEqual(calls, [('list-notifications', '--json')])
        self.assertEqual(len(rows), 1)

    def test_outside_cmux_is_named(self):
        ok, why = cn.probe(lambda *a, **k: proc(rc=1, err=DENIED))
        self.assertFalse(ok)
        self.assertEqual(why, 'not started inside cmux')

    def test_other_failure_is_its_first_line(self):
        ok, why = cn.probe(lambda *a, **k: proc(rc=1, err='Error: socket gone\nmore'))
        self.assertFalse(ok)
        self.assertEqual(why, 'Error: socket gone')


# --- W46 U2: a lane's owner messages on its own tab ----------------------------------------------------------------

import json, shutil, tempfile  # noqa: E402
from unittest import mock  # noqa: E402
from nightlane import core, notify  # noqa: E402

LONG_Q = 'Which payment provider should checkout use, ' + 'and why ' * 80 + '— end of question?'


class FakeCmux:
    def __init__(self, rc=0, err=''):
        self.calls, self.rc, self.err = [], rc, err

    def run(self, *args, timeout=None):
        self.calls.append(list(args))
        return proc(self.rc, POST_OUT if not self.rc else '', self.err)

    def posts(self):
        return [c for c in self.calls if c[:1] == ['notify']]


class LaneOnTab(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, HOME=self.tmp, NIGHTLANE_STATE_DIR=os.path.join(self.tmp, 'state'),
                              NIGHTLANE_CONFIG=os.devnull, NIGHTLANE_NOTIFY_CMUX='auto', NIGHTLANE_NOTIFY_DESKTOP='1',
                              NIGHTLANE_NOTIFY_TELEGRAM_ENV=os.path.join(self.tmp, 'none.env'))
        env.start(); self.addCleanup(env.stop)
        for k in ('NIGHTLANE_NO_NOTIFY', 'NIGHTLANE_NOTIFY_NTFY', 'NIGHTLANE_NOTIFY_WEBHOOK'):
            os.environ.pop(k, None)
        repo = os.path.join(self.tmp, 'shop', '.claude', 'plans', 'active')
        os.makedirs(repo)
        self.goal = os.path.join(repo, 'NIGHTLANE-checkout.md')
        with open(self.goal, 'w') as f:
            f.write(f'# Goal\n\n## Units\n\n- [ ] U1 Pay page\n  - BLOCKED(owner): {LONG_Q} — since 2026-11-30\n')
        self.st = {'goal': self.goal, 'surface': SURFACE, 'backend': 'cmux', 'cycle': 3}
        self.cmux = FakeCmux()
        rp = mock.patch.object(cn, '_runner', lambda: self.cmux.run)
        rp.start(); self.addCleanup(rp.stop)
        self.popen = mock.patch.object(notify.subprocess, 'Popen')
        self.spawned = self.popen.start(); self.addCleanup(self.popen.stop)
        wp = mock.patch.object(notify.shutil, 'which', return_value='/usr/bin/osascript')
        wp.start(); self.addCleanup(wp.stop)

    def desktop_calls(self):
        return [c for c in self.spawned.call_args_list if c.args and c.args[0][0] in ('osascript', 'notify-send')]

    def test_one_line(self):
        self.assertEqual(cn.one_line('a\n\n b \nc'), 'a · b · c')
        self.assertEqual(cn.lane_message(self.st, 'x\ny')['body'], 'x · y')

    def test_names(self):
        self.assertEqual(cn.project(self.goal), 'shop')
        self.assertEqual(cn.short_name(self.goal), 'checkout')

    def test_question_goes_whole_to_the_lane_tab_and_no_osascript(self):
        core.notify('nightlane finished — model reported DONE\ngoal: x', self.st, asks=True)
        [post] = self.cmux.posts()
        self.assertEqual(post[post.index('--surface') + 1], SURFACE)
        self.assertEqual(post[post.index('--title') + 1], 'nightlane · shop')
        self.assertEqual(post[post.index('--subtitle') + 1], 'checkout')
        body = post[post.index('--body') + 1]
        self.assertIn(LONG_Q, body)  # never cut (W34)
        self.assertEqual(body, 'nightlane finished — model reported DONE · Questions for you: U1: ' + LONG_Q)
        self.assertNotIn('\n', body)  # cmux keeps only the first line of a body
        self.assertNotIn('--reply', post)
        self.assertEqual(self.desktop_calls(), [])

    def test_headless_lane_gets_the_desktop_banner_as_today(self):
        core.notify('stalled', dict(self.st, backend='headless'))
        self.assertEqual(self.cmux.posts(), [])
        self.assertEqual(len(self.desktop_calls()), 1)

    def test_no_lane_is_todays_behaviour(self):
        core.notify('hello')
        self.assertEqual(self.cmux.posts(), [])
        self.assertEqual(len(self.desktop_calls()), 1)

    def test_cmux_refusing_falls_back_to_the_desktop_banner(self):
        self.cmux.rc, self.cmux.err = 1, DENIED
        res = notify.send('q', lane=cn.lane_message(self.st, 'q'))
        self.assertEqual(res[0], {'kind': 'cmux', 'target': SURFACE, 'ok': False, 'detail': cn.DENIED})
        self.assertEqual(len(self.desktop_calls()), 1)

    def test_the_same_ask_twice_posts_once(self):
        core.notify('waiting', self.st, asks=True)
        core.notify('waiting', self.st, asks=True)
        self.assertEqual(len(self.cmux.posts()), 1)
        self.assertEqual(self.desktop_calls(), [])  # the second one was already on the tab: still no banner
        with open(os.path.join(self.tmp, 'state', cn.SENT_FILE)) as f:
            self.assertEqual(len(json.load(f)), 1)

    def test_a_new_message_posts_again(self):
        core.notify('first', self.st)
        core.notify('second', self.st)
        self.assertEqual(len(self.cmux.posts()), 2)

    def test_off_in_config_posts_nothing(self):
        os.environ['NIGHTLANE_NOTIFY_CMUX'] = 'off'
        core.notify('waiting', self.st, asks=True)
        self.assertEqual(self.cmux.posts(), [])
        self.assertEqual(len(self.desktop_calls()), 1)

    def test_desktop_off_keeps_the_cmux_banner_quiet(self):
        os.environ['NIGHTLANE_NOTIFY_DESKTOP'] = '0'
        core.notify('waiting', self.st)
        [post] = self.cmux.posts()
        self.assertEqual(post[post.index('--desktop') + 1], 'false')

    def test_no_surface_or_tmux_lane_is_not_posted(self):
        self.assertIsNone(cn.lane_message(dict(self.st, surface=''), 'x'))
        self.assertIsNone(cn.lane_message(dict(self.st, backend='tmux'), 'x'))
        self.assertIsNotNone(cn.lane_message({k: v for k, v in self.st.items() if k != 'backend'}, 'x'))  # v2 lane

    def test_supervisor_owner_alert_posts_the_questions_whole(self):
        from nightlane import supervisor
        m = {}
        supervisor.alert(m, 'owner:x:1', 'checkout: 1 units are waiting on you — cut…', 'en', wake=False,
                         st=self.st, head='1 units are waiting on you.', asks=True)
        supervisor.alert(m, 'owner:x:1', 'again', 'en', wake=False, st=self.st, asks=True)
        [post] = self.cmux.posts()
        self.assertIn(LONG_Q, post[post.index('--body') + 1])


if __name__ == '__main__':
    unittest.main()
