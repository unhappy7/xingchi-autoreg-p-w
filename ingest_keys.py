"""ingest_keys.py | Python 3.12+ | врезка выхлопа авторега в пул xingchiapi-client

Читает accounts.jsonl (выход autoreg.py: поля email, api_key, group_id, ...),
полностью сохранённые аккаунты кладёт в data/client.sqlite3 — таблицу
accounts(email, state_json) в формате, который читает pool/xingchi_pool.py.
Авторег и пул не меняются; скрипт только мост между ними. Идемпотентен:
повторный запуск обновляет записи по email, добавляет новые аккаунты.

Запуск:
  ./venv/bin/python -I ingest_keys.py                    # autoreg/accounts.jsonl + imported
  ./venv/bin/python -I ingest_keys.py --src путь.jsonl   # конкретный файл
"""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB = HERE / "data" / "client.sqlite3"
DEFAULT_SRC = HERE / "autoreg" / "accounts.jsonl"
IMPORTED_SRC = HERE / "autoreg" / "accounts.jsonl.imported"
GROUP_NAME = "GPT公益"  # рабочая группа пула (id=3, см. GROUP в .env)
BASE_URL = "https://api.xingchiapi.com/v1"
ACTIVE_STATUSES = {"active", "enabled", "ok"}


def load_records(src: Path) -> list[dict]:
    recs = []
    if not src.is_file():
        return recs
    for line in src.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(r, dict) and r.get("email") and isinstance(r.get("api_key"), str):
            recs.append(r)
    return recs


def build_state(rec: dict) -> str:
    key = rec["api_key"]
    gid = rec.get("group_id")
    name = f"auto-{rec.get('user_id') or rec.get('email')}"
    status = "active" if rec.get("key_status") == 200 else "disabled"
    state = {
        "email": rec["email"],
        "api_keys": [{
            "key": key,
            "name": name,
            "group": {"id": gid, "name": GROUP_NAME} if gid else GROUP_NAME,
            "group_id": gid,
            "status": status,
        }],
        "api_key": key,
        "api_group": GROUP_NAME,
        "api_key_name": name,
        "api_base_url": BASE_URL,
        "source": "autoreg",
        "ts": rec.get("ts"),
    }
    return json.dumps(state, ensure_ascii=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", action="append", default=[])
    args = ap.parse_args()
    sources = [Path(s) for s in args.src] or [DEFAULT_SRC, IMPORTED_SRC]

    records: dict[str, dict] = {}
    for src in sources:
        for r in load_records(src):
            records[r["email"].strip().casefold()] = r
    if not records:
        print("нет аккаунтов с ключами — нечего вносить")
        return 1

    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS accounts (email TEXT PRIMARY KEY, state_json TEXT NOT NULL)")
    up = 0
    for email, rec in sorted(records.items()):
        con.execute(
            "INSERT INTO accounts(email, state_json) VALUES(?, ?) "
            "ON CONFLICT(email) DO UPDATE SET state_json=excluded.state_json",
            (email, build_state(rec)),
        )
        up += 1
    con.commit()
    con.close()
    print(f"занесено {up} аккаунтов → {DB}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
