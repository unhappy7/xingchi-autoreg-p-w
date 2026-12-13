![Xingchi — Linux, Python 3.12, SQLite](docs/cover.png)

<p align="center">
  <a href="README.md">Русский</a> &nbsp;·&nbsp; <strong>English</strong>
</p>

# Local dashboard and HTTP relay

Use the Xingchi dashboard to check the relay, find the model name, and read logs. Clients such as ZCode send requests through the relay. You can open the dashboard without a database or API keys.

[Installation](#installation) · [First launch](#first-launch) · [Relay](#check-the-relay) · [ZCode](#connect-zcode) · [Troubleshooting](#troubleshooting)

## Quick start

First time here? Start with [installation](#installation). If you already have a `venv` folder, open a terminal in the folder containing `webui.py` and run this command.

```bash
./venv/bin/python -B webui.py
```

Leave the terminal open and **[open the dashboard on port 8795](http://127.0.0.1:8795/)**. If the page already loads, you can use the running instance.

> [!NOTE]
> Running `./run.sh` without arguments selects `pool` mode, which requires an existing database. Start the dashboard separately with `webui.py`.

<details>
<summary><strong>All sections</strong></summary>

- [Addresses and ports](#which-address-should-i-use)
- [Steps 1–4 · Installation](#installation)
- [Steps 5–6 · First launch](#first-launch)
- [Steps 7–8 · Check the relay](#check-the-relay)
- [Steps 9–10 · Connect ZCode](#connect-zcode)
- [Controls and logs](#controls-and-logs)
- [Stop, restart, and update](#stop-and-restart)
- [Troubleshooting](#troubleshooting)
- [Private data](#private-data)
- [Project files](#project-files)

</details>

## Which address should I use?

| Goal | Where to go | What to expect |
| --- | --- | --- |
| Open the dashboard | [http://127.0.0.1:8795/](http://127.0.0.1:8795/) in a browser | A page with status cards and buttons |
| Check the relay | [http://127.0.0.1:8799/health](http://127.0.0.1:8799/health) in a browser | Text containing `status`, `model`, `accounts`, and `slots` |
| Find the exact model name | [http://127.0.0.1:8799/v1/models](http://127.0.0.1:8799/v1/models) in a browser | A list of models with an `id` field |
| Configure ZCode | `http://127.0.0.1:8799/v1` in the **Base URL** field | The client appends the request path |

`127.0.0.1` means “this computer.” If you open that address on your phone, the phone will try to connect to itself. This guide assumes the browser, ZCode, and both services run on the same Linux computer.

The dashboard is in Russian. This guide includes the labels you'll see on screen alongside their English meanings.

## Installation

### 1. Open a terminal

Search for **Terminal** or **Konsole** in your applications menu. On Ubuntu, `Ctrl+Alt+T` usually opens a terminal. Paste the commands in the `bash` blocks one line at a time and press `Enter`. Most Linux terminals use `Ctrl+Shift+V` to paste.

Check what you already have installed.

```bash
python3.12 --version
git --version
curl --version
```

Look for `Python 3.12.x`. You need Git for the `git clone` installation method. `curl` lets you check the services from a terminal. The dashboard uses the Python standard library, SQLite, and Linux `/proc`. It uses Linux `pidfd` to stop processes started outside the dashboard. This guide covers Linux installations only.

<details>
<summary>Ubuntu 24.04 says a command is missing or venv is unavailable</summary>

If you have administrator access, install the packages from the Ubuntu repository.

```bash
sudo apt update
sudo apt install python3.12 python3.12-venv git curl
```

The terminal usually hides the characters you type at a `sudo` password prompt. Enter your password and press `Enter`. Then repeat the version checks. Other distributions may use different package names and package managers.

</details>

### 2. Get the project

**Already downloaded it?** Find the folder containing `webui.py` in your file manager. Right-click an empty area, choose **Open in Terminal**, and continue with step 3.

**First download?** Choose one of the following methods.

**Using Git**

```bash
cd ~
git clone https://github.com/unhappy7/xingchi-autoreg-p-w.git
cd xingchi-autoreg-p-w
```

`cd ~` takes you to your home directory. Git creates a folder named `xingchi-autoreg-p-w` there. If Git says the destination already exists, inspect that folder and keep its contents safe.

**Using a ZIP file**

1. Open the [GitHub repository](https://github.com/unhappy7/xingchi-autoreg-p-w).
2. Select **Code → Download ZIP**.
3. Extract the archive. The folder is usually named `xingchi-autoreg-p-w-main`.
4. Open a terminal in the folder where you can see `webui.py`. Depending on your archive utility, you may need to open one more folder to find it.

### 3. Check your location

The **project root** is the folder containing `webui.py`. Run the rest of the commands from this folder. Check the current path and the four files below.

```bash
pwd
ls -l webui.py run.sh requirements.txt pool/xingchi_pool.py
```

If `ls` lists four files, you're in the right place. If you see `No such file or directory`, find `webui.py` in your file manager and open a terminal in that folder. Save the path printed by `pwd` for your next session.

### 4. Create the Python environment

Run these commands once for a fresh copy.

```bash
python3.12 -m venv venv
./venv/bin/python --version
./venv/bin/python -c 'import sqlite3; print(sqlite3.sqlite_version)'
```

The first command may finish silently. The second should print `Python 3.12.x`. The third prints the SQLite version. Use the folder name `venv` exactly as shown. Both `webui.py` and `run.sh` look for that path. The commands in this guide use the environment directly, so you can skip manual activation.

You now have what you need to open the dashboard, check service status, and read logs. [requirements.txt](requirements.txt) lists dependencies for the separate registration module. Its browser components are outside the repository.

## First launch

### 5. Start the dashboard in your first terminal

```bash
./venv/bin/python -B webui.py
```

Wait for the terminal to print the dashboard address.

```text
панель: http://127.0.0.1:8795
```

The command keeps running while the dashboard serves requests. Leave this terminal open. For the next commands, open a **second terminal** in the project root.

### 6. Open the page and check the result

Open the [dashboard](http://127.0.0.1:8795/) and wait a few seconds. Look for **Подключение · OpenAI Responses** (Connection) at the top, followed by the status cards.

| What you see on first launch | What it means |
| --- | --- |
| `Аккаунтов в базе` shows `0` | A fresh copy has no working database. The dashboard creates the `data/` directory when it starts |
| `Нет соединения с релеем на порту 8799` | The dashboard is running. It cannot reach the relay on port `8799` yet |
| `Модель есть в каталоге` | The relay is responding and the model from `/health` appears in `/v1/models` |
| The log shows `(пусто)` | The selected log in this copy has no entries yet |

**If your goal was to open the dashboard, you're done.** You can inspect the cards without pressing any of the buttons under «Действия» (Actions).

If the port is busy, first check whether you can open an existing dashboard. You can also run a separate dashboard on a different free port.

```bash
./venv/bin/python -B webui.py --port 8805
```

In that case, visit [http://127.0.0.1:8805/](http://127.0.0.1:8805/) and replace `8795` with `8805` in the dashboard commands. The relay address stays the same.

## Check the relay

### 7. Find out whether the relay is running

In your second terminal, check the local addresses. `--noproxy '*'` sends these checks directly to your computer. You can also open the links in the table at the top of this guide.

```bash
curl --noproxy '*' -sS --max-time 3 http://127.0.0.1:8799/health
curl --noproxy '*' -sS --max-time 3 http://127.0.0.1:8799/v1/models
```

For a running service, the first response should look similar to this sample. The numbers are examples.

```json
{
  "status": "ok",
  "accounts": 1,
  "slots": 10,
  "in_flight": 0,
  "probed": 1,
  "skipped": 0,
  "model": "gpt-6.3-astra"
}
```

In the second response, look inside the `data` array for an `id` matching `model` in the first response. For example, both fields might contain `gpt-6.3-astra`.

- **Both responses arrived and the names match.** Continue to [Connect ZCode](#connect-zcode). You only need one relay instance.
- **`Connection refused`.** Nothing is accepting connections on port `8799`. Check the prerequisites below.
- **`401 Unauthorized`.** The relay requires authorization. The dashboard's built-in check sends no client key. Ask the relay administrator about the access settings.

### 8. If you already have a configured relay

Check which copy of the project you intend to use. In this version, `run.sh` in `pool` mode and the «Пересобрать пул» (Restart pool) button expect an existing database at `data/client.sqlite3`. They use a separate HTTP proxy at `127.0.0.1:7890`. A fresh copy contains no proxy, live database, or credentials. You can leave port `7890` out of your browser setup.

If you received only the source files, ask the administrator for access to a configured relay. An empty file named `client.sqlite3` lacks the tables and records the service expects. Copying `.env.example` also leaves the database uninitialized.

To read the relay's configuration help without starting the service, run this command from the project root.

```bash
./venv/bin/python -B pool/xingchi_pool.py --help
```

When your configured relay starts, wait for `Слушаю http://127.0.0.1:8799 (health: /health)` (Listening) and repeat step 7. The dashboard updates automatically. Successful `/health` and `/v1/models` checks confirm that the local API responds. Testing generation requires a separate request from your client.

## Connect ZCode

### 9. Fill in the provider settings

1. Click **Скопировать URL** (Copy URL) in the dashboard. If the address is highlighted but the clipboard is unchanged, press `Ctrl+C` in the browser.
2. Open the providers section in ZCode settings. Create a connection or edit your existing Xingchi connection.
3. Fill in the fields below and save. Menu labels may vary by ZCode version.

| Field | Value |
| --- | --- |
| Name | For example, `Xingchi Pool` |
| Protocol | `OpenAI Responses` |
| Base URL | `http://127.0.0.1:8799/v1` |
| Model | The exact `id` from step 7. The standard dashboard configuration uses `gpt-6.3-astra` |
| API Key | Use the client key if the administrator configured one. For a relay with authentication disabled, leave this blank. If your client requires a nonempty field in that mode, use `local-placeholder` |

ZCode appends `/responses` to the base address. A correctly routed request appears in the log as `POST /v1/responses`. If you see `POST /responses`, the Base URL is missing `/v1`. If you see `/v1/responses/responses`, remove the extra `/responses` from the Base URL.

### 10. Check the reply in the client

Choose the saved provider and model in a new chat. Send a short message without personal data, such as “Reply with the word OK.” This step contacts the external service and may use quota. Wait for the complete reply in the chat. With streaming, `HTTP 200` can arrive before the reply is complete.

## Controls and logs

### Read the status cards

| Card | What it shows |
| --- | --- |
| Подключение (Connection) | Client address, model, and the latest local catalog check |
| Пул (Pool) | The loaded pool, its calculated slot count, and active requests in `in_flight` |
| Аккаунтов в базе (Database accounts) | Row count in this copy's SQLite database. «Сегодня» (Today) uses the UTC date in `state_json.ts` |
| Склейка истории (History merging) | How the local process handles conversation history. A dash means the dashboard cannot determine the settings |
| Процессы (Processes) | The Linux process ID, or PID, when the dashboard recognizes a process belonging to this copy |

**Why does the dashboard show `pool: стоп` (stopped) while the relay responds?** Two dashboard copies can reach the same port `8799`. Each reads its own database and logs. To identify a PID, the dashboard also checks the process owner, interpreter, script path, database path, and port. Check `/health` and the path printed by `pwd` first.

**Can I select 10 workers?** This version allows 1 or 2 concurrent registration tasks. The quantity field sets the total size of the job. `slots=10` refers to relay requests. For example, `in_flight=3` means that the relay is processing three requests right now.

### Understand what each button does

| Button | Effect |
| --- | --- |
| Скопировать URL (Copy URL) | Copies the Base URL or selects it for manual copying |
| лог авторега / лог пула (Registration log / Pool log) | Switches the text shown at the bottom of the page |
| Авторег (Registration) | Requests a separate registration process. A duplicate launch while a job is active returns `409` |
| Ingest → пул (Import into pool) | Writes local data to SQLite. When the importer reports «занесено» (records written), the dashboard queues a relay restart |
| Пересобрать пул (Restart pool) | Stops the recognized relay and attempts to start it again. Active requests may be interrupted |
| Остановить авторег и пул (Stop registration and pool) | Requests that both processes stop. The dashboard stays open |

«Команда принята» (Command accepted) and status `202` mean the command is in the queue. Wait for the result below the buttons. For the relay, also check `/health`. An import already in progress can finish and queue another restart even after you press Stop. Wait for the import to finish before stopping the services.

### Find more details

Click **лог пула** (Pool log) or **лог авторега** (Registration log). The dashboard displays up to 60 lines from the last 64 KiB of the selected file. If you started a component manually, its messages may appear in the terminal where you launched it.

The browser refreshes the displayed data every 2 seconds. The dashboard server reads the database and logs every second. It checks `/health` every 3 seconds and the catalog about every 30 seconds after success or every 3 seconds after an error. A PID or model change triggers a new catalog check.

<details>
<summary>Read the same information without a browser</summary>

These commands read dashboard state. Output may include personal information and local file paths.

```bash
curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:8795/api/state | python3.12 -m json.tool
curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:8795/api/proxy | python3.12 -m json.tool
```

| Route | Response |
| --- | --- |
| `GET /api/state` | `pool` for the relay, `db` for the local database, `procs` for PIDs, `pending` for commands in progress, and `results` for recent results |
| `GET /api/proxy` | Port, PID, history settings, and check time. This route makes no external IP lookup |
| `GET /api/log?name=pool` | The pool log in the `log` field |
| `GET /api/log?name=autoreg` | The registration log, also returned when `name` is omitted |

</details>

## Stop and restart

**To close the page**, close its tab. The dashboard keeps running in the terminal. Open the [dashboard](http://127.0.0.1:8795/) again whenever you need it.

**To stop only the dashboard**, press `Ctrl+C` in the first terminal. Processes started in separate sessions may continue running. The dashboard stores the queue and command results in memory. The database and log files stay on disk.

**To stop everything managed by this copy**, wait for imports and active requests to finish. Click «Остановить авторег и пул» (Stop registration and pool), wait for the result, then press `Ctrl+C` in the dashboard terminal. A relay launched from another copy remains under that copy's control.

**Next time**, open a terminal in the project root and run `./venv/bin/python -B webui.py`. You can reuse the same project folder and `venv`.

### Update a Git checkout

Stop the services managed by this copy first. Back up your private settings and data outside the repository. Check the working tree.

```bash
git status --short --branch
```

If you're on `main`, it tracks `origin/main`, and there are no changes below the branch line, get the update.

```bash
git pull --ff-only
```

If you have local edits or a conflict, save your work separately before updating. For a ZIP installation, extract the new version into a separate folder and repeat the installation steps. After the update, restart the dashboard to load the new code.

## Troubleshooting

Start with the first step that failed. If the page won't open, check the dashboard terminal. If the page loads but your client gets no reply, check `/health` and the model catalog.

| Symptom | What to do |
| --- | --- |
| `python3.12: command not found` | Install Python 3.12 and repeat step 1 |
| `ensurepip is not available` | Install the `venv` package for your Python version. On Ubuntu 24.04, this is `python3.12-venv`. Repeat step 4 |
| `./venv/bin/python: No such file or directory` | Check `pwd` and `ls -l webui.py`. If the folder is correct, revisit step 4 |
| `Permission denied` for `run.sh` | A ZIP extraction may have lost the executable bit. Check `ls -l run.sh`. To open the dashboard, use the command in step 5 |
| `Address already in use` | Open the existing dashboard or choose `--port 8805`. Check the address printed in the terminal |
| `Файл базы не найден` (Database file missing) | The relay expects a prepared database. You can still start the dashboard at step 5 |
| Database size shows `0` or `–` | A missing file or an empty table gives `0`. After the first refresh, `–` can indicate a SQLite error. Check the file path and permissions |
| `GET /v1` or `GET /models` returns `404` | This version serves the catalog at `GET /v1/models`. Use `GET /health` to check service status |
| `GET /v1/chat/completions` returns `400` | The browser address bar sends `GET`. Open the [catalog](http://127.0.0.1:8799/v1/models) for a browser check |
| `Модель из /health отсутствует в /v1/models` (Model missing from catalog) | Compare `model` and `data[].id` in step 7. Allow time for a refresh after restarting |
| Dashboard returns `400`, `403`, or `409` | Check the form values, the address you opened, or commands already in progress, respectively |
| Relay returns `429` or `503` | Wait for capacity or service availability to recover. Follow `Retry-After` when present |
| `502` with Claude Messages | This version has a known `UnboundLocalError` in `_forward_claude()` when merging is enabled with a separate upstream. The catalog check doesn't exercise that path |

## Private data

The dashboard has no separate password prompt. Use it on a trusted computer and keep access local. Before sharing screenshots or logs, remove tokens, email addresses, passwords, request content, and personal paths. The dashboard only masks some strings beginning with `sk-`.

| Files on disk | How to handle them |
| --- | --- |
| [autoreg/.env.example](autoreg/.env.example) | Public template with the reserved domain `example.invalid` and empty private fields |
| `autoreg/.env`, `autoreg/keys.txt`, `autoreg/accounts.jsonl*` | Private settings and data. Keep them out of Git and bug reports |
| `data/client.sqlite3*`, `data/*.log`, `autoreg/fail_*.png` | Live database, logs, and screenshots. Store backups in a secure location outside the project |
| `venv/`, `.venv/`, `__pycache__/` | Local environment and Python cache. Recreate the environment for a new copy |

[.gitignore](.gitignore) helps exclude new local files. It cannot remove data from existing commits. If a secret reaches a public repository, revoke it and issue a replacement first.

## Project files

| File | Purpose |
| --- | --- |
| [webui.py](webui.py) | Dashboard server, HTML, CSS, JavaScript, status checks, and command queue |
| [run.sh](run.sh) | Shell wrapper for individual components |
| [pool/xingchi_pool.py](pool/xingchi_pool.py) | HTTP relay and local model catalog |
| [pool/xingchi_chat_bridge.py](pool/xingchi_chat_bridge.py) | Chat Completions and Responses conversion, including streaming replies |
| [pool/xingchi_history_merge.py](pool/xingchi_history_merge.py) | Conversation history processing |
| [pool/xingchi_tor.py](pool/xingchi_tor.py) | Relay network settings |
| [ingest_keys.py](ingest_keys.py) | Import of local records into SQLite |
| [autoreg/autoreg.py](autoreg/autoreg.py) | Separate registration module |

<details>
<summary>For developers — check a copy before committing</summary>

Run these commands from the Git project root. They check syntax without starting services. The last commands show tracked files and staged changes.

```bash
python3.12 -I -B - <<'PY'
from pathlib import Path
from subprocess import check_output

paths = check_output(['git', 'ls-files', '-z', '--', '*.py']).decode().split('\0')
for name in filter(None, paths):
    compile(Path(name).read_bytes(), name, 'exec')
    print('OK', name)
PY
bash -n run.sh
git ls-files
git diff --cached --check
git diff --cached
```

</details>
