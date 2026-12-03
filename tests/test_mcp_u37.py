"""v3 U37: the stateless MCP 2026-07-28 revision next to the 2025 handshake, driven over real pipes."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nightlane import mcp_server  # noqa: E402
from test_mcp import Base  # noqa: E402

V = 'io.modelcontextprotocol/protocolVersion'
CAPS = 'io.modelcontextprotocol/clientCapabilities'
INFO = 'io.modelcontextprotocol/serverInfo'


def meta(version='2026-07-28', caps=True, **extra):
    m = {V: version, 'io.modelcontextprotocol/clientInfo': {'name': 'test', 'version': '0'}}
    if caps:
        m[CAPS] = {}
    m.update(extra)
    return m


class Stateless(Base):
    def req(self, method, params=None, **kw):
        p = dict(params or {})
        p['_meta'] = meta(**kw)
        return self.srv.request(method, p)

    def test_discover_without_a_handshake(self):
        out = self.req('server/discover')['result']
        self.assertEqual(out['resultType'], 'complete')
        self.assertEqual(out['supportedVersions'], ['2026-07-28'])
        self.assertEqual(out['capabilities'], {'tools': {'listChanged': False}})
        self.assertIsInstance(out['ttlMs'], int)
        self.assertGreaterEqual(out['ttlMs'], 0)
        self.assertIn(out['cacheScope'], ('public', 'private'))
        self.assertIn('verify', out['instructions'])
        self.assertEqual(out['_meta'][INFO]['name'], 'nightlane')
        self.assertTrue(out['_meta'][INFO]['version'])

    def test_tools_list_and_call_are_stateless(self):
        out = self.req('tools/list')['result']
        self.assertEqual(out['resultType'], 'complete')
        self.assertEqual({t['name'] for t in out['tools']},
                         {'status', 'report', 'verify', 'pause', 'resume', 'queue'})
        for t in out['tools']:
            self.assertEqual(t['inputSchema']['type'], 'object')
        self.assertIn('ttlMs', out)
        self.assertIn(out['cacheScope'], ('public', 'private'))
        self.lane('alpha')
        res = self.req('tools/call', {'name': 'status', 'arguments': {}})['result']
        self.assertEqual(res['resultType'], 'complete')
        self.assertFalse(res['isError'])
        self.assertEqual(res['structuredContent']['lanes'][0]['lane'], 'alpha')
        self.assertIn(INFO, res['_meta'])
        # a tool error is still a result (isError), not a protocol error
        bad = self.req('tools/call', {'name': 'status', 'arguments': {'nope': 1}})['result']
        self.assertTrue(bad['isError'])
        self.assertEqual(bad['resultType'], 'complete')
        self.assertEqual(self.req('tools/call', {'name': 'zzz'})['error']['code'], -32602)

    def test_unsupported_version_is_32022_with_data(self):
        for ver in ('1900-01-01', '2025-11-25'):  # unknown, and a legacy one sent the stateless way
            err = self.req('tools/list', version=ver)['error']
            self.assertEqual(err['code'], -32022)
            self.assertEqual(err['message'], 'Unsupported protocol version')
            self.assertEqual(err['data']['requested'], ver)
            self.assertIn('2026-07-28', err['data']['supported'])
            self.assertIn('2025-11-25', err['data']['supported'])

    def test_missing_meta_fields_are_invalid_params(self):
        self.assertEqual(self.srv.request('server/discover')['error']['code'], -32602)  # no _meta at all
        self.assertEqual(self.srv.request('server/discover', {'_meta': {}})['error']['code'], -32602)
        self.assertEqual(self.req('tools/list', caps=False)['error']['code'], -32602)
        self.assertEqual(self.srv.request('tools/list', {'_meta': {V: 7, CAPS: {}}})['error']['code'], -32602)
        self.assertEqual(self.srv.request('tools/list', {'_meta': 'x'})['error']['code'], -32602)
        self.assertEqual(self.req('resources/list')['error']['code'], -32601)

    def test_legacy_handshake_still_works_on_the_same_process(self):
        self.assertEqual(self.req('server/discover')['result']['resultType'], 'complete')
        init = self.srv.init()['result']
        self.assertEqual(init['protocolVersion'], '2025-11-25')
        self.assertEqual(init['serverInfo']['name'], 'nightlane')
        legacy = self.srv.request('tools/list')['result']
        self.assertNotIn('resultType', legacy)  # 2025 results stay exactly as they were
        self.assertEqual(len(legacy['tools']), 6)
        self.assertEqual(self.srv.request('ping')['result'], {})
        # an initialize that carries a modern _meta is still the legacy handshake
        again = self.srv.request('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                               'clientInfo': {'name': 't', 'version': '0'}, '_meta': meta()})
        self.assertEqual(again['result']['protocolVersion'], '2025-06-18')
        self.assertEqual(self.req('tools/list')['result']['resultType'], 'complete')

    def test_stdio_probe_order_from_the_spec(self):
        """A dual-era client sends server/discover first: we answer DiscoverResult, so it never falls back."""
        out = self.req('server/discover')
        self.assertIn('result', out)
        self.assertNotIn('error', out)
        self.srv.send({'jsonrpc': '2.0', 'method': 'notifications/cancelled', 'params': {'requestId': 99}})
        self.assertEqual(self.req('tools/list')['id'], self.srv.n)  # the notification got no reply


class InProcess(unittest.TestCase):
    def test_handle_modern_in_process(self):
        out = mcp_server.handle({'jsonrpc': '2.0', 'id': 'a', 'method': 'server/discover',
                                 'params': {'_meta': meta()}})
        self.assertEqual(out['id'], 'a')
        self.assertEqual(out['result']['supportedVersions'], list(mcp_server.MODERN_VERSIONS))
        self.assertEqual(mcp_server.SUPPORTED_VERSIONS[0], '2026-07-28')
        self.assertEqual(mcp_server.UNSUPPORTED_PROTOCOL_VERSION, -32022)

    def test_docs(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, 'docs', 'reference', 'mcp.md')) as f:
            doc = f.read()
        for needle in ('2026-07-28', 'server/discover', '-32022', 'io.modelcontextprotocol/protocolVersion'):
            self.assertIn(needle, doc)
        self.assertNotIn('Not supported yet: the stateless', doc)


if __name__ == '__main__':
    unittest.main()
