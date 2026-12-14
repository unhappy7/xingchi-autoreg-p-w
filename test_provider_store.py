"""Изолированные тесты хранилища на фиктивных ключах."""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from pool.provider_store import ProviderError, import_keys, normalize_base_url, read_keys, summary


URL = "https://example.test/v1"
KEY = "sk-fake-first"


class ProviderStoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "тест #1?.sqlite"

    def rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            return read_keys(db)

    def test_url(self):
        for text, expected in (
            (" HTTPS://EXAMPLE.TEST:443/// ", URL),
            ("https://Example.Test.:08443/Proxy/API///", "https://example.test:8443/Proxy/API"),
            ("https://пример.рф", "https://xn--e1afmkfd.xn--p1ai/v1"),
            ("http://LOCALHOST:80", "http://localhost/v1"),
            ("http://127.0.0.1:8080/abc/", "http://127.0.0.1:8080/abc"),
            ("http://[::1]:4444/", "http://[::1]:4444/v1"),
            ("http://93.184.216.34:8082", "http://93.184.216.34:8082/v1"),
            ("HTTP://93.184.216.34:80/api/v1/", "http://93.184.216.34:80/api/v1"),
        ):
            with self.subTest(text=text):
                self.assertEqual(normalize_base_url(text), expected)
                self.assertEqual(normalize_base_url(expected), expected)

    def test_invalid_urls(self):
        for text in (None, "", "example.test", "https:///api", "ftp://example.test", "http://example.test",
                     "http://example.test:8082", "http://93.184.216.34", "http://93.184.216.34:0",
                     "http://127.0.0.2:8082", "http://192.168.1.1:8082", "http://169.254.1.1:8082",
                     "http://224.0.0.1:8082", "http://[::2]:8082", "http://user@93.184.216.34:8082",
                     "http://127.0.0.2", "http://localhost.evil", "http://[::2]", "https://[::1]suffix",
                     "https://x:y@example.test", "https://@example.test", "https://bad..host",
                     "https://host:", "https://host:0", "https://host:65536", "https://host:word",
                     URL + "?", URL + "#", URL + "?q=x", URL + "#x", URL + "\\x", URL + "\n",
                     URL + "/a\tb", URL + "/%0d", URL + "/%5C", URL + "/%2e%2e/x"):
            with self.subTest(text=text), self.assertRaises(ProviderError):
                normalize_base_url(text)

    def test_batch_and_explicit_update(self):
        result = import_keys(self.path, "HTTPS://EXAMPLE.TEST:443/", f" {KEY} \r\n\nsk-fake-2\n{KEY}",
                             "org/M:free, m2\r\norg/M:free", discover=self.fail)
        self.assertEqual(result, dict(added=2, duplicates=1, updated=0, models=["org/M:free", "m2"], base_url=URL))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT email, state_json FROM accounts").fetchall(), [])
        self.assertEqual(import_keys(self.path, URL, KEY, "m2,org/M:free")["duplicates"], 1)
        result = import_keys(self.path, URL + "/", f"{KEY}\n{KEY}\nsk-fake-3", "new")
        self.assertEqual(result, dict(added=1, duplicates=1, updated=1, models=["new"], base_url=URL))
        self.assertEqual(self.rows(), [(1, URL, KEY, ("new",)), (2, URL, "sk-fake-2", ("org/M:free", "m2")),
                                      (3, URL, "sk-fake-3", ("new",))])

    def test_discover_once(self):
        import_keys(self.path, URL, KEY, "old")
        callback = Mock(return_value=["a", "b", "a"])
        result = import_keys(self.path, "https://EXAMPLE.TEST", f"\n {KEY}\nsecond", " \n", discover=callback)
        callback.assert_called_once_with(URL, KEY)
        self.assertEqual(result, dict(added=1, duplicates=1, updated=0, models=["a", "b"], base_url=URL))
        self.assertEqual(self.rows(), [(1, URL, KEY, ("old",)), (2, URL, "second", ("a", "b"))])

    def test_bad_models_and_discovery(self):
        for result in (None, "a", [], ("a",), [None], ["a", 2], [""], ["a,b"], ["bad\nid"], ["a b"]):
            with self.subTest(result=result), self.assertRaises(ProviderError):
                import_keys(self.path, URL, KEY, "", discover=Mock(return_value=result))
        for text in (None, "", ",,\n,", "good,bad name", "m\x00"):
            with self.subTest(text=text), self.assertRaises(ProviderError):
                import_keys(self.path, URL, KEY, text)
        with self.assertRaises(ProviderError) as failure:
            import_keys(self.path, URL, KEY, "", discover=Mock(side_effect=RuntimeError(KEY)))
        self.assertNotIn(KEY, str(failure.exception))
        self.assertFalse(self.path.exists())

    def test_key_in_public_fields_is_rejected_before_discovery(self):
        discover = Mock(return_value=["m"])
        encoded = KEY.replace("-", "%2D")
        for url, models in ((URL + "/" + KEY, ""), (URL + "/" + encoded, ""), (URL, "m," + KEY)):
            with self.subTest(url=url), self.assertRaises(ProviderError) as failure:
                import_keys(self.path, url, KEY, models, discover=discover)
            self.assertNotIn(KEY, str(failure.exception))
        discover.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_bad_keys_before_discovery(self):
        callback = Mock(return_value=["m"])
        for key in ("MASKED", "masked:xxx", "sk-a***b", "sk-a...b", "sk-a…b", "Неверный", "a b", "a\tb",
                     "a\x00b", "a\x1cb", "a\x7f", "None", "null", "undefined", "-", "sk-masked", "sk-xxx",
                     "YOUR_API_KEY_HERE", "sk-redacted", "k" * 4097):
            with self.subTest(key=key[:15]), self.assertRaises(ProviderError) as failure:
                import_keys(self.path, URL, f"{KEY}\n{key}", "", discover=callback)
            self.assertNotIn(KEY, str(failure.exception))
        for keys in (None, "\r\n \t", "same\n" * 1001):
            with self.assertRaises(ProviderError):
                import_keys(self.path, URL, keys, "", discover=callback)
        callback.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_limits(self):
        keys = ["k" * 4096] + [f"fake-{i}" for i in range(999)]
        self.assertEqual(import_keys(self.path, URL, "\n".join(keys), "m")["added"], 1000)
        self.assertEqual([row[2] for row in self.rows()], keys)

    def test_accounts_and_missing_table(self):
        self.assertEqual(summary(self.path), [])
        self.assertFalse(self.path.exists())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE accounts(email TEXT PRIMARY KEY, state_json TEXT NOT NULL, extra INT)")
            db.execute("INSERT INTO accounts VALUES('fake@example.test', '{}', 7)")
            self.assertEqual(read_keys(db), [])
            self.assertTrue(db.in_transaction)
        self.assertEqual(summary(self.path), [])
        self.path.chmod(0o644)
        import_keys(self.path, URL, KEY, "m")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT * FROM accounts").fetchall(), [("fake@example.test", "{}", 7)])

    def test_summary_read_only(self):
        other = URL + "/other"
        import_keys(self.path, URL, KEY, "a,b")
        import_keys(self.path, URL, "second", "b,c")
        import_keys(self.path, other, KEY, "d")
        with patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect:
            self.assertEqual(summary(self.path), [dict(base_url=URL, count=2, models=["a", "b", "c"]),
                                                  dict(base_url=other, count=1, models=["d"])])
            self.assertTrue(connect.call_args.kwargs["uri"])
            self.assertIn("mode=ro", connect.call_args.args[0])

    def test_file_errors(self):
        self.path.write_bytes(b"broken sqlite file " + KEY.encode())
        for path in (self.path, str(self.path) + "\0" + KEY, self.path.parent):
            for function, args in ((summary, ()), (import_keys, (URL, KEY, "m"))):
                with self.subTest(function=function.__name__, path=path), self.assertRaises(ProviderError) as failure:
                    function(path, *args)
                self.assertNotIn(KEY, str(failure.exception))

    def test_rollback(self):
        import_keys(self.path, URL, KEY, "old")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER stop BEFORE INSERT ON provider_keys WHEN NEW.api_key='last'
                          BEGIN SELECT RAISE(ABORT, 'sk-fake-first'); END""")
        with self.assertRaises(ProviderError) as failure:
            import_keys(self.path, URL, f"{KEY}\nsecond\nlast", "new")
        self.assertNotIn(KEY, str(failure.exception))
        self.assertEqual(self.rows(), [(1, URL, KEY, ("old",))])

    def test_bad_stored_fields(self):
        import_keys(self.path, URL, KEY, "m")
        with closing(sqlite3.connect(self.path)) as db:
            for field, value in (("id", -1), ("base_url", "https://example.test"), ("api_key", "MASKED"),
                                 ("api_key", b"abc"), ("models_json", KEY), ("models_json", '["a", "a"]'),
                                 ("models_json", "{}"), ("models_json", "[1]"), ("models_json", "[]")):
                with self.subTest(field=field, value=value):
                    db.execute(f"UPDATE provider_keys SET {field}=?", (value,))
                    with self.assertRaises(ProviderError) as failure:
                        read_keys(db)
                    self.assertNotIn(KEY, str(failure.exception))
                    db.rollback()


if __name__ == "__main__":
    unittest.main()
