"""webui.py | Python 3.12 stdlib | локальная панель управления, Linux

  ./venv/bin/python -B webui.py [--port 8795]

GET читает снимки из памяти. Импорт провайдера выполняется в потоке запроса,
серия замеров — в фоновом потоке, остальные POST ставят команды в очередь.
Пул запускается только по явной команде перезапуска.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import logging
import os
import queue
import re
import secrets
import select
import signal
import socket
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import product
from pathlib import Path
from urllib.parse import parse_qs

from autoreg.registration_info import aff_snapshot, log_line
from pool.model_probe import PATHS as SCAN_PATHS, DirectTarget, ProbeError, probe, summarize
from pool.token_usage import summary as usage_summary
from pool.provider_catalog import discover_models
from pool.provider_store import ProviderError, import_keys, summary

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_CATALOG_BYTES = 8 * 1024 * 1024
PYTHON = HERE / "venv/bin/python"
POOL_PORT = 8799
PROXY = "http://127.0.0.1:7890"
# Локальный merge-посредник перед Xingchi; пул пересылает ему запросы аккаунтов.
MERGE_UPSTREAM = "http://127.0.0.1:18990/v1"
LOGS = {"autoreg": DATA / "autoreg.log", "pool": DATA / "pool.log"}
SCRIPTS = {"autoreg": HERE / "autoreg/autoreg.py", "pool": HERE / "pool/xingchi_pool.py"}
ACTIONS = {"/api/reg": "reg", "/api/ingest": "ingest",
           "/api/pool/restart": "restart", "/api/stop": "stop"}


def pool_get(path: str) -> tuple[dict, str]:
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", POOL_PORT, timeout=2)) as conn:
            conn.request("GET", path)
            with conn.getresponse() as response:
                if response.status != 200:
                    return {}, f"GET {path} · HTTP {response.status}"
                raw = response.read(MAX_CATALOG_BYTES + 1)
                if len(raw) > MAX_CATALOG_BYTES:
                    return {}, f"GET {path} · слишком большой ответ"
                data = json.loads(raw)
                if isinstance(data, dict):
                    return data, ""
    except TimeoutError:
        return {}, f"GET {path} · нет ответа за 2 с"
    except (OSError, http.client.HTTPException):
        return {}, f"Нет соединения с релеем на порту {POOL_PORT}"
    except (ValueError, RecursionError):
        pass
    return {}, f"GET {path} · некорректный JSON"


def pool_status() -> dict:
    data, error = pool_get("/health")
    if error or data.get("status") != "ok":
        return {"status": None, "accounts": None, "error": error or "Релей не готов"}
    return data


def check_catalog(models: list[str]) -> str:
    catalog, error = pool_get("/v1/models")
    if error:
        return error
    items = catalog.get("data")
    if not isinstance(items, list):
        return "GET /v1/models · некорректный каталог"
    ids = {m["id"] for m in items if isinstance(m, dict) and isinstance(m.get("id"), str)}
    if not models or not ids.issuperset(models):
        return "Каталог /v1/models не содержит все модели из /health"
    return ""


def proxy_status(pid: int | None) -> dict:
    # /health не сообщает режим склейки. Читаем аргументы локального релея.
    status = {"port": POOL_PORT, "pid": pid, "merge": None, "max_items": None,
              "keep_recent": None, "checked_at": int(time.time())}
    if not pid or project_process(pid) != "pool":
        return status
    try:
        args = os.fsdecode(Path(f"/proc/{pid}/cmdline").read_bytes()).split("\0")
        parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
        parser.add_argument("--merge", action=argparse.BooleanOptionalAction, default=True)
        parser.add_argument("--merge-max-items", type=int, default=90)
        parser.add_argument("--merge-keep-recent", type=int, default=24)
        flags, _ = parser.parse_known_args(args)
        status.update(merge=flags.merge, max_items=flags.merge_max_items,
                      keep_recent=flags.merge_keep_recent)
    except (OSError, argparse.ArgumentError):
        pass
    return status


def tail(path: Path, n: int = 60, *, registration: bool = False) -> str:
    try:
        with path.open("rb") as stream:
            offset = max(0, os.fstat(stream.fileno()).st_size - 65536)
            partial = False
            if registration and offset:
                stream.seek(offset - 1)
                partial = stream.read(1) != b"\n"
            else:
                stream.seek(offset)
            lines = stream.read(65536).decode(errors="replace").splitlines()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        return f"Ошибка чтения лога: {exc.strerror}"
    if partial:
        # The first fragment may lack the field name needed to mask a key.
        lines = lines[1:]
    lines = lines[-n:]
    if registration:
        return "\n".join(log_line(line) for line in lines)
    return re.sub(r"sk-[\w-]+", "sk-…", "\n".join(lines))


def accounts_stats() -> dict:
    db = DATA / "client.sqlite3"
    if not db.exists():
        return {"accounts": 0, "new_today": 0}
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as con:
            total, fresh = con.execute("""
                SELECT count(*), count(CASE WHEN json_valid(state_json) THEN
                    CASE WHEN date(json_extract(state_json, '$.ts')) = date('now') THEN 1 END
                END) FROM accounts
            """).fetchone()
        return {"accounts": total, "new_today": fresh}
    except sqlite3.Error:
        return {"accounts": None, "new_today": None}


def project_process(pid: int) -> str | None:
    """Распознаём только процессы текущего владельца с точным путём скрипта."""
    proc = Path("/proc") / str(pid)
    try:
        if proc.stat().st_uid != os.getuid() or not (proc / "exe").samefile(PYTHON):
            return None
        cwd = (proc / "cwd").readlink()
        args = os.fsdecode((proc / "cmdline").read_bytes()).rstrip("\0").split("\0")[1:]
        while args and args[0] in ("-B", "-I", "-u"):
            args.pop(0)
        if not args or args[0].startswith("-"):
            return None
        script = (cwd / args[0]).resolve()
        if script == SCRIPTS["autoreg"]:
            return "autoreg"
        if script == SCRIPTS["pool"]:
            db = cwd / args[args.index("--db") + 1]
            port = args[args.index("--port") + 1]
            if port == str(POOL_PORT) and db.resolve() == DATA / "client.sqlite3":
                return "pool"
    except (OSError, ValueError, IndexError):
        pass
    return None


def discover() -> dict:
    found = dict.fromkeys(SCRIPTS)
    for proc in Path("/proc").iterdir():
        if proc.name.isdecimal():
            pid = int(proc.name)
            name = project_process(pid)
            if name:
                found[name] = pid
    return found


def stop_external(name: str, pid: int) -> None:
    # pidfd не позволит отправить сигнал другому процессу при переиспользовании PID.
    fd = os.pidfd_open(pid)
    try:
        if project_process(pid) != name:
            raise RuntimeError(f"{name}: процесс изменился, остановка отменена")
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        poll = select.poll()
        poll.register(fd, select.POLLIN)
        if not poll.poll(10000):
            raise RuntimeError(f"{name}: не остановлен за 10 с")
    finally:
        os.close(fd)


class Panel:
    def __init__(self):
        self.lock = threading.Lock()
        self.queue = queue.SimpleQueue()
        self.pending = set()
        self.results = {}
        self.children: dict[str, subprocess.Popen] = {}
        self.pids = discover()
        self.pool = {"status": None, "accounts": None}
        self.catalog_target = None
        self.catalog_deadline = 0.0
        self.catalog_error = ""
        self.proxy = proxy_status(self.pids["pool"])
        self.db = {"accounts": None, "new_today": None}
        self.usage = None
        self.providers = None
        self.providers_lock = threading.Lock()
        self.logs = dict.fromkeys(LOGS, "")
        self.aff = None
        self.scan = {"id": None, "running": False, "cancelled": False, "total": 0,
                     "current": None, "samples": [], "error": ""}
        self.scan_cancel = threading.Event()

    def start(self):
        for interval, update in ((3, self.refresh_pool), (1, self.refresh_local),
                                 (15, self.refresh_providers)):
            threading.Thread(target=self.periodic, args=(interval, update), daemon=True).start()
        threading.Thread(target=self.control, daemon=True).start()

    @staticmethod
    def periodic(interval, update):
        while True:
            started = time.monotonic()
            try:
                update()
            except Exception:
                logging.exception("Ошибка обновления %s", update.__name__)
            time.sleep(max(0.1, interval - (time.monotonic() - started)))

    def refresh_proxy(self):
        pid = self.pids["pool"]
        if pid != self.proxy["pid"] or time.time() - self.proxy["checked_at"] >= 30:
            self.proxy = proxy_status(pid)

    def refresh_pool(self):
        pool = pool_status()
        if pool.get("status") == "ok":
            models = pool.get("models") or [pool.get("model")]
            pool["models"] = [m for m in models if isinstance(m, str) and m] if isinstance(models, list) else []
            target = (self.pids["pool"], tuple(pool["models"]))
            if target != self.catalog_target or time.monotonic() >= self.catalog_deadline:
                self.catalog_error = check_catalog(pool["models"])
                self.catalog_target = target
                self.catalog_deadline = time.monotonic() + (3 if self.catalog_error else 30)
            pool["catalog_error"] = self.catalog_error
        else:
            self.catalog_target = None
        pool["base_url"] = f"http://127.0.0.1:{POOL_PORT}/v1"
        self.pool = pool

    def refresh_local(self):
        self.aff = aff_snapshot(SCRIPTS["autoreg"].with_name(".env"))
        self.logs = {name: tail(path, registration=name == "autoreg") for name, path in LOGS.items()}
        self.db = accounts_stats()
        try:
            self.usage = usage_summary(DATA / "usage.sqlite3")
        except (OSError, sqlite3.Error):
            self.usage = None

    def refresh_providers(self):
        # Периодическое чтение и обновление после импорта публикуем по порядку.
        with self.providers_lock:
            db = DATA / "client.sqlite3"
            try:
                rows = summary(db) if db.exists() else []
                self.providers = [{k: row[k] for k in ("base_url", "count", "models")}
                                  for row in rows]
            except (ProviderError, sqlite3.Error, OSError):
                self.providers = None

    def state(self):
        with self.lock:
            return {"pool": self.pool, "db": self.db, "providers": self.providers, "usage": self.usage,
                    "aff": self.aff, "procs": self.pids.copy(), "pending": sorted(self.pending),
                    "results": self.results.copy()}

    def scan_state(self):
        with self.lock:
            snapshot = {**self.scan, "samples": self.scan["samples"].copy()}
        snapshot["summary"] = summarize(snapshot["samples"])
        return snapshot

    @staticmethod
    def scan_models(opts):
        if opts.keys() - {"protocol"} != {"base_url", "api_key"}:
            return {"error": "Укажите Base URL и один API-ключ"}, 400
        protocol = opts.get("protocol", "openai")
        if protocol not in ("openai", "anthropic", "gemini"):
            return {"error": "Неизвестный протокол API"}, 400
        try:
            return {"models": DirectTarget(opts["base_url"], opts["api_key"], protocol).models()}, 200
        except ProbeError as exc:
            return {"error": str(exc)}, 400

    def start_scan(self, opts):
        models, api, repeats = (opts.get(k) for k in ("models", "api", "repeats"))
        fields = {"models", "api", "repeats"}
        direct = opts.keys() - {"protocol"} == fields | {"base_url", "api_key"}
        protocol = opts.get("protocol", "openai")
        if protocol not in ("openai", "anthropic", "gemini"):
            return {"error": "Неизвестный протокол API"}, 400
        allowed = (*SCAN_PATHS, "both") if protocol == "openai" else (protocol,)
        if ((not direct and opts.keys() != fields) or api not in allowed
                or type(repeats) is not int or not 1 <= repeats <= 20):
            return {"error": "Выберите API и от 1 до 20 повторов"}, 400
        apis = list(SCAN_PATHS) if api == "both" else [api]
        if (not isinstance(models, list) or not models
                or not all(isinstance(m, str) and m for m in models)
                or len(set(models)) != len(models)):
            return {"error": "Выберите модели без повторов"}, 400
        total = len(models) * len(apis) * repeats
        if total > 500:
            return {"error": "До 500 запросов за серию. Уменьшите выборку или число повторов"}, 400
        # Каталог запрашиваем заново, чтобы не хранить привязку моделей к ключу.
        target = POOL_PORT
        if direct:
            try:
                target = DirectTarget(opts["base_url"], opts["api_key"], protocol)
                if not set(models).issubset(target.models()):
                    return {"error": "Список моделей изменился. Загрузите его заново"}, 400
            except ProbeError as exc:
                return {"error": str(exc)}, 400
        else:
            pool = self.pool
            if pool.get("status") != "ok":
                return {"error": "Пул недоступен"}, 503
            if not set(models).issubset(pool.get("models", [])):
                return {"error": "Выберите модели из каталога работающего пула"}, 400
            if error := check_catalog(models):
                return {"error": error}, 409
        with self.lock:
            if self.scan["running"] or (not direct and self.pending.intersection({"restart", "stop", "ingest"})):
                return {"error": "Уже идёт проверка или смена состояния пула"}, 409
            job = secrets.token_hex(8)
            previous = self.scan, self.scan_cancel
            self.scan_cancel = threading.Event()
            # Только публичные параметры. Адрес и ключ живут в аргументе рабочего потока.
            self.scan = {"models": models, "api": api, "repeats": repeats, "source": "direct" if direct else "pool",
                         "protocol": protocol, "id": job, "total": total, "running": True, "cancelled": False,
                         "current": None, "started": time.time(), "samples": [], "error": ""}
            # По одному запросу, чередуя модели, чтобы замеры не конкурировали за слоты.
            plan = product(range(1, repeats + 1), models, apis)
            try:
                threading.Thread(target=self.run_scan, args=(plan, target), daemon=True).start()
            except (RuntimeError, OSError):
                self.scan, self.scan_cancel = previous
                return {"error": "Не удалось запустить проверку"}, 503
        return {"id": job, "total": total}, 202

    def stop_scan(self, opts):
        with self.lock:
            if not self.scan["running"] or opts != {"id": self.scan["id"]}:
                return {"error": "Эта серия уже завершена"}, 409
            self.scan_cancel.set()
        return {"msg": "Остановка проверки"}, 202

    def run_scan(self, plan, target):
        cancel = self.scan_cancel
        try:
            for repeat, model, api in plan:
                with self.lock:
                    if cancel.is_set():
                        break
                    current = {"repeat": repeat, "model": model, "api": api, "started": time.time()}
                    self.scan["current"] = current
                result = probe(target, model, api, cancel)
                with self.lock:
                    if cancel.is_set():
                        break  # Прерывание пользователем не считается ошибкой модели.
                    self.scan["samples"].append({**current, **result})
        except Exception:
            with self.lock:
                self.scan["error"] = "Внутренняя ошибка измерения. Серия прервана."
        finally:
            with self.lock:
                self.scan.update(running=False, current=None, cancelled=cancel.is_set(), ended=time.time())

    def submit(self, action, opts):
        # Бронируем запуск до передачи команды рабочему потоку.
        with self.lock:
            if action == "reg" and ("reg" in self.pending or self.pids["autoreg"]):
                return {"error": "Авторег уже запущен или ожидает запуска"}, 409
            if action in self.pending or "stop" in self.pending:
                return {"error": "Команда уже выполняется или идёт остановка"}, 409
            if self.scan["running"] and self.scan["source"] == "pool" and action in ("stop", "restart", "ingest"):
                self.scan_cancel.set()
            self.pending.add(action)
            self.results.pop(action, None)
            self.queue.put((action, opts))
        return {"msg": "Команда принята"}, 202

    def finish(self, action, message):
        with self.lock:
            self.results[action] = message
            self.pending.discard(action)

    def ingest(self):
        try:
            result = subprocess.run([PYTHON, "-B", HERE / "ingest_keys.py"], cwd=HERE,
                                    capture_output=True, text=True, errors="replace", timeout=120)
            output = (result.stdout + result.stderr).strip()[-300:]
            message = f"Ingest (код {result.returncode}): {output or 'пусто'}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            message = f"Ошибка ingest: {exc}"
        # Пул читает базу только на старте — после ingest всегда пересборка.
        if "занесено" in message:
            with self.lock:
                if "restart" not in self.pending:
                    self.pending.add("restart")
                    self.results.pop("restart", None)
                    self.queue.put(("restart", {}))
            message += " · пересборка пула поставлена в очередь"
        self.finish("ingest", message)

    # Только поток control меняет children и выполняет запуск или остановку.
    def sync_processes(self):
        for name, child in list(self.children.items()):
            code = child.poll()
            if code is not None:
                del self.children[name]
                with self.lock:
                    action = "reg" if name == "autoreg" else "restart"
                    self.results[action] = f"{name}: завершён (код {code})"
        pids = discover()
        pids.update({name: child.pid for name, child in self.children.items()})
        with self.lock:
            self.pids = pids
        self.refresh_proxy()

    def spawn(self, name, args):
        script = SCRIPTS[name]
        with LOGS[name].open("ab", buffering=0) as log:
            child = subprocess.Popen([PYTHON, "-B", "-u", script, *args], cwd=script.parent,
                                     stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        self.children[name] = child
        with self.lock:
            self.pids[name] = child.pid
        return f"{name}: запущен (pid {child.pid})"

    def stop(self, name):
        pid = self.pids[name]
        if pid is None:
            return f"{name}: не запущен"
        try:
            if name in self.children:
                child = self.children[name]
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGTERM)
                    child.wait(timeout=10)
                del self.children[name]
            else:
                stop_external(name, pid)
        except ProcessLookupError:
            self.children.pop(name, None)
        with self.lock:
            self.pids[name] = None
            self.results.pop("reg" if name == "autoreg" else "restart", None)
        return f"{name}: остановлен"

    def execute(self, action, opts):
        if action == "reg":
            if self.pids["autoreg"]:
                return "Авторег уже запущен"
            conc = max(1, min(2, int(opts.get("conc") or 2)))
            pause_min = max(0.0, float(opts.get("pause_min") or 3))
            pause_max = max(pause_min, float(opts.get("pause_max") or 8))
            return self.spawn("autoreg", ["--count", str(opts.get("count", 12)),
                                          "--conc", str(conc), "--headless",
                                          "--proxy", PROXY,
                                          "--pause-min", str(pause_min),
                                          "--pause-max", str(pause_max)])
        if action == "restart":
            self.stop("pool")
            with socket.socket() as sock:
                sock.settimeout(1)
                if sock.connect_ex(("127.0.0.1", POOL_PORT)) == 0:
                    return f"Порт {POOL_PORT} занят, запуск отменён"
            return self.spawn("pool", ["--db", DATA / "client.sqlite3", "--group", "3",
                                       "--model", "gpt-6.3-astra", "--proxy", PROXY,
                                       "--port", str(POOL_PORT), "--probe", "--retries", "3", "--merge",
                                       "--upstream", MERGE_UPSTREAM])
        if action == "stop":
            messages = []
            for name in SCRIPTS:
                try:
                    messages.append(self.stop(name))
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    messages.append(f"{name}: {exc}")
            return " · ".join(messages)
        raise ValueError(action)

    def control(self):
        while True:
            try:
                action, opts = self.queue.get(timeout=1)
            except queue.Empty:
                self.sync_processes()
                continue
            try:
                if action == "ingest":
                    threading.Thread(target=self.ingest, daemon=True).start()
                    continue
                self.sync_processes()
                message = self.execute(action, opts)
                self.refresh_proxy()
            except Exception as exc:
                message = f"Ошибка: {exc}"
            self.finish(action, message)


PANEL_FILES = {
    "/": ("index.html", "text/html"),
    "/panel.css": ("panel.css", "text/css"),
    "/panel.js": ("panel.js", "text/javascript"),
}


class Handler(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, fmt, *args):
        pass

    def _send(self, body, kind, code=200, *, static=False):
        data = body.encode()
        if static:
            tag = '"' + hashlib.sha256(data).hexdigest() + '"'
            if tag in self.headers.get('If-None-Match', '').split(', '):
                code = 304
        self.send_response(code)
        if static:
            self.send_header('ETag', tag)
        self.send_header('Cache-Control', 'private, no-cache' if static else 'no-store')
        if code == 304:
            self.end_headers()
            return
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False), "application/json", code)

    def do_GET(self):
        panel = self.server.panel
        path, _, query = self.path.partition("?")
        if path in PANEL_FILES:
            filename, kind = PANEL_FILES[path]
            self._send((HERE / "panel" / filename).read_text(encoding="utf-8"), kind, static=True)
        elif path == "/api/state":
            self._json(panel.state())
        elif path == "/api/scan":
            self._json(panel.scan_state())
        elif path == "/api/proxy":
            self._json(panel.proxy)
        elif path == "/api/log":
            name = parse_qs(query, keep_blank_values=True).get("name", ["autoreg"])[0]
            if name not in LOGS:
                return self._json({"error": "Неизвестный лог"}, 400)
            self._json({"log": panel.logs[name]})
        else:
            self._json({"error": "not found"}, 404)

    def _local_request(self) -> bool:
        if self.client_address[0] not in ("127.0.0.1", "::1"):
            return False
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            hosts.update(("127.0.0.1", "localhost"))
        host = self.headers.get("Host", "").lower()
        if host not in hosts or len(self.headers.get_all("Host", [])) != 1:
            return False
        # У локальных клиентов без браузера оба заголовка могут отсутствовать.
        origins = self.headers.get_all("Origin", [])
        sites = self.headers.get_all("Sec-Fetch-Site", [])
        return origins in ([], [f"http://{host}"]) and sites in ([], ["same-origin"])

    def _local_json(self, path):
        if not self._local_request():
            return self._json({"error": "Недопустимый источник запроса"}, 403)
        if (len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"):
            return self._json({"error": "Требуется application/json"}, 415)
        lengths = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,19}", lengths[0])):
            return self._json({"error": "Некорректная длина запроса"}, 400)
        size = int(lengths[0])
        if size > MAX_IMPORT_BYTES:
            return self._json({"error": "Размер запроса превышает 5 МиБ"}, 413)
        if path.startswith("/api/scan/") and size > 131072:
            return self._json({"error": "Слишком большой список моделей"}, 413)
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError
        except TimeoutError:
            return self._json({"error": "Таймаут чтения запроса"}, 408)
        except (OSError, ValueError, RecursionError):
            return self._json({"error": "Ожидается объект JSON"}, 400)
        if path == "/api/scan/models":
            return self._json(*self.server.panel.scan_models(body))
        if path == "/api/scan/start":
            return self._json(*self.server.panel.start_scan(body))
        if path == "/api/scan/stop":
            return self._json(*self.server.panel.stop_scan(body))
        return self._import_provider(body)

    def _import_provider(self, body):
        base_url, keys, models = body.get("base_url"), body.get("keys"), body.get("models", "")
        if (body.keys() - {"base_url", "keys", "models"}
                or not all(isinstance(v, str) for v in (base_url, keys, models))):
            return self._json({"error": "Ожидается JSON со строками base_url, keys и models"}, 400)

        # Тело и ключи остаются только в потоке запроса, вне очереди команд и снимков.
        try:
            result = import_keys(DATA / "client.sqlite3", base_url, keys, models,
                                 discover=lambda url, key: discover_models(url, key, proxy=PROXY))
        except ProviderError as exc:
            return self._json({"error": str(exc)}, 400)
        except (sqlite3.Error, OSError):
            return self._json({"error": "Не удалось сохранить провайдера"}, 503)
        except Exception:
            return self._json({"error": "Не удалось выполнить импорт"}, 500)
        self.server.panel.refresh_providers()
        self._json({k: result[k] for k in ("added", "updated", "duplicates", "models", "base_url")})

    def do_POST(self):
        path = self.path.partition("?")[0]
        if path in ("/api/providers/import", "/api/scan/models", "/api/scan/start", "/api/scan/stop"):
            return self._local_json(path)
        action = ACTIONS.get(path)
        if not action:
            return self._json({"error": "not found"}, 404)
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{self.server.server_port}",
                                     f"http://localhost:{self.server.server_port}"):
            return self._json({"error": "Недопустимый источник запроса"}, 403)
        opts = {}
        if action == "reg":
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 <= size <= 4096 or self.headers.get("Transfer-Encoding"):
                    raise ValueError
                body = json.loads(self.rfile.read(size)) if size else {}
                if not isinstance(body, dict):
                    raise ValueError
                count = body.get("count", 12)
                if type(count) is not int or not 1 <= count <= 40:
                    raise ValueError
                conc = body.get("conc", 2)
                if type(conc) is not int or not 1 <= conc <= 2:
                    raise ValueError
                opts = {"count": count, "conc": conc}
                for key, lo, hi in (("pause_min", 0, 600), ("pause_max", 0, 600)):
                    if key in body:
                        val = body[key]
                        if not isinstance(val, (int, float)) or not lo <= val <= hi:
                            raise ValueError
                        opts[key] = val
                if opts.get("pause_max", 0) < opts.get("pause_min", 0):
                    raise ValueError
            except TimeoutError:
                return self._json({"error": "Таймаут чтения запроса"}, 408)
            except (ValueError, RecursionError):
                return self._json({"error": "Ожидается JSON: count 1–40, conc 1–2, pause 0–600"}, 400)
        self._json(*self.server.panel.submit(action, opts))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8795)
    args = ap.parse_args()
    DATA.mkdir(exist_ok=True)
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.panel = Panel()
        server.panel.start()
        print(f"панель: http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
