"""Only a command the reply's tool shell started holds the long-turn alert back. An MCP
server (or anything else the agent starts directly, and what runs below it) using CPU beside an idle reply is not
"running tests": the alert still comes. Fake process tables only (never the real `ps`)."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import os, sys, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, ROOT)
from nightlane import proctree  # noqa: E402
import test_long_turn_running_tests as u1  # noqa: E402


def table(mcp_cpu, tool_cpu=None, tty='ttys004'):
    """login zsh → claude → {MCP servers (node, uvx → python, npx → sh → node, a browser under an MCP), the Bash
    tool's zsh → command}."""
    rows = [
        (500, 1, tty, '0:00.10', '-zsh'),
        (501, 500, tty, '12:30.50', 'claude --dangerously-skip-permissions'),
        (503, 501, '??', mcp_cpu, 'node /opt/mcp/server.js'),
        (510, 501, '??', mcp_cpu, 'uvx some-mcp'),
        (511, 510, '??', mcp_cpu, 'python -m some_mcp'),
        (520, 501, '??', mcp_cpu, 'npm exec @scope/mcp'),
        (521, 520, '??', mcp_cpu, 'sh -c mcp-server'),
        (522, 521, '??', mcp_cpu, 'node mcp-server'),
        (530, 503, '??', mcp_cpu, '/Applications/Chrome.app/Contents/MacOS/Chrome --headless'),
        (540, 501, tty, '0:00.02', '/bin/zsh -c -l source ~/.zshrc; eval python3 -m unittest'),
    ]
    if tool_cpu is not None:
        rows.append((541, 540, tty, tool_cpu, 'python3 -m unittest discover -s tests'))
    return ''.join(f'{p:>5} {pp:>5} {t:<8} {c:>10} {cmd}\n' for p, pp, t, c, cmd in rows)


class Commands(unittest.TestCase):
    def test_only_the_tool_shells_children_count(self):
        rows = proctree.parse(table('1:00.00', '1:00.00'))
        self.assertEqual([r['pid'] for r in proctree.commands(rows, [500])], [541])

    def test_busy_mcp_beside_an_idle_reply_is_not_busy(self):
        rows0 = proctree.parse(table('1:00.00'))
        _, prev = proctree.busy(rows0, [500], None)
        row, _ = proctree.busy(proctree.parse(table('9:00.00')), [500], prev)
        self.assertIsNone(row)

    def test_busy_tool_command_still_counts_beside_a_busy_mcp(self):
        _, prev = proctree.busy(proctree.parse(table('1:00.00', '1:00.00')), [500], None)
        row, _ = proctree.busy(proctree.parse(table('9:00.00', '2:00.00')), [500], prev)
        self.assertEqual(row['pid'], 541)

    def test_agent_as_root_and_no_agent_above(self):
        rows = proctree.parse(table('1:00.00', '1:00.00'))
        self.assertEqual([r['pid'] for r in proctree.commands(rows, [501])], [541])  # headless: runner pid = agent
        self.assertEqual(proctree.commands(rows, [503]), [])  # an MCP's tree, no agent above: never a command


class Alert(u1.LongTurnTests):
    """The U1 harness (fake cmux tab, fake `ps`, injected clock) with a busy MCP server and no tool command."""

    def test_busy_mcp_server_beside_idle_reply_alerts(self):
        self.tick(28, table('1:00.00'), prime=False)
        mark = self.tick(31, table('4:00.00'))  # the MCP gained 3 CPU minutes; the reply runs nothing
        self.assertEqual(mark['kind'], 'busy')
        self.assertNotIn('cmd', mark)
        self.assertEqual(len(self.notified), 1)


# the inherited running-tests cases run in their own module; here only the tool-shell case
for _n in [n for n in dir(u1.LongTurnTests) if n.startswith('test_')]:
    setattr(Alert, _n, None)


if __name__ == '__main__':
    unittest.main()
