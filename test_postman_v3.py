"""Tests for postman_v3 (run: python3 test_postman_v3.py). Standard library only.

Fixtures in tests/fixtures/postman-v3 are real Postman v3 files (see SOURCES.txt there).
"""

import copy
import json
import os
import random
import shutil
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backend import postman_v3 as P  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, 'tests', 'fixtures', 'postman-v3')
COLLS = os.path.join(FIX, 'samples')     # (not 'collections/': the repo ignores that name)
EXAMPLE_V21 = os.path.join(HERE, 'examples', 'order-service.json')


def rd(path, mode='r'):
    with open(path, mode, **({} if 'b' in mode else {'encoding': 'utf-8', 'newline': ''})) as f:
        return f.read()


def wr(path, mode='w', data=''):
    with open(path, mode, **({} if 'b' in mode else {'encoding': 'utf-8', 'newline': ''})) as f:
        f.write(data)


def snapshot(root):
    out = {}
    for f in P.list_files(root):
        with open(os.path.join(root, f), 'rb') as fh:
            out[f] = fh.read()
    return out


def strip_private(o, keep=()):
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            if k == P.PRIVATE:
                if keep:
                    out[k] = {kk: vv for kk, vv in v.items() if kk in keep}
                continue
            out[k] = strip_private(v, keep)
        return out
    if isinstance(o, list):
        return [strip_private(v, keep) for v in o]
    return o


def clean(o):
    """v2.1 dict without what reading adds (private entries, derived ids)."""
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items() if k not in (P.PRIVATE, 'id', '_postman_id')}
    if isinstance(o, list):
        return [clean(v) for v in o]
    return o


def find(coll, *names):
    cur = coll
    for n in names:
        cur = next(i for i in cur['item'] if i['name'] == n)
    return cur


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def copy_coll(self, name):
        dst = os.path.join(self.tmp, name)
        shutil.copytree(os.path.join(COLLS, name), dst)
        return dst

    def changed_files(self, before, after):
        return sorted(f for f in set(before) | set(after) if before.get(f) != after.get(f))


# ---------------------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------------------

class YamlReadTests(unittest.TestCase):
    def test_scalars_and_typing(self):
        v = P.yaml_load("a: 1\nb: '1'\nc: true\nd: null\ne: ~\nf:\ng: 1.5\nh: 0x1F\ni: \"x\\ty\"\nj: '{{var}}'\n"
                        "k: it''s\nl: 'it''s'\nm: a: b\n".replace("m: a: b\n", ''))
        self.assertEqual(v, {'a': 1, 'b': '1', 'c': True, 'd': None, 'e': None, 'f': None, 'g': 1.5,
                             'h': 31, 'i': 'x\ty', 'j': '{{var}}', 'k': "it''s", 'l': "it's"})

    def test_block_scalars(self):
        text = ('a: |-\n  x\n\n  y\nb: |\n  x\nc: |+\n  x\n\n\nd: >-\n  folded\n  line\n\n  para\n'
                'e: |2-\n    indented\n  base\nf: >\n  a\n    more\n  b\ng: |-\n\n  lead\n')
        v = P.yaml_load(text)
        self.assertEqual(v['a'], 'x\n\ny')
        self.assertEqual(v['b'], 'x\n')
        self.assertEqual(v['c'], 'x\n\n\n')
        self.assertEqual(v['d'], 'folded line\npara')
        self.assertEqual(v['e'], '  indented\nbase')
        self.assertEqual(v['f'], 'a\n  more\nb\n')
        self.assertEqual(v['g'], '\nlead')

    def test_multiline_quoted_and_plain(self):
        text = ('a: "one\n  two\n\n  three\\\n  four\\ \n  five"\nb: \'x\n\n  y\'\nc: plain\n  folded\n\n  again\n'
                'd: "{\\r\n\n  \\    \\"k\\": 1\\r\n\n  }"\n')
        v = P.yaml_load(text)
        self.assertEqual(v['a'], 'one two\nthreefour  five')    # escaped space + folded break
        self.assertEqual(v['b'], 'x\ny')
        self.assertEqual(v['c'], 'plain folded\nagain')
        self.assertEqual(v['d'], '{\r\n    "k": 1\r\n}')

    def test_sequences_comments_flow(self):
        text = ('# head\nlist:\n  - a   # trailing\n  - key: v\n    other: w\n  -\n    nested: 1\n'
                'compact:\n- x\n- y\nempty_map: {}\nempty_list: []\nflow: [1, "two", {k: v}]\n'
                'hash: a#b\nurl: http://x/y?z=1#frag\n')
        v = P.yaml_load(text)
        self.assertEqual(v['list'], ['a', {'key': 'v', 'other': 'w'}, {'nested': 1}])
        self.assertEqual(v['compact'], ['x', 'y'])
        self.assertEqual((v['empty_map'], v['empty_list']), ({}, []))
        self.assertEqual(v['flow'], [1, 'two', {'k': 'v'}])
        self.assertEqual(v['hash'], 'a#b')
        self.assertEqual(v['url'], 'http://x/y?z=1#frag')

    def test_crlf_bom_unicode(self):
        data = '\ufeffname: Ünïcödé ✓\r\nbody: |-\r\n  line1\r\n\r\n  line2\r\n'.encode('utf-8')
        doc = P._parse(data)
        self.assertEqual(doc.value, {'name': 'Ünïcödé ✓', 'body': 'line1\n\nline2'})
        self.assertTrue(doc.crlf and doc.bom)

    def test_errors_name_file_and_line(self):
        cases = {
            'a: &x 1\n': 'anchors', 'a: *x\n': 'aliases', 'a: !tag 1\n': 'tags',
            'a: 1\n---\nb: 2\n': 'multiple YAML documents', 'a: [1,\n  2]\n': 'spanning lines',
            'a: 1\na: 2\n': 'duplicate key', 'a:\n\t- 1\n': 'tab', 'a: 1\n   b: 2\n': 'bad indentation',
            '? complex\n': 'complex', 'a: "open\n': 'unterminated', 'a: x: y\n': 'quote the value',
        }
        for text, needle in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(P.FormatError) as cm:
                    P.yaml_load(text, 'f.yaml')
                self.assertIn(needle, str(cm.exception))
                self.assertTrue(str(cm.exception).startswith('f.yaml:'), str(cm.exception))

    def test_limits(self):
        deep = ''.join(' ' * (2 * i) + f'k{i}:\n' for i in range(P.MAX_DEPTH + 5)) + ' ' * 200 + 'v: 1\n'
        with self.assertRaises(P.FormatError):
            P.yaml_load(deep)
        with self.assertRaises(P.FormatError):
            P.yaml_load(b'a: ' + b'x' * (P.MAX_FILE_BYTES + 1))
        with self.assertRaises(P.FormatError):
            P.yaml_load(b'a: \xff\xfe')
        with self.assertRaises(P.FormatError):
            P.yaml_load('a: b\x00c\n')


