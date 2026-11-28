"""v3 U16: agent adapters for the headless runner.

An adapter turns one cycle into an argv and the agent's stdout back into ONE normalized result dict, the shape the
runner already speaks (Claude Code's `--output-format json`):

    {'result': str, 'session_id': str | None, 'usage': {input_tokens, output_tokens, cache_read_input_tokens, ...},
     'total_cost_usd': float | None, 'num_turns': int, 'is_error': bool}

    argv(st, prompt, rules, resume=None) -> list[str]   # rules = the lane's system rules
    parse(stdout) -> dict | None                        # None = no usable output (a crash)
    limit(text) -> bool                                 # is this a usage-limit reply?
    reset(text) -> (datetime | None, kind)              # when the limit lifts

Adapters:
- `claude` (default): `claude -p --output-format json [--model] [--permission-mode] [--resume] --append-system-prompt`.
- `codex`: `codex exec --json [-m] [--sandbox …] [resume <thread_id>] <rules + prompt>`. Flags and the JSONL events
  (`thread.started.thread_id`, `item.completed` with `item.type == "agent_message"` + `text`, `turn.completed.usage`
  with `input_tokens`/`cached_input_tokens`/`output_tokens`, `turn.failed`, `error`) come from the Codex docs
  (developers.openai.com/codex/noninteractive → learn.chatgpt.com/docs/non-interactive-mode and the CLI reference,
  read 2026-11-28). Codex has no system-prompt flag, so the rules go in front of the prompt.

- `gemini`: `gemini --output-format json --skip-trust [-m] [--approval-mode …] [--resume <session_id>] --prompt
  <rules + prompt>`. Facts from Gemini CLI 0.71.1 (`gemini --help`, its bundled docs/cli/headless.md and
  trusted-folders.md, and its JsonFormatter source, read 2026-11-28): success prints ONE pretty-printed object
  `{session_id, response, stats: {models: {<model>: {api: {totalRequests}, tokens: {input, prompt, candidates, cached,
  thoughts}}}}}` on stdout; an error prints `{session_id, error: {type, message, code}}` on **stderr** and exits with
  the code (41 auth, 42 input, 53 turn limit). Without `--skip-trust` an untrusted folder exits at once in headless
  mode. Quota errors are `TerminalQuotaError`/`RetryableQuotaError` ("You have exhausted your capacity/daily quota…",
  "quota will reset after 1h2m3s"). There is no append-system-prompt flag, so the rules go in front of the prompt.

The agent command: `--agent-cmd`, else AUTOPILOT_<NAME>_CMD (AUTOPILOT_AGENT_CMD for claude, kept for back-compat),
else the binary name.
"""
import datetime as dt
import json
import re
import shlex

from autopilot import core

NAMES = ('claude', 'codex', 'gemini')


class Claude:
    name = 'claude'
    binary = 'claude'
    priced = True  # its JSON carries total_cost_usd, so --max-cost can see its cycles (v3 U39)
    env_cmd = 'AUTOPILOT_AGENT_CMD'
    limit_in_errors_only = False  # Claude Code puts a limit reply in `result`
    stderr_result = False  # True: the runner captures stderr and passes it to parse()

    def base(self, st):
        return shlex.split(st.get('agent_cmd') or core._cfg(self.env_cmd, self.binary) or self.binary)

    def argv(self, st, prompt, rules, resume=None):
        argv = self.base(st) + ['-p', '--output-format', 'json']
        if st.get('model'):
            argv += ['--model', st['model']]
        if st.get('permission_mode'):
            argv += ['--permission-mode', st['permission_mode']]
        if resume:
            argv += ['--resume', resume]
        return argv + ['--append-system-prompt', rules, prompt]

    def parse(self, out, err=''):
        """The `--output-format json` object (the last JSON object line of stdout); None when there is none."""
        for line in reversed((out or '').strip().splitlines()):
            line = line.strip()
            if line.startswith('{'):
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    return d
        try:
            d = json.loads(out)
            return d if isinstance(d, dict) else None
        except (TypeError, ValueError):
            return None

    def blocked(self, res):
        """Does this result need the owner (auth, billing) rather than a retry? Beyond the shared text checks."""
        return False

    def limit(self, text):
        return bool(core.LIMIT_KIND_RE.search(text) or re.search(r'usage limit reached', text, re.I))

    def reset(self, text):
        return core.parse_reset(text)


