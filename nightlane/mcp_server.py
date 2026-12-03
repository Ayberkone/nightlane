"""`nightlane mcp`: a stdlib MCP server over stdio (v3 U24), so any agent or IDE can watch and steer lanes.

Transport: newline-delimited JSON-RPC 2.0 on stdin/stdout, one message per line, logs on stderr
(https://modelcontextprotocol.io/specification/2025-11-25/basic/transports). Two eras on one process (U37):
- legacy (2025-11-25 and older): `initialize` → `notifications/initialized`, version negotiation as in
  .../basic/lifecycle;
- stateless 2026-07-28: no handshake, each request carries `_meta["io.modelcontextprotocol/protocolVersion"]` and
  `clientCapabilities`; `server/discover`; -32022 with `data: {supported, requested}` for a version we don't speak
  (https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning, .../server/discover).
Tools: .../server/tools.

Tools: status, report, verify (read-only); pause, resume, queue (change lane/supervisor state). They call the same
code as the CLI, so `pause` here is exactly `NIGHTLANE_LANE=<lane> nightlane pause`.
"""
import contextlib
import io
import json
import os
import re
import sys
import time

from nightlane import __version__

# legacy (handshake) revisions, newest first; an unknown requested version gets the newest (the spec: reply with one
# we support)
PROTOCOL_VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
# stateless revisions (v3 U37): no handshake, every request names its version in _meta
# (https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning)
MODERN_VERSIONS = ('2026-07-28',)
SUPPORTED_VERSIONS = MODERN_VERSIONS + PROTOCOL_VERSIONS
META_VERSION = 'io.modelcontextprotocol/protocolVersion'
META_CLIENT_CAPS = 'io.modelcontextprotocol/clientCapabilities'
META_SERVER_INFO = 'io.modelcontextprotocol/serverInfo'
DISCOVER_TTL_MS = 3600 * 1000  # our tools and capabilities never change while the process lives
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603
UNSUPPORTED_PROTOCOL_VERSION = -32022
SERVER_INFO = {'name': 'nightlane', 'title': 'nightlane', 'version': __version__}
CAPABILITIES = {'tools': {'listChanged': False}}
LANE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:@%+-]{0,199}$')

INSTRUCTIONS = (
    'nightlane runs coding agents unattended through bounded cycles and keeps only the progress git can prove. '
    'Use status to list lanes (each has a lane id), report for the morning report, verify to audit any goal file '
    'against git (VERIFIED vs CLAIMED), pause/resume to hold or continue a lane, queue to chain a goal after a lane. '
    'Pass absolute paths.')

_LANE = {'type': 'string', 'description': 'lane id from the status tool; may be omitted when exactly one lane is live'}
TOOLS = [
    {'name': 'status', 'title': 'Lane status',
     'description': 'List every nightlane lane (id, status, units proven by git / claimed / total, cycle, goal, '
                    'deadline, why it finished), '
                    'or the full state of one lane.',
     'inputSchema': {'type': 'object', 'properties': {'lane': {'type': 'string', 'description': 'one lane id'}},
                     'additionalProperties': False},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'report', 'title': 'Morning report',
     'description': 'The morning report: per lane what git proves (VERIFIED), what is only CLAIMED, '
                    'and what needs the owner.',
     'inputSchema': {'type': 'object', 'properties': {
         'since': {'type': 'string', 'description': 'a duration like 12h or 90m (default 12h)'},
         'lang': {'type': 'string', 'enum': ['en', 'tr']}}, 'additionalProperties': False},
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'verify', 'title': 'Verify a goal file',
     'description': 'Audit a goal file against its git repo, whoever ran the agent: each ticked unit is VERIFIED '
                    '(its `done: <sha>` is a real commit) or only CLAIMED, plus suspicious ticks. '
                    'run_verify=true also runs each unit\'s `verify:` command in the repo.',
     'inputSchema': {'type': 'object', 'properties': {
         'goal': {'type': 'string', 'description': 'path to the goal .md file'},
         'repo': {'type': 'string', 'description': 'the git repo (default: the one holding the goal file)'},
         'run_verify': {'type': 'boolean', 'description': 'also run the verify: commands (default false)'},
         'timeout': {'type': 'integer', 'minimum': 1, 'description': 'seconds per verify command (default 300)'}},
         'required': ['goal'], 'additionalProperties': False},
     'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': True,
                     'openWorldHint': False}},
    {'name': 'pause', 'title': 'Pause a lane',
     'description': 'Hold a running or stalled lane: no new cycle starts until resume.',
     'inputSchema': {'type': 'object', 'properties': {'lane': _LANE}, 'additionalProperties': False},
     'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': True,
                     'openWorldHint': False}},
    {'name': 'resume', 'title': 'Resume a lane',
     'description': 'Continue a lane: unpause a paused one, or re-send the resume prompt to a stalled, blocked or '
                    'quarantined one.',
     'inputSchema': {'type': 'object', 'properties': {'lane': _LANE}, 'additionalProperties': False},
     'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False,
                     'openWorldHint': False}},
    {'name': 'queue', 'title': 'Goal chains',
     'description': 'Without goal: list the supervisor\'s goal chains. With lane + goal: queue that goal to start '
                    'in the lane\'s tab once its current goal ends.',
     'inputSchema': {'type': 'object', 'properties': {
         'lane': {'type': 'string', 'description': 'the lane whose tab runs the goal next'},
         'goal': {'type': 'string', 'description': 'path to the goal .md file to queue'},
         'hours': {'type': 'number', 'exclusiveMinimum': 0, 'description': 'its time budget (default 12)'},
         'max_cycles': {'type': 'integer', 'minimum': 1, 'description': 'its cycle cap (default 30)'}},
         'additionalProperties': False},
     'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False,
                     'openWorldHint': False}},
]
TOOL_NAMES = {t['name'] for t in TOOLS}


