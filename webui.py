"""webui.py | Python 3.12 stdlib | локальная панель управления, Linux

  ./venv/bin/python -B webui.py [--port 8795]

GET читает снимки из памяти. POST ставит команды в очередь.
Пул запускается только по явной команде перезапуска.
"""

from __future__ import annotations

import argparse
import http.client
import json
import logging
import os
import queue
import re
import select
import signal
import socket
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
PYTHON = HERE / "venv/bin/python"
POOL_PORT = 8799
PROXY = "http://127.0.0.1:7890"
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
                data = json.loads(response.read(65536))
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


def check_catalog(model: str) -> str:
    catalog, error = pool_get("/v1/models")
    if error:
        return error
    items = catalog.get("data")
    if not isinstance(items, list):
        return "GET /v1/models · некорректный каталог"
    if not model or not any(isinstance(m, dict) and m.get("id") == model for m in items):
        return "Модель из /health отсутствует в /v1/models"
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


def tail(path: Path, n: int = 60) -> str:
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - 65536))
            lines = stream.read(65536).decode(errors="replace").splitlines()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        return f"Ошибка чтения лога: {exc.strerror}"
    return re.sub(r"sk-[\w-]+", "sk-…", "\n".join(lines[-n:]))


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
        self.logs = dict.fromkeys(LOGS, "")

    def start(self):
        for interval, update in ((3, self.refresh_pool), (1, self.refresh_local)):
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
            target = (self.pids["pool"], pool.get("model"))
            if target != self.catalog_target or time.monotonic() >= self.catalog_deadline:
                self.catalog_error = check_catalog(pool.get("model"))
                self.catalog_target = target
                self.catalog_deadline = time.monotonic() + (3 if self.catalog_error else 30)
            pool["catalog_error"] = self.catalog_error
        else:
            self.catalog_target = None
        pool["base_url"] = f"http://127.0.0.1:{POOL_PORT}/v1"
        self.pool = pool

    def refresh_local(self):
        self.logs = {name: tail(path) for name, path in LOGS.items()}
        self.db = accounts_stats()

    def state(self):
        with self.lock:
            return {"pool": self.pool, "db": self.db, "procs": self.pids.copy(),
                    "pending": sorted(self.pending), "results": self.results.copy()}

    def submit(self, action, opts):
        # Бронируем запуск до передачи команды рабочему потоку.
        with self.lock:
            if action == "reg" and ("reg" in self.pending or self.pids["autoreg"]):
                return {"error": "Авторег уже запущен или ожидает запуска"}, 409
            if action in self.pending or "stop" in self.pending:
                return {"error": "Команда уже выполняется или идёт остановка"}, 409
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
                                       "--port", str(POOL_PORT), "--probe", "--retries", "3", "--merge"])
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


PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>xingchi · панель</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{color-scheme:dark;--bg:#0e0f1a;--card:#171827;--fg:#f7f5ff;--dim:#b1aac4;--acc:#cfbaff;--ok:#74dfc4;--bad:#ff93a4;--warn:#ffb48f}
*{box-sizing:border-box}body{background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,sans-serif;margin:0;padding:24px;max-width:980px;margin-inline:auto}
h1{font-size:20px;margin:0 0 4px}.sub{color:var(--dim);font-size:12px;margin-bottom:20px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin-bottom:20px}
.card{background:var(--card);border:1px solid #30363d;border-radius:8px;padding:14px;overflow-wrap:anywhere}
.card h2{margin:0 0 8px;font-size:12px;text-transform:uppercase;color:var(--dim);letter-spacing:.06em}
.big{font-size:26px;font-weight:600}.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:8px}
button{background:var(--card);color:var(--fg);border:1px solid #30363d;border-radius:6px;padding:8px 14px;cursor:pointer;font-size:13px}
button:hover{border-color:var(--acc)}button.primary{background:var(--acc);border-color:var(--acc);color:#fff}
button.danger{border-color:var(--bad);color:var(--bad)}button:disabled{opacity:.55;cursor:default}
input{background:#0d1117;color:var(--fg);border:1px solid #30363d;border-radius:6px;padding:7px 10px;width:90px}
pre{background:#010409;border:1px solid #30363d;border-radius:8px;padding:12px;max-height:300px;overflow:auto;font:12px/1.45 ui-monospace,monospace;white-space:pre-wrap;margin:8px 0 20px}
#toast{position:fixed;bottom:16px;right:16px;background:var(--card);border:1px solid var(--acc);border-radius:8px;padding:10px 16px;display:none}
.tabs{display:flex;gap:6px;margin-bottom:8px}.tab{cursor:pointer;padding:4px 12px;border-radius:6px;color:var(--dim)}
.tab.on{background:var(--card);color:var(--fg);border:1px solid #30363d}
#result{color:var(--dim);white-space:pre-line}
.connection{margin-bottom:16px}.connection .row{justify-content:space-between;margin-bottom:10px}
.connection h2{margin:0}.connection code{user-select:all;font-size:14px}
.connection .endpoint{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.connection .endpoint button{margin-left:auto}.connection .sub{margin:6px 0 0}
#catalog-status{font-size:13px}
body{max-width:1120px;font-family:'IBM Plex Sans',system-ui,sans-serif}
header{position:relative;isolation:isolate;overflow:hidden;background:#171429;padding:42px 32px;border-radius:22px 22px 0 0}
header svg{position:absolute;right:0;top:0;width:78%;height:100%;z-index:-1;mask-image:linear-gradient(90deg,transparent,#000 48%)}
.swifts{transform:translate(454px,76px)}
@media(prefers-reduced-motion:no-preference){.swifts{animation:glide 4.8s ease-out forwards}.mist{animation:drift 4.8s ease-out forwards}}
@keyframes glide{to{transform:translate(510px,57px)}}
@keyframes drift{to{transform:translateX(-45px)}}
h1{font:normal clamp(36px,5vw,60px)/1.15 'C059',Georgia,serif;letter-spacing:-.04em}
header .sub{margin:0;color:#e5dcf3}
.card{border-color:#303145;border-radius:16px;padding:20px}
.connection{border-radius:0 0 22px 22px}
.card h2{text-transform:none;letter-spacing:0;font-size:14px}
.sub{font-size:14px}.big{font-size:32px;font-variant-numeric:tabular-nums}
button.primary,button.primary:hover{background:#cfbaff;color:#211931}
button:focus-visible,input:focus-visible{outline:2px solid var(--warn);outline-offset:3px}
@media(max-width:680px){body{padding:12px}header{padding:130px 18px 18px}header svg{width:100%;height:165px;mask-image:linear-gradient(#000 56%,transparent)}.card{padding:15px}.connection .endpoint button{margin:0}.tabs{flex-wrap:wrap}input{max-width:100%}}
</style></head><body>
<header>__SUMMIT__<h1>Xingchi Pool</h1><div class="sub">Локальный релей :8799</div></header>
<section class="card connection" aria-labelledby="connection-title">
 <div class="row"><h2 id="connection-title">Подключение · OpenAI Responses</h2><span id="catalog-status" role="status">Проверка каталога…</span></div>
 <div class="endpoint"><span>Base URL</span><code id="base-url">–</code>
 <button id="copy-url" onclick="copyUrl()" disabled>Скопировать URL</button></div>
 <div class="sub" id="connection-detail">Клиент добавляет /responses к базовому адресу.</div>
</section>
<div class="grid">
 <div class="card"><h2>Пул</h2><div class="big" id="pool-acc">–</div><div id="pool-detail" class="sub"></div></div>
 <div class="card"><h2>Аккаунтов в базе</h2><div class="big" id="db-acc">–</div><div class="sub" id="db-fresh"></div></div>
 <div class="card"><h2>Склейка истории</h2><div class="big" id="merge">–</div><div class="sub" id="merge-detail"></div></div>
 <div class="card"><h2>Процессы</h2><div id="procs"></div></div>
</div>
<div class="card" style="margin-bottom:20px"><h2>Действия</h2>
 <div class="row"><button id="reg" class="primary" onclick="reg()">▶ Авторег</button>
 <input id="count" type="number" aria-label="Количество аккаунтов" value="12" min="1" max="40" required> аккаунтов
 <select id="conc" aria-label="Параллельность" title="Параллельные регистрации (максимум 2 — Cloudflare режет больше)">
  <option value="1">1 поток</option><option value="2" selected>2 потока</option></select>
 <span class="sub">пауза между аккаунтами, с:</span>
 <input id="pmin" type="number" aria-label="Пауза мин" value="3" min="0" max="600" step="0.5" style="width:70px"> –
 <input id="pmax" type="number" aria-label="Пауза макс" value="8" min="0" max="600" step="0.5" style="width:70px">
 <button id="ingest" onclick="api('ingest')">⇄ Ingest → пул</button></div>
 <div class="row"><button id="restart" onclick="api('pool/restart')">⟳ Пересобрать пул</button>
 <button id="stop" class="danger" onclick="api('stop')">■ Остановить авторег и пул</button></div>
 <div role="status" id="result"></div>
</div>
<div class="tabs">
 <button class="tab on" data-t="autoreg" onclick="tab('autoreg')">лог авторега</button>
 <button class="tab" data-t="pool" onclick="tab('pool')">лог пула</button>
</div>
<pre id="log">…</pre>
<div id="toast" role="alert"></div>
<script>
let cur='autoreg', timer, version=0;
const $=id=>document.getElementById(id);
function toast(m){const t=$('toast');t.textContent=m;t.style.display='block';clearTimeout(timer);timer=setTimeout(()=>t.style.display='none',3500)}
async function copyUrl(){
 const url=$('base-url');
 try{await navigator.clipboard.writeText(url.textContent);toast('Base URL скопирован')}
 catch(e){window.getSelection().selectAllChildren(url);toast('Адрес выделен. Нажмите Ctrl+C')}
}
function showConnection(p){
 const live=p.status==='ok', problem=p.error||p.catalog_error;
 $('base-url').textContent=p.base_url||'–';
 $('copy-url').disabled=!p.base_url;
 $('catalog-status').textContent=problem||(live?'Модель есть в каталоге':'Проверка каталога…');
 $('catalog-status').className=problem?'bad':live?'ok':'warn';
 $('connection-detail').textContent=`${p.model||'Модель не определена'} · POST /v1/responses · GET /v1/models`;
}
async function request(url,opt){
 const r=await fetch(url,opt);const j=await r.json();
 if(!r.ok)throw new Error(j.error||r.statusText);
 return j;
}
async function api(path,body){
 const opt={method:'POST'};
 if(body){opt.headers={'Content-Type':'application/json'};opt.body=JSON.stringify(body)}
 try{toast((await request('/api/'+path,opt)).msg)}catch(e){toast(e.message)}
 refresh();
}
function reg(){
 if(!$('count').reportValidity()||!$('pmin').reportValidity()||!$('pmax').reportValidity())return;
 const pmin=+$('pmin').value||0,pmax=+$('pmax').value||0;
 if(pmax<pmin){toast('пауза-макс должна быть ≥ пауза-мин');return}
 api('reg',{count:$('count').valueAsNumber,conc:+$('conc').value,pause_min:pmin,pause_max:pmax});
}
function tab(t){
 cur=t;document.querySelectorAll('.tab').forEach(e=>e.classList.toggle('on',e.dataset.t===t));
 $('log').textContent='…';refresh();
}
async function refresh(){
 const v=++version;
 try{
  const [h,px,lg]=await Promise.all([request('/api/state'),request('/api/proxy'),request('/api/log?name='+cur)]);
  if(v!==version)return;
  const p=h.pool, live=p.status==='ok';
  showConnection(p);
  $('pool-acc').textContent=live?p.accounts+' ключей':p.error?'нет связи':'проверка…';
  $('pool-acc').className='big '+(live?(p.accounts?'ok':'warn'):'bad');
  $('pool-detail').textContent=live?`слоты ${p.slots} · in-flight ${p.in_flight}`:'';
  $('db-acc').textContent=h.db.accounts??'–';
  $('db-fresh').textContent='сегодня: '+(h.db.new_today??'–');
  const merge=live&&px.pid===h.procs.pool?px.merge:null;
  $('merge').textContent=merge===null?'–':merge?'Включена':'Выключена';
  $('merge').className='big '+(merge?'ok':'warn');
  $('merge-detail').textContent=merge?`Порог ${px.max_items} элементов · сохраняются последние ${px.keep_recent}`:
   (merge===null?'Нет данных о режиме релея':'История передаётся целиком');
  $('procs').replaceChildren();
  for(const [name,pid] of Object.entries(h.procs)){
   const row=document.createElement('div');row.className=pid?'ok':'bad';
   row.textContent=name+': '+(pid?'pid '+pid:'стоп');$('procs').append(row);
  }
  const labels={reg:'Запуск авторега',ingest:'Импорт',restart:'Перезапуск пула',stop:'Остановка'};
  for(const id of Object.keys(labels))$(id).disabled=h.pending.includes(id)||h.pending.includes('stop')||(id==='reg'&&!!h.procs.autoreg);
  $('result').textContent=[...h.pending.map(k=>labels[k]+'…'),...Object.values(h.results)].join('\\n');
  const log=$('log'), text=lg.log||'(пусто)';
  if(log.textContent!==text){const follow=log.scrollHeight-log.scrollTop-log.clientHeight<24;log.textContent=text;if(follow)log.scrollTop=log.scrollHeight}
 }catch(e){if(v===version)toast('Ошибка обновления: '+e.message)}
}
refresh();setInterval(refresh,2000);
</script></body></html>""".replace("__SUMMIT__", (HERE / "summit.svg").read_text(encoding="utf-8"))


class Handler(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, fmt, *args):
        pass

    def _send(self, body, kind, code=200):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False), "application/json", code)

    def do_GET(self):
        panel = self.server.panel
        path, _, query = self.path.partition("?")
        if path == "/":
            self._send(PAGE, "text/html")
        elif path == "/api/state":
            self._json(panel.state())
        elif path == "/api/proxy":
            self._json(panel.proxy)
        elif path == "/api/log":
            name = parse_qs(query, keep_blank_values=True).get("name", ["autoreg"])[0]
            if name not in LOGS:
                return self._json({"error": "Неизвестный лог"}, 400)
            self._json({"log": panel.logs[name]})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        action = ACTIONS.get(self.path.partition("?")[0])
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