# "You've hit your usage limit. … try again in 2 hours 5 minutes." / "… try again at 3:00 PM." (Codex CLI wording)
CODEX_LIMIT_RE = re.compile(r"hit your usage limit|usage limit (?:reached|exceeded)", re.I)
IN_RE = re.compile(r'try again in\s+((?:\d+\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b[\s,and]*)+)',
                   re.I)
UNIT_SECS = {'d': 86400, 'h': 3600, 'm': 60, 's': 1}


class Codex(Claude):
    name = 'codex'
    binary = 'codex'
    priced = False  # usage only, no price
    env_cmd = 'AUTOPILOT_CODEX_CMD'
    limit_in_errors_only = True  # an agent message that merely mentions a limit is not one
    # Claude Code permission modes → the codex exec sandbox; a codex sandbox name passes through.
    SANDBOX = {'acceptEdits': ['--sandbox', 'workspace-write'], 'auto': ['--sandbox', 'workspace-write'],
               'plan': ['--sandbox', 'read-only'], 'bypassPermissions': ['--dangerously-bypass-approvals-and-sandbox'],
               'read-only': ['--sandbox', 'read-only'], 'workspace-write': ['--sandbox', 'workspace-write'],
               'danger-full-access': ['--sandbox', 'danger-full-access']}

    def argv(self, st, prompt, rules, resume=None):
        argv = self.base(st) + ['exec', '--json']
        if st.get('model'):
            argv += ['--model', st['model']]
        # codex exec defaults to a read-only sandbox, where a lane cannot commit → workspace-write unless told
        argv += self.SANDBOX.get(st.get('permission_mode') or 'workspace-write', ['--sandbox', 'workspace-write'])
        if resume:
            argv += ['resume', resume]  # exec flags go before `resume` (docs)
        return argv + [f'{rules}\n\n---\n\n{prompt}']

    def parse(self, out, err=''):
        """JSONL events → the normalized result. None when no event parsed (a crash, a wrong binary)."""
        res = {'result': '', 'session_id': None, 'usage': {}, 'total_cost_usd': None, 'num_turns': 0,
               'is_error': False}
        seen, texts, errors = False, [], []
        usage = {'input_tokens': 0, 'output_tokens': 0, 'cache_read_input_tokens': 0}
        for line in (out or '').splitlines():
            line = line.strip()
            if not line.startswith('{'):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            seen = True
            typ = ev.get('type')
            if typ == 'thread.started' and ev.get('thread_id'):
                res['session_id'] = str(ev['thread_id'])
            elif typ == 'item.completed' and isinstance(ev.get('item'), dict):
                it = ev['item']
                if it.get('type') == 'agent_message' and it.get('text'):
                    texts.append(str(it['text']))
            elif typ == 'turn.completed':
                res['num_turns'] += 1
                u = ev.get('usage') if isinstance(ev.get('usage'), dict) else {}
                for src, dst in (('input_tokens', 'input_tokens'), ('cached_input_tokens', 'cache_read_input_tokens'),
                                 ('output_tokens', 'output_tokens')):
                    v = u.get(src)
                    if isinstance(v, int) and not isinstance(v, bool):
                        usage[dst] += v
            elif typ in ('turn.failed', 'error'):
                err = ev.get('error')
                msg = err.get('message') if isinstance(err, dict) else (err or ev.get('message'))
                errors.append(str(msg or typ))
        if not seen:
            return None
        res['usage'] = usage
        if errors:
            res['is_error'] = True
            res['error'] = '\n'.join(errors)
        res['result'] = '\n\n'.join(texts) or res.get('error', '')
        return res

    def limit(self, text):
        return bool(CODEX_LIMIT_RE.search(text))

    def reset(self, text, base=None):
        base = base or core.now()
        m = IN_RE.search(text or '')
        if m:
            secs = sum(int(n) * UNIT_SECS[u[0].lower()]
                       for n, u in re.findall(r'(\d+)\s*([a-z]+)', m.group(1), re.I) if u[0].lower() in UNIT_SECS)
            if 0 < secs <= 7 * 86400:
                return (base + dt.timedelta(seconds=secs)).replace(microsecond=0), 'usage'
        at, _ = core.parse_reset(re.sub(r'try again at', 'resets at', text or '', flags=re.I), base)
        return at, 'usage'


