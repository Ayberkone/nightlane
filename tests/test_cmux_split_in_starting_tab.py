"""Lanes open inside the starting tab — split once, then stack (mocked cmux CLI, temp state dir)."""
import json, os, stat, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
sys.path.insert(0, HERE)
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
from _fsutil import _r, _w  # noqa: E402
from nightlane import backends, core  # noqa: E402
from nightlane.backends import cmux_split  # noqa: E402
from nightlane.backends.cmux import CmuxBackend  # noqa: E402

# A cmux that keeps its tree in $FAKE_STATE. new-split adds a pane after the starting surface's pane, new-surface adds
# a tab to a pane; `split_fails` refuses splits; `no_pane_token` answers new-split with the surface only; `real_split`
# answers as cmux 0.65 does ("OK surface:N workspace:N") and `tree_lags` shows a new split pane one tree read late.
FAKE = '''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps(a) + "\\n")
p = os.environ["FAKE_STATE"]; st = json.load(open(p))
def opt(k):
    return a[a.index(k) + 1] if k in a else None
wss = st["tree"]["windows"][0]["workspaces"]
def new_surface():
    st["n"] = st.get("n", 10) + 1
    return {"id": "UUID-S%d" % st["n"], "ref": "surface:%d" % st["n"]}
if a[0] == "tree":
    print(json.dumps(st["tree"]))
    for w in wss:
        w["panes"] += st.pop("pending", {}).get(w["ref"], [])
elif a[0] == "new-split":
    if st.get("split_fails"):
        sys.stderr.write("Error: no such surface"); sys.exit(1)
    s = opt("--surface")
    for w in wss:
        if any(s in (x["id"], x["ref"]) for pn in w["panes"] for x in pn["surfaces"]):
            sf = new_surface(); st["n"] += 1
            pn = {"id": "UUID-P%d" % st["n"], "ref": "pane:%d" % st["n"], "surfaces": [sf]}
            if st.get("tree_lags"):
                st.setdefault("pending", {}).setdefault(w["ref"], []).append(pn)
            else:
                w["panes"].append(pn)
            if st.get("real_split"):
                print("OK " + sf["ref"] + " " + w["ref"])
            else:
                print("OK " + sf["ref"] + ("" if st.get("no_pane_token") else " " + pn["ref"] + " " + w["ref"]))
            break
    else:
        sys.stderr.write("Error: no such surface"); sys.exit(1)
elif a[0] == "new-surface":
    for w in wss:
        for pn in w["panes"]:
            if opt("--pane") in (pn["id"], pn["ref"]):
                sf = new_surface(); pn["surfaces"].append(sf); print("OK " + sf["ref"]); break
        else:
            continue
        break
    else:
        sys.stderr.write("Error: no such pane"); sys.exit(1)
elif a[0] == "new-workspace":
    print("OK workspace:7")
elif a[0] == "workspace-group" and a[1] == "list":
    print(json.dumps({"groups": []}))
elif a[0] == "workspace-group" and a[1] == "create":
    print("OK workspace_group:1")
elif a[0] == "read-screen":
    print("> ")
elif a[0] == "close-surface":
    if st.get("close_fails"):
        sys.stderr.write("Error: Cannot close the last surface"); sys.exit(1)
    for w in wss:
        for pn in w["panes"]:
            pn["surfaces"] = [x for x in pn["surfaces"] if opt("--surface") not in (x["id"], x["ref"])]
json.dump(st, open(p, "w"))
'''