class YamlWriteTests(unittest.TestCase):
    def test_quoting_of_ambiguous_strings(self):
        for s in ['123', '1.5', 'true', 'False', 'null', '~', '', '0x1A', '1e3', '{{var}}', '[x]',
                  '- x', 'a: b', 'a #b', ' lead', 'trail ', '@x', '`x', '%x', "it's", 'say "hi"', '-',
                  '?', 'x:', '#', '.inf', '---', 'tab\tin', 'é', '\x07bell']:
            with self.subTest(s=s):
                out = P.yaml_dump({'k': s, s: 'v'})
                self.assertEqual(P.yaml_load(out), {'k': s, s: 'v'})
        self.assertEqual(P.yaml_dump({'u': '{{base_url}}/x'}), 'u: "{{base_url}}/x"\n')
        self.assertEqual(P.yaml_dump({'u': '{{base_url}}/x'}, single_quote=True), "u: '{{base_url}}/x'\n")
        self.assertEqual(P.yaml_dump({'n': '42', 'b': 'true', 'e': ''}), 'n: "42"\nb: "true"\ne: ""\n')

    def test_postman_layout(self):
        doc = {'$kind': 'http-request', 'url': 'https://x', 'method': 'POST',
               'headers': {'Content-Type': 'application/json'},
               'body': {'type': 'json', 'content': '{\n  "a": 1\n}'},
               'scripts': [{'type': 'afterResponse', 'code': 'x()\ny()', 'language': 'text/javascript'}],
               'settings': {}, 'order': 1000}
        self.assertEqual(P.yaml_dump(doc), (
            '$kind: http-request\nurl: https://x\nmethod: POST\nheaders:\n  Content-Type: application/json\n'
            'body:\n  type: json\n  content: |-\n    {\n      "a": 1\n    }\nscripts:\n  - type: afterResponse\n'
            '    code: |-\n      x()\n      y()\n    language: text/javascript\nsettings: {}\norder: 1000\n'))

    def test_folding_long_text(self):
        long = 'word ' * 40
        out = P.yaml_dump({'description': long.strip()})
        self.assertTrue(all(len(line) <= 80 for line in out.splitlines()), out)
        self.assertEqual(P.yaml_load(out)['description'], long.strip())
        out = P.yaml_dump({'d': (long + '\n') * 2})
        self.assertIn('>', out.splitlines()[0])
        self.assertEqual(P.yaml_load(out)['d'], (long + '\n') * 2)

    def test_multiline_edge_cases(self):
        for s in ['a\n', 'a\n\n', '\n\na', 'a\n \nb', '  lead\nnext', 'x\n  ', 'tab\t\nx', '\n', ' ',
                  'line\r\nwith crlf', 'a\n\n\n\nb\n\n', 'ü\n€\n😀']:
            with self.subTest(s=s):
                for sq in (False, True):
                    out = P.yaml_dump({'k': s, 'l': [s]}, single_quote=sq)
                    self.assertEqual(P.yaml_load(out), {'k': s, 'l': [s]})

    def test_fuzz_round_trip(self):
        rnd = random.Random(20261129)
        alphabet = ['a', 'b', ' ', '  ', '\n', '\n\n', ':', '#', '-', '"', "'", '\\', '{', '}', '[', ']',
                    ',', '\t', 'é', '😀', '{{x}}', 'true', '1', '.', '|', '>', '&', '*', '!', '%', '@', '?',
                    '\r', 'word ' * 12]

        def text():
            return ''.join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 12)))

        def value(depth):
            r = rnd.random()
            if depth > 3 or r < 0.5:
                return rnd.choice([text, text, text, lambda: rnd.randint(-5, 10**16), lambda: rnd.random() * 100,
                                   lambda: rnd.choice([True, False, None])])()
            if r < 0.75:
                return [value(depth + 1) for _ in range(rnd.randint(0, 4))]
            return {text() or 'k': value(depth + 1) for _ in range(rnd.randint(0, 4))}

        for i in range(1500):
            v = {'root': value(0), text() or 'x': value(1)}
            style = dict(single_quote=rnd.random() < 0.5, line_width=rnd.choice([80, 40, 0]),
                         literal=rnd.random() < 0.3, quote_keys=('value',) if rnd.random() < 0.3 else ())
            out = P.yaml_dump(v, **style)
            self.assertTrue(P._same(P.yaml_load(out), v), (i, v, out))

    def test_real_files_reproduced_byte_for_byte(self):
        """Most Postman-written fixture files come out of the writer unchanged."""
        same = total = 0
        for dp, dn, fn in os.walk(FIX):
            for f in fn:
                if not f.endswith('.yaml'):
                    continue
                total += 1
                d = P._parse(rd(os.path.join(dp, f), 'rb'))
                if any(P.yaml_dump(d.value, **st) == d.text for st in P._STYLES):
                    same += 1
        self.assertGreater(same / total, 0.75, f'{same}/{total}')


# ---------------------------------------------------------------------------------------
# Collections: real samples
# ---------------------------------------------------------------------------------------

