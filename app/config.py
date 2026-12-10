"""Настройки берутся из переменных окружения (или файла .env)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env = BASE_DIR / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

# --- Пользователь Кабинета продавца Kaspi (суб-пользователь, которого вы добавили) ---
KASPI_EMAIL = os.getenv("KASPI_EMAIL", "")
KASPI_PASSWORD = os.getenv("KASPI_PASSWORD", "")
KASPI_MERCHANT_ID = os.getenv("KASPI_MERCHANT_ID", "")  # ID магазина, напр. 30123456

# --- Почта для автоматического чтения кода 2FA от Kaspi (IMAP) ---
IMAP_HOST = os.getenv("IMAP_HOST", "imap.gmail.com")
IMAP_USER = os.getenv("IMAP_USER", "")
IMAP_PASSWORD = os.getenv("IMAP_PASSWORD", "")  # для Gmail — "пароль приложения"

# --- Демпинг ---
CITY_ID = os.getenv("CITY_ID", "750000000")  # 750000000 = Алматы
CHECK_INTERVAL_SEC = int(os.getenv("CHECK_INTERVAL_SEC", "120"))
DRY_RUN = os.getenv("DRY_RUN", "1") == "1"  # 1 = только считать, не менять цены
CONCURRENCY = int(os.getenv("CONCURRENCY", "3"))
# Упёрлись в минимум -> ставим максимум и ждём столько минут, потом снова демпингуем
BOUNCE_PAUSE_MIN = int(os.getenv("BOUNCE_PAUSE_MIN", "30"))

# 0 = показывать окно браузера при входе в Kaspi (удобно для отладки на ПК)
HEADLESS = os.getenv("HEADLESS", "1") == "1"

# --- Веб-панель ---
PANEL_PASSWORD = os.getenv("PANEL_PASSWORD", "admin")

DB_PATH = Path(os.getenv("DB_PATH", BASE_DIR / "data" / "demper.db"))
COOKIES_PATH = Path(os.getenv("COOKIES_PATH", BASE_DIR / "data" / "kaspi_cookies.json"))