class ToolError(Exception):
    """A tool execution error: goes back as a result with isError, so the model can correct itself."""


def _core():
    from nightlane import core
    return core


def _lane_files():
    core = _core()
    out = []
    try:
        names = sorted(os.listdir(core.STATE_DIR))
    except OSError:
        return out
    for n in names:
        if not n.endswith('.json'):
            continue
        try:
            with open(os.path.join(core.STATE_DIR, n)) as f:
                st = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and 'status' in st and 'goal' in st:
            out.append((n[:-5], st))
    return out


def _summary(lane, st):
    core = _core()
    path = os.path.join(core.STATE_DIR, lane + '.log')
    try:
        idle = int(time.time() - os.path.getmtime(path))
    except OSError:
        idle = None
    try:
        proof = core.units_proof(st.get('goal'), st)
    except Exception:
        proof = None
    proven, claimed, units = proof if proof else (None, None, None)
    return {'lane': lane, 'status': st.get('status'), 'proven': proven, 'claimed': claimed, 'units': units,
            'cycle': st.get('cycle'), 'max_cycles': st.get('max_cycles'),
            'goal': st.get('goal'), 'progress': st.get('progress'), 'deadline': st.get('deadline'),
            'backend': st.get('backend') or 'cmux', 'repo': st.get('repo'),
            'finished_reason': st.get('finished_reason'),
            'blocked': (st.get('blocked') or {}).get('error') if isinstance(st.get('blocked'), dict) else None,
            'quarantined': (st.get('quarantined') or {}).get('reason')
            if isinstance(st.get('quarantined'), dict) else None,
            'log_idle_secs': idle}


def _pick_lane(lane, statuses):
    lanes = dict(_lane_files())
    if lane:
        if not isinstance(lane, str) or not LANE_RE.match(lane):
            raise ToolError(f'bad lane id {lane!r}')
        if lane not in lanes:
            raise ToolError(f'no lane {lane!r}; known: {", ".join(sorted(lanes)) or "none"}')
        return lane, lanes[lane]
    live = [k for k, st in lanes.items() if st.get('status') in statuses]
    if len(live) == 1:
        return live[0], lanes[live[0]]
    raise ToolError('pass lane: ' + (f'{len(live)} lanes could match ({", ".join(sorted(live))})' if live
                                     else 'no lane is in a state this applies to'))


def _call_cli(fn, argv, lane=None):
    """Run a CLI entry point with its prints captured (stdout is the protocol channel) and NIGHTLANE_LANE set."""
    buf = io.StringIO()
    old = os.environ.get('NIGHTLANE_LANE')
    if lane is not None:
        os.environ['NIGHTLANE_LANE'] = lane
    try:
        with contextlib.redirect_stdout(buf):
            try:
                rc = fn(argv)
            except SystemExit as e:  # argparse
                rc = e.code if isinstance(e.code, int) else 2
    finally:
        if lane is not None:
            if old is None:
                os.environ.pop('NIGHTLANE_LANE', None)
            else:
                os.environ['NIGHTLANE_LANE'] = old
    return rc or 0, buf.getvalue().strip()