class RealSampleRoundTripTests(TempDirCase):
    def test_noop_save_is_byte_identical(self):
        for name in sorted(os.listdir(COLLS)):
            for keep in (None, ('path', 'name'), ('path',)):
                with self.subTest(name=name, keep=keep):
                    d = self.copy_coll(name)
                    before = snapshot(d)
                    coll = P.read_collection(d)
                    if keep:
                        coll = strip_private(coll, keep)
                    changed = P.write_collection(d, json.loads(json.dumps(coll)))
                    self.assertEqual(changed, [])
                    self.assertEqual(snapshot(d), before)
                    shutil.rmtree(d)

    def test_rerender_without_private_data_matches_disk(self):
        """Even when every request is rebuilt from the v2.1 view, Postman-written files keep
        their bytes (unchanged values keep their original text)."""
        d = self.copy_coll('workslocal')
        before = snapshot(d)
        coll = P.read_collection(d)
        coll = strip_private(coll)
        coll[P.PRIVATE] = {'path': ''}
        self.assertEqual(P.write_collection(d, coll), [])
        self.assertEqual(snapshot(d), before)

    def test_read_shapes(self):
        c = P.read_collection(os.path.join(COLLS, 'workslocal'))
        self.assertEqual(c['info']['name'], 'workslocal')      # the folder name (no `name:` in the definition)
        self.assertEqual(c['info']['schema'], P.SCHEMA_V21)
        self.assertEqual([i['name'] for i in c['item']], ['Health', 'Auth', 'Account', 'API Keys', 'Tunnels'])
        keys = find(c, 'API Keys')
        self.assertEqual(keys['auth'], {'type': 'bearer', 'bearer': [{'key': 'token', 'value': '{{auth_token}}', 'type': 'string'}]})
        create = find(c, 'API Keys', 'Create API Key')
        self.assertEqual(create['request']['method'], 'POST')
        self.assertEqual(create['request']['body']['options']['raw']['language'], 'json')
        self.assertEqual(create['event'][0]['listen'], 'test')
        self.assertEqual([r['code'] for r in create['response']], [201, 401, 400, 403])   # by `order`
        self.assertEqual(c['event'][0]['listen'], 'test')
        self.assertTrue(c['info']['description'].startswith('WorksLocal tunneling relay API.'))

    def test_read_body_and_auth_variants(self):
        rune = P.read_collection(os.path.join(COLLS, 'rune-infer'))
        mp = find(rune, 'Audio', 'Audio Transcription (Multipart)')
        fd = mp['request']['body']['formdata']
        self.assertEqual(fd[0]['type'], 'file')
        self.assertTrue(any(e.get('disabled') for e in fd))
        shop = P.read_collection(os.path.join(COLLS, 'testnizer-shop'))
        gql = find(shop, 'Admin', 'GraphQL body')
        self.assertEqual(gql['request']['body']['mode'], 'graphql')
        self.assertIn('query', gql['request']['body']['graphql'])
        farms = P.read_collection(os.path.join(COLLS, 'bcgov-farms'))
        imp = find(farms, 'Imports', 'Import BPU')
        self.assertEqual(imp['request']['body']['mode'], 'file')
        code = find(farms, 'Generic Codes', 'Get Code')
        self.assertEqual(code['request']['url']['variable'][0]['key'], 'codeTableName')
        clin = P.read_collection(os.path.join(COLLS, 'clinica'))
        lista = find(clin, 'Usuario', 'Lista')
        self.assertTrue(any(q.get('disabled') for q in lista['request']['url']['query']))

    def test_ids_are_stable_and_derived(self):
        a = P.read_collection(os.path.join(COLLS, 'workslocal'))
        b = P.read_collection(os.path.join(COLLS, 'workslocal'))
        item = find(a, 'Health', 'Health Check')
        self.assertEqual(item['id'], find(b, 'Health', 'Health Check')['id'])
        self.assertEqual(item['id'], P.derived_id('workslocal', 'Health/Health Check.request.yaml'))
        ids = []

        def walk(n):
            for i in n.get('item', []):
                ids.append(i['id'])
                walk(i)
        walk(a)
        self.assertEqual(len(ids), len(set(ids)))


# ---------------------------------------------------------------------------------------
# Collections: v2.1 -> v3 -> v2.1
# ---------------------------------------------------------------------------------------

