"""
Расходы Kaspi на один заказ и расчёт цены от себестоимости.

Источники (файлы от Kaspi, 2026):
  * комиссия по категориям — app/data/commissions.json (колонка «Комиссия с НДС»);
  * Kaspi Доставка — таблица «Стоимость Сервиса Kaspi Доставка c 1 января 2026 года»
    (тарифы без НДС, сверху добавляем НДС).
Если Kaspi поменяет тарифы — правим только этот файл.
"""
import json
import math
from functools import lru_cache
from pathlib import Path

VAT = 1.16               # НДС в Казахстане с 2026 года — 16%
DEFAULT_COMMISSION = 12.5  # % с НДС, если категорию не нашли

MODES = {"pickup": "Самовывоз", "city": "По городу", "kz": "По Казахстану", "express": "Express по городу"}
WEIGHTS = {"5": "до 5 кг", "15": "5–15 кг", "30": "15–30 кг", "60": "30–60 кг", "100": "60–100 кг", "999": "свыше 100 кг"}

# Заказы дешевле 10 000 ₸ — по сумме заказа, вес не важен: (до суммы, город, Казахстан, Express)
_BY_SUM = [
    (1000, 49.14, 49.14, 49.14),
    (3000, 149.14, 149.14, 149.14),
    (5000, 199.14, 199.14, 199.14),
    (10000, 699.14, 799.14, 799.14),
]
# От 10 000 ₸ — по весу
_BY_WEIGHT = {
    "5": (1099.14, 1299.14, 1699.14),
    "15": (1349.14, 1699.14, 1849.14),
    "30": (2299.14, 3599.14, 3149.14),
    "60": (2899.14, 5649.14, 3599.14),
    "100": (4149.14, 8549.14, 5599.14),
    "999": (6449.14, 11999.14, 8449.14),
}
_COL = {"city": 0, "kz": 1, "express": 2}


@lru_cache
def _table():
    path = Path(__file__).parent / "data" / "commissions.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"leaf": {}, "parent": {}}  # нет таблицы — берём комиссию по умолчанию


def commission_for(categories: list[str] | None) -> tuple[float, str | None]:
    """Комиссия (% с НДС) по цепочке категорий товара, от самой точной к общей."""
    t = _table()
    for name in reversed(categories or []):
        if name in t["leaf"]:
            return t["leaf"][name], name
        if name in t["parent"]:
            return t["parent"][name], name
    return DEFAULT_COMMISSION, None


def delivery(price: float, mode: str = "express", weight: str = "5") -> float:
    """Стоимость Kaspi Доставки за заказ, ₸ с НДС. Самовывоз — 0."""
    if mode not in _COL:
        return 0.0
    col = _COL[mode]
    if price < 10000:
        for limit, *fees in _BY_SUM:
            if price < limit:
                return round(fees[col] * VAT, 2)
    return round(_BY_WEIGHT.get(str(weight), _BY_WEIGHT["5"])[col] * VAT, 2)


def profit(price: float, cost: float, commission: float, mode: str = "express", weight: str = "5") -> float:
    """Чистыми с одной продажи: цена − себестоимость − комиссия − доставка."""
    return price - cost - price * commission / 100 - delivery(price, mode, weight)


# Границы, где меняется тариф доставки
_BANDS = [0, 1000, 3000, 5000, 10000, 10**9]


def price_for_margin(cost: float, margin_pct: float, commission: float,
                     mode: str = "express", weight: str = "5") -> int:
    """Минимальная цена, при которой прибыль = margin_pct % от себестоимости."""
    target = cost * (1 + margin_pct / 100)
    k = 1 - commission / 100
    best = None
    for lo, hi in zip(_BANDS, _BANDS[1:]):
        d = delivery(lo, mode, weight)
        p = max(lo, math.ceil((target + d) / k))
        if p < hi and profit(p, cost, commission, mode, weight) >= cost * margin_pct / 100 - 1e-6:
            best = p if best is None else min(best, p)
    return best


def calc(cost: float, commission: float, mode: str, weight: str,
         margin_min: float, margin_max: float, current: float | None = None) -> dict:
    """Всё для окна «Себестоимость»: мин/макс цена и прибыль при текущей цене."""
    def row(price):
        if not price:
            return None
        pr = profit(price, cost, commission, mode, weight)
        return {"price": price, "profit": round(pr), "margin": round(pr / cost * 100, 1) if cost else None,
                "commission": round(price * commission / 100), "delivery": round(delivery(price, mode, weight))}
    lo = price_for_margin(cost, margin_min, commission, mode, weight)
    hi = price_for_margin(cost, margin_max, commission, mode, weight)
    return {"min": row(lo), "max": row(hi), "current": row(current)}