def _str_arg(args, key, required=False):
    v = args.get(key)
    if v is None:
        if required:
            raise ToolError(f'missing argument: {key}')
        return None
    if not isinstance(v, str) or not v.strip():
        raise ToolError(f'{key} must be a non-empty string')
    return v


def tool_status(args):
    lane = _str_arg(args, 'lane')
    if lane:
        lane, st = _pick_lane(lane, ())
        return json.dumps(st, indent=1, ensure_ascii=False), {'lane': lane, 'state': st}
    rows = [_summary(k, st) for k, st in _lane_files()]
    if not rows:
        return 'no nightlane lanes yet', {'lanes': []}
    lines = [f"{r['lane']}: {r['status']} {_units(r)} · cycle {r['cycle']}/{r['max_cycles']} "
             f"{os.path.basename(str(r['goal']))}"
             + (f" until {str(r['deadline'])[11:16]}" if r['deadline'] else '')
             + (f" — {r['finished_reason']}" if r['finished_reason'] else '') for r in rows]
    return '\n'.join(lines), {'lanes': rows}


def _units(r):
    if r['units'] is None:
        return 'units ?'
    return f"{r['proven']}/{r['units']} proven" + (f" · {r['claimed']} claimed" if r['claimed'] else '')


def tool_report(args):
    core = _core()
    from nightlane import report
    since = _str_arg(args, 'since') or '12h'
    secs = core.duration_secs(since)
    if not secs:
        raise ToolError(f'since wants a duration like 12h or 90m (got {since!r})')
    lang = args.get('lang')
    if lang is not None and lang not in ('en', 'tr'):
        raise ToolError('lang must be en or tr')
    reps = report.build(core.STATE_DIR, since=secs)
    return report.render(reps, lang), {'lanes': reps}