RICH_V21 = {
    'info': {'name': 'Rich', 'schema': P.SCHEMA_V21, 'description': 'Collection docs'},
    'auth': {'type': 'basic', 'basic': [{'key': 'username', 'value': 'u', 'type': 'string'},
                                        {'key': 'password', 'value': '{{pw}}', 'type': 'string'}]},
    'event': [{'listen': 'prerequest', 'script': {'type': 'text/javascript', 'exec': ['console.log(1)']}}],
    'variable': [{'key': 'base', 'value': 'http://localhost:1'}, {'key': 'off', 'value': 'x', 'disabled': True}],
    'item': [
        {'name': 'Folder: one/two', 'description': 'folder docs',
         'auth': {'type': 'apikey', 'apikey': [{'key': 'key', 'value': 'X-Key', 'type': 'string'},
                                               {'key': 'value', 'value': '{{k}}', 'type': 'string'},
                                               {'key': 'in', 'value': 'header', 'type': 'string'}]},
         'item': [
             {'name': 'Query & path', 'request': {
                 'method': 'GET',
                 'header': [{'key': 'Accept', 'value': '*/*'}, {'key': 'X-Off', 'value': '1', 'disabled': True},
                            {'key': 'X-Doc', 'value': 'v', 'description': 'documented'}],
                 'url': {'raw': '{{base}}/users/:id?page=1&size=10',
                         'query': [{'key': 'page', 'value': '1'}, {'key': 'size', 'value': '10'},
                                   {'key': 'debug', 'value': 'true', 'disabled': True}],
                         'variable': [{'key': 'id', 'value': '42', 'description': 'user id'}]},
                 'description': 'Gets a user.\n\nWith *markdown*.'},
              'response': [{'name': '200 OK', 'originalRequest': {'method': 'GET', 'url': '{{base}}/users/42', 'header': []},
                            'status': 'OK', 'code': 200, '_postman_previewlanguage': 'json',
                            'header': [{'key': 'Content-Type', 'value': 'application/json'}],
                            'body': '{\n  "id": 42\n}'},
                           {'name': '404', 'originalRequest': {'method': 'GET', 'url': '{{base}}/users/0', 'header': []},
                            'status': 'Not Found', 'code': 404, '_postman_previewlanguage': 'text',
                            'header': [], 'body': 'nope'}]},
             {'name': 'Form', 'request': {'method': 'POST', 'header': [], 'url': '{{base}}/form',
                                          'body': {'mode': 'formdata', 'formdata': [
                                              {'key': 'f', 'type': 'file', 'src': ['/tmp/a.txt']},
                                              {'key': 't', 'type': 'text', 'value': 'v', 'disabled': True}]}},
              'response': []},
         ]},
        {'name': 'Urlencoded', 'request': {'method': 'POST', 'header': [], 'url': '{{base}}/token',
                                           'auth': {'type': 'noauth'},
                                           'body': {'mode': 'urlencoded', 'urlencoded': [
                                               {'key': 'grant_type', 'value': 'client_credentials'},
                                               {'key': 'scope', 'value': 'a b'}]}},
         'event': [{'listen': 'test', 'script': {'type': 'text/javascript',
                                                 'exec': ['pm.test("ok", () => {', '  pm.response.to.have.status(200);', '});']}}],
         'protocolProfileBehavior': {'followRedirects': False, 'disabledSystemHeaders': {'accept': True}},
         'response': []},
        {'name': 'GraphQL', 'request': {'method': 'POST', 'header': [], 'url': '{{base}}/graphql',
                                        'body': {'mode': 'graphql', 'graphql': {'query': 'query { me { id } }',
                                                                                'variables': '{"a": 1}'}}},
         'response': []},
        {'name': 'Binary', 'request': {'method': 'PUT', 'header': [], 'url': '{{base}}/upload',
                                       'body': {'mode': 'file', 'file': {'src': '/tmp/b.bin'}}}, 'response': []},
        {'name': 'XML', 'request': {'method': 'POST', 'header': [{'key': 'Content-Type', 'value': 'application/xml'}],
                                    'url': '{{base}}/xml',
                                    'body': {'mode': 'raw', 'raw': '<a>\n  <b/>\n</a>\n',
                                             'options': {'raw': {'language': 'xml'}}}}, 'response': []},
        {'name': 'Bearer', 'request': {'method': 'DELETE', 'header': [], 'url': '{{base}}/x',
                                       'auth': {'type': 'bearer', 'bearer': [{'key': 'token', 'value': '{{t}}', 'type': 'string'}]}},
         'response': []},
        {'name': 'Empty folder', 'item': []},
    ],
}


class V21RoundTripTests(TempDirCase):
    def round_trip(self, src):
        d = os.path.join(self.tmp, 'coll')
        P.write_collection(d, copy.deepcopy(src))
        return d, P.read_collection(d)

    def test_repo_example_collection(self):
        src = json.loads(rd(EXAMPLE_V21))
        d, back = self.round_trip(src)
        self.assertEqual(clean(back), clean(src))
        self.assertIn('Auth/Register.request.yaml', P.list_files(d))

    def test_rich_collection(self):
        d, back = self.round_trip(RICH_V21)
        self.assertEqual(clean(back), clean(RICH_V21))
        files = P.list_files(d)
        self.assertIn('Folder- one-two/Query & path.request.yaml', files)
        self.assertIn('Folder- one-two/.resources/Query & path.resources/examples/200 OK.example.yaml', files)
        self.assertIn('Empty folder/.resources/definition.yaml', files)
        text = rd(os.path.join(d, 'Folder- one-two', 'Query & path.request.yaml'))
        self.assertIn('pathVariables:', text)
        self.assertIn('examples: ./.resources/Query & path.resources/examples', text)

    def test_write_is_idempotent(self):
        d, back = self.round_trip(RICH_V21)
        before = snapshot(d)
        self.assertEqual(P.write_collection(d, back), [])
        self.assertEqual(P.write_collection(d, RICH_V21), [])     # same content, no private data
        self.assertEqual(snapshot(d), before)

    def test_secret_variables_are_not_written(self):
        src = copy.deepcopy(RICH_V21)
        src['variable'].append({'key': 'tok', 'value': 'SECRET-123', 'type': 'secret'})
        d, back = self.round_trip(src)
        text = rd(os.path.join(d, '.resources', 'definition.yaml'))
        self.assertNotIn('SECRET-123', text)
        self.assertIn('secret: true', text)
        self.assertEqual(back['variable'][-1], {'key': 'tok', 'value': '', 'type': 'secret'})

    def test_new_files_are_owner_only(self):
        if os.name != 'posix':
            self.skipTest('POSIX permissions')
        d, _ = self.round_trip(RICH_V21)
        for f in P.list_files(d):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, f)).st_mode), 0o600, f)


# ---------------------------------------------------------------------------------------
# Collections: edits
# ---------------------------------------------------------------------------------------

