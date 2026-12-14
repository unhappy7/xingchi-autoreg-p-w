"""Чтение каталога OpenAI-совместимого провайдера при ручном импорте."""

from __future__ import annotations

import http.client
import json
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request

if __package__:
    from .provider_store import ProviderError, normalize_base_url
    from .xingchi_tor import proxy_opener
else:
    from provider_store import ProviderError, normalize_base_url
    from xingchi_tor import proxy_opener

MAX_CATALOG_BYTES = 4 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    """Не передавать Bearer-ключ второму адресу при редиректе."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def discover_models(base_url: str, key: str, *, proxy: str | None = None) -> list[str]:
    url = normalize_base_url(base_url) + "/models"
    request = Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    hint = "Укажите модели вручную или проверьте Base URL."
    try:
        opener = proxy_opener(proxy, NoRedirect())
        with opener.open(request, timeout=12) as response:
            raw = response.read(MAX_CATALOG_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        raise ProviderError(f"Каталог /models вернул HTTP {exc.code}. {hint}") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise ProviderError(f"Не удалось загрузить каталог /models. {hint}") from None
    if len(raw) > MAX_CATALOG_BYTES:
        raise ProviderError(f"Каталог /models больше 4 МиБ. {hint}")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise ProviderError(f"Некорректный JSON в ответе /models. {hint}") from None
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ProviderError(f"В ответе /models нет списка data. {hint}")
    models = dict.fromkeys(
        item["id"].strip() for item in items
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip()
    )
    if not models or any(key in name for name in models):
        raise ProviderError(f"Каталог /models не содержит пригодного списка моделей. {hint}")
    return list(models)
