# Xingchi Pool

[Русский](README.md) · **English**

Compare language models and connect your apps to multiple providers through one local API. The scanner measures how long you wait for the first text and how fast the rest arrives. The pool gives your apps a shared model catalog and tracks token usage.

| What you want to do | Where to start | What happens to your key |
| --- | --- | --- |
| Try a provider once | [Scanner → Direct](#test-a-provider-directly) | The dashboard uses one key in memory without saving it to the database |
| Connect a provider to your apps | [Providers](#import-a-provider) | The dashboard stores your keys in a local SQLite database |
| Test the route your app uses | [Scanner → Through the pool](#test-through-the-pool) | The pool selects a key for the requested model |

## Quick start

Use Linux, Git and Python 3.12 with `venv`. The dashboard, scanner and pool use the Python standard library. You can skip `requirements.txt` for these features.

```bash
git clone https://github.com/unhappy7/xingchi-autoreg-p-w.git
cd xingchi-autoreg-p-w
python3.12 -m venv venv
./venv/bin/python -B webui.py
```

Open **[http://127.0.0.1:8795/](http://127.0.0.1:8795/)**. The interface is in Russian. **Пул выключен** means the pool is off, which is normal on first launch. You can go straight to the [scanner](http://127.0.0.1:8795/#scanner). Direct tests work without a Xingchi account, an existing database or a proxy.

If you already have a checkout with `venv`, run just the last command. The dashboard looks for `venv/bin/python` when it starts the pool. Running `./run.sh` without arguments starts the pool separately.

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

Open [http://127.0.0.1:8796/](http://127.0.0.1:8796/). Replace `8795` with `8796` in the dashboard links below. The pool still uses port `8799`.

</details>

![Xingchi Pool dashboard showing pool status, concurrent requests and token usage with sample data](docs/dashboard.png)

## Test a provider directly

Your provider may charge for each generation. Start with one model, one API and one repetition.

1. Open [Сканер](http://127.0.0.1:8795/#scanner) (Scanner) and select **Напрямую** (Direct).
2. Enter the provider’s **Base URL** and one **API Key** without the `Bearer` prefix. Leave `/models` and generation endpoints out of the URL.
3. Check **Протокол API** (API protocol) and click **Загрузить модели** (Load models). Confirm sending the key if prompted.
4. Select the models to test. For an OpenAI-compatible provider, choose **Chat**, **Responses** or **Оба API** (Both APIs).
5. Set the repetition count, check the number of requests and click **Запустить проверку** (Start test).

| Protocol | Example Base URL | What the scanner tests |
| --- | --- | --- |
| OpenAI-compatible | `https://api.example.com/v1` | Chat Completions, Responses or both |
| Anthropic Messages | `https://api.anthropic.com/v1` | Messages |
| Gemini | `https://generativelanguage.googleapis.com/v1beta` | `streamGenerateContent` |

Replace `api.example.com` with your provider’s host. **Авто по URL** (Detect from URL) recognizes the official Anthropic and Gemini hosts. For a custom gateway, choose the protocol explicitly. If it serves Claude or Gemini models through an OpenAI-compatible API, select **OpenAI-совместимый**.

If you omit the path, the dashboard adds `/v1` or `/v1beta` for native Gemini. Use HTTPS. The dashboard accepts plain HTTP for `localhost`, `127.0.0.1`, `[::1]` and public IPv4 addresses with an explicit port. HTTP sends the key and request without encryption.

The dashboard connects directly to the provider without using the pool’s proxy or following redirects. It checks the selected IDs against the catalog again before starting. Once the test starts, the dashboard clears the URL and key fields. Neither value goes into SQLite or the JSON report.

## Import a provider

The pool can use your own OpenAI-compatible APIs, Xingchi or both. For native Anthropic Messages and Gemini tests, use the direct scanner.

> [!IMPORTANT]
> The dashboard saves imported keys **in plain text** in `data/client.sqlite3` (table `provider_keys`, file mode `0600`). Automatic catalog lookup during import and requests from a dashboard-managed pool use the HTTP proxy at `http://127.0.0.1:7890`. See `PROXY` in [webui.py](webui.py).

1. Open [Провайдеры](http://127.0.0.1:8795/#providers) (Providers) or click **Добавить провайдера** (Add provider) on the overview page.
2. Enter your provider’s **Base URL**, such as `https://api.example.com/v1`.
3. Leave **ID моделей** (Model IDs) blank to fetch `GET {Base URL}/models` with the first key. To skip this network request, enter the IDs separated by commas or newlines.
4. Paste your **API-ключи** (API keys) one per line or click **Выбрать TXT** (Choose TXT). Each import accepts up to 1,000 keys and a total request size of 5 MiB.
5. Click **Сохранить ключи** (Save keys) and check **В базе** (In the database). After all imports, click **Включить пул** (Start pool) or **Перезагрузить пул** (Restart pool) once. Restarting interrupts active requests.

All new keys in a batch get the same model list. If their permissions differ, import them in separate batches. Importing the same key for the same Base URL twice does not create a duplicate. Enter model IDs explicitly to replace the list for an existing key.

## Connect a client

On [Обзор](http://127.0.0.1:8795/#overview) (Overview), copy the Base URL. Click a model under **Модели пула** (Pool models) to copy its ID. Use these values in ZCode or another OpenAI-compatible client.

| Client setting | Value |
| --- | --- |
| Base URL | `http://127.0.0.1:8799/v1` |
| Protocol | Chat Completions or Responses, depending on what the provider supports |
| Model | The exact, case-sensitive ID from the pool catalog |
| API Key | The pool’s client key if `--client-key` is set. Otherwise leave it blank or enter `local-placeholder` if the client requires a value |

The client does not need the provider key. It appends `/responses` or `/chat/completions` to the Base URL itself.

With the default settings, you can check the pool and its local catalog without generating text:

```bash
curl -fsS http://127.0.0.1:8799/health
curl -fsS http://127.0.0.1:8799/v1/models
```

If several providers offer the same ID, any of them may receive the request. To compare specific providers, test them directly. See the [pool guide](pool/README-pool.md) (in Russian) for routing details and client examples.

## Test through the pool

Open [Сканер](http://127.0.0.1:8795/#scanner), select **Через пул** (Through the pool), choose models from the running pool and start a test. You do not need to reenter a key. The measurements include time spent waiting in the pool. Successful requests count toward pool usage.

In either mode, the scanner sends one request at a time. Choose 1 to 20 repetitions per model and API. For example, 3 models × 2 APIs × 5 repetitions means 30 requests. A run allows up to 500 generations, with a 90-second deadline and a 2 MiB response limit for each.

Closing the browser tab does not stop a run. Reopen the scanner to check progress or click **Остановить проверку** (Stop test). Click **Скачать JSON** (Download JSON) to keep a copy. The dashboard holds only the latest report in memory until you start another run or restart the dashboard.

## Read the results

The scanner asks each model to print 20 consecutive integers separated by spaces, starting at a random number. **Ответы** (`ok`) counts completed generations with nonempty text. **Верно** (`verified`) counts exact matches to the requested sequence. Both counts use all attempts as the denominator.

![Report comparing latency, generation speed and correct answers across three sample models](docs/scan-report.png)

In this example, `demo-balanced` starts responding first. `demo-quick` produces the rest faster but gets one answer wrong. Both screenshots use simulated data. Expand a model row to inspect individual requests.

| Metric | What it measures |
| --- | --- |
| Headers / first byte | Time from request start to the HTTP headers and to the first byte of the response body |
| TTFS / TTFT | Time to the first SSE event and to the first visible text. Role metadata and separate reasoning fields do not count as visible text |
| Last text / total time | Time to the last text fragment and to the end of the response |
| TPS / TPOT | Estimated tokens per second and milliseconds per token between the first and last text fragments |
| Max gap | Longest pause between visible text fragments |

The scanner reports the median and p95 for each metric using successful responses where that metric was available. With fewer than 20 measurements, p95 equals the maximum. A dash means there is no measurement. A plain JSON response has no streaming timestamps. TPS and TPOT require output token counts and multiple text fragments received at different times.

## Usage and local files

In **Обзор**, select **Сегодня** (Today) or **Всё время** (All time) to see token totals and average speeds for pool requests. Direct tests appear only in the scanner report. If the provider omits `usage`, the dashboard counts those responses separately and leaves their tokens out of the totals.

| Path | Contents |
| --- | --- |
| `data/client.sqlite3` | Xingchi accounts, imported keys and models |
| `data/usage.sqlite3` | Daily token and model speed statistics |
| `data/pool.log` | Pool log, also available under [Журналы](http://127.0.0.1:8795/#logs) (Logs) |

Keep the dashboard and pool local. Keep `data/`, key files and database backups private. Exported reports include model IDs and request timestamps.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| The scanner cannot load models | Check the protocol, base path and catalog access. Direct tests require a working `/models` endpoint |
| Direct tests work but catalog import fails | Check the proxy at `127.0.0.1:7890`. Entering IDs manually skips catalog lookup, but the pool still needs its proxy |
| A provider is in the database but its models are missing | Restart the pool and check `GET /v1/models` |
| The client gets `404` | Check port `8799`, a single `/v1` in the URL, the exact ID and support for the selected API |
| A separately started pool uses `--client-key` | The dashboard connects without a client key, so its checks may return `401` |

To stop the pool, open [Действия](http://127.0.0.1:8795/#actions) (Actions). If both processes are running, the shared stop button also stops automatic registration. Press `Ctrl+C` in the terminal to stop the dashboard. Before updating, download any report you need, stop the processes and run `git pull --ff-only` in a clean checkout. Then start `webui.py` again.

## Tests

From the project root:

```bash
./venv/bin/python -B -m unittest discover -q
```

The tests use temporary databases and local mock APIs. They require no live keys or paid requests.