class EditTests(TempDirCase):
    def setUp(self):
        super().setUp()
        self.d = self.copy_coll('workslocal')
        self.coll = P.read_collection(self.d)
        self.before = snapshot(self.d)

    def save(self):
        changed = P.write_collection(self.d, self.coll)
        self.after = snapshot(self.d)
        return changed

    def test_edit_one_request_changes_one_file(self):
        find(self.coll, 'API Keys', 'Create API Key')['request']['url'] = '{{base_url}}/api/v2/keys'
        self.assertEqual(self.save(), ['API Keys/Create API Key.request.yaml'])
        self.assertEqual(self.changed_files(self.before, self.after), ['API Keys/Create API Key.request.yaml'])
        old = self.before['API Keys/Create API Key.request.yaml'].decode().splitlines()
        new = self.after['API Keys/Create API Key.request.yaml'].decode().splitlines()
        self.assertEqual(len(old), len(new))
        self.assertEqual([(a, b) for a, b in zip(old, new) if a != b],
                         [("url: '{{base_url}}/api/v1/keys'", "url: '{{base_url}}/api/v2/keys'")])

    def test_edit_header_and_script(self):
        req = find(self.coll, 'API Keys', 'Create API Key')
        req['request']['header'].append({'key': 'X-Trace', 'value': '1', 'disabled': True})
        req['event'][0]['script']['exec'].append('// done')
        self.assertEqual(self.save(), ['API Keys/Create API Key.request.yaml'])
        doc = P.yaml_load(self.after['API Keys/Create API Key.request.yaml'])
        self.assertEqual(doc['headers'], [{'key': 'Content-Type', 'value': 'application/json'},
                                          {'key': 'X-Trace', 'value': '1', 'disabled': True}])
        self.assertTrue(doc['scripts'][0]['code'].endswith('// done'))
        self.assertEqual(doc['scripts'][0]['type'], 'afterResponse')

    def test_edit_example(self):
        ex = find(self.coll, 'Health', 'Health Check')['response'][0]
        ex['body'] = '{"ok": true}'
        changed = self.save()
        self.assertEqual(changed, ['Health/.resources/Health Check.resources/examples/200 OK.example.yaml'])

    def test_rename_request_moves_file_and_examples(self):
        item = find(self.coll, 'API Keys', 'Create API Key')
        ex_names = [r['name'] for r in item['response']]
        item['name'] = 'Create key: new/style'
        self.save()
        files = set(self.after)
        self.assertNotIn('API Keys/Create API Key.request.yaml', files)
        self.assertIn('API Keys/Create key- new-style.request.yaml', files)
        self.assertIn('API Keys/.resources/Create key- new-style.resources/examples/201 Created.example.yaml', files)
        doc = P.yaml_load(self.after['API Keys/Create key- new-style.request.yaml'])
        self.assertEqual(doc['name'], 'Create key: new/style')
        self.assertEqual(doc['examples'], './.resources/Create key- new-style.resources/examples')
        self.assertEqual(self.after['API Keys/.resources/Create key- new-style.resources/examples/201 Created.example.yaml'],
                         self.before['API Keys/.resources/Create API Key.resources/examples/201 Created.example.yaml'])
        back = P.read_collection(self.d)
        self.assertEqual([r['name'] for r in find(back, 'API Keys', 'Create key: new/style')['response']], ex_names)

    def test_rename_keeps_inode(self):
        if os.name != 'posix':
            self.skipTest('inodes')
        ino = os.stat(os.path.join(self.d, 'Auth', 'Login Page.request.yaml')).st_ino
        find(self.coll, 'Auth', 'Login Page')['name'] = 'Sign in'
        self.assertEqual(self.save(), ['Auth/Sign in.request.yaml'])      # moved, content unchanged
        self.assertEqual(os.stat(os.path.join(self.d, 'Auth', 'Sign in.request.yaml')).st_ino, ino)

    def test_rename_folder_moves_directory(self):
        os.makedirs(os.path.join(self.d, 'Health', 'notes'))
        wr(os.path.join(self.d, 'Health', 'notes', 'README.txt'), 'w', data='mine')
        find(self.coll, 'Health')['name'] = 'Status'
        self.save()
        files = set(self.after)
        self.assertFalse(any(f.startswith('Health/') for f in files))
        self.assertIn('Status/Health Check.request.yaml', files)
        self.assertIn('Status/notes/README.txt', files)     # not ours, but travels with the folder
        self.assertEqual(self.changed_files(self.before, self.after),
                         sorted(['Health/.resources/Health Check.resources/examples/200 OK.example.yaml',
                                 'Health/.resources/Readiness Check.resources/examples/200 Ready.example.yaml',
                                 'Health/.resources/definition.yaml', 'Health/Health Check.request.yaml',
                                 'Health/Readiness Check.request.yaml',
                                 'Status/.resources/Health Check.resources/examples/200 OK.example.yaml',
                                 'Status/.resources/Readiness Check.resources/examples/200 Ready.example.yaml',
                                 'Status/.resources/definition.yaml', 'Status/Health Check.request.yaml',
                                 'Status/Readiness Check.request.yaml', 'Status/notes/README.txt']))
        self.assertEqual(self.after['Status/Health Check.request.yaml'], self.before['Health/Health Check.request.yaml'])

    def test_move_request_between_folders(self):
        src = find(self.coll, 'Health')
        item = src['item'].pop(0)
        find(self.coll, 'Account')['item'].append(item)
        self.save()
        self.assertIn('Account/Health Check.request.yaml', self.after)
        self.assertIn('Account/.resources/Health Check.resources/examples/200 OK.example.yaml', self.after)
        self.assertNotIn('Health/Health Check.request.yaml', self.after)
        doc = P.yaml_load(self.after['Account/Health Check.request.yaml'])
        self.assertGreater(doc['order'], P.yaml_load(self.after['Account/Get Account.request.yaml'])['order'])

    def test_delete_request_and_folder(self):
        keys = find(self.coll, 'API Keys')
        keys['item'] = [i for i in keys['item'] if i['name'] != 'Revoke API Key']
        self.coll['item'] = [i for i in self.coll['item'] if i['name'] != 'Tunnels']
        self.save()
        self.assertFalse(any('Revoke API Key' in f for f in self.after))
        self.assertFalse(any(f.startswith('Tunnels/') for f in self.after))
        self.assertFalse(os.path.exists(os.path.join(self.d, 'Tunnels')))
        self.assertEqual(len(self.after), len(self.before) - 7)

    def test_reorder_changes_only_order_values(self):
        h = find(self.coll, 'Health')
        h['item'].reverse()
        changed = self.save()
        self.assertEqual(len(changed), 1)
        for f in changed:
            old = self.before[f].decode().splitlines()
            new = self.after[f].decode().splitlines()
            self.assertEqual([a for a, b in zip(old, new) if a != b], ['order: 1000'])
        back = P.read_collection(self.d)
        self.assertEqual([i['name'] for i in find(back, 'Health')['item']], ['Readiness Check', 'Health Check'])

    def test_swap_names(self):
        h = find(self.coll, 'Health')
        a, b = h['item']
        a['name'], b['name'] = b['name'], a['name']
        self.save()
        self.assertEqual(P.yaml_load(self.after['Health/Health Check.request.yaml'])['url'], '{{base_url}}/health/ready')
        self.assertEqual(P.yaml_load(self.after['Health/Readiness Check.request.yaml'])['url'], '{{base_url}}/health')

    def test_new_request_and_collision(self):
        h = find(self.coll, 'Health')
        h['item'].append({'name': 'health check', 'request': {'method': 'GET', 'url': '{{base_url}}/h2', 'header': []}})
        h['item'].append({'name': 'CON', 'request': {'method': 'GET', 'url': 'x', 'header': []}})
        self.save()
        self.assertIn('Health/health check-1.request.yaml', self.after)
        self.assertIn('Health/CON-.request.yaml', self.after)
        doc = P.yaml_load(self.after['Health/health check-1.request.yaml'])
        self.assertEqual(doc['name'], 'health check')
        self.assertEqual(doc['order'], 3000)

    def test_unknown_data_survives(self):
        f = os.path.join(self.d, 'Health', 'Health Check.request.yaml')
        text = rd(f).replace('order: 1000\n', 'order: 1000\nx-future:\n  nested: [1]\n# a comment\n'
                                                    'protocolSettings: {}\n')
        text = text.replace("url: '{{base_url}}/health'", "# url comment\nurl: '{{base_url}}/health'")
        wr(f, 'w', data=text)
        with open(os.path.join(self.d, 'Health', 'Socket.request.yaml'), 'w', encoding='utf-8', newline='') as fh:
            fh.write('$kind: websocket-request\nurl: wss://x\norder: 5000\n')
        wr(os.path.join(self.d, 'Health', 'notes.md'), 'w', data='# notes\n')
        coll = P.read_collection(self.d)
        self.assertEqual(len(find(coll, 'Health')['item']), 2)       # websocket file is not ours
        find(coll, 'Health', 'Health Check')['request']['method'] = 'HEAD'
        P.write_collection(self.d, coll)
        new = rd(f)
        self.assertEqual(new, text.replace('method: GET', 'method: HEAD'))
        self.assertEqual(rd(os.path.join(self.d, 'Health', 'Socket.request.yaml')),
                         '$kind: websocket-request\nurl: wss://x\norder: 5000\n')
        self.assertTrue(os.path.exists(os.path.join(self.d, 'Health', 'notes.md')))

    def test_unknown_fields_inside_lossy_groups_survive(self):
        d = self.copy_coll('postair')
        coll = P.read_collection(d)
        before = snapshot(d)
        coll['item'][0]['item'][0]['name'] += ''     # touch nothing
        req = None
        for folder in coll['item']:
            for it in folder.get('item', []):
                if it['request'].get('url') and it.get('event'):
                    req = it
                    break
            if req:
                break
        req['request']['method'] = 'POST'
        changed = P.write_collection(d, coll)
        self.assertEqual(len(changed), 1)
        doc = P.yaml_load(snapshot(d)[changed[0]])
        olddoc = P.yaml_load(before[changed[0]])
        olddoc['method'] = 'POST'
        self.assertEqual(doc, olddoc)

    def test_crlf_and_bom_kept_on_edit(self):
        d = self.copy_coll('bcgov-farms')
        coll = P.read_collection(d)
        item = find(coll, 'Generic Codes', 'Get Code')
        item['request']['method'] = 'PUT'
        changed = P.write_collection(d, coll)
        self.assertEqual(changed, ['Generic Codes/Get Code.request.yaml'])
        data = rd(os.path.join(d, changed[0]), 'rb')
        self.assertNotIn(b'\n', data.replace(b'\r\n', b''))
        self.assertIn(b'method: PUT\r\n', data)

    def test_conflict_detection(self):
        f = os.path.join(self.d, 'Health', 'Health Check.request.yaml')
        wr(f, 'a', data='# edited elsewhere\n')
        find(self.coll, 'Health', 'Readiness Check')['request']['method'] = 'HEAD'
        self.save()                                   # unrelated edit: other file left alone
        self.assertTrue(rd(f).endswith('# edited elsewhere\n'))
        find(self.coll, 'Health', 'Health Check')['request']['method'] = 'HEAD'
        with self.assertRaises(P.ConflictError):
            P.write_collection(self.d, self.coll)
        self.assertTrue(rd(f).endswith('# edited elsewhere\n'))

    def test_files_added_elsewhere_are_not_deleted(self):
        with open(os.path.join(self.d, 'Health', 'New One.request.yaml'), 'w', encoding='utf-8', newline='') as fh:
            fh.write('$kind: http-request\nurl: x\nmethod: GET\norder: 9000\n')
        find(self.coll, 'Health')['item'].append({'name': 'New One', 'request': {'method': 'GET', 'url': 'y'}})
        self.save()
        self.assertIn('Health/New One.request.yaml', self.after)
        self.assertIn('Health/New One-1.request.yaml', self.after)


