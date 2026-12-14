"""Локальное хранилище ключей OpenAI-совместимых провайдеров в SQLite."""

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit


class ProviderError(ValueError):
    """Ошибка без исходных данных, ключей и подробностей внешних исключений."""


def _host(name: str) -> str:
    if name.startswith("["):
        return f"[{IPv6Address(name[1:-1])}]"
    name = name.encode("idna").decode("ascii").lower().removesuffix(".")
    if re.fullmatch(r"[0-9.]+", name):
        return str(IPv4Address(name))
    if len(name) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in name.split(".")
    ):
        raise ValueError
    return name


def normalize_base_url(value: str) -> str:
    """Разрешить HTTP локально и для публичного IPv4 с явным портом."""
    try:
        if not isinstance(value, str) or not value.isprintable():
            raise ValueError
        text = value.strip(" ")
        # Проверяем и пустые разделители запроса и фрагмента до разбора URL.
        if re.search(r"[\s\\?#]", text):
            raise ValueError
        parts = urlsplit(text)
        authority = re.fullmatch(r"(\[[0-9a-fA-F:.]+\]|[^\[\]:@%]+)(?::[0-9]+)?", parts.netloc)
        if not authority or parts.scheme not in ("https", "http") or parts.port == 0:
            raise ValueError
        host = _host(authority[1])
        port = parts.port
        external_http = parts.scheme == "http" and host not in ("localhost", "127.0.0.1", "[::1]")
        if external_http:
            address = IPv4Address(authority[1])
            if port is None or not address.is_global or address.is_multicast:
                raise ProviderError("Для внешнего HTTP укажите публичный IPv4 и порт.")
        # При повторной проверке адреса из базы внешний HTTP по-прежнему требует :80.
        if port and (external_http or port != (443 if parts.scheme == "https" else 80)):
            host += f":{port}"
        path = parts.path.rstrip("/") or "/v1"
        decoded = unquote(path, errors="strict")
        if (
            not decoded.isprintable() or "\\" in decoded
            or re.search(r"%(?![0-9a-fA-F]{2})", path)
            or any(segment in (".", "..") for segment in decoded.split("/"))
        ):
            raise ValueError
        path = quote(path, safe="/%:@!$&'()*+,;=")
        return f"{parts.scheme}://{host}{path}"
    except ProviderError:
        raise
    except ValueError:
        raise ProviderError("Некорректный базовый URL провайдера.") from None


_PLACEHOLDERS = {
    "none", "null", "nil", "undefined", "n/a", "true", "false", "bearer", "hidden", "sk-",
    "api_key", "api-key", "your_api_key", "your-api-key", "your_api_key_here", "changeme",
    "sk-your-api-key", "sk-your-key", "sk-masked", "sk-redacted", "sk-xxx", "xxxx", "xxxxxxxx",
}


def _check_key(key: str) -> None:
    # Алфавит токена Bearer, с дополнительной проверкой на маски и заглушки.
    if (
        not isinstance(key, str) or not 1 <= len(key) <= 4096
        or not re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", key) or not re.search(r"[a-zA-Z0-9]", key)
        or "..." in key or key.lower().startswith(("masked", "redacted"))
        or key.lower() in _PLACEHOLDERS or re.fullmatch(r"sk-[xX]{4,}", key)
    ):
        raise ProviderError("Ожидается полный ключ без маски, пробелов и служебных символов.")


def _models(values: list[str]) -> list[str]:
    if not isinstance(values, list) or not values or any(
        not isinstance(name, str) or not re.fullmatch(r"[\w.:/@+~-]+", name) for name in values
    ):
        raise ProviderError("Ожидается непустой список корректных идентификаторов моделей.")
    return list(dict.fromkeys(values))


def _stored_models(raw: str) -> list[str]:
    if isinstance(raw, str):
        try:
            values = json.loads(raw)
            if _models(values) == values:
                return values
        except (ValueError, RecursionError):
            pass
    raise ProviderError("Некорректные модели в хранилище провайдеров.")


