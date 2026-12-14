"""Exercise the scanner through the real dashboard on isolated loopback ports."""

import http.client
import json
import re
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import webui
from pool.xingchi_chat_bridge import StreamTranslator


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/v1/models':
            self.reply({'data': [{'id': m} for m in self.server.catalog]})
        elif self.path == '/health':
            self.reply({'status': 'ok', 'models': self.server.catalog})
        else:
            self.send_error(404)

    def reply(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def event(self, data):
        payload = data if isinstance(data, str) else json.dumps(data)
        self.wfile.write(f'data: {payload}\r\n\r\n'.encode())

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        model = payload['model']
        self.server.calls.append((self.path, model, payload.get('stream'), self.headers.get('Authorization')))
        chat = self.path == '/v1/chat/completions'
        prompt = payload['messages'][0]['content'] if chat else str(payload['input'])
        n = int(re.search(r'\b\d{3}\b', prompt)[0])
        answer = ' '.join(str(i) for i in range(n, n + 20))
        refusal = {'type': 'refusal', 'refusal': 'private-detail'}
        if model == 'ref-json':
            return self.reply({'output_text': answer, 'output': [{'type': 'message', 'content': [refusal]}]})
        if model == 'denied':
            return self.reply({'error': 'private-detail'}, 403)
        if model == 'json':
            return self.reply({'choices': [{'message': {'content': answer}, 'finish_reason': 'stop'}]})
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.end_headers()
        self.wfile.write(b': ping\n\n')
        if model == 'hang':
            self.server.started.set()
            self.server.release.wait(4)
            return
        if model == 'error':
            return self.event({'error': {'message': 'private-detail'}})
        if model == 'bad':
            return self.event('{private-detail')
        if model == 'oversize':
            return self.event({'choices': [{'delta': {'content': 'x' * 4096}}]})
        if not chat:
            self.event({'type': 'response.created', 'response': {}})
            if model != 'done':
                self.event({'type': 'response.output_text.delta', 'delta': answer})
            if model in ('done', 'good'):
                self.event({'type': 'response.output_text.done', 'text': answer})
            if model == 'ref-final':
                return self.event({'type': 'response.completed', 'response': {'output': [refusal]}})
            if model in ('ref-delta', 'ref-done'):
                event = {'type': 'response.refusal.delta', 'delta': 'private-detail'} if model == 'ref-delta' else {
                    **refusal, 'type': 'response.refusal.done'}
                completed = {'type': 'response.completed', 'response': {}}
                return self.wfile.write(b''.join(f'data: {json.dumps(e)}\n\n'.encode() for e in (event, completed)))
            kind = 'incomplete' if model == 'cut' else 'completed'
            return self.event({'type': 'response.' + kind, 'response': {'status': kind,
                               'usage': {'input_tokens': 12, 'output_tokens': 42,
                                         'output_tokens_details': {'reasoning_tokens': 3}}}})
        self.event({'choices': [{'delta': {'role': 'assistant', 'content': ''}}]})
        self.event({'choices': [{'delta': {'reasoning_content': 'private-detail', 'content': ' '}}]})
        time.sleep(0.02)
        if model == 'wrong':
            answer = 'private-detail'
        if model != 'empty':
            self.event({'choices': [{'delta': {'content': answer[:3]}}]})
            time.sleep(0.01)
            self.event({'choices': [{'delta': {'content': answer[3:]}}]})
        if model == 'cut':
            return
        if model == 'bridge':
            usage = {'input_tokens': 12, 'output_tokens': 100, 'output_tokens_details': {'reasoning_tokens': 80}}
            chunks = StreamTranslator(model).feed({'type': 'response.completed', 'response': {'usage': usage}})
            return self.wfile.write(b''.join(chunks))
        self.event({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})
        self.event({'choices': [], 'usage': {'prompt_tokens': 13, 'completion_tokens': 39}})
        self.event('[DONE]')


class NativeRelay(Relay):
    def authorized(self):
        gemini = self.path.startswith('/v1beta/')
        header = 'x-goog-api-key' if gemini else 'x-api-key'
        return (self.headers.get(header) == 'synthetic-value' and not self.headers.get('Authorization')
                and 'synthetic-value' not in self.path
                and (gemini or self.headers.get('anthropic-version') == '2023-06-01'))

    def do_GET(self):
        if not self.authorized():
            return self.reply({}, 401)
        if self.path.startswith('/v1/models'):
            second = 'after_id=claude-a' in self.path
            name = 'claude-b' if second else 'claude-a'
            return self.reply(dict(data=[dict(id=name)], last_id=name, has_more=not second))
        if self.path.startswith('/v1beta/models'):
            if 'pageToken=more' in self.path:
                return self.reply(dict(models=[dict(name='models/gemma-b', supportedGenerationMethods=['generateContent'])]))
            return self.reply(dict(models=[dict(name='models/gemini-a', supportedGenerationMethods=['generateContent']),
                                           dict(name='models/vector', supportedGenerationMethods=['embedContent'])],
                                   nextPageToken='more'))
        self.reply({}, 404)

    def do_POST(self):
        if not self.authorized():
            return self.reply({}, 401)
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        claude = self.path == '/v1/messages'
        if claude and body.get('stream') and body.get('max_tokens') and body['model'] == 'claude-b':
            prompt = body['messages'][0]['content']
        elif self.path == '/v1beta/models/gemma-b:streamGenerateContent?alt=sse':
            prompt = body['contents'][0]['parts'][0]['text']
        else:
            return self.reply({}, 400)
        n = int(re.search(r'\b\d{3}\b', str(prompt))[0])
        text = ' '.join(map(str, range(n, n + 20)))
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        if claude:
            self.event(dict(type='message_start', message=dict(usage=dict(input_tokens=11, output_tokens=1))))
            self.event(dict(type='content_block_delta', index=0, delta=dict(type='thinking_delta', thinking='hidden')))
        else:
            self.event(dict(candidates=[dict(content=dict(parts=[dict(thought=True, text='hidden')]))]))
        for part in (text[:12], text[12:]):
            time.sleep(.015)
            if claude:
                self.event(dict(type='content_block_delta', index=1, delta=dict(type='text_delta', text=part)))
            else:
                self.event(dict(candidates=[dict(content=dict(parts=[dict(text=part)]))]))
        reason = getattr(self.server, 'reason', 'end_turn' if claude else 'STOP')
        if reason is None:
            return
        if claude:
            self.event(dict(type='message_delta', delta=dict(stop_reason=reason), usage=dict(output_tokens=39)))
            self.event(dict(type='message_stop'))
        else:
            self.event(dict(candidates=[dict(finishReason=reason)], usageMetadata=dict(
                promptTokenCount=11, candidatesTokenCount=39, thoughtsTokenCount=20, totalTokenCount=70)))


class ScannerTests(unittest.TestCase):
    def serve(self, handler):
        server = self.enterContext(ThreadingHTTPServer(('127.0.0.1', 0), handler))
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        self.relay = self.serve(Relay)
        self.relay.catalog = ['good', 'wrong', 'json', 'empty', 'denied', 'hang', 'cut', 'error']
        self.relay.calls = []
        self.relay.catalog.extend(['bridge', 'done', 'ref-json', 'ref-final', 'ref-delta', 'ref-done'])
        self.relay.started = threading.Event()
        self.relay.release = threading.Event()
        self.addCleanup(self.relay.release.set)
        self.enterContext(patch.object(webui, 'POOL_PORT', self.relay.server_port))
        self.enterContext(patch.object(webui, 'proxy_status', return_value={}))
        self.enterContext(patch.object(webui, 'discover', return_value={'pool': None, 'autoreg': None}))
        self.ui = self.serve(webui.Handler)
        self.ui.panel = webui.Panel()
        self.ui.panel.refresh_pool()

    def api(self, path='', payload=None, **headers):
        with closing(http.client.HTTPConnection('127.0.0.1', self.ui.server_port, timeout=2)) as conn:
            conn.request('GET' if payload is None else 'POST', '/api/scan' + path,
                         None if payload is None else json.dumps(payload),
                         {'Content-Type': 'application/json', **headers})
            with conn.getresponse() as response:
                return response.status, json.load(response)

    def start(self, models, api='chat', repeats=1):
        code, data = self.api('/start', dict(models=models, api=api, repeats=repeats))
        self.assertEqual(code, 202, data)
        return data['id']

    def finished(self):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            code, data = self.api()
            self.assertEqual(code, 200)
            if not data['running']:
                return data
            time.sleep(0.01)
        self.fail('scan did not finish')

    def test_protocol_selection_is_explicit_and_direct_only(self):
        opts = dict(base_url=f'http://127.0.0.1:{self.relay.server_port}', api_key='synthetic-value')
        for protocol in ('unknown', None, []):
            self.assertEqual(self.api('/models', dict(opts, protocol=protocol))[0], 400)
        for api in ('anthropic', 'gemini'):
            params = dict(api=api, models=['good'], repeats=1)
            self.assertEqual(self.api('/start', params)[0], 400)
            self.assertEqual(self.api('/start', dict(params, protocol=api))[0], 400)
            self.assertEqual(self.api('/start', dict(params, **opts, protocol='openai'))[0], 400)
        self.assertFalse(self.relay.calls)

    def test_native_reject_interrupted_or_blocked_after_correct_text(self):
        relay = self.serve(NativeRelay)
        for protocol, model, reasons in [('anthropic', 'claude-b', (None, 'max_tokens', 'refusal')),
                                         ('gemini', 'gemma-b', (None, 'MAX_TOKENS', 'SAFETY'))]:
            opts = dict(base_url=f'http://127.0.0.1:{relay.server_port}', api_key='synthetic-value',
                        protocol=protocol, models=[model], api=protocol, repeats=1)
            other = 'gemini' if protocol == 'anthropic' else 'anthropic'
            self.assertEqual(self.api('/start', dict(opts, api=other))[0], 400)
            for reason in reasons:
                with self.subTest(protocol=protocol, reason=reason):
                    relay.reason = reason
                    self.assertEqual(self.api('/start', opts)[0], 202)
                    sample, = self.finished()['samples']
                    self.assertEqual(sample['chunks'], 2)
                    self.assertFalse(sample['ok'])
                    self.assertFalse(sample['verified'])

    def test_native_catalog_generation_and_usage(self):
        relay = self.serve(NativeRelay)
        for protocol, names in [('anthropic', ['claude-a', 'claude-b']), ('gemini', ['gemini-a', 'gemma-b'])]:
            with self.subTest(protocol=protocol):
                opts = dict(base_url=f'http://127.0.0.1:{relay.server_port}', api_key='synthetic-value', protocol=protocol)
                self.assertEqual(self.api('/models', opts), (200, {'models': names}))
                args = dict(opts, models=names[1:], repeats=1)
                self.assertEqual(self.api('/start', dict(args, api='both'))[0], 400)
                self.assertEqual(self.api('/start', dict(args, api=protocol))[0], 202)
                report = self.finished()
                self.assertNotIn(opts['api_key'], str(report))
                self.assertNotIn(opts['base_url'], str(report))
                sample, = report['samples']
                self.assertTrue(sample['verified'], sample)
                self.assertEqual(sample['api'], protocol)
                self.assertEqual(sample['input_tokens'], 11)
                self.assertEqual(sample['chunks'], 2)
                self.assertGreater(sample['ttft_ms'] - sample['ttfs_ms'], 8)
                self.assertAlmostEqual(sample['tps'] * (sample['last_text_ms'] - sample['ttft_ms']) / 1000, 38, delta=.02)

    def test_direct_without_pool_or_import(self):
        self.ui.panel.pool = {'status': 'offline'}
        credentials = dict(base_url=f'http://127.0.0.1:{self.relay.server_port}', api_key='temporary-test-value')
        with patch.object(webui, 'import_keys') as save, patch.object(webui, 'POOL_PORT', 0):
            status, catalog = self.api('/models', credentials)
            self.assertEqual(status, 200, catalog)
            self.assertIn('good', catalog['models'])
            self.assertFalse(self.relay.calls)
            opts = dict(credentials, models=['good'], api='both', repeats=1)
            self.assertEqual(self.api('/start', opts)[0], 202)
            report = self.finished()
            self.assertEqual(report['source'], 'direct')
            self.assertEqual([s['verified'] for s in report['samples']], [True, True])
            self.assertEqual([call[-1] for call in self.relay.calls], ['Bearer temporary-test-value'] * 2)
            for value in credentials.values():
                self.assertNotIn(value, str((catalog, report, self.ui.panel.scan)))
            save.assert_not_called()

    def test_direct_cancel_private_and_validate(self):
        credentials = dict(base_url=f'http://127.0.0.1:{self.relay.server_port}', api_key='volatile-test-value')
        self.assertEqual(self.api('/models', credentials, Origin='https://example.invalid')[0], 403)
        self.assertEqual(self.api('/models', dict(credentials, extra=1))[0], 400)
        opts = dict(credentials, models=['hang'], api='chat', repeats=2)
        self.assertEqual(self.api('/start', dict(opts, models=['absent']))[0], 400)
        status, job = self.api('/start', opts)
        self.assertEqual(status, 202)
        self.assertTrue(self.relay.started.wait(1))
        active = self.api()[1]
        self.assertEqual(self.api('/stop', {'id': job['id']})[0], 202)
        report = self.finished()
        self.assertTrue(report['cancelled'])
        for value in credentials.values():
            self.assertNotIn(value, str((job, active, report)))
        self.assertEqual(len(self.relay.calls), 1)

    def test_bridge_decode_rate(self):
        self.start(['bridge', 'good'])
        detailed, plain = self.finished()['samples']
        self.assertEqual(detailed['reasoning_tokens'], 80)
        self.assertIsNone(plain['reasoning_tokens'])
        for row, intervals in ((detailed, 19), (plain, 38)):
            self.assertTrue(row['verified'])
            span = row['last_text_ms'] - row['ttft_ms']
            self.assertAlmostEqual(row['tps'] * span / 1000, intervals, delta=0.01)

    def test_done_with_and_without_delta(self):
        self.start(['done', 'good'], 'responses')
        for row in self.finished()['samples']:
            self.assertTrue(row['verified'])
            self.assertEqual(row['chunks'], 1)
            self.assertIsNotNone(row['ttft_ms'])

    def test_responses_refusals_override_text(self):
        self.start(['ref-json', 'ref-final', 'ref-delta', 'ref-done'], 'responses')
        report = self.finished()
        self.assertNotIn('private-detail', str(report))
        self.assertEqual(len(report['samples']), 4)
        for row in report['samples']:
            self.assertFalse(row['ok'], row['model'])
            self.assertIn('отказ', row['error'])

    def test_thread_failure_allows_retry(self):
        self.start(['good'])
        previous = self.finished()
        with patch.object(webui, 'check_catalog', return_value=None), patch.object(
                threading.Thread, 'start', side_effect=RuntimeError('private-detail')):
            data, code = self.ui.panel.start_scan(dict(models=['good'], api='chat', repeats=1))
        self.assertEqual(code, 503)
        self.assertNotIn('private-detail', str(data))
        self.assertEqual(self.ui.panel.scan_state(), previous)
        self.start(['good'])
        self.assertTrue(self.finished()['samples'][0]['verified'])

    def test_chat_metrics_exclude_role_and_reasoning(self):
        self.start(['good'])
        report = self.finished()
        self.assertEqual(self.relay.calls, [('/v1/chat/completions', 'good', True, None)])
        sample, = report['samples']
        self.assertTrue(sample['ok'] and sample['verified'])
        self.assertEqual((sample['input_tokens'], sample['output_tokens']), (13, 39))
        times = [sample[k] for k in ('headers_ms', 'first_byte_ms', 'ttfs_ms', 'ttft_ms', 'last_text_ms', 'total_ms')]
        self.assertEqual(times, sorted(times))
        self.assertGreater(sample['ttft_ms'] - sample['ttfs_ms'], 10)
        self.assertGreater(sample['tps'], 0)
        self.assertAlmostEqual(sample['tpot_ms'] * sample['tps'], 1000, delta=3)
        self.assertEqual(sample['chunks'], 2)
        self.assertNotIn('private-detail', str(report))

    def test_both_apis_repeated_and_incomplete_distinguished(self):
        self.start(['good', 'cut'], 'both', 2)
        report = self.finished()
        self.assertEqual(report['total'], 8)
        self.assertEqual(len(report['summary']), 4)
        for group in report['summary']:
            self.assertEqual(group['attempts'], 2)
            self.assertEqual(group['verified'], 2 if group['model'] == 'good' else 0)
            self.assertEqual(group['total_ms']['count'], group['verified'])
        self.assertEqual(len(report['samples']), 8)
        for s in report['samples']:
            self.assertEqual(s['verified'], s['model'] == 'good')
            self.assertEqual(s['ok'], s['model'] == 'good')
            if s['model'] == 'cut':
                self.assertGreater(s['chunks'], 0)
                self.assertIsNone(s['chars'])
            else:
                self.assertGreater(s['chars'], 0)
            if s['api'] == 'responses' and s['ok']:
                self.assertEqual((s['input_tokens'], s['output_tokens'], s['reasoning_tokens']), (12, 42, 3))
                self.assertIsNone(s['tps'])
        self.assertEqual(sum(path == '/v1/responses' for path, *_ in self.relay.calls), 4)

    def test_no_raw_errors_or_invented_measurements(self):
        self.start(['json', 'wrong', 'empty', 'denied', 'error'])
        report = self.finished()
        self.assertNotIn('private-detail', str(report))
        rows = {s['model']: s for s in report['samples']}
        self.assertTrue(rows['json']['verified'])
        for key in ('ttft_ms', 'ttfs_ms', 'tps', 'output_tokens'):
            self.assertIsNone(rows['json'][key])
        self.assertTrue(rows['wrong']['ok'])
        self.assertFalse(rows['wrong']['verified'])
        self.assertEqual(rows['denied']['status'], 403)
        for model in ('empty', 'denied', 'error'):
            self.assertFalse(rows[model]['ok'])
            self.assertTrue(rows[model]['error'])

    def test_validate_catalog_options_and_origin_before_generating(self):
        opts = dict(models=['good'], api='chat', repeats=1)
        for bad in (dict(models=[]), dict(models=['unknown']), dict(models=['good', 'good']),
                    dict(repeats=True), dict(repeats=0), dict(repeats=21), dict(api='other'), dict(url='other')):
            self.assertEqual(self.api('/start', opts | bad)[0], 400, bad)
        self.assertEqual(self.api('/start', opts, Origin='https://example.org')[0], 403)
        self.assertEqual(self.api('/start', opts, **{'Content-Type': 'text/plain'})[0], 415)
        self.relay.catalog.remove('good')
        self.assertNotEqual(self.api('/start', opts)[0], 202)
        self.assertEqual(self.relay.calls, [])

    def test_cancel_inflight_does_not_send_next_request(self):
        job = self.start(['hang', 'good'])
        self.assertTrue(self.relay.started.wait(1))
        self.assertEqual(self.api('/start', dict(models=['good'], api='chat', repeats=1))[0], 409)
        self.assertEqual(self.api('/stop', {'id': 'old'})[0], 409)
        self.assertEqual(self.api('/stop', {'id': job})[0], 202)
        self.assertTrue(self.finished()['cancelled'])
        self.assertEqual(len(self.relay.calls), 1)

    def test_bad_data_size_limit_and_timeout_allow_next_probe(self):
        self.relay.catalog.extend(['bad', 'oversize'])
        self.ui.panel.refresh_pool()
        with patch('pool.model_probe.TIMEOUT', 0.3), patch('pool.model_probe.MAX_BODY', 1024):
            self.start(['bad', 'oversize', 'hang', 'good'])
            report = self.finished()
        bad, large, hang, good = report['samples']
        self.assertNotIn('private-detail', str(report))
        self.assertFalse(bad['ok'])
        self.assertIn('размер', large['error'].lower())
        self.assertIn('таймаут', hang['error'].lower())
        self.assertTrue(good['verified'])

    def test_latency_stats_ignore_errors_and_absent_values(self):
        from pool.model_probe import summarize
        rows = [dict(model='m', api='chat', ok=True, verified=i != 3,
                     ttft_ms=i, total_ms=i + 1) for i in range(1, 21)]
        rows.append(dict(model='m', api='chat', ok=False, verified=False, ttft_ms=1000, total_ms=2000))
        rows.append(dict(model='m', api='chat', ok=True, verified=True, ttft_ms=None, total_ms=100))
        group, = summarize(rows)
        self.assertEqual((group['attempts'], group['ok'], group['verified']), (22, 21, 20))
        self.assertEqual(group['ttft_ms'], {'count': 20, 'median': 10.5, 'p95': 19})
        self.assertIsNone(group['tps']['median'])