class RandomEditTests(TempDirCase):
    """Seeded random renames, moves, deletes, reorders and additions on every fixture: reading
    back gives the edited v2.1 view, files not ours keep their bytes, a second save is a no-op."""

    def test_random_edits(self):
        for seed in range(6):
            rnd = random.Random(seed)
            for name in sorted(os.listdir(COLLS)):
                with self.subTest(seed=seed, name=name):
                    d = self.copy_coll(name)
                    before = snapshot(d)
                    coll = P.read_collection(d)
                    owned = set(coll[P.PRIVATE]['files'])
                    self.edit(coll, rnd)
                    expect = clean(json.loads(json.dumps(coll)))
                    P.write_collection(d, coll)
                    back = P.read_collection(d)
                    self.assertEqual(clean(back), expect)
                    after = snapshot(d)
                    self.assertEqual(sorted(v for f, v in before.items() if f not in owned),
                                     sorted(v for f, v in after.items() if f not in back[P.PRIVATE]['files']))
                    self.assertFalse([f for f in after if '.mv-' in f or f.endswith('.tmp')])
                    self.assertEqual(P.write_collection(d, back), [])
                    shutil.rmtree(d)

    @staticmethod
    def edit(coll, rnd):
        def walk(n, acc):
            for it in n.get('item', []):
                acc.append((it, n))
                walk(it, acc)
            return acc
        for _ in range(4):
            nodes = walk(coll, [])
            reqs = [(n, p) for n, p in nodes if 'request' in n]
            folders = [n for n, p in nodes if 'item' in n] + [coll]
            op = rnd.choice(['rename', 'edit', 'move', 'delete', 'reorder', 'add', 'renamefolder'])
            if op == 'rename' and reqs:
                n, p = rnd.choice(reqs)
                n['name'] += rnd.choice([' v2', ': x/y', '.', ''])
            elif op == 'edit' and reqs:
                n, p = rnd.choice(reqs)
                n['request']['method'] = rnd.choice(['GET', 'POST', 'PATCH'])
                n['request'].setdefault('header', []).append({'key': 'X-T', 'value': '1'})
            elif op == 'move' and reqs:
                n, p = rnd.choice(reqs)
                p['item'].remove(n)
                rnd.choice(folders)['item'].append(n)
            elif op == 'delete' and reqs:
                n, p = rnd.choice(reqs)
                p['item'].remove(n)
            elif op == 'reorder':
                rnd.shuffle(rnd.choice(folders)['item'])
            elif op == 'add':
                rnd.choice(folders)['item'].append({'name': 'New ' + str(rnd.randint(0, 3)), 'response': [],
                                                    'request': {'method': 'GET', 'url': '{{u}}/n', 'header': []}})
            elif op == 'renamefolder' and len(folders) > 1:
                rnd.choice(folders[:-1])['name'] += ' (old)'


