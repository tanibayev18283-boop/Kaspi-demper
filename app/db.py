"""SQLite-хранилище: товары, настройки демпинга, журнал изменений."""
import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    sku            TEXT PRIMARY KEY,      -- ваш артикул (SKU) в Kaspi
    product_id     TEXT,                  -- ID карточки kaspi.kz/shop/p/...-<ID>/
    name           TEXT,
    current_price  INTEGER,
    min_price      INTEGER,               -- ниже этой цены не опускаемся
    max_price      INTEGER,               -- выше не поднимаем
    step           INTEGER DEFAULT 1,     -- на сколько тенге быть дешевле конкурента
    enabled        INTEGER DEFAULT 0,
    competitor_price INTEGER,
    competitor_name  TEXT,
    my_position    INTEGER,
    last_checked   TEXT,
    last_status    TEXT
);
CREATE TABLE IF NOT EXISTS price_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT DEFAULT (datetime('now','localtime')),
    sku       TEXT,
    old_price INTEGER,
    new_price INTEGER,
    reason    TEXT,
    applied   INTEGER
);
"""


@contextmanager
def conn():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(config.DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


NEW_COLUMNS = {
    "stock": "INTEGER",          # желаемый остаток (бот держит его, None = не трогать)
    "cabinet_stock": "INTEGER",  # остаток, который сейчас стоит в Кабинете Kaspi
    "avail_json": "TEXT",        # склады/точки товара из Кабинета (как есть)
    "image": "TEXT",             # ссылка на фото товара
    "bounce": "INTEGER DEFAULT 1",  # упёрлись в мин -> на макс и пауза
    "pause_until": "REAL",       # до какого времени (unix) демпинг на паузе
    "cost": "INTEGER",           # себестоимость (закуп + доставка до вас), ₸
    "commission": "REAL",        # комиссия Kaspi, % с НДС (NULL = по категории)
    "category": "TEXT",          # цепочка категорий Kaspi (JSON)
    "delivery_mode": "TEXT",     # pickup / city / kz / express
    "weight": "TEXT",            # весовая группа для заказов от 10 000 ₸
    "margin_min": "REAL",        # маржа для «Мин», % от себестоимости
    "margin_max": "REAL",        # маржа для «Макс», % от себестоимости
    "preorder": "INTEGER",       # дни предзаказа, которые держит бот (NULL = не трогать, 0 = выкл)
    "cabinet_preorder": "INTEGER",  # дни предзаказа, которые сейчас стоят в Кабинете
    "supplier_out": "INTEGER DEFAULT 0",  # 1 = нет у поставщика (PDD) -> снят с продажи
    "supplier_url": "TEXT",      # ссылка на товар у поставщика
    "supplier_ts": "TEXT",       # когда последний раз проверяли поставщика
    "archived": "INTEGER DEFAULT 0",
    "sent_price": "INTEGER",     # что бот отправил в Kaspi (ждём подтверждения)
    "sent_stock": "INTEGER",
    "sent_ts": "REAL",           # когда отправил; NULL = Kaspi подтвердил
    "conflict": "TEXT",
    "ext_ts": "REAL",            # когда последний раз цену/остаток поменяли НЕ через бота          # Kaspi не принял / кто-то перезаписал — бот ждёт вас  # 1 = в Kaspi не в продаже (архив)
    "off_sale": "INTEGER DEFAULT 0",  # 1 = снят с продажи вручную, бот его не возвращает
}


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        have = {r["name"] for r in c.execute("PRAGMA table_info(products)")}
        for col, typ in NEW_COLUMNS.items():
            if col not in have:
                c.execute(f"ALTER TABLE products ADD COLUMN {col} {typ}")
        c.execute("UPDATE products SET image=NULL WHERE image=''")  # повторить неудачные фото


def upsert_offer(sku, product_id, name, price, cabinet_stock=None, avail_json=None, image=None,
                 cabinet_preorder=None):
    with conn() as c:
        c.execute(
            """INSERT INTO products (sku, product_id, name, current_price, max_price, cabinet_stock, avail_json, image,
                                    cabinet_preorder)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(sku) DO UPDATE SET product_id=excluded.product_id,
                   name=excluded.name, current_price=excluded.current_price,
                   cabinet_stock=excluded.cabinet_stock,
                   avail_json=COALESCE(excluded.avail_json, products.avail_json),
                   image=COALESCE(excluded.image, products.image),
                   cabinet_preorder=excluded.cabinet_preorder""",
            (sku, product_id, name, price, price, cabinet_stock, avail_json, image, cabinet_preorder),
        )


def all_products():
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT p.*, (SELECT MAX(ts) FROM price_log l WHERE l.sku=p.sku) AS last_change "
            "FROM products p ORDER BY enabled DESC, name")]


def update_fields(sku, **fields):
    """Частичное обновление настроек товара (только переданные поля)."""
    allowed = {"min_price", "max_price", "step", "enabled", "stock", "bounce", "pause_until",
               "cost", "commission", "category", "delivery_mode", "weight", "margin_min", "margin_max",
               "preorder", "supplier_out", "supplier_url", "supplier_ts", "off_sale", "conflict", "sent_ts", "ext_ts"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return
    keys = ", ".join(f"{k}=?" for k in fields)
    with conn() as c:
        c.execute(f"UPDATE products SET {keys} WHERE sku=?", (*fields.values(), sku))


def enabled_products():
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM products WHERE enabled=1")]


def update_settings(sku, min_price, max_price, step, enabled, stock):
    with conn() as c:
        c.execute(
            "UPDATE products SET min_price=?, max_price=?, step=?, enabled=?, stock=? WHERE sku=?",
            (min_price, max_price, step, int(enabled), stock, sku),
        )


def set_stock_all(stock):
    with conn() as c:
        c.execute("UPDATE products SET stock=?", (stock,))


def get_product(sku):
    with conn() as c:
        r = c.execute("SELECT * FROM products WHERE sku=?", (sku,)).fetchone()
        return dict(r) if r else None


def save_check(sku, **fields):
    keys = ", ".join(f"{k}=?" for k in fields)
    with conn() as c:
        c.execute(
            f"UPDATE products SET {keys}, last_checked=datetime('now','localtime') WHERE sku=?",
            (*fields.values(), sku),
        )


def log_change(sku, old, new, reason, applied):
    with conn() as c:
        c.execute(
            "INSERT INTO price_log (sku, old_price, new_price, reason, applied) VALUES (?,?,?,?,?)",
            (sku, old, new, reason, int(applied)),
        )


def recent_log(limit=100, sku=None):
    with conn() as c:
        if sku:
            return [dict(r) for r in c.execute(
                "SELECT l.*, p.name FROM price_log l LEFT JOIN products p USING(sku) "
                "WHERE l.sku=? ORDER BY l.id DESC LIMIT ?", (sku, limit))]
        return [dict(r) for r in c.execute(
            "SELECT l.*, p.name FROM price_log l LEFT JOIN products p USING(sku) "
            "ORDER BY l.id DESC LIMIT ?", (limit,))]


def set_image(sku, image):
    with conn() as c:
        c.execute("UPDATE products SET image=? WHERE sku=?", (image, sku))


def without_image(limit):
    with conn() as c:
        return [r["sku"] for r in c.execute(
            "SELECT sku FROM products WHERE image IS NULL ORDER BY enabled DESC, name LIMIT ?", (limit,))]


def image_stats():
    with conn() as c:
        r = c.execute("SELECT SUM(image IS NOT NULL AND image<>''), SUM(image IS NULL), COUNT(*) FROM products").fetchone()
        return {"ok": r[0] or 0, "left": r[1] or 0, "total": r[2] or 0}
