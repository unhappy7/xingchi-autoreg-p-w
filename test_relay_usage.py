"""Интеграционные тесты учёта токенов на локальном HTTP-релее."""

import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / 'pool'))
from xingchi_pool import AccountKeys, Pool, create_server
from token_usage import summary


HOST = "127.0.0.1"
RESPONSES = "/v1/responses"
CHAT = "/v1/chat/completions"
MODEL = "test-responses"
EXTERNAL = "test-raw-chat"


def responses_reply():
    return {
        "id": "resp_local",
        "object": "response",
        "model": MODEL,
        "status": "completed",
        "output": [{
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "pong"}],
        }],
        "usage": {"input_tokens": 13, "output_tokens": 7, "total_tokens": 20},
    }


class StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((self.path, json.loads(body)))
        status, reply = self.server.reply
        self.send_response(status)
        if isinstance(reply, dict):
            data = json.dumps(reply).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for part in reply:
            self.wfile.write(f"{len(part):X}\r\n".encode() + part + b"\r\n")
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")


class RelayUsageTests(unittest.TestCase):
    def start_server(self, server):
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.usage_path = Path(temp.name) / "usage.sqlite3"
        self.stub = self.start_server(ThreadingHTTPServer((HOST, 0), StubHandler))
        self.stub.calls = []
        base = f"http://{HOST}:{self.stub.server_port}"
        pool = Pool(accounts=[
            AccountKeys(email="local@example.invalid", key_name="local", key="test-local",
                        group_id=1, group="gpt", base_url=base + "/v1"),
            AccountKeys(email="raw@example.invalid", key_name="external", key="test-raw",
                        group_id=None, group="external", base_url=base + "/raw/v1",
                        provider_models=(EXTERNAL,)),
        ])
        self.relay = self.start_server(create_server(
            pool, host=HOST, port=0, model=MODEL, proxy=None, chat_bridge=True,
            retries=0, upstream_timeout=3, queue_timeout=2, usage_path=self.usage_path,
        ))

    def request(self, path, payload=None, *, expected_status=200):
        with closing(HTTPConnection(HOST, self.relay.server_port, timeout=5)) as client:
            if payload is None:
                client.request("GET", path)
            else:
                client.request("POST", path, json.dumps(payload).encode(),
                               {"Content-Type": "application/json"})
            with client.getresponse() as response:
                body = response.read()
                self.assertEqual(response.status, expected_status, body)
                return body

    def assert_usage(self, **expected):
        # Сохранение может завершиться уже после отправки последнего байта.
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if summary(self.usage_path)["all"]["requests"] >= expected["requests"]:
                break
            time.sleep(0.02)
        # Не принимать начальные нули или первый из двух дублей за итог.
        time.sleep(0.15)
        counts = summary(self.usage_path)["all"]
        self.assertEqual({key: counts[key] for key in expected}, expected)

    def test_responses_json(self):
        reply = responses_reply()
        self.stub.reply = (200, reply)
        body = self.request(RESPONSES, {"model": MODEL, "input": "ping"})
        self.assertEqual(json.loads(body), reply)
        self.assertEqual(self.stub.calls[0][0], RESPONSES)
        self.assert_usage(requests=1, missing=0, input=13, output=7, total=20)

    def test_responses_sse_split_and_repeated_usage(self):
        event = {"type": "response.completed", "response": responses_reply()}
        frame = b"event: response.completed\ndata: " + json.dumps(event).encode() + b"\n\n"
        # В обоих повторах разрываем имя поля и само число между HTTP-чанками.
        key_cut = frame.index(b'"usage"') + len(b'"us')
        value_cut = frame.index(b'"input_tokens": 13') + len(b'"input_tokens": 1')
        parts = (frame[:key_cut], frame[key_cut:value_cut], frame[value_cut:])
        delta = b'data: {"type":"response.output_text.delta","delta":"test"}\n\n'
        chunks = (delta[:20], delta[20:], delta) + parts * 2 + (b"data: [DONE]\n\n",)
        self.stub.reply = (200, chunks)
        body = self.request(RESPONSES, {"model": MODEL, "input": "ping", "stream": True})
        self.assertEqual(body, b"".join(chunks))
        self.assertEqual(self.stub.calls[0][0], RESPONSES)
        self.assert_usage(requests=1, missing=0, input=13, output=7, total=20)
        row, = summary(self.usage_path)['speed']['today']
        self.assertEqual(row['model'], MODEL)
        self.assertLessEqual(row['ttfs'], row['ttft'])
        self.assertGreater(row['tps'], 0)

    def test_chat_bridge_counts_responses_json(self):
        self.stub.reply = (200, responses_reply())
        body = self.request(CHAT, {
            "model": MODEL, "messages": [{"role": "user", "content": "ping"}],
        })
        (path, upstream), = self.stub.calls
        self.assertEqual(path, RESPONSES)
        self.assertIn("input", upstream)
        self.assertNotIn("messages", upstream)
        self.assertEqual(json.loads(body)["choices"][0]["message"]["content"], "pong")
        self.assert_usage(requests=1, missing=0, input=13, output=7, total=20)

    def test_external_chat_raw_counts_chat_usage(self):
        payload = {"model": EXTERNAL, "messages": [{"role": "user", "content": "ping"}]}
        reply = {
            "id": "chatcmpl-local", "object": "chat.completion", "model": EXTERNAL,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "pong"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 23, "completion_tokens": 5, "total_tokens": 28},
        }
        self.stub.reply = (200, reply)
        body = self.request(CHAT, payload)
        self.assertEqual(self.stub.calls, [("/raw/v1/chat/completions", payload)])
        self.assertEqual(json.loads(body), reply)
        self.assert_usage(requests=1, missing=0, input=23, output=5, total=28)

    def test_http_errors_and_health_are_not_counted(self):
        health = json.loads(self.request("/health"))
        self.assertEqual(health["status"], "ok")
        self.assertEqual(self.stub.calls, [])
        error = {"error": {"message": "synthetic error"}, "usage": responses_reply()["usage"]}
        for status in (400, 503):
            with self.subTest(status=status):
                self.stub.reply = (status, error)
                body = self.request(RESPONSES, {"model": MODEL, "input": "ping"},
                                    expected_status=status)
                self.assertEqual(json.loads(body), error)
        self.assert_usage(requests=0, missing=0, input=0, output=0, total=0)

    def test_success_without_usage_increments_missing_only(self):
        payload = {"model": MODEL, "input": "ping"}
        self.stub.reply = (200, responses_reply())
        self.request(RESPONSES, payload)
        reply = responses_reply()
        del reply["usage"]
        reply["id"] = "resp_without_usage"
        self.stub.reply = (200, reply)
        self.assertEqual(json.loads(self.request(RESPONSES, payload)), reply)
        self.assert_usage(requests=2, missing=1, input=13, output=7, total=20)


if __name__ == "__main__":
    unittest.main()
