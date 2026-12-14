"""Isolated tests for token accounting, with no application startup."""

import importlib.util
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


# Load only this module, without executing the application's pool/__init__.py.
_spec = importlib.util.spec_from_file_location(
    "token_usage", Path(__file__).parent / "pool" / "token_usage.py"
)
usage = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(usage)


def counters(inputs=0, outputs=0, total=0, requests=0, missing=0):
    return dict(input=inputs, output=outputs, total=total, requests=requests, missing=missing)


class TokenUsageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data" / "usage.sqlite3"
        clock = patch.object(usage, "_today", return_value="2026-01-31")
        self.today = clock.start()
        self.addCleanup(clock.stop)

    def test_model_speed(self):
        with patch.object(usage, 'perf_counter', side_effect=[10, 10.25, 10.5, 12.5, 13]):
            s = usage.UsageSample()
            s.model = 'demo'
            s.stream({'type':'response.created'})
            s.stream({'type':'response.output_text.delta','delta':'hello'})
            s.stream({'choices':[{'delta':{'content':'world'}}]})
            s.observe({'usage':{'output_tokens':21}})
            s.save(self.path)
        self.today.return_value = '2026-02-01'
        stats = usage.summary(self.path)['speed']
        self.assertEqual(stats['today'], [])
        row, = stats['all']
        self.assertEqual([row[k] for k in ('model','ttfs','ttft','tps','duration')], ['demo',250,500,10,3000])

    def record(self, *observations):
        sample = usage.UsageSample()
        for data in observations:
            sample.observe(data)
        sample.save(self.path)

    def test_missing_database_has_no_side_effects(self):
        empty = {"today": counters(), "all": counters(), "since": None}
        self.assertEqual(usage.summary(self.path), empty)
        self.assertFalse(self.path.parent.exists())
        self.path.parent.mkdir()
        self.assertEqual(usage.summary(self.path), empty)
        self.assertFalse(self.path.exists())

    def test_chat_and_responses_raw_and_wrapped(self):
        chat = {
            "prompt_tokens": 12, "completion_tokens": 8,
            "prompt_tokens_details": {"cached_tokens": 7},
            "completion_tokens_details": {"reasoning_tokens": 5},
        }
        response = {
            "input_tokens": 3, "output_tokens": 7,
            "input_tokens_details": {"cached_tokens": 2},
            "output_tokens_details": {"reasoning_tokens": 4},
        }
        for data in (chat, response, {"usage": chat}, {"usage": response}):
            self.record(data)
        self.assertEqual(usage.summary(self.path)["today"], counters(30, 30, 60, 4))

    def test_message_stream_keeps_input_and_latest_cumulative_output(self):
        sample = usage.UsageSample()
        sample.stream({
            "type": "message_start",
            "message": {"usage": {"input_tokens": 12, "output_tokens": 1}},
        })
        sample.stream({"type": "message_delta", "usage": {"output_tokens": 3}})
        sample.stream({"type": "message_delta", "usage": {"output_tokens": 8}})
        sample.save(self.path)
        self.assertEqual(usage.summary(self.path)["all"], counters(12, 8, 20, 1))

    def test_stream_keeps_last_valid_snapshot_once(self):
        event = {
            "type": "response.completed",
            "response": {"usage": {"input_tokens": 4, "output_tokens": 6, "total_tokens": 11}},
        }
        self.record({"total_tokens": 2}, event, event, {"usage": None}, {},
                    {"input_tokens": -1, "output_tokens": 9}, {"total_tokens": False})
        self.assertEqual(usage.summary(self.path)["all"], counters(4, 6, 11, 1))

    def test_zero_and_partial_counts_are_valid(self):
        self.record({"total_tokens": 15}, {"input_tokens": 0, "output_tokens": 0})
        self.record({"total_tokens": 0})
        self.record({"usage": {"total_tokens": 8}})
        self.record({"prompt_tokens": 3})
        self.record({"output_tokens": 1})
        self.assertEqual(usage.summary(self.path)["today"], counters(3, 1, 12, 5))

    def test_malformed_or_absent_usage_counts_as_missing(self):
        invalid = [
            None, [], "text", {}, {"usage": []}, {"usage": {}}, {"cached_tokens": 3},
            {"response": None, "type": "response.completed"},
            {"type": "response.completed", "response": {"usage": None}},
            {"input_tokens": True}, {"total_tokens": 1.5}, {"prompt_tokens": "8"},
            {"completion_tokens": -1}, {"output_tokens": None}, {"total_tokens": 2**63},
        ]
        self.record()
        for data in invalid:
            self.record(data)
        n = len(invalid) + 1
        self.assertEqual(usage.summary(self.path)["all"], counters(requests=n, missing=n))

    def test_local_day_is_selected_at_save_and_since_includes_missing(self):
        self.record()
        sample = usage.UsageSample()
        sample.observe({"input_tokens": 5, "output_tokens": 1})
        self.today.return_value = "2026-02-01"
        sample.save(self.path)
        self.record({"total_tokens": 7})
        expected = {
            "today": counters(5, 1, 13, 2),
            "all": counters(5, 1, 13, 3, 1),
            "since": "2026-01-31",
        }
        self.assertEqual(usage.summary(self.path), expected)
        self.today.return_value = "2026-02-02"
        expected["today"] = counters()
        self.assertEqual(usage.summary(self.path), expected)

    def test_only_one_aggregate_row_per_day_is_stored(self):
        self.record({"model": "example", "input": "sample text", "usage": {"total_tokens": 9}})
        self.record()
        with closing(sqlite3.connect(self.path)) as db:
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            self.assertEqual(tables, [("daily_usage",)])
            self.assertEqual(db.execute("SELECT * FROM daily_usage").fetchall(),
                             [("2026-01-31", 0, 0, 9, 2, 1)])

    def test_retry_after_write_error_and_repeat_save(self):
        sample = usage.UsageSample()
        sample.observe({"total_tokens": 4})
        with self.assertRaises(sqlite3.OperationalError):
            sample.save(self.path.parent.parent)  # A directory cannot be opened as a database.
        sample.save(self.path)
        sample.observe({"total_tokens": 5})
        sample.save(self.path)
        self.assertEqual(usage.summary(self.path)["all"], counters(total=4, requests=1))

    def test_concurrent_saves_and_reads(self):
        shared = usage.UsageSample()
        shared.observe({"input_tokens": 2, "output_tokens": 3})

        def worker(i):
            if i % 3 == 0:
                shared.save(self.path)
            elif i % 3 == 1:
                self.record({"prompt_tokens": 2, "completion_tokens": 3})
            else:
                self.record()
            result = usage.summary(self.path)
            self.assertEqual(result["today"], result["all"])
            counts = result["all"]
            self.assertEqual(counts["total"], 5 * (counts["requests"] - counts["missing"]))

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(worker, range(60)))
        self.assertEqual(usage.summary(self.path)["all"], counters(42, 63, 105, 41, 20))


if __name__ == "__main__":
    unittest.main()