def _save(db: sqlite3.Connection, url: str, keys: list[str], models: list[str], explicit: bool) -> dict:
    # BEGIN охватывает и создание таблиц, и всю пачку ключей.
    db.execute("BEGIN IMMEDIATE")
    db.execute("CREATE TABLE IF NOT EXISTS accounts(email TEXT PRIMARY KEY, state_json TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS provider_keys(
        id INTEGER PRIMARY KEY, base_url TEXT NOT NULL, api_key TEXT NOT NULL,
        models_json TEXT NOT NULL, UNIQUE(base_url, api_key)
    )""")
    encoded = json.dumps(models, ensure_ascii=False, separators=(",", ":"))
    requested = set(models)
    added = updated = 0
    for key in dict.fromkeys(keys):
        row = db.execute(
            "SELECT id, models_json FROM provider_keys WHERE base_url=? AND api_key=?", (url, key)
        ).fetchone()
        if row is None:
            db.execute("INSERT INTO provider_keys(base_url, api_key, models_json) VALUES(?,?,?)",
                       (url, key, encoded))
            added += 1
        elif explicit and set(_stored_models(row[1])) != requested:
            db.execute("UPDATE provider_keys SET models_json=? WHERE id=?", (encoded, row[0]))
            updated += 1
    return {"added": added, "duplicates": len(keys) - added - updated, "updated": updated,
            "models": models, "base_url": url}


def _db_path(db_path) -> Path:
    try:
        path = Path(db_path).absolute()
        if "\0" not in str(path):
            return path
    except (TypeError, ValueError, OSError):
        pass
    raise ProviderError("Некорректный путь к базе данных.")


def import_keys(db_path, base_url: str, keys: str, models: str, *, discover=None) -> dict:
    """Импортировать пачку. Только явно заданные модели заменяют прежний набор."""
    url = normalize_base_url(base_url)
    if not isinstance(keys, str) or not isinstance(models, str):
        raise ProviderError("Ключи и модели нужно передать текстом.")
    batch = [key for line in re.split(r"[\r\n]", keys) if (key := line.strip(" \t"))]
    if not 1 <= len(batch) <= 1000:
        raise ProviderError("Укажите от 1 до 1000 непустых строк с ключами.")
    # Проверяем и закодированные сегменты пути до первого обращения к провайдеру.
    decoded_url = unquote(url).casefold()
    segments = set(urlsplit(decoded_url).path.split("/"))
    for key in batch:
        _check_key(key)
        token = key.casefold()
        if token in segments or (len(token) >= 12 and token in decoded_url):
            raise ProviderError("Проверьте Base URL. Ключи указываются отдельно.")
    explicit = bool(models.strip())
    if explicit:
        names = _models([name for item in re.split(r"[,\r\n]", models) if (name := item.strip())])
    else:
        if not callable(discover):
            raise ProviderError("Укажите модели или функцию их получения.")
        try:
            found = discover(url, batch[0])
        except ProviderError:
            raise
        except Exception:
            raise ProviderError("Не удалось получить модели. Укажите ID вручную.") from None
        names = _models(found)
    # Не публикуем случайно вставленный в соседнее поле ключ в сводке и /models.
    if not set(batch).isdisjoint(names):
        raise ProviderError("Проверьте ID моделей. Ключи указываются отдельно.")
    try:
        path = _db_path(db_path)
        if not path.exists():
            path.touch(mode=0o600)
        if not path.is_file():
            raise ProviderError("Ожидается файл базы данных.")
        path.chmod(0o600)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
            return _save(db, url, batch, names, explicit)
    except (OSError, sqlite3.Error):
        raise ProviderError("Не удалось сохранить ключи провайдера.") from None


def _rows(db: sqlite3.Connection, *, with_keys: bool):
    try:
        if not db.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='provider_keys'").fetchone():
            return
        # Для сводки не загружаем столбец с ключами даже в память Python.
        column = "api_key" if with_keys else "NULL"
        query = f"SELECT id, base_url, {column}, models_json FROM main.provider_keys ORDER BY id"
        for ident, url, key, raw in db.execute(query):
            if type(ident) is not int or ident <= 0 or normalize_base_url(url) != url:
                raise ProviderError("Некорректная запись провайдера.")
            if with_keys:
                _check_key(key)
            yield ident, url, key, tuple(_stored_models(raw))
    except sqlite3.Error:
        raise ProviderError("Не удалось прочитать ключи провайдеров.") from None


def read_keys(connection: sqlite3.Connection) -> list[tuple[int, str, str, tuple[str, ...]]]:
    """Вернуть проверенные записи по возрастанию id, не закрывая соединение."""
    return list(_rows(connection, with_keys=True))


def summary(db_path) -> list[dict]:
    """Сгруппировать число ключей и объединение моделей по адресам без записи в БД."""
    counts = Counter()
    models = {}
    try:
        path = _db_path(db_path)
        if not path.exists():
            return []
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            for _, url, _, names in _rows(db, with_keys=False):
                counts[url] += 1
                models.setdefault(url, {}).update(dict.fromkeys(names))
    except (OSError, sqlite3.Error):
        raise ProviderError("Не удалось прочитать сводку провайдеров.") from None
    return [{"base_url": url, "count": counts[url], "models": list(models[url])}
            for url in sorted(counts)]
