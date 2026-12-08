"""
Вход в Кабинет продавца Kaspi (mc.shop.kaspi.kz) от имени суб-пользователя.

Почему так: Kaspi сам забирает XML-прайс раз в час, а изменение цены через
Кабинет применяется за минуты. Поэтому демпинг-сервисы (SaleScout и др.)
просят добавить их почту как пользователя магазина и меняют цены от его имени.

Kaspi ввёл двухфакторку: при входе с нового устройства приходит код на почту.
Мы читаем этот код по IMAP (или вы вводите его вручную в панели).
После входа cookies сохраняются, и повторный вход нужен редко.
"""
import email
import imaplib
import json
import re
import time
from email.header import decode_header

from playwright.sync_api import sync_playwright

from . import config

LOGIN_URL = "https://idmc.shop.kaspi.kz/login"
CABINET_URL = "https://kaspi.kz/mc/"

# Код, введённый вручную в веб-панели (если IMAP не настроен)
MANUAL_CODE: dict = {"code": None}


def _decode(s):
    parts = decode_header(s or "")
    return "".join(p.decode(enc or "utf-8", "ignore") if isinstance(p, bytes) else p for p, enc in parts)


def read_code_from_imap(since_ts: float, timeout: int = 120) -> str | None:
    """Ждём письмо от Kaspi и вытаскиваем из него 4–6-значный код."""
    use_imap = bool(config.IMAP_USER and config.IMAP_PASSWORD and "your-mail" not in config.IMAP_USER)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not use_imap:  # ждём, пока введут код вручную в панели
            if MANUAL_CODE.get("code"):
                return MANUAL_CODE.pop("code")
            time.sleep(2)
            continue
        try:
            m = imaplib.IMAP4_SSL(config.IMAP_HOST)
            m.login(config.IMAP_USER, config.IMAP_PASSWORD)
            m.select("INBOX")
            _, data = m.search(None, '(FROM "kaspi")')
            for num in reversed(data[0].split()[-5:]):
                _, msg_data = m.fetch(num, "(RFC822)")
                msg = email.message_from_bytes(msg_data[0][1])
                msg_ts = email.utils.parsedate_to_datetime(msg["Date"]).timestamp()
                if msg_ts < since_ts - 60:
                    continue
                body = ""
                for part in msg.walk():
                    if part.get_content_type() in ("text/plain", "text/html"):
                        body += part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "ignore")
                text = _decode(msg["Subject"]) + " " + re.sub(r"<[^>]+>", " ", body)
                found = re.search(r"\b(\d{4,6})\b", text)
                if found:
                    m.logout()
                    return found.group(1)
            m.logout()
        except Exception as e:  # noqa: BLE001
            print("IMAP error:", e)
        if MANUAL_CODE["code"]:
            return MANUAL_CODE.pop("code") or None
        time.sleep(5)
    return MANUAL_CODE.get("code")


def _first_visible(page, selectors):
    for sel in selectors:
        loc = page.locator(sel)
        for i in range(loc.count()):
            if loc.nth(i).is_visible():
                return loc.nth(i)
    return None


def _logged_in(url: str) -> bool:
    return "idmc." not in url and "kaspi.kz/mc" in url


def _click_continue(page):
    for name in ("Продолжить", "Войти", "Подтвердить"):
        btn = page.get_by_role("button", name=name)
        for i in range(btn.count()):
            if btn.nth(i).is_visible() and btn.nth(i).is_enabled():
                btn.nth(i).click()
                return True
    page.keyboard.press("Enter")
    return False


def _step(name, fn):
    try:
        fn()
        print(f"[вход] {name}: ок")
    except Exception as e:  # noqa: BLE001
        print(f"[вход] {name}: не получилось автоматически ({e}). Доделайте вручную в окне браузера.")


CODE_SEL = ('input[autocomplete="one-time-code"], input[inputmode="numeric"], '
            'input[type="tel"], input[name*="code" i], input[placeholder*="код" i]')


def login(headless: bool | None = None, wait_sec: int = 300) -> list[dict]:
    """
    Логинится через настоящий браузер и сохраняет cookies в файл.
    Бот сам вводит почту/пароль/код. Если где-то застрял — у вас есть wait_sec
    секунд, чтобы доделать вход руками в этом же окне.
    Профиль браузера сохраняется в data/browser, чтобы Kaspi «помнил» устройство
    и реже просил код.
    """
    if not (config.KASPI_EMAIL and config.KASPI_PASSWORD):
        raise RuntimeError("Укажите KASPI_EMAIL и KASPI_PASSWORD в .env")
    if headless is None:
        headless = config.HEADLESS
    started = time.time()
    profile = config.COOKIES_PATH.parent / "browser"
    profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), headless=headless, locale="ru-RU")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(CABINET_URL, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)

        if not _logged_in(page.url):
            if "idmc." not in page.url:
                page.goto(LOGIN_URL, wait_until="domcontentloaded")
                page.wait_for_timeout(2000)

            # Шаг 1: вкладка Email + почта
            def email_step():
                tab = page.get_by_text("Email", exact=True)
                for i in range(tab.count()):
                    if tab.nth(i).is_visible():
                        tab.nth(i).click()
                        break
                page.wait_for_timeout(1000)
                field = _first_visible(page, [
                    'input[type="email"]', 'input[placeholder*="mail" i]',
                    'input[name*="mail" i]', 'input[name="username"]',
                    'input[type="text"]:not([type="tel"])'])
                if not field:
                    raise RuntimeError("поле Email не найдено")
                field.click()
                field.fill("")
                field.type(config.KASPI_EMAIL, delay=40)
                page.wait_for_timeout(300)
                _click_continue(page)
            _step("почта", email_step)

            # Шаг 2: пароль
            def pwd_step():
                page.wait_for_selector('input[type="password"]', state="visible", timeout=15_000)
                field = _first_visible(page, ['input[type="password"]'])
                field.click()
                field.type(config.KASPI_PASSWORD, delay=40)
                page.wait_for_timeout(300)
                _click_continue(page)
            _step("пароль", pwd_step)

            # Шаг 3: ждём входа; если просят код — берём из IMAP или из панели
            deadline = time.time() + wait_sec
            code_done, last_imap = False, 0.0
            while time.time() < deadline and not _logged_in(page.url):
                page.wait_for_timeout(2000)
                if code_done or not page.locator(CODE_SEL).count():
                    continue
                code = MANUAL_CODE.pop("code", None)
                if not code and time.time() - last_imap > 10:
                    last_imap = time.time()
                    code = read_code_from_imap(started, timeout=1)
                if code:
                    def code_step(code=code):
                        inputs = page.locator(CODE_SEL)
                        if inputs.count() > 1:  # по одной цифре в поле
                            for i, ch in enumerate(code):
                                inputs.nth(i).fill(ch)
                        else:
                            inputs.first.fill(code)
                        page.wait_for_timeout(300)
                        _click_continue(page)
                    _step("код", code_step)
                    code_done = True

            if not _logged_in(page.url):
                ctx.close()
                raise RuntimeError("Вход не завершён за 5 минут. Попробуйте ещё раз.")

        page.wait_for_timeout(3000)
        cookies = ctx.cookies()
        ctx.close()

    config.COOKIES_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.COOKIES_PATH.write_text(json.dumps(cookies, ensure_ascii=False), encoding="utf-8")
    return cookies


def load_cookies() -> list[dict]:
    if config.COOKIES_PATH.exists():
        return json.loads(config.COOKIES_PATH.read_text(encoding="utf-8"))
    return []