def tool_verify(args):
    from nightlane import verify
    goal = _str_arg(args, 'goal', required=True)
    repo = _str_arg(args, 'repo')
    run_v = args.get('run_verify', False)
    if not isinstance(run_v, bool):
        raise ToolError('run_verify must be a boolean')
    timeout = args.get('timeout', verify.VERIFY_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout < 1:
        raise ToolError('timeout must be a number of seconds ≥ 1')
    res = verify.audit(goal, repo, run_v, int(timeout))
    if 'error' in res:
        raise ToolError(res['error'])
    return verify.render(res), res


def tool_pause(args):
    core = _core()
    lane, _ = _pick_lane(_str_arg(args, 'lane'), ('running', 'stalled'))
    rc, out = _call_cli(core.cli, ['pause'], lane)
    if rc:
        raise ToolError(f'{lane}: {out}')
    return out, {'lane': lane, 'status': (core.load(lane) or {}).get('status')}


def tool_resume(args):
    core = _core()
    lane, st = _pick_lane(_str_arg(args, 'lane'), ('paused', 'stalled') + core.HELD)
    cmd = 'unpause' if st.get('status') == 'paused' else 'resume'
    rc, out = _call_cli(core.cli, [cmd], lane)
    if rc:
        raise ToolError(f'{lane}: {out}')
    return out, {'lane': lane, 'did': cmd, 'status': (core.load(lane) or {}).get('status')}


def tool_queue(args):
    from nightlane import supervisor
    goal = _str_arg(args, 'goal')
    lane = _str_arg(args, 'lane')
    if goal is None:
        q = supervisor.jload(supervisor.QUEUE, {}) or {}
        chains = {k: [dict(e) for e in v] for k, v in (q.get('chains') or {}).items()
                  if lane is None or k == lane}
        pid = supervisor.running_pid()
        lines = [f"supervisor: {'pid ' + str(pid) if pid else 'NOT running'}"]
        lines += [f"chain {k}: {' → '.join(os.path.basename(e['goal']) for e in v) or '(empty)'}"
                  for k, v in chains.items()]
        return '\n'.join(lines), {'supervisor_pid': pid, 'chains': chains}
    if not lane:
        raise ToolError('queue wants lane with goal: the chain runs in that lane\'s tab')
    if not LANE_RE.match(lane):
        raise ToolError(f'bad lane id {lane!r}')
    hours, cycles = args.get('hours', 12), args.get('max_cycles', 30)
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours <= 0:
        raise ToolError('hours must be a positive number')
    if isinstance(cycles, bool) or not isinstance(cycles, int) or cycles < 1:
        raise ToolError('max_cycles must be a positive integer')
    path = os.path.abspath(os.path.expanduser(goal))
    if not os.path.isfile(path):
        raise ToolError(f'goal file missing: {path}')
    rc, out = _call_cli(supervisor.cli, ['queue', lane, path, '--hours', str(hours), '--max-cycles', str(cycles)])
    if rc and 'queued' not in out:
        raise ToolError(out or f'queue failed (exit {rc})')
    q = supervisor.jload(supervisor.QUEUE, {}) or {}
    return out, {'lane': lane, 'chain': (q.get('chains') or {}).get(lane, [])}


HANDLERS = {'status': tool_status, 'report': tool_report, 'verify': tool_verify,
            'pause': tool_pause, 'resume': tool_resume, 'queue': tool_queue}


def call_tool(name, args):
    try:
        text, data = HANDLERS[name](args)
        res = {'content': [{'type': 'text', 'text': text or 'ok'}], 'isError': False}
    except ToolError as e:
        text, data = str(e), {'error': str(e)}
        res = {'content': [{'type': 'text', 'text': text}], 'isError': True}
    except Exception as e:  # a bug in one tool must not kill the server
        text = f'{name} failed: {type(e).__name__}: {e}'
        data = {'error': text}
        res = {'content': [{'type': 'text', 'text': text}], 'isError': True}
    res['structuredContent'] = data if isinstance(data, dict) else {'result': data}
    return res


def _err(mid, code, message, data=None):
    err = {'code': code, 'message': message}
    if data is not None:
        err['data'] = data
    return {'jsonrpc': '2.0', 'id': mid, 'error': err}


def _modern(mid, method, params):
    """A 2026-07-28 request (its _meta names a protocol version): served statelessly, from this request alone."""
    meta = params['_meta']
    want = meta.get(META_VERSION)
    if not isinstance(want, str) or not want:
        return _err(mid, INVALID_PARAMS, f'_meta["{META_VERSION}"] must be a version string')
    if want not in MODERN_VERSIONS:
        # a legacy version here too: those are spoken only after an initialize handshake
        return _err(mid, UNSUPPORTED_PROTOCOL_VERSION, 'Unsupported protocol version',
                    {'supported': list(SUPPORTED_VERSIONS), 'requested': want})
    if not isinstance(meta.get(META_CLIENT_CAPS), dict):
        return _err(mid, INVALID_PARAMS, f'_meta["{META_CLIENT_CAPS}"] is required on every request')

    def ok(result):
        result = dict(result, resultType='complete')
        result['_meta'] = {META_SERVER_INFO: SERVER_INFO}
        return {'jsonrpc': '2.0', 'id': mid, 'result': result}

    if method == 'server/discover':
        return ok({'supportedVersions': list(MODERN_VERSIONS), 'capabilities': CAPABILITIES,
                   'ttlMs': DISCOVER_TTL_MS, 'cacheScope': 'public', 'instructions': INSTRUCTIONS})
    if method == 'tools/list':
        return ok({'tools': TOOLS, 'ttlMs': DISCOVER_TTL_MS, 'cacheScope': 'public'})
    if method == 'tools/call':
        out = _tools_call(mid, params)
        return ok(out['result']) if 'result' in out else out
    if method == 'ping':  # gone from 2026-07-28; answering it costs nothing
        return ok({})
    return _err(mid, METHOD_NOT_FOUND, f'Method not found: {method}')


def _tools_call(mid, params):
    name, args = params.get('name'), params.get('arguments')
    args = {} if args is None else args
    if name not in TOOL_NAMES:
        return _err(mid, INVALID_PARAMS, f'Unknown tool: {name}')
    if not isinstance(args, dict):
        return _err(mid, INVALID_PARAMS, 'arguments must be an object')
    unknown = sorted(set(args) - set(next(t for t in TOOLS if t['name'] == name)['inputSchema']['properties']))
    if unknown:
        return {'jsonrpc': '2.0', 'id': mid, 'result': {
            'content': [{'type': 'text', 'text': f'{name}: unknown argument(s) {", ".join(unknown)}'}],
            'isError': True}}
    return {'jsonrpc': '2.0', 'id': mid, 'result': call_tool(name, args)}


def handle(msg, session=None):
    """One parsed message → the response dict, or None for a notification / a response to us."""
    session = session if session is not None else {}
    if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0':
        return _err(msg.get('id') if isinstance(msg, dict) else None, INVALID_REQUEST, 'not a JSON-RPC 2.0 message')
    method = msg.get('method')
    if 'id' not in msg:  # a notification (initialized, cancelled, …) or a malformed one: never answered
        if method == 'notifications/initialized':
            session['ready'] = True
        return None
    mid = msg['id']
    if method is None:  # a response to a request we never send
        return None
    if not isinstance(method, str) or isinstance(mid, bool) or not isinstance(mid, (str, int)):
        return _err(mid if isinstance(mid, (str, int)) and not isinstance(mid, bool) else None,
                    INVALID_REQUEST, 'bad method or id')
    params = msg.get('params')
    params = {} if params is None else params
    if not isinstance(params, dict):
        return _err(mid, INVALID_PARAMS, 'params must be an object')
    meta = params.get('_meta')
    if meta is not None and not isinstance(meta, dict):
        return _err(mid, INVALID_PARAMS, '_meta must be an object')
    if method != 'initialize' and (method == 'server/discover' or (meta and META_VERSION in meta)):
        # the 2026-07-28 era is chosen per request by its _meta; a legacy session on the same process is unaffected
        params = dict(params, _meta=meta or {})
        return _modern(mid, method, params)
    if method == 'initialize':
        want = params.get('protocolVersion')
        ver = want if want in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        session['version'] = ver
        return {'jsonrpc': '2.0', 'id': mid, 'result': {
            'protocolVersion': ver, 'capabilities': CAPABILITIES, 'serverInfo': SERVER_INFO,
            'instructions': INSTRUCTIONS}}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {'tools': TOOLS}}
    if method == 'tools/call':
        return _tools_call(mid, params)
    return _err(mid, METHOD_NOT_FOUND, f'Method not found: {method}')


