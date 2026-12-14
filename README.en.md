# Xingchi Pool

[Русский](README.md) · **English**

A local dashboard, key pool and account registration tool for Xingchi and any OpenAI-compatible API. One address, `http://127.0.0.1:8799/v1`, serves everything: clients such as ZCode or OpenCode see a shared model catalog, and the pool picks a key, tracks token usage and compacts long history.

| What you want to do | Where to start | What happens to your key |
| --- | --- | --- |
| Try a provider once | [Scanner → Direct](#test-a-provider-directly) | The dashboard uses one key in memory without saving it to the database |
| Connect a provider to your apps | [Providers](#import-a-provider) | The dashboard stores your keys in a local SQLite database |
| Test the route your app uses | [Scanner → Through the pool](#test-through-the-pool) | The pool selects a key for the requested model |

## Quick start

Use Linux, Git and Python 3.12 with `venv`. The dashboard, scanner and pool use the Python standard library.

```bash
git clone https://github.com/unhappy7/xingchi-autoreg-p-w.git
cd xingchi-autoreg-p-w
python3.12 -m venv venv
./venv/bin/python -B webui.py
```

Open **[http://127.0.0.1:8795/](http://127.0.0.1:8795/)**. The interface is in Russian. **Пул выключен** means the pool is off, which is normal on first launch. You can go straight to the [scanner](http://127.0.0.1:8795/#scanner). Direct tests need no Xingchi account, database or proxy.

If you already have a checkout with `venv`, run just the last command. The dashboard looks for `venv/bin/python` to start the pool and the registration tool. Running `./run.sh` without arguments starts the pool separately.

<details>
<summary>Install prerequisites on Ubuntu 24.04 or change the dashboard port</summary>

```bash
sudo apt update
sudo apt install python3.12 python3.12-venv git curl
```

If port `8795` is busy, start the dashboard on a free port:

```bash
./venv/bin/python -B webui.py --port 8796
```

Open [http://127.0.0.1:8796/](http://127.0.0.1:8796/) and replace `8795` with `8796` in the links below. The pool port stays `8799`.

</details>

![Xingchi Pool overview: pool state, load and token usage on demo data](docs/dashboard.png)

## How the project fits together

Three parts work together but start separately:

| Component | File | Port | Purpose |
| --- | --- | --- | --- |
| Dashboard | `webui.py` | `8795` | Controls the pool and registration, model scanner, usage stats, logs |
| Pool | `pool/xingchi_pool.py` | `8799` | OpenAI-compatible relay: model catalog, key selection, history compaction |
| Autoreg | `autoreg/autoreg.py` | — | Registers Xingchi accounts in a Camoufox browser and issues API keys |

Data flow: autoreg writes accounts to `autoreg/accounts.jsonl` → `ingest_keys.py` moves them into `data/client.sqlite3` → the pool reads the database and serves clients. The dashboard starts and stops these processes but works on its own without them.

## Installation

### 1. Dependencies

The dashboard, scanner and pool run on the standard library. Only the registration tool needs extra packages:

```bash
./venv/bin/pip install -r requirements.txt
```

`requirements.txt` lists `camoufox` and `requests`. Camoufox downloads its own browser once:

```bash
./venv/bin/python -m camoufox fetch
```

`./venv/bin/python -m camoufox active` prints the installed version, `list` shows the available ones.

### 2. Registration settings

```bash
cp autoreg/.env.example autoreg/.env
```

Fill in `autoreg/.env`:

| Variable | Default | Purpose |
| --- | --- | --- |
| `PROXY` | `http://127.0.0.1:7890` | HTTP proxy for the browser. `none` for a direct connection |
| `COUNT` | `1` | How many accounts to register |
| `CONC` | `2` | Parallel tasks, 1 to 2 |
| `DOMAIN` | `gmail.com` | Account email domain |
| `GROUP` | `3` | Key group ID on Xingchi (`GPT公益`) |
| `HEADLESS` | `1` | Run the browser without a window |
| `AFF_CODE` | referral code | Inserted into `/register?aff=...` |
| `PASSWORD` | empty | Fixed password. Empty means random |

A proxy is needed if Xingchi is not reachable directly from your network. In `run.sh` mode the pool also expects an HTTP proxy on `127.0.0.1:7890` (the address is set in `webui.py`). SOCKS is not supported.

### 3. Verify the installation

```bash
./venv/bin/python -B -m unittest discover -q
```

The tests use temporary databases and local API mocks. No real keys or paid requests are needed.

## Account registration

The registration tool opens the signup page in Camoufox, solves Turnstile, creates the account, checks in and issues an API key. Each account is appended to `autoreg/accounts.jsonl`, full keys go to `autoreg/keys.txt`, and screenshots of failed attempts are saved as `autoreg/fail_*.png`.

From the dashboard: the **Действия** tab → **Авторег**. The dashboard passes the count, concurrency, pauses and proxy; other settings come from `.env`.

Run it manually:

```bash
cd autoreg
../venv/bin/python -I autoreg.py --count 2 --conc 1 --headless
```

| Option | Purpose |
| --- | --- |
| `--count N` | Number of accounts |
| `--conc N` | Parallel tasks (1–2) |
| `--proxy URL` | Browser proxy |
| `--headless` | No browser window |
| `--domain D` | Email domain |
| `--group ID` | Key group ID |
| `--aff CODE` | Referral code |
| `--password P` | Fixed password |
| `--ts-wait N` | Seconds to wait for Turnstile (default 90) |
| `--pause-min` / `--pause-max` | Pause between accounts, seconds |

After a run, move the accounts into the pool:

```bash
./venv/bin/python -I ingest_keys.py
```

`ingest_keys.py` is idempotent: a repeated run updates records by email and adds new ones. `--src path.jsonl` reads another file. By default it reads `autoreg/accounts.jsonl` and `autoreg/accounts.jsonl.imported`.

## Import a provider

The pool works with your OpenAI-compatible APIs, with Xingchi, or both. For native Anthropic Messages and Gemini use the direct scanner.

> [!IMPORTANT]
> On import the dashboard stores keys **unencrypted** in `data/client.sqlite3` (table `provider_keys`, file mode `0600`). Automatic catalog loading and a pool started from the dashboard need the HTTP proxy `http://127.0.0.1:7890`.

1. Open [Providers](http://127.0.0.1:8795/#providers) or press **Добавить провайдера** on the **Обзор** tab.
2. Enter the provider **Base URL**, for example `https://api.example.com/v1`.
3. Leave **ID моделей** empty to fetch the catalog via `GET /models` with the first key. If you know the IDs, list them separated by commas or newlines and no network request is made on import.
4. Paste **API-ключи**, one per line, or press **Выбрать TXT**. One upload allows up to 1,000 keys and 5 MiB.
5. Press **Сохранить ключи** and check the **В базе** summary. After all imports press **Включить пул** or **Перезагрузить пул** once. A reload interrupts in-flight requests.

All keys in one batch get the same model list. If access differs, import separate batches. Re-importing the same key with the same Base URL creates no duplicate. To replace the model list, specify IDs explicitly.

## Connect a client

On the [Overview](http://127.0.0.1:8795/#overview) copy the Base URL and click the model you need in **Модели пула**. Use these values in ZCode, OpenCode or any OpenAI-compatible client.

| Client field | Value |
| --- | --- |
| Base URL | `http://127.0.0.1:8799/v1` |
| Protocol | Chat Completions or Responses, depending on provider support |
| Model | Exact ID from the catalog, case-sensitive |
| API Key | The pool client key if `--client-key` is set. Otherwise leave it empty, or use `local-placeholder` if the field is required |

The client never needs a provider key. Do not append `/responses` or `/chat/completions` to the Base URL: the client adds the path itself.

Check the pool and the local catalog without a generation:

```bash
curl -fsS http://127.0.0.1:8799/health
curl -fsS http://127.0.0.1:8799/v1/models
```

If several providers expose the same ID, a request may go to any of them. To compare specific providers, test them directly. Routing details and client examples are in the [pool guide](pool/README-pool.md).

## Test a provider directly

A provider may bill tokens for every generation. For the first test, pick one model, one API and one repeat.

1. Open the [Scanner](http://127.0.0.1:8795/#scanner) and choose **Напрямую**.
2. Enter the provider **Base URL** and one **API Key** without the `Bearer` prefix. Use the base address without `/models` or a generation path.
3. Check the **API protocol** and press **Загрузить модели**. Confirm the key upload if the dashboard asks.
4. Select models. For an OpenAI-compatible API choose **Chat**, **Responses** or **Both**.
5. Set the repeat count, check the request total and press **Запустить проверку**.

| Protocol | Example Base URL | What the scanner tests |
| --- | --- | --- |
| OpenAI-compatible | `https://api.example.com/v1` | Chat Completions and/or Responses |
| Anthropic Messages | `https://api.anthropic.com/v1` | Messages |
| Gemini | `https://generativelanguage.googleapis.com/v1beta` | `streamGenerateContent` |

Replace `api.example.com` with your own service. **Авто по URL** detects the official Anthropic and Gemini addresses. For your own gateway choose the protocol manually.

With an empty path the dashboard adds `/v1`, or `/v1beta` for native Gemini. Prefer HTTPS. HTTP is allowed for `localhost`, `127.0.0.1`, `[::1]` and a public IPv4 with an explicit port. Over HTTP the key and request travel unencrypted.

The dashboard talks to the provider directly, without the pool proxy or redirects. After start, the address and key fields are cleared; neither value reaches SQLite or the JSON report.

## Test through the pool

In the [Scanner](http://127.0.0.1:8795/#scanner) choose **Через пул**, select models from a running pool and start a series. No key is needed again. Timing includes waiting in the pool, and successful requests count toward its statistics.

In both modes the scanner sends requests one at a time. Each model-and-API pair allows 1 to 20 repeats. For example, 3 models × 2 APIs × 5 repeats is 30 requests. A series is capped at 500 generations, 90 seconds each and 2 MiB per response.

Closing the tab does not stop a series. Return to the scanner to watch progress or press **Остановить проверку**. **Скачать JSON** saves the results. A new series or a dashboard restart replaces the last report in memory.

## Reading the results

The scanner asks the model to print 20 consecutive integers from a random start, separated by spaces. **Ответы** (`ok`) counts generations that finished with non-empty text. **Верно** (`verified`) counts how often the model exactly followed the task. Both are counted over all attempts.

![Comparison of three demo models by latency, speed and accuracy](docs/scan-report.png)

In this example `demo-balanced` starts answering earlier, while `demo-quick` produces continuation faster but is wrong once. Both screenshots use demo numbers. Expand a model row to inspect each request.

| Metric | What it shows |
| --- | --- |
| Headers / first byte | Time from request start to HTTP headers and to the first byte of the response body |
| TTFS / TTFT | Time to the first SSE event and to the first visible text. Reasoning roles and fields are not counted as text |
| Last text / total time | When the last text fragment arrived and when the response finished |
| TPS / TPOT | Estimated tokens per second and milliseconds per token between the first and last text fragments |
| Max gap | The longest interval between visible text fragments |

The scanner shows the median and p95 over successful responses with a measurement. With fewer than 20 samples p95 equals the maximum. A dash means no data. TPS and TPOT need output-token data and several fragments received at different times.

## Usage stats and local data

On the **Overview** choose **Сегодня** or **Всё время** to see tokens and average speed for pool requests. Direct tests stay only in the scanner report. If a provider returned no `usage`, the dashboard reports those responses separately and does not add their tokens to the total.

| Path | Contents |
| --- | --- |
| `data/client.sqlite3` | Xingchi accounts, imported keys and models |
| `data/usage.sqlite3` | Daily usage and model speed statistics |
| `data/pool.log` | Pool log, available on the [Logs](http://127.0.0.1:8795/#logs) tab |
| `autoreg/accounts.jsonl`, `autoreg/keys.txt` | Accounts and keys issued by registration |

Keep the dashboard and pool local. Do not publish `data/`, key files or database backups.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| The scanner cannot load models | Check the protocol, base path and catalog access. A direct test needs a working `/models` |
| Direct tests work but catalog import fails | Check the proxy on `127.0.0.1:7890`. Entering IDs manually skips the catalog request, but the pool still needs the proxy |
| The provider is in the database but models are missing | Reload the pool and check `GET /v1/models` |
| The client gets `404` | Check port `8799`, a single `/v1` in the address, the exact ID and API support |
| The pool runs separately with `--client-key` | The dashboard calls the pool without a client key, so dashboard checks may return `401` |
| `Missing auth credential: apiKey` in a client | The client provider needs a non-empty `apiKey`. For a local pool a placeholder such as `local-placeholder` works |
| Xingchi answers `client_not_allowed` | Upstream requires official client headers (`codex_cli_rs`, `Originator`). The pool forwards them from the client; make sure the client sends them |
| `USER_INACTIVE` or `INSUFFICIENT_BALANCE` | The provider account or key is no longer paid. Remove it from the pool and import a working one |
| Registration fails with `no turnstile token` | Raise `--ts-wait`, check the proxy and the `fail_*.png` screenshot |

To stop the pool open [Actions](http://127.0.0.1:8795/#actions). If both processes run, the shared button stops registration too. `Ctrl+C` in the terminal ends the dashboard itself.

## Updating

```bash
git status --short --branch
git pull --ff-only
```

Save your report and stop the processes first, then restart `webui.py`.

## Tests

From the project root:

```bash
./venv/bin/python -B -m unittest discover -q
```

## License and responsibility

The project uses only your own accounts and API keys. Follow your provider's terms of service and the laws of your country when registering accounts and automating them.
