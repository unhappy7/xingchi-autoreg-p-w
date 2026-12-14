"""Generation checks through the local relay or directly. Never publish raw responses."""

import http.client
import json
import math
import re
import secrets
import socket
import threading
from contextlib import closing, contextmanager, suppress
from statistics import median
from time import perf_counter
from urllib.parse import clear_cache, urlencode, urlsplit

from .provider_store import normalize_base_url


TIMEOUT = 90
MAX_BODY = 2 * 1024 * 1024
MAX_CATALOG_PAGES = 20
PATHS = {'chat': '/chat/completions', 'responses': '/responses'}
METRICS = ('headers_ms', 'first_byte_ms', 'ttfs_ms', 'ttft_ms', 'last_text_ms',
           'total_ms', 'tpot_ms', 'tps', 'max_gap_ms')


class ProbeError(Exception):
    """Only fixed, safe diagnostics may reach the dashboard."""


class DirectTarget:
    """In-memory configuration for a single provider."""

    __slots__ = ('_url', '_key', 'protocol')

    def __init__(self, base_url: str, api_key: str, protocol: str = 'openai'):
        if protocol not in ('openai', 'anthropic', 'gemini'):
            raise ProbeError('Неизвестный протокол API')
        self.protocol = protocol
        if (not isinstance(api_key, str) or not 1 <= len(api_key) <= 4096
                or not re.fullmatch(r'[a-zA-Z0-9._~+/-]+=*', api_key)):
            raise ProbeError('Некорректный ключ API')
        try:
            if not isinstance(base_url, str) or len(base_url) > 4096:
                raise ValueError
            self._url = urlsplit(normalize_base_url(base_url))
            if protocol == 'gemini' and not urlsplit(base_url.strip(' ')).path.rstrip('/'):
                self._url = self._url._replace(path='/v1beta')
        except ValueError:
            raise ProbeError('Некорректный адрес API') from None
        finally:
            # Даже отклонённый URL не должен оставаться в кэше urlsplit.
            clear_cache()
        self._key = api_key

    def _valid_model(self, name):
        return (isinstance(name, str) and 1 <= len(name) <= 256
                and name.isprintable() and not any(c.isspace() for c in name)
                and '//' not in name and '%' not in name
                and (self.protocol == 'openai' or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', name))
                and self._key.lower() not in name.lower())

    def _catalog_page(self, obj):
        gemini = self.protocol == 'gemini'
        data = obj.get('models' if gemini else 'data')
        if not isinstance(data, list):
            raise ProbeError('Некорректный каталог моделей')
        for item in data:
            if not isinstance(item, dict):
                continue
            name = item.get('name' if gemini else 'id')
            if gemini and isinstance(name, str):
                methods = item.get('supportedGenerationMethods')
                if methods is not None and (not isinstance(methods, list) or 'generateContent' not in methods):
                    continue
                name = name.removeprefix('models/')
            if self._valid_model(name):
                yield name

    def _next_page(self, obj):
        if self.protocol == 'anthropic' and obj.get('has_more'):
            param, cursor = 'after_id', obj.get('last_id')
        elif self.protocol == 'gemini' and obj.get('nextPageToken') not in (None, ''):
            param, cursor = 'pageToken', obj['nextPageToken']
        else:
            return None
        if (not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048
                or not cursor.isprintable() or self._key.lower() in cursor.lower()):
            raise ProbeError('Некорректное продолжение каталога моделей')
        return '/models?' + urlencode({param: cursor})

    def models(self) -> list[str]:
        deadline = perf_counter() + min(TIMEOUT, 15)
        try:
            names, seen = {}, set()
            path, remaining = '/models', MAX_BODY
            for _ in range(MAX_CATALOG_PAGES):
                if path in seen:
                    raise ProbeError('Повтор страницы каталога моделей')
                seen.add(path)
                with _request(self, path, threading.Event(), deadline) as response:
                    if response.status != 200:
                        raise ProbeError(f'Ошибка каталога моделей: HTTP {response.status}')
                    raw = b''.join(block for block, _ in _blocks(response, {}, perf_counter, remaining))
                remaining -= len(raw)
                obj = _decode(raw)
                names.update(dict.fromkeys(self._catalog_page(obj)))
                path = self._next_page(obj)
                if perf_counter() >= deadline:
                    raise TimeoutError
                if path is None:
                    return list(names)
            raise ProbeError('Слишком много страниц каталога моделей')
        except ProbeError:
            raise
        except TimeoutError:
            raise ProbeError('Таймаут запроса каталога моделей') from None
        except Exception:
            raise ProbeError('Не удалось получить каталог моделей') from None


@contextmanager
def _request(target, path, cancel, deadline, body=None):
    if cancel.is_set():
        raise ProbeError('Остановлено')
    headers = {'Accept': 'application/json'}
    if body is not None:
        headers.update({'Accept': 'text/event-stream', 'Content-Type': 'application/json'})
    if isinstance(target, DirectTarget):
        url = target._url
        cls = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
        connection = cls(url.hostname, url.port, timeout=min(10, deadline - perf_counter()))
        if target.protocol == 'anthropic':
            headers['x-api-key'] = target._key
            headers['anthropic-version'] = '2023-06-01'
        elif target.protocol == 'gemini':
            headers['x-goog-api-key'] = target._key
        else:
            headers['Authorization'] = 'Bearer ' + target._key
        path = url.path + path
    else:
        connection = http.client.HTTPConnection('127.0.0.1', target, timeout=min(1, TIMEOUT))
        path = '/v1' + path
    with closing(connection) as conn:
        conn.connect()
        left = deadline - perf_counter()
        if left <= 0:
            raise TimeoutError
        conn.sock.settimeout(left)
        with _interruptible(conn, cancel, deadline):
            if cancel.is_set():
                raise ProbeError('Остановлено')
            conn.request('GET' if body is None else 'POST', path, body, headers)
            with conn.getresponse() as response:
                yield response


@contextmanager
def _interruptible(conn, cancel, deadline):
    # HTTPConnection can release its socket to HTTPResponse on Connection: close.
    # Keep a duplicate for shutdown, including while blocked reading headers.
    done = threading.Event()
    # Duplicate the descriptor, not the TLS state (SSLSocket.dup is unsupported).
    sock = conn.sock
    with socket.fromfd(sock.fileno(), sock.family, sock.type, sock.proto) as guard:
        def interrupt():
            while not done.is_set():
                left = deadline - perf_counter()
                if cancel.is_set() or left <= 0:
                    with suppress(OSError):
                        guard.shutdown(socket.SHUT_RDWR)
                    return
                done.wait(min(0.05, left))

        worker = threading.Thread(target=interrupt, daemon=True)
        worker.start()
        try:
            yield
        finally:
            done.set()
            worker.join()


def _blocks(response, result, elapsed, limit=None):
    if limit is None:
        limit = MAX_BODY
    size = 0
    while block := response.read1(16384):
        at = elapsed()
        if not size:
            result['first_byte_ms'] = at
        size += len(block)
        if size > limit:
            raise ProbeError('Превышен допустимый размер ответа')
        yield block, at
    if response.length:
        raise ProbeError('Ответ оборвался до конца тела HTTP')


def _events(blocks):
    # A read can contain several events or only part of a UTF-8 character.
    # Timestamp the read, not the cost of decoding the preceding events.
    pending = bytearray()
    data, name = [], b''
    for block, at in blocks:
        lines = block.split(b'\n')
        pending.extend(lines[0])
        for rest in lines[1:]:
            line = bytes(pending).removesuffix(b'\r')
            pending = bytearray(rest)
            if not line:
                if data:
                    yield name, b'\n'.join(data), at
                data, name = [], b''
            elif line.startswith(b'data:'):
                data.append(line[5:].removeprefix(b' '))
            elif line.startswith(b'event:'):
                name = line[6:].strip()


def _usage(obj, result):
    usage = obj.get('usage')
    if not isinstance(usage, dict):
        return
    details = usage.get('output_tokens_details') or usage.get('completion_tokens_details')
    counts = {'input_tokens': usage.get('input_tokens', usage.get('prompt_tokens')),
              'output_tokens': usage.get('output_tokens', usage.get('completion_tokens')),
              'reasoning_tokens': details.get('reasoning_tokens') if isinstance(details, dict) else None}
    _counts(result, **counts)


def _counts(result, **counts):
    for name, count in counts.items():
        if type(count) is int and 0 <= count < 2 ** 53:
            result[name] = count


def _decode(raw):
    return _object(json.loads(raw))


def _object(obj):
    if not isinstance(obj, dict):
        raise ProbeError('Неожиданный формат ответа')
    if obj.get('error') or obj.get('type') in ('error', 'response.failed'):
        raise ProbeError('API вернул ошибку генерации')
    return obj


def _chat_text(obj, stream):
    choices = obj.get('choices')
    if choices == [] and stream:
        return ''  # usage-only event
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProbeError('Нет поля choices в ответе Chat')
    choice = choices[0]
    reason = choice.get('finish_reason')
    if reason == 'length':
        raise ProbeError('Достигнут лимит генерации')
    if reason not in ('stop', None):
        raise ProbeError('Генерация текста прервана')
    part = choice.get('delta' if stream else 'message') or {}
    if not isinstance(part, dict):
        raise ProbeError('Некорректное сообщение Chat')
    if part.get('refusal'):
        raise ProbeError('Модель отказалась отвечать')
    return part.get('content')


def _check_refusal(item):
    if not isinstance(item, dict):
        return
    if item.get('type') == 'refusal' or item.get('refusal'):
        raise ProbeError('Модель отказалась отвечать')
    if item.get('type') == 'message':
        for part in item.get('content') or []:
            _check_refusal(part)


def _response_text(obj):
    if not isinstance(obj, dict) or obj.get('error') or obj.get('status') not in (None, 'completed'):
        raise ProbeError('Генерация Responses не завершена')
    _check_refusal(obj)
    for item in obj.get('output') or []:
        _check_refusal(item)
    if isinstance(obj.get('output_text'), str):
        return obj['output_text']
    return ''.join(part['text'] for msg in obj.get('output', [])
                   if isinstance(msg, dict) and msg.get('type') == 'message'
                   for part in msg.get('content', []) if isinstance(part, dict)
                   and part.get('type') == 'output_text' and isinstance(part.get('text'), str))


def _anthropic_text(obj, kind, result):
    if kind == 'message_start':
        obj = _object(obj.get('message'))
    _usage(obj, result)
    delta = _object(obj.get('delta', {}))
    reason = delta.get('stop_reason') or obj.get('stop_reason')
    if reason == 'max_tokens':
        raise ProbeError('Достигнут лимит генерации')
    if reason not in (None, 'end_turn', 'stop_sequence'):
        raise ProbeError('Генерация текста прервана')
    if kind == 'content_block_delta':
        return delta.get('text') if delta.get('type') == 'text_delta' else ''
    content = [obj.get('content_block')] if kind == 'content_block_start' else obj.get('content', [])
    return ''.join(part['text'] for part in content if isinstance(part, dict)
                   and part.get('type') == 'text' and isinstance(part.get('text'), str))


def _gemini_text(obj, result):
    usage = _object(obj.get('usageMetadata', {}))
    _counts(result, input_tokens=usage.get('promptTokenCount'),
            output_tokens=usage.get('candidatesTokenCount'), reasoning_tokens=usage.get('thoughtsTokenCount'))
    if _object(obj.get('promptFeedback', {})).get('blockReason'):
        raise ProbeError('Запрос отклонён моделью')
    candidates = obj.get('candidates', [])
    if not isinstance(candidates, list):
        raise ProbeError('Некорректный ответ Gemini')
    if not candidates:
        return '', False
    candidate = _object(candidates[0])
    reason = candidate.get('finishReason')
    if reason == 'MAX_TOKENS':
        raise ProbeError('Достигнут лимит генерации')
    if reason not in (None, 'STOP', 'FINISH_REASON_UNSPECIFIED'):
        raise ProbeError('Генерация текста прервана')
    parts = _object(candidate.get('content', {})).get('parts', [])
    text = ''.join(part['text'] for part in parts if isinstance(part, dict)
                   and not part.get('thought') and isinstance(part.get('text'), str))
    return text, reason == 'STOP'


def _stream(blocks, api, result):
    parts = []
    emitted = set()
    finished = False
    for name, raw, at in _events(blocks):
        if result['ttfs_ms'] is None:
            result['ttfs_ms'] = at
        if name == b'error':
            raise ProbeError('Ошибка в потоке SSE')
        if raw.strip() == b'[DONE]':
            if api == 'chat':
                return ''.join(parts)
            break
        obj = _decode(raw)
        if api in PATHS:
            _usage(obj, result)
        if api == 'gemini':
            text, stop = _gemini_text(obj, result)
            finished |= stop  # A usage-only event may follow STOP.
        elif api == 'anthropic':
            kind = obj.get('type') or name.decode()
            text = _anthropic_text(obj, kind, result)
            if kind == 'message_stop':
                return ''.join(parts)
        elif api == 'chat':
            text = _chat_text(obj, True)
        else:
            kind = obj.get('type') or name.decode()
            if kind in ('response.refusal.delta', 'response.refusal.done'):
                raise ProbeError('Модель отказалась отвечать')
            _check_refusal(obj.get('item'))
            _check_refusal(obj.get('part'))
            if kind in ('response.failed', 'response.incomplete', 'response.cancelled'):
                raise ProbeError('Генерация Responses прервана')
            if kind == 'response.completed':
                response = obj.get('response')
                final = _response_text(response)
                _usage(response, result)
                return ''.join(parts) if parts else final
            if kind not in ('response.output_text.delta', 'response.output_text.done'):
                continue
            # A done event repeats the full text of just one content part.
            key = (obj.get('output_index', 0), obj.get('content_index', 0))
            if kind == 'response.output_text.done':
                if key in emitted:
                    continue
                text = obj.get('text')
            else:
                text = obj.get('delta')
            if isinstance(text, str) and text:
                emitted.add(key)
        if not isinstance(text, str) or not text:
            continue
        parts.append(text)
        if result['ttft_ms'] is None:
            if not text.strip():
                continue
            result['ttft_ms'] = at
        else:
            gap = at - result['last_text_ms']
            result['max_gap_ms'] = max(result['max_gap_ms'] or 0, gap)
        result['last_text_ms'] = at
        result['chunks'] += 1
    if finished:
        return ''.join(parts)
    raise ProbeError('Поток оборвался без завершения')


def _read(response, api, result, elapsed):
    result['headers_ms'] = elapsed()
    result['status'] = response.status
    if response.status != 200:
        raise ProbeError(f'HTTP {response.status}')
    blocks = _blocks(response, result, elapsed)
    result['stream'] = response.headers.get_content_type() == 'text/event-stream'
    if result['stream']:
        return _stream(blocks, api, result)
    raw = b''.join(block for block, _ in blocks)
    if api == 'gemini':
        data = json.loads(raw)
        if not isinstance(data, list):
            return _gemini_text(_object(data), result)[0]
        fragments = [_gemini_text(_object(item), result) for item in data]
        if not any(stop for _, stop in fragments):
            raise ProbeError('Поток оборвался без завершения')
        return ''.join(text for text, _ in fragments)
    obj = _decode(raw)
    if api == 'anthropic':
        return _anthropic_text(obj, 'message', result)
    _usage(obj, result)
    return _chat_text(obj, False) if api == 'chat' else _response_text(obj)


def probe(port: int | DirectTarget, model: str, api: str, cancel: threading.Event) -> dict:
    direct = isinstance(port, DirectTarget)
    protocol = port.protocol if direct else 'openai'
    if not isinstance(api, str) or (api not in PATHS if protocol == 'openai' else api != protocol):
        raise ProbeError('Неизвестный тип API')
    if direct and not port._valid_model(model):
        raise ProbeError('Некорректное имя модели')
    start = 100 + secrets.randbelow(881)
    prompt = (f'Start at {start} and output exactly 20 consecutive integers in ascending order, '
              'separated by single spaces. Output only the numbers, no other text.')
    if api == 'gemini':
        path = f'/models/{model}:streamGenerateContent?alt=sse'
        payload = {'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
                   'generationConfig': {'maxOutputTokens': 2048}}
    else:
        path = '/messages' if api == 'anthropic' else PATHS[api]
        payload = {'model': model, 'stream': True}
        if api == 'responses':
            payload.update(input=prompt, max_output_tokens=2048)
        else:
            payload.update(messages=[{'role': 'user', 'content': prompt}], max_tokens=2048)
            if api == 'chat':
                payload['stream_options'] = {'include_usage': True}
    body = json.dumps(payload).encode()
    result = dict.fromkeys((*METRICS, 'input_tokens', 'output_tokens', 'reasoning_tokens', 'status'))
    result.update(ok=False, verified=False, stream=False, error='', chars=None, chunks=0)
    started = perf_counter()

    def elapsed():
        return (perf_counter() - started) * 1000

    try:
        with _request(port, path, cancel, started + TIMEOUT, body) as response:
            text = _read(response, api, result, elapsed)
            result['total_ms'] = elapsed()
        if not isinstance(text, str) or not text.strip():
            raise ProbeError('Нет текста в ответе')
        expected = ' '.join(str(n) for n in range(start, start + 20))
        result.update(ok=True, verified=text.strip() == expected, chars=len(text))
    except ProbeError as exc:
        result['error'] = str(exc)
    except TimeoutError:
        result['error'] = 'Таймаут соединения с API' if direct else 'Таймаут соединения с пулом'
    except (http.client.HTTPException, OSError):
        peer = 'API' if direct else 'пулом'
        result['error'] = f'Нет соединения с {peer} или оборван HTTP-ответ'
    except (ValueError, TypeError, RecursionError):
        result['error'] = 'Некорректные данные JSON или SSE'

    if result['total_ms'] is None:
        result['total_ms'] = elapsed()
    if cancel.is_set():
        result.update(ok=False, verified=False, error='Остановлено')
    elif result['total_ms'] >= TIMEOUT * 1000:
        result.update(ok=False, verified=False, error=f'Таймаут запроса ({TIMEOUT} с)')

    # Tokens and SSE messages are not interchangeable. Estimate decode rate
    # only when multiple visible fragments arrived at distinct times.
    tokens = result['output_tokens'] or 0
    if api != 'gemini':  # candidatesTokenCount already excludes thoughts.
        tokens -= result['reasoning_tokens'] or 0
    if result['ok'] and result['chunks'] > 1 and tokens > 1:
        span = result['last_text_ms'] - result['ttft_ms']
        if span > 0:
            result.update(tpot_ms=span / (tokens - 1), tps=(tokens - 1) * 1000 / span)
    for key in METRICS:
        if result[key] is not None:
            result[key] = round(result[key], 4)
    return result


def summarize(samples):
    groups = {}
    for entry in samples:
        groups.setdefault((entry['model'], entry['api']), []).append(entry)
    summary = []
    for (model, api), rows in groups.items():
        good = [s for s in rows if s['ok']]
        stats = dict(model=model, api=api, attempts=len(rows), ok=len(good),
                     verified=sum(s['verified'] for s in good))
        for key in METRICS:
            values = sorted(s[key] for s in good if s.get(key) is not None)
            count = len(values)
            stats[key] = {'count': count, 'median': median(values) if count else None,
                          'p95': values[math.ceil(count * .95) - 1] if count else None}
        summary.append(stats)
    return summary
