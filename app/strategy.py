"""Логика демпинга — чистая функция, без сети. Легко тестировать и менять."""
from dataclasses import dataclass


@dataclass
class Decision:
    new_price: int | None  # None = ничего не менять
    reason: str


def decide(current: int, competitor: int | None, min_price: int | None,
           max_price: int | None, step: int = 1) -> Decision:
    """
    competitor — самая низкая цена среди ДРУГИХ продавцов (без нас).
    Правила:
      1. Нет конкурентов -> поднимаемся до max_price.
      2. Цель = competitor - step, но в пределах [min_price, max_price].
      3. Если конкурент ниже нашего минимума -> стоим на min_price (не уходим в минус).
      4. Если мы уже дешевле конкурента с запасом больше step -> поднимаемся
         до competitor - step (не теряем маржу зря).
    """
    if not min_price:
        return Decision(None, "не задана минимальная цена — пропуск")
    max_price = max_price or current
    step = max(1, step or 1)

    if competitor is None:
        target, reason = max_price, "конкурентов нет — ставим максимум"
    else:
        target = competitor - step
        reason = f"конкурент {competitor} ₸ → ставим на {step} ₸ дешевле"
        if target < min_price:
            target, reason = min_price, f"конкурент {competitor} ₸ ниже минимума — держим минимум"

    target = max(min_price, min(target, max_price))
    if target == current:
        return Decision(None, "цена уже оптимальная")
    return Decision(target, reason)


def hit_floor(best: int | None, min_price: int | None, step: int = 1) -> bool:
    """Упёрлись в минимум: стать дешевле самой низкой цены можно только ниже «Мин»."""
    if best is None or not min_price:
        return False
    return best - max(1, step or 1) < min_price
