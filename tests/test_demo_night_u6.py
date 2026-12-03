"""fix-demo-night U6: docs/assets/demo.gif is the night of three lanes, recorded from docs/launch/demo.tape.

- the tape runs the three-lane night (not `--lanes 1`) in a clean shell: a temp HOME, no personal config, and none
  of the terminal/lane variables the demo itself drops (so `status` lists every lane, as the owner wants);
- it ends on the morning: the cross-lane headline (`nightlane report`), `nightlane status` and the lane whose bad
  tick the rules gate caught (`nightlane report --lane fix-rounding`), so the GIF's last frame is the report;
- the GIF is a GIF, at most 5 MB and at most 1200 px wide (GitHub shows the README about 880 px wide; wider
  recordings shrink the text below readable);
- the README's alt text describes the new GIF (three lanes, a rejected tick, VERIFIED), not the old usage-limit one."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os
import re
import struct
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, ROOT)
from nightlane import demo  # noqa: E402

TAPE = os.path.join(ROOT, 'docs', 'launch', 'demo.tape')
GIF = os.path.join(ROOT, 'docs', 'assets', 'demo.gif')
README = os.path.join(ROOT, 'README.md')


def _read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def shown_commands():
    """The commands typed while the recording is visible (between Show and the end, Hide blocks left out)."""
    cmds, hidden = [], True
    for line in _read(TAPE).splitlines():
        s = line.strip()
        if s == 'Hide':
            hidden = True
        elif s == 'Show':
            hidden = False
        elif s.startswith('Type ') and not hidden:
            cmds.append(re.match(r'Type\s+"(.*)"\s*$', s).group(1))
    return [c for c in cmds if not c.startswith('#')]


def hidden_setup():
    out, hidden = [], True
    for line in _read(TAPE).splitlines():
        s = line.strip()
        if s in ('Hide', 'Show'):
            hidden = s == 'Hide'
        elif s.startswith('Type ') and hidden:
            out.append(s)
    return '\n'.join(out)


class Tape(unittest.TestCase):
    def test_runs_the_night_not_the_single_lane_demo(self):
        demos = [c for c in shown_commands() if c.startswith('nightlane demo')]
        self.assertEqual(len(demos), 1, shown_commands())
        self.assertNotIn('--lanes 1', demos[0])
        self.assertIn('--dir /tmp/nightlane-demo', demos[0])  # kept, so the morning commands can read it

    def test_ends_on_the_morning_report(self):
        cmds = shown_commands()
        after = cmds[[i for i, c in enumerate(cmds) if c.startswith('nightlane demo')][0] + 1:]
        joined = ' ; '.join(after)
        self.assertIn('nightlane status', joined)
        self.assertRegex(joined, r'nightlane report(?! --lane)')  # the headline across the lanes
        self.assertTrue(after[-1].startswith('nightlane report --lane fix-rounding'), after)  # the rules-gate catch
        lines = _read(TAPE).rstrip().splitlines()
        self.assertRegex(lines[-1].strip(), r'^Sleep \d+(\.\d+)?s$')
        self.assertGreaterEqual(float(re.search(r'[\d.]+', lines[-1]).group()), 6)  # held on screen

    def test_clean_shell(self):
        setup = hidden_setup()
        self.assertIn('NIGHTLANE_CONFIG=/dev/null', setup)
        self.assertIn('HOME=$(mktemp -d', setup)
        self.assertIn('NIGHTLANE_STATE_DIR=/tmp/nightlane-demo/state', setup)
        unset = ' '.join(re.findall(r'unset ([A-Z_ ]+)', setup)).split()
        for var in demo.TERM_VARS:
            self.assertIn(var, unset)

    def test_morning_commands_exist(self):
        env = dict(os.environ, PYTHONPATH=ROOT)
        helped = subprocess.run([sys.executable, '-m', 'nightlane', 'report', '--help'], cwd=ROOT, env=env,
                                capture_output=True, text=True)
        self.assertEqual(helped.returncode, 0, helped.stderr)
        self.assertIn('--lane', helped.stdout)


class Gif(unittest.TestCase):
    def test_size_and_width(self):
        with open(GIF, 'rb') as f:
            head = f.read(10)
        self.assertIn(head[:6], (b'GIF87a', b'GIF89a'))
        width, height = struct.unpack('<HH', head[6:10])
        self.assertLessEqual(width, 1200)
        self.assertGreater(height, 0)
        self.assertLessEqual(os.path.getsize(GIF), 5 * 1024 * 1024)

    def test_shrink_step_is_written_down(self):
        # vhs alone writes ~6 MB for this night; the launch README says how the 5 MB GIF was made
        kit = _read(os.path.join(ROOT, 'docs', 'launch', 'README.md'))
        self.assertIn('ffmpeg -y -i docs/assets/demo.gif', kit)
        self.assertIn('palettegen=max_colors=64', kit)
        self.assertIn('docs/launch/README.md', _read(TAPE))

    def test_readme_alt_text_is_the_night(self):
        alt = re.search(r'!\[([^\]]*)\]\((?:https://raw\.githubusercontent\.com/Ayberkone/nightlane/main/)?'
                        r'docs/assets/demo\.gif\)', _read(README)).group(1)
        self.assertIn('three lanes', alt)
        self.assertIn('rejected', alt)
        self.assertIn('VERIFIED', alt)
        self.assertNotIn('usage limit', alt)


if __name__ == '__main__':
    unittest.main()
