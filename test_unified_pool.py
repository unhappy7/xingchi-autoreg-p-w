"""Интеграция провайдеров с legacy-пулом на временной SQLite и loopback HTTP."""

import json
import secrets
import socket
import sqlite3
import sys
import unittest
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'pool'))
from provider_store import import_keys, summary, ProviderError
from provider_catalog import discover_models
from xingchi_pool import load_pool, create_server

HOST = "127.0.0.1"
XINGCHI = "xingchi-only"
CHAT = "/v1/chat/completions"
RESPONSES = "/v1/responses"


def opencode_messages():
    messages = [{"role": "system", "content": "Answer briefly."}]
    for i in range(110):
        messages.extend([{"role": "user", "content": f"question-{i:03d}"},
                         {"role": "assistant", "content": f"answer-{i:03d}"}])
    messages.extend([
        {"role": "user", "content": "Check the build."},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_build", "type": "function",
             "function": {"name": "status", "arguments": '{"id":42}'}}]},
        {"role": "tool", "tool_call_id": "call_build", "content": "passed"},
        {"role": "assistant", "content": "Build passed."},
        {"role": "user", "content": "Continue."},
    ])
    return messages


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def record(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.server.base, self.command, self.path, self.headers, body))

    def reply(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.record()
        if self.server.redirect:
            self.send_response(302)
            self.send_header("Location", self.server.redirect)
            self.end_headers()
            return
        self.reply({"object": "list", "data": [{"id": "auto-a"}, {"id": "auto-b"}]})

    def do_POST(self):
        self.record()
        if self.path.endswith("/chat/completions"):
            self.reply({"object": "chat.completion", "id": "chat-raw"})
            return
        self.reply({"id": "resp_local", "object": "response", "status": "completed",
                    "output": [{"type": "message", "role": "assistant",
                                "content": [{"type": "output_text", "text": "bridge-ok"}]}]})


class UnifiedPoolTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "pool.sqlite"
        self.calls = []
        self.keys = []
        self.client_key = self.key()
        resolve = socket.getaddrinfo

        def local_only(host, *args, **kwargs):
            self.assertEqual(host, HOST, "Попытка соединения за пределами loopback")
            return resolve(host, *args, **kwargs)

        self.enterContext(patch.object(socket, "getaddrinfo", local_only))

    def key(self):
        key = "sk-test-" + secrets.token_hex(16)
        self.keys.append(key)
        return key

    def serve(self, server):
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server.server_port

    def upstream(self, prefix="/api/v1", redirect=None):
        server = HTTPServer((HOST, 0), Upstream)
        server.base = f"http://{HOST}:{server.server_port}{prefix}"
        server.calls = self.calls
        server.redirect = redirect
        self.serve(server)
        return server.base

    def start_pool(self, **options):
        pool = load_pool(self.db, group="3")
        self.port = self.serve(create_server(pool, host=HOST, port=0, model=XINGCHI, **options))

    def add_legacy(self):
        self.legacy, self.xkey = self.upstream("/v1"), self.key()
        state = {"api_base_url": self.legacy, "models": ["old-snapshot"],
                 "api_keys": [{"key": self.xkey, "group_id": 3, "status": "active"}]}
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE accounts (email TEXT PRIMARY KEY, state_json TEXT)")
            db.execute("INSERT INTO accounts VALUES (?, ?)", ("test@example.invalid", json.dumps(state)))

    def mixed_pool(self, **options):
        self.add_legacy()
        self.a, self.b = self.upstream(), self.upstream("/other/v1")
        self.akey, self.bkey = self.key(), self.key()
        import_keys(self.db, self.a, self.akey, "alpha, shared")
        import_keys(self.db, self.b, self.bkey, "beta\nshared")
        self.start_pool(**options)

    def assert_public(self, value):
        text = str(value)
        self.assertFalse(any(key in text for key in self.keys), "Интерфейс раскрыл полный ключ")

    def request(self, path, body=None, status=200):
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.client_key}"}
        with closing(HTTPConnection(HOST, self.port, timeout=5)) as client:
            client.request("GET" if body is None else "POST", path, body, headers)
            response = client.getresponse()
            raw = response.read()
            self.assert_public((response.getheaders(), raw))
            self.assertEqual(response.status, status)
            return json.loads(raw)

    def take_call(self, base, path, key, originator=None):
        self.assertEqual(len(self.calls), 1)
        target, method, actual, headers, body = self.calls.pop()
        self.assertEqual(target, base)
        self.assertEqual(method, "GET" if path.endswith("/models") else "POST")
        self.assertEqual(actual, path)
        self.assertEqual(headers.get_all("Authorization"), [f"Bearer {key}"])
        self.assertEqual(headers.get("Originator"), originator)
        return body

    def check_catalog(self, accounts, expected):
        health = self.request("/health")
        self.assertEqual(health["accounts"], accounts)
        self.assertIn("model", health)
        self.assertCountEqual(health["models"], expected)
        models = self.request("/v1/models")["data"]
        self.assertCountEqual([item["id"] for item in models], expected)
        self.assertEqual(len(self.calls), 0)
        return health

    def test_import_100_keys_and_reload_external_only(self):
        base = self.upstream()
        keys = [self.key() for _ in range(100)]
        models = ["alpha", "beta", "gamma"]
        for added, duplicates in [(100, 0), (0, 100)]:
            result = import_keys(self.db, base + "/", "\n".join(keys), "alpha, beta\ngamma")
            self.assert_public((result, summary(self.db)))
            self.assertEqual((result["added"], result["duplicates"], result["updated"]),
                             (added, duplicates, 0))
            self.assertEqual(result["base_url"], base)
            self.assertCountEqual(result["models"], models)
            pool = load_pool(self.db, group="3")
            self.assertCountEqual([account.key for account in pool.accounts], keys)
        self.start_pool()
        self.check_catalog(100, models)

    def test_discover_once_with_first_key(self):
        base = self.upstream()
        keys = [self.key(), self.key()]
        discover = Mock(wraps=discover_models)
        result = import_keys(self.db, base + "/", "\n".join(keys), "", discover=discover)
        discover.assert_called_once_with(base, keys[0])
        self.take_call(base, "/api/v1/models", keys[0])
        self.assertCountEqual(result["models"], ["auto-a", "auto-b"])
        self.start_pool()
        self.check_catalog(2, ["auto-a", "auto-b"])

    def test_http_ipv4_discovery_and_model_routing_via_local_proxy(self):
        proxy = self.upstream("")
        key = self.key()
        base = "http://93.184.216.34:8082"
        import_keys(self.db, base, key, "",
                    discover=lambda url, token: discover_models(url, token, proxy=proxy))
        self.take_call(proxy, base + "/v1/models", key)
        self.start_pool(proxy=proxy)
        self.check_catalog(1, ["auto-a", "auto-b"])
        self.request(RESPONSES, json.dumps({"model": "auto-b", "input": "hello"}))
        self.take_call(proxy, base + "/v1/responses", key)

    def test_discovery_does_not_follow_redirect(self):
        base = self.upstream(redirect=self.upstream() + "/models")
        key = self.key()
        with self.assertRaises(ProviderError) as error:
            import_keys(self.db, base, key, "", discover=discover_models)
        self.assert_public(error.exception)
        self.take_call(base, "/api/v1/models", key)

    def test_mixed_catalog_raw_chat_and_xingchi_bridge(self):
        self.mixed_pool()
        health = self.check_catalog(3, [XINGCHI, "alpha", "beta", "shared"])
        self.assertEqual(health["model"], XINGCHI)
        self.assert_public(summary(self.db))
        messages = [{"role": "user", "content": "hello"}]
        raw = json.dumps({"model": "alpha", "messages": messages}, indent=2).encode()
        self.assertEqual(self.request(CHAT, raw)["id"], "chat-raw")
        self.assertEqual(self.take_call(self.a, "/api/v1/chat/completions", self.akey), raw)

        chat = self.request(CHAT, json.dumps({"model": XINGCHI, "messages": messages}))
        self.assertEqual(chat["choices"][0]["message"]["content"], "bridge-ok")
        body = json.loads(self.take_call(self.legacy, RESPONSES, self.xkey, "codex_cli_rs"))
        self.assertEqual(body["model"], XINGCHI)
        self.assertIn("input", body)
        self.assertNotIn("messages", body)

    def check_opencode_bridge(self, messages, *, merged=True):
        self.request(CHAT, json.dumps({"model": XINGCHI, "messages": messages}))
        body = json.loads(self.take_call(self.legacy, RESPONSES, self.xkey, "codex_cli_rs"))
        self.assertEqual(body["instructions"], messages[0]["content"])
        items = body["input"]
        self.assertEqual(items[-5:], [
            messages[-5],
            {"type": "function_call", "call_id": "call_build", "name": "status", "arguments": '{"id":42}'},
            {"type": "function_call_output", "call_id": "call_build", "output": "passed"},
            *messages[-2:],
        ])
        if merged:
            self.assertLessEqual(len(items), 90)
            history = json.dumps(items[:-5])
            for message in messages[1:-5]:
                self.assertIn(message["content"], history)
        else:
            self.assertEqual(items[:-5], messages[1:-5])

    def test_opencode_long_chat(self):
        self.add_legacy()
        self.start_pool()
        self.check_opencode_bridge(opencode_messages())

    def test_opencode_long_chat_mixed_pool(self):
        self.mixed_pool()
        messages = opencode_messages()
        raw = json.dumps({"model": "alpha", "messages": messages}, indent=2).encode()
        self.request(CHAT, raw)
        self.assertEqual(self.take_call(self.a, "/api/v1/chat/completions", self.akey), raw)
        self.check_opencode_bridge(messages)

    def test_opencode_long_chat_no_merge(self):
        self.mixed_pool(merge=False)
        self.check_opencode_bridge(opencode_messages(), merged=False)

    def test_shared_chat_model_uses_xingchi_and_external(self):
        legacy, external = self.upstream("/v1"), self.upstream()
        xkey, ekey = self.key(), self.key()
        state = {"api_base_url": legacy, "api_keys": [{"key": xkey, "group_id": 3}]}
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE accounts (email TEXT PRIMARY KEY, state_json TEXT)")
            db.execute("INSERT INTO accounts VALUES (?, ?)", ("test@example.invalid", json.dumps(state)))
        import_keys(self.db, external, ekey, XINGCHI)
        self.start_pool()
        self.check_catalog(2, [XINGCHI])

        targets = []
        for text in ("first", "second"):
            messages = [{"role": "user", "content": text}]
            raw = json.dumps({"model": XINGCHI, "messages": messages}, indent=2).encode()
            reply = self.request(CHAT, raw)
            self.assertEqual(len(self.calls), 1)
            targets.append(self.calls[0][0])
            if targets[-1] == legacy:
                body = json.loads(self.take_call(legacy, RESPONSES, xkey, "codex_cli_rs"))
                self.assertEqual(body["model"], XINGCHI)
                self.assertEqual(body["input"][0]["role"], "user")
                self.assertEqual(body["input"][0]["content"], text)
                self.assertNotIn("messages", body)
                self.assertEqual(reply["choices"][0]["message"]["content"], "bridge-ok")
            else:
                self.assertEqual(self.take_call(external, "/api/v1/chat/completions", ekey), raw)
                self.assertEqual(reply["id"], "chat-raw")
        self.assertCountEqual(targets, [legacy, external])

    def test_responses_routing_and_round_robin(self):
        self.mixed_pool()
        routes = {self.a: ("/api/v1/responses", self.akey, None),
                  self.b: ("/other/v1/responses", self.bkey, None),
                  self.legacy: (RESPONSES, self.xkey, "codex_cli_rs")}
        for model, base in [("beta", self.b), (XINGCHI, self.legacy), ("alpha", self.a)]:
            self.request(RESPONSES, json.dumps({"model": model, "input": "hello"}))
            body = self.take_call(base, *routes[base])
            self.assertEqual(json.loads(body)["model"], model)

        order = []
        for _ in range(4):
            self.request(RESPONSES, json.dumps({"model": "shared", "input": "hello"}))
            self.assertEqual(len(self.calls), 1)
            base = self.calls[0][0]
            self.take_call(base, *routes[base])
            order.append(base)
        self.assertCountEqual(order[:2], [self.a, self.b])
        self.assertEqual(order[2:], order[:2])

    def test_unknown_model_stays_local(self):
        self.mixed_pool()
        for path, data in [(CHAT, {"messages": [{"role": "user", "content": "hello"}]}),
                           (RESPONSES, {"input": "hello"})]:
            with self.subTest(path=path):
                self.request(path, json.dumps({"model": "unknown", **data}), status=404)
                self.assertEqual(len(self.calls), 0)


if __name__ == "__main__":
    unittest.main()
