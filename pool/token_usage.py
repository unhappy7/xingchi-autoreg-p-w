"""Local daily token counts. Call save only after a successful response."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from threading import Lock
from time import perf_counter


_TOKEN_FIELDS = frozenset({
    "input_tokens", "output_tokens", "prompt_tokens", "completion_tokens", "total_tokens"
})
_COUNTERS = ("input", "output", "total", "requests", "missing")
_MAX_INTEGER = (1 << 63) - 1
_TIMEOUT = 30.0


def _today() -> str:
    return date.today().isoformat()


def _snapshot(data: object) -> tuple[int, int, int] | None:
    if not isinstance(data, dict):
        return None
    if data.get("type") == "response.completed":
        response = data.get("response")
        if not isinstance(response, dict):
            return None
        usage = response.get("usage")
    else:
        usage = data.get("usage", data)

    if not isinstance(usage, dict):
        return None
    fields = _TOKEN_FIELDS.intersection(usage)
    if not fields:
        return None
    for field in fields:
        value = usage[field]
        if type(value) is not int or not 0 <= value <= _MAX_INTEGER:
            return None

    inputs = usage.get("input_tokens", usage.get("prompt_tokens", 0))
    outputs = usage.get("output_tokens", usage.get("completion_tokens", 0))
    total = usage.get("total_tokens", inputs + outputs)
    if total > _MAX_INTEGER:
        return None
    return inputs, outputs, total


class UsageSample:
    """One response, including any number of streaming usage updates."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._counts: tuple[int, int, int] | None = None
        self._saved = False
        self.model = None
        self.started = perf_counter()
        self.first_event = self.first_text = self.last_text = None

    def stream(self, event: dict) -> None:
        now = perf_counter()
        if self.first_event is None:
            self.first_event = now
        delta = event.get('delta')
        content = delta if event.get('type') == 'response.output_text.delta' else None
        if isinstance(delta, dict):
            content = delta.get('text')
        choices = event.get('choices')
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            part = choices[0].get('delta')
            content = part.get('content') if isinstance(part, dict) else choices[0].get('text')
        if isinstance(content, str) and content:
            if self.first_text is None:
                self.first_text = now
            self.last_text = now
        self.observe(event)

    def observe(self, data: object) -> None:
        if not isinstance(data, dict):
            return
        with self._lock:
            if self._saved:
                return
            if data.get("type") == "message_start":
                data = data.get("message")
            elif data.get("type") == "message_delta" and self._counts is not None:
                usage = data.get("usage")
                if isinstance(usage, dict) and "output_tokens" in usage:
                    # Output is cumulative; only carry forward the input count.
                    data = {"usage": {"input_tokens": self._counts[0], **usage}}
            counts = _snapshot(data)
            if counts is not None:
                self._counts = counts

    def save(self, path: Path) -> None:
        """Commit once per sample. A failed write can be retried."""
        with self._lock:
            if self._saved:
                return
            day = _today()
            counts = self._counts or (0, 0, 0)
            missing = int(self._counts is None)
            elapsed = (perf_counter() - self.started) * 1000
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path, timeout=_TIMEOUT)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS daily_usage (
                        day TEXT PRIMARY KEY,
                        input INTEGER NOT NULL,
                        output INTEGER NOT NULL,
                        total INTEGER NOT NULL,
                        requests INTEGER NOT NULL,
                        missing INTEGER NOT NULL
                    ) WITHOUT ROWID
                """)
                db.execute("""
                    INSERT INTO daily_usage (day, input, output, total, requests, missing)
                    VALUES (?, ?, ?, ?, 1, ?)
                    ON CONFLICT(day) DO UPDATE SET
                        input = input + excluded.input,
                        output = output + excluded.output,
                        total = total + excluded.total,
                        requests = requests + 1,
                        missing = missing + excluded.missing
                """, (day, *counts, missing))
                if self.model:
                    def delay(t):
                        return (t - self.started) * 1000 if t is not None else None
                    tps = None
                    if counts[1] > 1 and self.first_text is not None and self.last_text > self.first_text:
                        tps = (counts[1] - 1) / (self.last_text - self.first_text)
                    db.execute('''CREATE TABLE IF NOT EXISTS model_speed (
                        day TEXT, model TEXT, requests INTEGER, duration REAL,
                        ttfs REAL, events INTEGER, ttft REAL, texts INTEGER, tps REAL, rates INTEGER,
                        PRIMARY KEY(day, model)) WITHOUT ROWID''')
                    db.execute('''INSERT INTO model_speed VALUES (?,?,1,?,?,?,?,?,?,?)
                        ON CONFLICT(day,model) DO UPDATE SET requests=requests+1,
                        duration=duration+excluded.duration, ttfs=ttfs+excluded.ttfs,
                        events=events+excluded.events, ttft=ttft+excluded.ttft,
                        texts=texts+excluded.texts, tps=tps+excluded.tps, rates=rates+excluded.rates''',
                        (day, self.model, elapsed, delay(self.first_event) or 0, int(self.first_event is not None),
                         delay(self.first_text) or 0, int(self.first_text is not None), tps or 0, int(tps is not None)))
            self._saved = True


def summary(path: Path) -> dict:
    """Read one consistent snapshot without creating a database or directory."""
    today = _today()
    result = {
        "today": dict.fromkeys(_COUNTERS, 0),
        "all": dict.fromkeys(_COUNTERS, 0),
        "since": None,
    }
    if not path.exists():
        return result

    uri = path.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=_TIMEOUT)) as db:
        # During the first save the file can exist before the table is committed.
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_usage'"
        ).fetchone():
            return result
        for day, *values in db.execute(
            "SELECT day, input, output, total, requests, missing FROM daily_usage ORDER BY day"
        ):
            if result["since"] is None:
                result["since"] = day
            if day == today:
                result["today"] = dict(zip(_COUNTERS, values))
            for key, value in zip(_COUNTERS, values):
                result["all"][key] += value
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='model_speed'").fetchone():
            result['speed'] = {}
            for period, day in [('today', today), ('all', None)]:
                rows = db.execute('''SELECT model, SUM(requests), SUM(duration)/SUM(requests),
                    SUM(ttfs)/SUM(events), SUM(ttft)/SUM(texts), SUM(tps)/SUM(rates), SUM(rates)
                    FROM model_speed WHERE ? IS NULL OR day=? GROUP BY model ORDER BY 2 DESC, model''', (day, day))
                keys = ('model','requests','duration','ttfs','ttft','tps','rates')
                result['speed'][period] = [dict(zip(keys, row)) for row in rows]
    return result
