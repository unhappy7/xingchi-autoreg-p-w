import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from pool import model_probe as mp


KEY = 'fake-loopback-only'


class FakeAPI(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.reply(self.server.catalog)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        prompt = payload.get('input') or payload['messages'][0]['content']
        start = int(prompt.split()[2])
        text = ' '.join(map(str, range(start, start + 20)))
        self.reply({'output_text': text} if 'input' in payload else
                   {'choices': [{'message': {'content': text}}]})

    def reply(self, obj):
        self.server.calls.append((self.path, self.headers.get('Authorization')))
        self.send_response(self.server.status)
        if self.server.status == 302:
            self.send_header('Location', '/redirect')
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())


class DirectTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeAPI)
        self.server.status = 200
        self.server.calls = []
        self.server.catalog = {'data': [{'id': 'org/model'}]}
        self.url = f'http://127.0.0.1:{self.server.server_port}/custom/'
        worker = threading.Thread(target=self.server.serve_forever, args=(0.01,))
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def test_paths_and_auth(self):
        target = mp.DirectTarget(self.url, KEY)
        self.assertEqual(target.models(), ['org/model'])
        for api in ('chat', 'responses'):
            result = mp.probe(target, 'org/model', api, threading.Event())
            self.assertTrue(result['verified'], result)
        self.assertTrue(mp.probe(self.server.server_port, 'm', 'chat', threading.Event())['ok'])
        self.assertEqual(self.server.calls, [('/custom/' + path, 'Bearer ' + KEY)
                         for path in ('models', 'chat/completions', 'responses')] +
                         [('/v1/chat/completions', None)])

    def test_catalog_filters_reflections(self):
        target = mp.DirectTarget(self.url, KEY)
        ids = ['a', 'prefix-' + KEY, self.url, 'a', 'b:free']
        self.server.catalog = {'data': [{'id': name} for name in ids]}
        self.assertEqual(target.models(), ['a', 'b:free'])
        self.assert_safe(target)

    def assert_safe(self, obj):
        self.assertNotIn(KEY, repr(obj))
        self.assertNotIn(self.url, repr(obj))

    def test_validation(self):
        for url, key in [(self.url + '?' + KEY, KEY), (self.url, KEY + '\n'), (self.url, '')]:
            with self.assertRaises(mp.ProbeError) as err:
                mp.DirectTarget(url, key)
            self.assert_safe(err.exception)

    def test_no_redirect_or_raw_errors(self):
        target = mp.DirectTarget(self.url, KEY)
        self.server.catalog = {'error': KEY + self.url}
        for status in (302, 401, 200):
            self.server.status = status
            with self.assertRaises(mp.ProbeError) as err:
                target.models()
            self.assert_safe(err.exception)
        self.assertEqual(len(self.server.calls), 3)

    def test_size_and_cancel(self):
        target = mp.DirectTarget(self.url, KEY)
        with patch.object(mp, 'MAX_BODY', 5), self.assertRaises(mp.ProbeError):
            target.models()
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(mp.probe(target, 'm', 'chat', cancel)['error'], 'Остановлено')
        self.assertEqual(len(self.server.calls), 1)