class Split(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        exe = os.path.join(self.tmp, 'cmux'); _w(exe, FAKE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        self.log = os.path.join(self.tmp, 'calls'); self.state = os.path.join(self.tmp, 'cmux.json')
        self.sd = os.path.join(self.tmp, 'state'); os.makedirs(self.sd)
        self.cwd = os.path.join(self.tmp, 'my proj'); os.makedirs(self.cwd)
        self.set_cmux()
        env = {'CMUX_BUNDLED_CLI_PATH': exe, 'FAKE_LOG': self.log, 'FAKE_STATE': self.state,
               'CMUX_SURFACE_ID': 'UUID-MGR', 'CMUX_WORKSPACE_ID': 'UUID-WS1', 'NIGHTLANE_CMUX_GROUP': 'off',
               'HOME': self.tmp, 'NIGHTLANE_STATE_DIR': self.sd}
        p = mock.patch.dict(os.environ, env); p.start(); self.addCleanup(p.stop)
        os.environ['NIGHTLANE_CMUX_LAYOUT'] = 'stack'  # tile is the default now; these are the stack mode's tests
        p = mock.patch.object(core, 'STATE_DIR', self.sd); p.start(); self.addCleanup(p.stop)
        self.b = CmuxBackend(); self.b.snap_wait = 0
        p = mock.patch.object(cmux_split, 'TREE_WAIT', 0); p.start(); self.addCleanup(p.stop)

    def set_cmux(self, **extra):
        st = {'tree': {'windows': [{'workspaces': [
            {'id': 'UUID-WS1', 'ref': 'workspace:1', 'title': 'manager',
             'panes': [{'id': 'UUID-P1', 'ref': 'pane:1', 'surfaces': [{'id': 'UUID-MGR', 'ref': 'surface:1'}]}]}]}]}}
        st.update(extra)
        _w(self.state, json.dumps(st))

    def patch_cmux(self, **kv):
        st = json.loads(_r(self.state)); st.update(kv); _w(self.state, json.dumps(st))

    def calls(self, verb=None):
        cs = [json.loads(x) for x in _r(self.log).splitlines()] if os.path.exists(self.log) else []
        return [c for c in cs if verb is None or c[0] == verb]

    def open(self, name='batch-tabs', command='claude go'):
        return self.b.new_tab(cwd=self.cwd, command=command, name=name, description='b · g.md')

    # ---- opening
    def test_first_lane_splits_the_starting_tab_right_with_cd(self):
        s = self.open()
        self.assertEqual(s, 'surface:11')
        sp = self.calls('new-split')
        self.assertEqual(len(sp), 1)
        self.assertEqual(sp[0][:4], ['new-split', 'right', '--surface', 'UUID-MGR'])
        cmd = sp[0][sp[0].index('--command') + 1]
        self.assertEqual(cmd, f"cd '{self.cwd}' && claude go")
        self.assertEqual(self.calls('new-workspace'), [])

    def test_second_lane_stacks_in_the_same_pane(self):
        self.open()
        s2 = self.open(name='fix-login')
        self.assertEqual(len(self.calls('new-split')), 1)
        ns = self.calls('new-surface')
        self.assertEqual(len(ns), 1)
        self.assertEqual(ns[0][ns[0].index('--pane') + 1], 'pane:12')
        self.assertIn(f"cd '{self.cwd}' && claude go", ns[0])
        self.assertTrue(s2.startswith('surface:'))

    def test_pane_found_from_the_tree_when_cmux_does_not_name_it(self):
        self.patch_cmux(no_pane_token=True)
        self.open(); self.open(name='two')
        ns = self.calls('new-surface')
        self.assertEqual(ns[0][ns[0].index('--pane') + 1], 'pane:12')

    def test_second_lane_stacks_when_the_tree_shows_the_split_late(self):
        # live check (cmux 0.65): new-split names no pane and the tree read right after it does not show the new tab
        self.patch_cmux(real_split=True, tree_lags=True)
        self.open()
        self.open(name='fix-login')
        self.assertEqual(len(self.calls('new-split')), 1)
        ns = self.calls('new-surface')
        self.assertEqual(len(ns), 1)
        self.assertEqual(ns[0][ns[0].index('--pane') + 1], 'pane:12')
        self.assertEqual(cmux_split.load()['panes']['UUID-MGR']['pane'], 'pane:12')

    def test_pane_learned_from_the_earlier_lane_when_the_tree_is_too_slow(self):
        self.patch_cmux(real_split=True, tree_lags=True)
        with mock.patch.object(cmux_split, 'TREE_TRIES', 1):
            self.open()
        self.assertEqual(cmux_split.load()['panes'], {})  # not known yet
        self.open(name='fix-login')
        self.assertEqual(len(self.calls('new-split')), 1)
        ns = self.calls('new-surface')
        self.assertEqual(ns[0][ns[0].index('--pane') + 1], 'pane:12')

    def test_lane_pane_gone_splits_again(self):
        self.open()
        st = json.loads(_r(self.state))
        st['tree']['windows'][0]['workspaces'][0]['panes'] = st['tree']['windows'][0]['workspaces'][0]['panes'][:1]
        _w(self.state, json.dumps(st))  # the owner closed the lane pane
        self.open(name='again')
        self.assertEqual(len(self.calls('new-split')), 2)
        self.assertEqual(self.calls('new-surface'), [])

    def test_not_started_from_a_cmux_tab_opens_a_workspace(self):
        os.environ.pop('CMUX_SURFACE_ID')
        self.assertEqual(self.open(), 'workspace:7')
        self.assertEqual(self.calls('new-split'), [])

    def test_split_refused_opens_a_workspace(self):
        self.patch_cmux(split_fails=True)
        self.assertEqual(self.open(), 'workspace:7')
        self.assertEqual(len(self.calls('new-split')), 1)

    def test_layout_workspace_never_splits(self):
        os.environ['NIGHTLANE_CMUX_LAYOUT'] = 'workspace'
        self.assertEqual(self.open(), 'workspace:7')
        self.assertEqual(self.calls('new-split'), [])

    def test_a_lane_starting_a_lane_opens_a_workspace(self):
        _w(os.path.join(self.sd, 'UUID-MGR.json'), json.dumps({'status': 'running', 'goal': '/x/NIGHTLANE-a.md'}))
        self.assertEqual(self.open(), 'workspace:7')
        self.assertEqual(self.calls('new-split'), [])

    def test_the_lane_is_known_by_its_uuid_and_its_ref(self):
        self.open()
        self.assertEqual(cmux_split.status_key('UUID-S11'), 'nightlane:batch-tabs')
        self.assertEqual(cmux_split.status_key('surface:11'), 'nightlane:batch-tabs')
        self.assertIsNone(cmux_split.lane('UUID-MGR'))

    # ---- living in a shared workspace
    def test_readiness_of_a_shared_lane_never_reads_workspace_signals(self):
        self.open()
        self.assertEqual(self.b.readiness('UUID-S11', 'UUID-WS1'), 'idle')
        self.assertFalse([c for c in self.calls() if c[:2] == ['workspace', 'status']])
        self.b.readiness('UUID-OWN', 'UUID-WS9')  # a lane with its own workspace still asks cmux
        self.assertTrue([c for c in self.calls() if c[:2] == ['workspace', 'status']])

    def test_two_lanes_pills_use_their_own_keys_and_no_bar(self):
        a = self.open(name='a'); b = self.open(name='b')
        self.b.set_status('UUID-WS1', 'running · a', progress=0.5, target=a)
        self.b.set_status('UUID-WS1', 'running · b', progress=0.2, target=b)
        keys = [c[1] for c in self.calls('set-status')]
        self.assertEqual(keys, ['nightlane:a', 'nightlane:b'])
        self.assertEqual(self.calls('set-progress'), [])
        self.b.log_line('UUID-WS1', 'x', target=a)
        lg = self.calls('log')[0]
        self.assertEqual(lg[lg.index('--source') + 1], 'nightlane:a')
        self.b.clear_status('UUID-WS1', target=a)
        self.assertEqual([c[1] for c in self.calls('clear-status')], ['nightlane:a'])
        self.assertEqual(self.calls('clear-progress'), [])

    def test_core_sidebar_paints_a_shared_lane_under_its_own_key(self):
        self.open()
        goal = os.path.join(self.tmp, 'NIGHTLANE-batch-tabs.md'); _w(goal, '- [x] U1 a\n- [ ] U2 b\n')
        backends.use(self.b); self.addCleanup(backends.use, None)
        with mock.patch.dict(os.environ, NIGHTLANE_CMUX_SIDEBAR='1'):
            st = {'goal': goal, 'status': 'running', 'cycle': 1, 'max_cycles': 5, 'workspace': 'UUID-WS1',
                  'backend': 'cmux'}
            self.assertTrue(core.sidebar(st, 'UUID-S11'))
        self.assertEqual(self.calls('set-status')[0][1], 'nightlane:batch-tabs')

    def test_close_never_closes_the_workspace(self):
        s = self.open()
        self.patch_cmux(close_fails=True)
        self.assertFalse(self.b.close_tab(s, 'UUID-WS1'))
        self.patch_cmux(close_fails=False)
        self.assertTrue(self.b.close_tab(s, 'UUID-WS1'))
        self.assertFalse([c for c in self.calls() if c[:2] == ['workspace', 'close']])
        self.assertIsNone(cmux_split.lane(s))  # forgotten once closed
        self.assertIsNone(cmux_split.lane('UUID-S11'))


if __name__ == '__main__':
    unittest.main()