# ---------------------------------------------------------------------------------------
# Hostile input
# ---------------------------------------------------------------------------------------

class HostileTests(TempDirCase):
    def test_symlinked_file_is_refused(self):
        if not hasattr(os, 'symlink'):
            self.skipTest('no symlinks')
        d = self.copy_coll('gym')
        secret = os.path.join(self.tmp, 'secret.txt')
        wr(secret, 'w', data='$kind: http-request\nurl: leaked\n')
        os.symlink(secret, os.path.join(d, 'evil.request.yaml'))
        with self.assertRaises(P.FormatError):
            P.read_collection(d)

    def test_symlinked_root_and_folder_refused(self):
        if not hasattr(os, 'symlink'):
            self.skipTest('no symlinks')
        d = self.copy_coll('gym')
        link = os.path.join(self.tmp, 'link')
        os.symlink(d, link)
        with self.assertRaises(P.FormatError):
            P.read_collection(link)
        with self.assertRaises(P.FormatError):
            P.write_collection(link, P.read_collection(d))
        outside = os.path.join(self.tmp, 'outside')
        os.mkdir(outside)
        coll = P.read_collection(d)
        os.symlink(outside, os.path.join(d, 'Sub'))
        coll['item'].append({'name': 'Sub', 'item': [{'name': 'x', 'request': {'method': 'GET', 'url': 'u'}}],
                             P.PRIVATE: {'path': 'Sub', 'name': 'Sub'}})
        try:
            P.write_collection(d, coll)
        except P.FormatError:
            pass
        self.assertEqual(os.listdir(outside), [])         # nothing written through the link
        with self.assertRaises(P.FormatError):
            P._atomic_write(d, 'Sub/x.request.yaml', b'x')

    def test_private_paths_cannot_escape(self):
        d = self.copy_coll('gym')
        coll = P.read_collection(d)
        for bad in ('../evil.request.yaml', '/etc/passwd', 'a/../../x', 'C:/x'):
            c = copy.deepcopy(coll)
            c['item'][0][P.PRIVATE]['path'] = bad
            with self.subTest(bad=bad), self.assertRaises(P.FormatError):
                P.write_collection(d, c)

    def test_names_cannot_escape(self):
        d = os.path.join(self.tmp, 'c')
        c = {'info': {'name': 'c', 'schema': P.SCHEMA_V21}, 'item': [
            {'name': '..', 'item': [{'name': '../../x', 'request': {'method': 'GET', 'url': 'u'}}]},
            {'name': '.git', 'item': []}]}
        P.write_collection(d, c)
        for f in P.list_files(self.tmp):
            self.assertTrue(f.startswith('c/'), f)
        self.assertFalse(os.path.exists(os.path.join(d, '.git')))

    def test_examples_path_escape_refused(self):
        d = self.copy_coll('gym')
        f = os.path.join(d, 'Admin Get HTML Report.request.yaml')
        text = rd(f)
        wr(f, 'w', data=text + 'examples: ../../../etc\n' if 'examples:' not in text else
                           '\n'.join(l if not l.startswith('examples:') else 'examples: ../../../etc'
                                     for l in text.split('\n')))
        with self.assertRaises(P.FormatError):
            P.read_collection(d)

    def test_huge_and_deep_and_duplicate(self):
        d = self.copy_coll('gym')
        f = os.path.join(d, 'Admin Get HTML Report.request.yaml')
        for content in (b'$kind: http-request\nurl: ' + b'x' * (P.MAX_FILE_BYTES + 10),
                        b'$kind: http-request\na:\n' + b''.join(b' ' * (i + 1) + b'- \n' for i in range(100)) + b'  x\n',
                        b'$kind: http-request\nurl: a\nurl: b\n'):
            wr(f, 'wb', data=content)
            with self.assertRaises(P.FormatError):
                P.read_collection(d)

    def test_not_a_collection(self):
        with self.assertRaises(P.FormatError):
            P.write_collection(os.path.join(self.tmp, 'x'), {'item': []})
        self.assertFalse(P.is_collection_dir(self.tmp))
        self.assertTrue(P.is_collection_dir(os.path.join(COLLS, 'workslocal')))