GEMINI_LIMIT_RE = re.compile(r'exhausted your (?:daily )?(?:quota|capacity)|quota will reset after|TerminalQuotaError|'
                             r'RetryableQuotaError|RESOURCE_EXHAUSTED|quota exceeded', re.I)
AFTER_RE = re.compile(r'reset after\s+((?:\d+(?:\.\d+)?\s*(?:ms|h|m|s))+)', re.I)
GEMINI_KEYS = ('session_id', 'response', 'stats', 'error')


def json_objects(text):
    """Every top-level JSON object in `text` that starts a line (pretty-printed objects included), in order."""
    dec, found, pos = json.JSONDecoder(), [], 0
    text = text or ''
    for m in re.finditer(r'(?m)^[ \t]*\{', text):
        if m.start() < pos:
            continue  # inside an object already decoded
        start = text.index('{', m.start())
        try:
            obj, end = dec.raw_decode(text, start)
        except ValueError:
            continue
        pos = end
        if isinstance(obj, dict):
            found.append(obj)
    return found


class Gemini(Claude):
    name = 'gemini'
    binary = 'gemini'
    priced = False  # usage only, no price
    env_cmd = 'AUTOPILOT_GEMINI_CMD'
    limit_in_errors_only = True  # a reply that mentions a quota is not one
    stderr_result = True  # the error object goes to stderr
    # Claude Code permission modes → --approval-mode; a Gemini mode name passes through.
    APPROVAL = {'acceptEdits': 'auto_edit', 'auto': 'auto_edit', 'plan': 'plan', 'bypassPermissions': 'yolo',
                'default': 'default', 'auto_edit': 'auto_edit', 'yolo': 'yolo'}
    BLOCKING_TYPES = ('FatalAuthenticationError', 'FatalUntrustedWorkspaceError')

    def argv(self, st, prompt, rules, resume=None):
        # --skip-trust: headless mode exits on an untrusted folder; the lane's cwd is the repo the owner chose
        argv = self.base(st) + ['--output-format', 'json', '--skip-trust']
        if st.get('model'):
            argv += ['--model', st['model']]
        pm = st.get('permission_mode')
        if pm:
            argv += ['--approval-mode', self.APPROVAL.get(pm, pm)]
        if resume:
            argv += ['--resume', resume]
        return argv + ['--prompt', f'{rules}\n\n---\n\n{prompt}']

    def parse(self, out, err=''):
        """stdout's result object and/or stderr's error object → the normalized result. None when neither parsed."""
        pick = lambda text: next((o for o in reversed(json_objects(text)) if any(k in o for k in GEMINI_KEYS)), None)
        d, e = pick(out), pick(err)
        if d is None and e is None:
            return None
        d, e = d or {}, e or {}
        res = {'result': str(d.get('response') or ''), 'session_id': d.get('session_id') or e.get('session_id'),
               'usage': {}, 'total_cost_usd': None, 'num_turns': 0, 'is_error': False}
        usage = {'input_tokens': 0, 'output_tokens': 0, 'cache_read_input_tokens': 0}
        stats = d.get('stats') if isinstance(d.get('stats'), dict) else {}
        models = stats.get('models') if isinstance(stats.get('models'), dict) else {}
        num = lambda v: v if isinstance(v, int) and not isinstance(v, bool) else 0
        for m in models.values():
            if not isinstance(m, dict):
                continue
            tok = m.get('tokens') if isinstance(m.get('tokens'), dict) else {}
            cached = num(tok.get('cached'))
            usage['input_tokens'] += num(tok.get('input')) if 'input' in tok else max(0, num(tok.get('prompt')) - cached)
            usage['cache_read_input_tokens'] += cached
            usage['output_tokens'] += num(tok.get('candidates')) + num(tok.get('thoughts'))
            api = m.get('api') if isinstance(m.get('api'), dict) else {}
            res['num_turns'] += num(api.get('totalRequests'))
        res['usage'] = usage
        error = d.get('error') or e.get('error')
        if error:
            if isinstance(error, dict):
                typ, msg, code = error.get('type'), error.get('message'), error.get('code')
            else:
                typ, msg, code = None, error, None
            res['is_error'] = True
            res['error'] = ': '.join(str(x) for x in (typ, msg) if x) or 'error'
            res['error_type'], res['error_code'] = typ, code
            if code == 429:
                res['api_error_status'] = 429
            res['result'] = res['result'] or res['error']
        return res

    def blocked(self, res):
        return res.get('error_code') == 41 or res.get('error_type') in self.BLOCKING_TYPES

    def limit(self, text):
        return bool(GEMINI_LIMIT_RE.search(text))

    def reset(self, text, base=None):
        base = base or core.now()
        m = AFTER_RE.search(text or '')
        if m:
            secs = 0.0
            for n, u in re.findall(r'(\d+(?:\.\d+)?)\s*(ms|h|m|s)', m.group(1), re.I):
                secs += float(n) * {'ms': 0.001, 'h': 3600, 'm': 60, 's': 1}[u.lower()]
            if 0 < secs <= 7 * 86400:
                return (base + dt.timedelta(seconds=round(secs))).replace(microsecond=0), 'usage'
        return Codex().reset(text, base)  # "try again in …" / "at …", else None → the fallback wait


