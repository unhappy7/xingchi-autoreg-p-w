"""PY | camou/autoreg.py | python 3.12 + camoufox beta.41 | xingchiapi.com

Авторег xingchiapi.com полного цикла:
  1. Camoufox с отключёнными защитами Firefox (tracking protection, safebrowsing, https-only)
  2. /register + Turnstile (humanize) -> токен -> POST /api/v1/auth/register
  3. POST /api/v1/user/checkin  (чек-ин)
  4. POST /api/v1/keys -> API-ключ

Запуск:
  python -I autoreg.py --count 10 --conc 2
"""

import sys
import os
import json
import time
import random
import string
import asyncio

from camoufox.async_api import AsyncCamoufox

ARGS = sys.argv[1:]
HERE = os.path.dirname(os.path.abspath(__file__))


def load_env(path: str):
    """Простой .env-парсер: KEY=VALUE, # комментарии, пустые значения пропускаются."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if v and k not in os.environ:
                os.environ[k] = v


load_env(os.path.join(HERE, ".env"))


def arg(name, default=None):
    flag = f"--{name}"
    if flag in ARGS:
        i = ARGS.index(flag)
        if i + 1 < len(ARGS) and not ARGS[i + 1].startswith("--"):
            return ARGS[i + 1]
        return True
    return default


COUNT = int(arg("count", os.environ.get("COUNT", "1")))
CONC = max(1, min(2, int(arg("conc", os.environ.get("CONC", "1")))))
PROXY = arg("proxy", os.environ.get("PROXY", "http://127.0.0.1:7890"))
HEADLESS = bool(arg("headless", False)) or os.environ.get("HEADLESS") == "1"
EMAIL_DOMAIN = arg("domain", os.environ.get("DOMAIN", "example.invalid"))
TS_WAIT = int(arg("ts-wait", "90"))
PASSWORD_FIXED = arg("password", os.environ.get("PASSWORD") or None)
GROUP_ID = int(arg("group", os.environ.get("GROUP", "0"))) or None
AFF_CODE = arg("aff", os.environ.get("AFF_CODE", ""))
PAUSE_MIN = float(arg("pause-min", os.environ.get("PAUSE_MIN", "3")))
PAUSE_MAX = float(arg("pause-max", os.environ.get("PAUSE_MAX", "8")))

OUT_ACCOUNTS = os.path.join(HERE, "accounts.jsonl")
OUT_KEYS = os.path.join(HERE, "keys.txt")

# Снимаем защиты Firefox, которые мешают автоматической загрузке форм:
# трекинг-протекция, safebrowsing, https-only, изоляция контента.
FF_PREFS = {
    "privacy.trackingprotection.enabled": False,
    "privacy.trackingprotection.pbmode.enabled": False,
    "privacy.trackingprotection.socialtracking.enabled": False,
    "privacy.trackingprotection.cryptomining.enabled": False,
    "privacy.trackingprotection.fingerprinting.enabled": False,
    "browser.safebrowsing.malware.enabled": False,
    "browser.safebrowsing.phishing.enabled": False,
    "browser.safebrowsing.downloads.enabled": False,
    "browser.safebrowsing.blockedURIs.enabled": False,
    "dom.security.https_only_mode": False,
    "dom.security.https_only_mode_pbm": False,
    "signon.rememberSignons": False,
    "extensions.enabledScopes": 0,
    "datareporting.healthreport.uploadEnabled": False,
    "toolkit.telemetry.enabled": False,
    "app.shield.optoutstudies.enabled": False,
}


def rand_email():
    tag = "".join(random.choices(string.ascii_lowercase + string.digits, k=10))
    return f"{tag}@{EMAIL_DOMAIN}"


def rand_password():
    if PASSWORD_FIXED:
        return PASSWORD_FIXED
    return "Fx" + "".join(random.choices(string.ascii_letters + string.digits, k=10)) + "!9a"


def save(rec):
    with open(OUT_ACCOUNTS, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if rec.get("api_key"):
        with open(OUT_KEYS, "a", encoding="utf-8") as f:
            f.write(rec["api_key"] + "\n")


def proxy_kwargs():
    if not PROXY or PROXY == "none":
        return None
    return {"server": PROXY}


async def register_one(idx: int) -> bool:
    email = rand_email()
    password = rand_password()
    tag = f"[{idx}]"

    kwargs = dict(
        headless=HEADLESS,
        humanize=True,
        locale="ru-RU",
        os="windows",
        proxy=proxy_kwargs(),
        geoip=bool(proxy_kwargs()),
        firefox_user_prefs=FF_PREFS,
    )

    async with AsyncCamoufox(**kwargs) as browser:
        page = await browser.new_page()
        try:
            reg_url = "https://xingchiapi.com/register" + (f"?aff={AFF_CODE}" if AFF_CODE else "")
            await page.goto(reg_url, wait_until="domcontentloaded", timeout=120000)
            await page.wait_for_selector('input[autocomplete="email"]', timeout=60000)
            await asyncio.sleep(2 + random.random() * 2)

            # 1) Turnstile
            token = ""
            deadline = time.time() + TS_WAIT
            while time.time() < deadline:
                await asyncio.sleep(1.5)
                try:
                    token = await page.evaluate(
                        """() => { const i = document.querySelector('input[name="cf-turnstile-response"]'); return i ? i.value : ''; }"""
                    )
                except Exception:
                    token = ""
                if token:
                    break
            if not token:
                raise RuntimeError("no turnstile token")

            # 2) Регистрация
            reg = await page.evaluate(
                """async ({email, password, token, aff}) => {
                    const payload = {email, password, turnstile_token: token};
                    if (aff) payload.aff_code = aff;
                    const r = await fetch('/api/v1/auth/register', {
                        method: 'POST', headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify(payload),
                    });
                    let j = null; try { j = await r.json(); } catch(e) {}
                    return {status: r.status, json: j};
                }""",
                {"email": email, "password": password, "token": token, "aff": AFF_CODE or None},
            )
            if reg["status"] >= 400:
                raise RuntimeError(f"register http {reg['status']}: {json.dumps(reg['json'])[:200]}")

            body = reg.get("json") or {}
            data = body.get("data") or body
            access = data.get("access_token")
            if not access:
                raise RuntimeError("no access_token")

            # 3) Чек-ин
            checkin = await page.evaluate(
                """async (t) => {
                    const r = await fetch('/api/v1/user/checkin', {
                        method: 'POST', headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + t},
                        body: JSON.stringify({}),
                    });
                    let j = null; try { j = await r.json(); } catch(e) {}
                    return {status: r.status, json: j};
                }""",
                access,
            )
            ci_ok = checkin["status"] < 400 and (checkin.get("json") or {}).get("code", 0) == 0
            ci_info = json.dumps(checkin.get("json"), ensure_ascii=False)[:160]
            try:
                ci_amount = checkin["json"]["data"]["amount"]
            except Exception:
                ci_amount = None

            # 4) Ключ (с группой — без группы ключ не работает)
            group_id = GROUP_ID
            if group_id is None:
                gr = await page.evaluate(
                    """async (t) => {
                        const r = await fetch('/api/v1/groups/available', {headers: {'Authorization': 'Bearer ' + t}});
                        let j = null; try { j = await r.json(); } catch(e) {}
                        return {status: r.status, json: j};
                    }""",
                    access,
                )
                try:
                    group_id = (gr["json"]["data"] or [{}])[0].get("id")
                except Exception:
                    group_id = None

            key = await page.evaluate(
                """async ({t, gid}) => {
                    const payload = {name: 'auto-' + Date.now()};
                    if (gid) payload.group_id = gid;
                    const r = await fetch('/api/v1/keys', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + t},
                        body: JSON.stringify(payload),
                    });
                    let j = null; try { j = await r.json(); } catch(e) {}
                    return {status: r.status, json: j, gid: gid};
                }""",
                {"t": access, "gid": group_id},
            )
            kb = key.get("json") or {}
            kd = kb.get("data") if isinstance(kb, dict) else None
            api_key = None
            if isinstance(kd, dict):
                api_key = kd.get("key") or kd.get("api_key") or kd.get("token")
            if not api_key and isinstance(kb, dict):
                api_key = kb.get("key")

            # Фолбэк: список ключей
            if not api_key:
                lst = await page.evaluate(
                    """async (t) => {
                        const r = await fetch('/api/v1/keys?page=1&page_size=5', {headers: {'Authorization': 'Bearer ' + t}});
                        let j = null; try { j = await r.json(); } catch(e) {}
                        return {status: r.status, json: j};
                    }""",
                    access,
                )
                try:
                    items = lst["json"]["data"]["items"] or lst["json"]["data"]
                    if isinstance(items, list) and items:
                        api_key = items[0].get("key") or items[0].get("api_key")
                except Exception:
                    pass

            rec = {
                "email": email,
                "password": password,
                "user_id": (data.get("user") or {}).get("id") if isinstance(data.get("user"), dict) else None,
                "access_token": access,
                "refresh_token": data.get("refresh_token"),
                "checkin_status": checkin["status"],
                "checkin": ci_info,
                "api_key": api_key,
                "group_id": key.get("gid"),
                "aff_code": AFF_CODE or None,
                "key_status": key.get("status"),
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            save(rec)
            print(f"{tag} OK {email} key={api_key[:14] + '…' if api_key else 'MISSING(' + str(key.get('status')) + ')'} grp={key.get('gid')} bal={ci_amount} checkin={checkin['status']}")
            return True

        except Exception as e:
            save({"email": email, "password": password, "error": str(e)[:300],
                  "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            try:
                await page.screenshot(path=os.path.join(HERE, f"fail_{int(time.time())}.png"), full_page=True)
            except Exception:
                pass
            print(f"{tag} FAIL {email} :: {str(e)[:160]}")
            return False


async def main():
    print(f"count={COUNT} conc={CONC} proxy={PROXY} domain={EMAIL_DOMAIN} aff={AFF_CODE or '-'}")
    queue = list(range(1, COUNT + 1))
    ok = 0
    lock = asyncio.Lock()

    async def worker():
        nonlocal ok
        while True:
            async with lock:
                if not queue:
                    return
                idx = queue.pop(0)
            success = await register_one(idx)
            if not success:
                print(f"[{idx}] retry после сбоя Turnstile/сети")
                success = await register_one(idx)
            if success:
                ok += 1
            # пауза между аккаунтами: не долбить Cloudflare непрерывно
            pause = random.uniform(PAUSE_MIN, PAUSE_MAX)
            if pause > 0 and queue:
                await asyncio.sleep(pause)

    await asyncio.gather(*[worker() for _ in range(min(CONC, COUNT))])
    print(f"done {ok}/{COUNT}")


asyncio.run(main())