# ---------------------------------------------------------------------------------------
# Environments, globals, helpers
# ---------------------------------------------------------------------------------------

class EnvironmentTests(TempDirCase):
    def test_read_and_noop_write(self):
        for f in ('environments/WorksLocal - Local.environment.yaml', 'environments/EShop Localhost.environment.yaml',
                  'globals/workspace.globals.yaml'):
            with self.subTest(f=f):
                dst = os.path.join(self.tmp, os.path.basename(f))
                shutil.copyfile(os.path.join(FIX, f), dst)
                before = rd(dst, 'rb')
                reader = P.read_globals if 'globals' in f else P.read_environment
                writer = P.write_globals if 'globals' in f else P.write_environment
                env = reader(dst)
                self.assertFalse(writer(dst, json.loads(json.dumps(env))))
                self.assertFalse(writer(dst, strip_private(env)))
                self.assertEqual(rd(dst, 'rb'), before)

    def test_shape_and_edit(self):
        dst = os.path.join(self.tmp, 'WorksLocal - Local.environment.yaml')
        shutil.copyfile(os.path.join(FIX, 'environments', 'WorksLocal - Local.environment.yaml'), dst)
        env = P.read_environment(dst)
        self.assertEqual(env['name'], 'WorksLocal - Local')
        self.assertEqual(env['values'][0], {'key': 'base_url', 'value': 'http://localhost:8787', 'enabled': True, 'type': 'default'})
        env['values'][0]['value'] = 'http://localhost:9999'
        env['values'].append({'key': 'token', 'value': 'abc', 'enabled': True, 'type': 'secret'})
        env['values'].append({'key': 'n', 'value': '42', 'enabled': False, 'type': 'default'})
        self.assertTrue(P.write_environment(dst, env))
        text = rd(dst)
        self.assertIn("value: 'http://localhost:9999'", text)
        self.assertNotIn('abc', text)
        self.assertIn("  - key: token\n    enabled: true\n    secret: true\n", text)
        self.assertIn("  - key: n\n    value: '42'\n    enabled: false\n", text)
        back = P.read_environment(dst)
        self.assertEqual(back['values'][-2], {'key': 'token', 'value': '', 'enabled': True, 'type': 'secret'})

    def test_json_globals_stay_json(self):
        dst = os.path.join(self.tmp, 'workspace.globals.yaml')
        wr(dst, 'w', data='{"name": "Globals", "values": [{"key": "a", "value": "1", "enabled": true}]}')
        g = P.read_globals(dst)
        self.assertFalse(P.write_globals(dst, g))
        g['values'][0]['value'] = '2'
        self.assertTrue(P.write_globals(dst, g))
        self.assertEqual(json.loads(rd(dst))['values'][0]['value'], '2')

    def test_new_environment_file(self):
        name = P.environment_file_name('Prod: EU/West')
        self.assertEqual(name, 'Prod- EU-West.environment.yaml')
        dst = os.path.join(self.tmp, name)
        P.write_environment(dst, {'name': 'Prod: EU/West', 'values': [{'key': 'u', 'value': '{{x}}', 'enabled': True}]})
        self.assertEqual(rd(dst), "name: 'Prod: EU/West'\nvalues:\n  - key: u\n    value: '{{x}}'\n    enabled: true\n")
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(os.stat(dst).st_mode), 0o600)


class HelperTests(TempDirCase):
    def test_sanitize_name(self):
        cases = {'a/b': 'a-b', 'Fail Test: No Login': 'Fail Test- No Login', 'https://x.com/a': 'https-x.com-a',
                 'feed.': 'feed-', '* Add': '- Add', 'say "hi"': 'say -hi-', 'x' * 70: 'x' * 64,
                 'nul': 'nul-', 'COM1': 'COM1-', '': 'Untitled', '{{base_url}}/api': '{{base_url}}-api',
                 'trail ': 'trail-', 'emoji 😀': 'emoji 😀'}
        for name, stem in cases.items():
            self.assertEqual(P.sanitize_name(name), stem, name)
        self.assertEqual(P.sanitize_name('.hidden', folder=True), '-hidden')

    def test_fingerprint_and_listing(self):
        d = self.copy_coll('gym')
        a = P.fingerprint(d)
        self.assertEqual(a, P.fingerprint(d))
        f = os.path.join(d, 'Admin Get HTML Report.request.yaml')
        st = os.stat(f)
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        self.assertNotEqual(a, P.fingerprint(d))
        self.assertIn('.resources/definition.yaml', P.list_files(d))

    def test_order_assignment(self):
        self.assertEqual(P._assign_orders([1000, 2000, 3000], False), [1000, 2000, 3000])
        out = P._assign_orders([2000, 1000, 3000], False)
        self.assertEqual(out, sorted(out))
        self.assertEqual(sum(a != b for a, b in zip(out, [2000, 1000, 3000])), 1)
        self.assertEqual(P._assign_orders([1000, None, 2000], False), [1000, 1500, 2000])
        self.assertEqual(P._assign_orders([1000, None, None], False), [1000, 2000, 3000])
        self.assertEqual(P._assign_orders([5, None, 6], False), [5, 5.5, 6])
        self.assertEqual(P._assign_orders([None, None], True), [None, None])

    def test_gitignore_template(self):
        t = P.gitignore_template()
        for line in ('.apiman/', '*.secret.*', '.venv*/', 'venv/'):
            self.assertIn(line + '\n', t)


if __name__ == '__main__':
    unittest.main(verbosity=1)