ADAPTERS = {'claude': Claude(), 'codex': Codex(), 'gemini': Gemini()}


def get(name):
    """The adapter for a lane's `agent` (default claude). Unknown → ValueError naming the choices."""
    try:
        return ADAPTERS[name or 'claude']
    except KeyError:
        raise ValueError(f"unknown agent {name!r} (choices: {', '.join(NAMES)})")


def add_fallback_args(p):
    """v3 U33: `--fallback-agent` (+ its command and model) for `run` and `headless`."""
    p.add_argument('--fallback-agent', choices=NAMES, default=None,
                   help='headless only: while the main agent waits out a usage limit, run the cycles on this agent '
                        '(same goal and progress files), then switch back when the limit resets')
    p.add_argument('--fallback-agent-cmd', default=None,
                   help='the fallback agent command (default: its binary, or AUTOPILOT_CODEX_CMD / AUTOPILOT_GEMINI_CMD)')
    p.add_argument('--fallback-model', default=None,
                   help='passed to the fallback agent as --model (--model and unit model: tags are for the main one)')


def fallback_error(a):
    """Why the fallback flags make no sense (a message), else None."""
    fb = getattr(a, 'fallback_agent', None)
    if not fb and (getattr(a, 'fallback_agent_cmd', None) or getattr(a, 'fallback_model', None)):
        return '--fallback-agent-cmd / --fallback-model need --fallback-agent'
    if fb and fb == (getattr(a, 'agent', None) or 'claude'):
        return f'--fallback-agent {fb} is the main agent already; pick another one ({", ".join(NAMES)})'
    return None