def handle_line(line, session=None):
    line = line.strip()
    if not line:
        return None
    try:
        msg = json.loads(line)
    except ValueError:
        return _err(None, PARSE_ERROR, 'Parse error')
    if isinstance(msg, list):  # batches were dropped from MCP (2025-06-18); one message per line
        return _err(None, INVALID_REQUEST, 'batches are not supported')
    try:
        return handle(msg, session)
    except Exception as e:
        return _err(msg.get('id') if isinstance(msg, dict) else None, INTERNAL_ERROR, f'{type(e).__name__}: {e}')


def serve(stdin=None, stdout=None):
    """Read requests until EOF. Only protocol messages reach the real stdout: fd 1 is pointed at stderr so a stray
    print or a child process (a resume that types into a tab, a verify command) can't corrupt the stream."""
    if stdout is None:
        stdout = os.fdopen(os.dup(1), 'w', encoding='utf-8', newline='\n')
        sys.stdout.flush()
        os.dup2(2, 1)
        sys.stdout = sys.stderr
    stdin = stdin or io.TextIOWrapper(sys.stdin.buffer, encoding='utf-8', errors='replace')
    session = {}
    for line in stdin:
        out = handle_line(line, session)
        if out is not None:
            stdout.write(json.dumps(out, ensure_ascii=False, separators=(',', ':')) + '\n')
            stdout.flush()
    return 0


USAGE = """usage: nightlane mcp

An MCP server on stdio (newline-delimited JSON-RPC 2.0) with the tools status, report, verify, pause, resume and
queue. Your MCP client starts it; you don't run it by hand. Claude Code:

  claude mcp add nightlane -- nightlane mcp

Docs: docs/reference/mcp.md"""


def cli(argv):
    if argv and argv[0] in ('-h', '--help'):
        print(USAGE)
        return 0
    if argv:
        print(f'nightlane mcp: unexpected argument {argv[0]!r}\n\n{USAGE}', file=sys.stderr)
        return 2
    try:
        return serve()
    except KeyboardInterrupt:
        return 0
