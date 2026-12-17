"""User-facing strings are English by default; NIGHTLANE_LANG=tr gives the old Turkish text."""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # tests/
import _fsutil  # noqa: E402,F401  the sandbox first: a test run on its own never touches the real ~/.nightlane
import json, os, string, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from nightlane import chain_status_page as csp, core, i18n, supervisor  # noqa: E402
from nightlane.i18n import t  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # tests/, for _fsutil
from _fsutil import _w, _wj  # noqa: E402

EN = {'NIGHTLANE_LANG': 'en', 'NIGHTLANE_CONFIG': os.devnull}
TR = {'NIGHTLANE_LANG': 'tr', 'NIGHTLANE_CONFIG': os.devnull}


def fields(tpl):
    return {f for _, f, _, _ in string.Formatter().parse(tpl) if f}


class Table(unittest.TestCase):
    def test_every_key_exists_in_both_locales_with_the_same_fields(self):
        en, tr = i18n.STRINGS['en'], i18n.STRINGS['tr']
        self.assertEqual(set(en), set(tr))
        for k in en:
            self.assertEqual(fields(en[k]), fields(tr[k]), k)

    def test_no_dict_in_the_package_writes_a_key_twice(self):
        # 17 Dec: two lanes each added 'dash.inbox.stale' (a suggestion's "stale" chip, a question's age note); the
        # later literal silently won, so the chip read "asked {n} days ago — still open?" with no number in it
        import ast, collections, glob
        pkg = os.path.join(os.path.dirname(HERE), 'nightlane')
        twice = []
        for path in sorted(glob.glob(os.path.join(pkg, '**', '*.py'), recursive=True)):
            with open(path, encoding='utf-8') as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Dict):
                    keys = collections.Counter(k.value for k in node.keys if isinstance(k, ast.Constant))
                    twice += [f'{os.path.relpath(path, pkg)}:{node.lineno}: {k!r}' for k, n in keys.items() if n > 1]
        self.assertEqual(twice, [])

    def test_english_table_has_no_turkish_letters(self):
        for k, v in i18n.STRINGS['en'].items():
            self.assertFalse(set(v) & set('çğıöşüÇĞİÖŞÜ'), k)

    def test_missing_field_or_unknown_key_never_raises(self):
        with mock.patch.dict(os.environ, EN):
            self.assertIn('{goal}', t('core.recovered'))
            self.assertEqual(t('no.such.key'), 'no.such.key')

    def test_unknown_language_falls_back_to_english(self):
        with mock.patch.dict(os.environ, {'NIGHTLANE_LANG': 'xx', 'NIGHTLANE_CONFIG': os.devnull}):
            self.assertEqual(t('sup.chain_end', name='G.md'), 'G.md finished, nothing else in the queue.')


class CoreNotifications(unittest.TestCase):
    def sent(self, env, fn):
        out = []
        with mock.patch.dict(os.environ, env), mock.patch.object(core, 'notify', out.append), \
                mock.patch.object(core, 'keep_awake'), mock.patch.object(core, 'log'), mock.patch.object(core, 'event'):
            fn()
        return out

    def test_recover_english_by_default_and_turkish_as_a_locale(self):
        st = {'goal': '/x/G.md', 'cycle': 4}
        self.assertEqual(self.sent(EN, lambda: core.recover(dict(st), 's', 'tab alive')),
                         ['✅ nightlane is running again — G.md, cycle 4: tab alive'])
        self.assertEqual(self.sent(TR, lambda: core.recover(dict(st), 's', 'tab alive')),
                         ['✅ nightlane devam ediyor — G.md, döngü 4: tab alive'])

    def test_old_turkish_texts_are_kept_verbatim(self):
        with mock.patch.dict(os.environ, TR):
            self.assertEqual(t('core.finished', reason='r', goal='G.md', cycle=3, progress='P.md'),
                             '🤖 nightlane bitti — r\nhedef: G.md, 3 döngü\nilerleme: P.md')
            self.assertEqual(t('core.limit', goal='G.md', cycle=2, kind='session', at='15:45') + t('core.limit_guess'),
                             '⏳ nightlane limitte — G.md, döngü 2: session limiti, 15:45 sonra devam'
                             ' (sıfırlanma saati okunamadı, tahmini)')
            self.assertEqual(t('core.stalled', goal='G.md', cycle=1),
                             '⚠️ nightlane TAKILDI — G.md, döngü 1: devam komutu sekmeye ulaşmadı; '
                             'birkaç kez daha denenecek.')

    def test_turkish_prompt_detection_is_unchanged(self):
        self.assertTrue(core.OVERNIGHT_RE.search('sabaha kadar çalış'))
        self.assertTrue(core.OVERNIGHT_RE.search('bütün gece devam et'))


class SupervisorAlerts(unittest.TestCase):
    def alert(self, env, key, **kw):
        out = []
        with mock.patch.dict(os.environ, env), mock.patch.object(supervisor.ap, 'notify', out.append), \
                mock.patch.object(supervisor, 'slog'):
            m = {}
            supervisor.alert(m, 'k', t(key, **kw), 'manager prompt')
        return out, m

    def test_alert_goes_out_in_english_and_the_manager_prompt_stays_english(self):
        out, m = self.alert(EN, 'sup.unreadable', name='G.md')
        self.assertEqual(out, ['🛟 nightlane supervisor — G.md: the tab cannot be read (closed?).'])
        self.assertEqual(m['wake'], 'manager prompt')

    def test_alert_in_turkish(self):
        out, m = self.alert(TR, 'sup.budget', name='G.md', n=2, left=3)
        self.assertEqual(out, ['🛟 nightlane gözcü — G.md: bütçe 2 kez yenilendi, hâlâ 3 iş açık. Durdu.'])
        self.assertEqual(m['wake'], 'manager prompt')


class Page(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        goal = os.path.join(self.d, 'NIGHTLANE-W.md')
        _w(goal, '- [x] a\n- [ ] b\n')
        _wj(os.path.join(self.d, 'W.json'), {'status': 'running', 'goal': goal, 'cycle': 1, 'max_cycles': 5, 'deadline': ''})

    def test_english_default(self):
        with mock.patch.dict(os.environ, EN):
            body = csp.nightlane_section(self.d)[0]
            page = csp.page([body], False)
        for s in ('>Running<', 'cycle 1/5', 'Units: 1/2 done', '1 running', '0 finished (last 48 h)'):
            self.assertIn(s, body)
        self.assertIn('<html lang="en">', page)
        self.assertIn('<title>Chain status</title>', page)
        self.assertNotIn('çalışıyor', page)
        with mock.patch.dict(os.environ, EN):
            self.assertIn('No chain or nightlane lane found.', csp.page([], False))

    def test_turkish_locale(self):
        with mock.patch.dict(os.environ, TR):
            body = csp.nightlane_section(self.d)[0]
            page = csp.page([body], False)
            empty = csp.page([], False)
        for s in ('>Çalışıyor<', 'döngü 1/5', 'Birimler: 1/2 bitti', '1 hat çalışıyor', '0 bitti (son 48 sa)'):
            self.assertIn(s, body)
        self.assertIn('<html lang="tr">', page)
        self.assertIn('<title>Zincir Durumu</title>', page)
        self.assertIn('Hiç zincir ya da nightlane hattı bulunamadı.', empty)


if __name__ == '__main__':
    unittest.main()
