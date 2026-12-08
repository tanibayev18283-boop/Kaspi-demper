"""
«Разведка»: ищем, откуда Кабинет продавца берёт «Самая низкая цена».

Бот открывает Кабинет (как вы в приложении), заходит в товар → «Изменить цену
и остатки» и записывает, какие данные Кабинет при этом получает. Это ваш
авторизованный доступ — ничего не обходим. Результат смотрим на странице /discover.
"""
import json
import re
import time

from playwright.sync_api import sync_playwright

from . import config, kaspi_auth

LOG: list[str] = []
STATE = {"running": False}
KEYWORDS = re.compile(r"min|low|best|competit|cheap|recommend|лучш|низк", re.I)


def out_dir():
    d = config.COOKIES_PATH.parent / "discover"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log(msg):
    LOG.append(f"{time.strftime('%H:%M:%S')} {msg}")
    print("[разведка]", msg, flush=True)


def _try_click(page, patterns, name):
    for pat in patterns:
        loc = page.get_by_text(re.compile(pat, re.I))
        try:
            n = loc.count()
        except Exception:  # noqa: BLE001
            n = 0
        for i in range(min(n, 5)):
            el = loc.nth(i)
            try:
                if el.is_visible():
                    el.click(timeout=5000)
                    page.wait_for_timeout(4000)
                    log(f"нажал «{name}» ({pat}) → {page.url}")
                    return True
            except Exception:  # noqa: BLE001
                continue
    log(f"не нашёл «{name}»")
    return False


def run(product_name: str, sku: str) -> dict:
    LOG.clear()
    STATE["running"] = True
    log("старт разведки, открываю браузер…")
    try:
        return _run(product_name, sku)
    except Exception as e:  # noqa: BLE001
        log(f"ошибка: {e}")
        return save([], [])
    finally:
        STATE["running"] = False


def _run(product_name: str, sku: str) -> dict:
    captured: list[dict] = []
    shots: list[str] = []

    def on_response(resp):
        url = resp.url
        if "kaspi" not in url or re.search(r"\.(js|css|png|jpg|svg|woff2?|ico)(\?|$)", url):
            return
        try:
            if "json" not in (resp.headers.get("content-type") or ""):
                return
            body = resp.text()
        except Exception:  # noqa: BLE001
            return
        captured.append({
            "method": resp.request.method, "url": url, "status": resp.status,
            "request": (resp.request.post_data or "")[:800],
            "body": body[:3000], "hit": bool(KEYWORDS.search(body)),
        })

    def snap(page, n):
        name = f"step{n}.png"
        try:
            page.screenshot(path=str(out_dir() / name), full_page=True)
            shots.append(name)
        except Exception:  # noqa: BLE001
            pass

    for f in out_dir().glob("step*.png"):
        f.unlink()
    profile = config.COOKIES_PATH.parent / "browser"
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), headless=config.HEADLESS, locale="ru-RU")
        try:
            ctx.add_cookies([{k: c[k] for k in ("name", "value", "domain", "path") if k in c}
                             for c in kaspi_auth.load_cookies()])
        except Exception as e:  # noqa: BLE001
            log(f"cookies не подставились: {e}")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("response", on_response)
        try:
            page.goto("https://kaspi.kz/mc/", wait_until="domcontentloaded")
            page.wait_for_timeout(6000)
            log(f"открыт Кабинет: {page.url}")
            snap(page, 1)
            if "idmc." in page.url:
                log("Кабинет просит вход — в панели нажмите «Войти в Kaspi», потом снова «Разведка цены»")
                return save(captured, shots)
            _try_click(page, [r"^\s*Товары\s*$", r"Товары"], "Товары")
            snap(page, 2)
            # поиск товара по артикулу/названию
            for sel in ['input[type="search"]', 'input[placeholder*="азвани"]', 'input[placeholder*="оиск"]', "input"]:
                box = page.locator(sel).first
                try:
                    if box.is_visible():
                        box.fill(sku or product_name[:30])
                        box.press("Enter")
                        page.wait_for_timeout(4000)
                        log(f"ищу товар «{sku or product_name[:30]}»")
                        break
                except Exception:  # noqa: BLE001
                    continue
            snap(page, 3)
            short = re.escape(product_name[:20]) if product_name else r"."
            _try_click(page, [short], "товар")
            snap(page, 4)
            _try_click(page, [r"Изменить цену", r"Цена и остатки", r"Редактировать"], "Изменить цену и остатки")
            page.wait_for_timeout(3000)
            snap(page, 5)
        except Exception as e:  # noqa: BLE001
            log(f"ошибка: {e}")
        finally:
            ctx.close()
    return save(captured, shots)


def save(captured, shots):
    captured.sort(key=lambda c: not c["hit"])
    res = {"log": list(LOG), "shots": shots, "captured": captured,
           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    (out_dir() / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"готово: записано ответов {len(captured)}")
    res["log"] = list(LOG)
    return res


def load() -> dict | None:
    f = out_dir() / "result.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
