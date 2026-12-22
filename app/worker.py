"""Фоновый цикл демпинга: каждые CHECK_INTERVAL_SEC проверяет включённые товары."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, db, kaspi_auth, kaspi_client
from .strategy import decide, hit_floor

VERSION = "v14.1"
STATE = {"running": False, "last_cycle": None, "last_error": None, "needs_login": False}
_stop = threading.Event()
LOGIN_LOCK = threading.Lock()


def do_login():
    """Один вход за раз (панель и фоновый цикл не мешают друг другу)."""
    if not LOGIN_LOCK.acquire(blocking=False):
        raise RuntimeError("Вход уже идёт — смотрите окно Kaspi")
    try:
        kaspi_auth.login()
        STATE["needs_login"] = False
        STATE["last_error"] = None
    finally:
        LOGIN_LOCK.release()


def sync_offers():
    """Подтянуть список товаров из Кабинета в базу."""
    offers = kaspi_client.list_my_offers()
    for o in offers:
        db.upsert_offer(o["sku"], o["product_id"], o["name"], o["price"], o["stock"], o["avail_json"], o.get("image"),
                        o.get("preorder"))
    if offers:
        # Товары, которых нет среди активных, — сняты с продажи (остаток закончился)
        active = {o["sku"] for o in offers}
        for p in db.all_products():
            if p["sku"] not in active:
                db.save_check(p["sku"], cabinet_stock=0)
    return len(offers)


def _pre_text(days):
    return f"предзаказ {days} дн" if days else "в наличии"


def want_stock(p: dict):
    """Какой остаток держать: 0, если снят с продажи или нет у поставщика, иначе заданный."""
    return 0 if (p.get("supplier_out") or p.get("off_sale")) else p.get("stock")


def apply_stock(p: dict, reason: str) -> bool:
    """Отправить в Kaspi желаемые остаток и предзаказ (цена остаётся текущей)."""
    stock, pre = want_stock(p), p.get("preorder")
    if (stock is None and pre is None) or not p.get("current_price"):
        return False
    parts = []
    if stock is not None and stock != p.get("cabinet_stock"):
        parts.append(f"остаток {p.get('cabinet_stock')} → {stock} шт")
    if pre is not None and pre != (p.get("cabinet_preorder") or 0):
        parts.append(f"{_pre_text(p.get('cabinet_preorder'))} → {_pre_text(pre)}")
    applied = False
    if not config.DRY_RUN:
        kaspi_client.update_price(p["sku"], p, p["current_price"], stock=stock, preorder=pre)
        fields = {}
        if stock is not None:
            fields["cabinet_stock"] = stock
        if pre is not None:
            fields["cabinet_preorder"] = pre
        db.save_check(p["sku"], **fields)
        applied = True
    db.log_change(p["sku"], p["current_price"], p["current_price"],
                  f"{', '.join(parts) or 'остаток/предзаказ'} ({reason})", applied)
    return True


def apply_stock_all(reason="вручную") -> int:
    n = 0
    for p in db.all_products():
        try:
            n += apply_stock(p, reason)
        except kaspi_client.AuthError:
            raise
        except Exception as e:  # noqa: BLE001
            db.save_check(p["sku"], last_status=f"ошибка остатка: {e}")
    return n


def keep_stock():
    """Каждый цикл: подтягиваем товары из Кабинета и пополняем остаток, если он упал."""
    try:
        sync_offers()
    except kaspi_client.AuthError:
        raise
    except Exception as e:  # noqa: BLE001
        STATE["last_error"] = f"{time.strftime('%d.%m %H:%M')} не удалось обновить товары: {e}"
        return
    for p in db.all_products():
        want = want_stock(p)
        low = want is not None and p.get("cabinet_stock") is not None and p["cabinet_stock"] < want
        out = (p.get("supplier_out") or p.get("off_sale")) and (p.get("cabinet_stock") or 0) > 0
        pre_off = p.get("preorder") is not None and p.get("cabinet_preorder") is not None \
            and p["cabinet_preorder"] != p["preorder"]
        if out or low or pre_off:
            try:
                apply_stock(p, ("снят с продажи вручную" if p.get("off_sale") else "нет у поставщика — сняли с продажи") if out else
                            "пополнение после заказа" if low else "вернули дни предзаказа")
            except kaspi_client.AuthError:
                raise
            except Exception as e:  # noqa: BLE001
                db.save_check(p["sku"], last_status=f"ошибка остатка: {e}")


def process(p: dict):
    sku = p["sku"]
    try:
        now = time.time()
        if p.get("off_sale"):
            db.save_check(sku, last_status="снят с продажи вручную")
            return
        if p.get("supplier_out"):
            db.save_check(sku, last_status="снят с продажи: нет у поставщика")
            return
        if p.get("pause_until") and p["pause_until"] > now:
            until = time.strftime("%H:%M", time.localtime(p["pause_until"]))
            db.save_check(sku, last_status=f"пауза на максимуме до {until} (упёрлись в минимум)")
            return
        best = kaspi_client.best_price(p["product_id"])
        current = p["current_price"] or 0
        step = p.get("step") or 1
        bounce = p.get("bounce", 1) is None or bool(p.get("bounce", 1))
        if bounce and p.get("max_price") and hit_floor(best, p.get("min_price"), step):
            # Упёрлись в минимум: поднимаемся на максимум и ждём, потом снова демпингуем
            pause = config.BOUNCE_PAUSE_MIN
            reason = (f"самая низкая {best} ₸ — упёрлись в минимум {p['min_price']} ₸ → "
                      f"поднимаем на максимум, пауза {pause} мин")
            new = p["max_price"]
            applied = False
            if new != current:
                if not config.DRY_RUN:
                    kaspi_client.update_price(sku, p, new, stock=want_stock(p))
                    applied = True
                    db.save_check(sku, current_price=new)
                db.log_change(sku, current, new, reason, applied)
            if not config.DRY_RUN:
                db.update_fields(sku, pause_until=now + pause * 60)
            status = ("ИЗМЕНЕНО: " if applied else ("ТЕСТ (DRY_RUN): " if new != current else "")) + reason
            db.save_check(sku, competitor_price=best, competitor_name="самая низкая в Kaspi",
                          my_position=None, last_status=status)
            return
        if best is None:
            status, position = "Kaspi не дал «самую низкую цену» — держим", None
        elif best == current and (not p.get("max_price") or current <= p["max_price"]) \
                and (not p.get("min_price") or current >= p["min_price"]):
            # Самая низкая цена — наша (или вровень): ничего не трогаем
            status, position = "мы самые дешёвые (или вровень) — держим", 1
        else:
            position = 1 if best > current else None
            d = decide(current, best, p["min_price"], p["max_price"], p["step"])
            status = d.reason
            if d.new_price is not None:
                applied = False
                if not config.DRY_RUN:
                    kaspi_client.update_price(sku, p, d.new_price, stock=want_stock(p))
                    applied = True
                    db.save_check(sku, current_price=d.new_price)
                db.log_change(sku, p["current_price"], d.new_price, d.reason, applied)
                status = ("ИЗМЕНЕНО: " if applied else "ТЕСТ (DRY_RUN): ") + d.reason
        db.save_check(sku, competitor_price=best, competitor_name="самая низкая в Kaspi",
                      my_position=position, last_status=status)
    except kaspi_client.AuthError:
        db.save_check(sku, last_status="нужен повторный вход в Kaspi")
        raise
    except Exception as e:  # noqa: BLE001
        db.save_check(sku, last_status=f"ошибка: {e}")


def fill_images(limit=25):
    """Понемногу подтягиваем фото товаров (по 25 за цикл, чтобы не нагружать Kaspi)."""
    for sku in db.without_image(limit):
        try:
            img = kaspi_client.offer_image(sku)
            db.set_image(sku, img or "")
            STATE["img_info"] = f"{time.strftime('%H:%M')} фото: {'есть' if img else 'Kaspi не дал'} ({sku})"
        except kaspi_client.AuthError:
            raise
        except Exception as e:  # noqa: BLE001
            # не помечаем товар — попробуем в следующий раз
            STATE["img_info"] = f"{time.strftime('%H:%M')} ошибка фото: {e}"
            return


def cycle():
    keep_stock()
    fill_images()
    products = [p for p in db.enabled_products() if p["product_id"]]
    with ThreadPoolExecutor(max_workers=config.CONCURRENCY) as ex:
        list(ex.map(process, products))
    STATE["last_cycle"] = time.strftime("%Y-%m-%d %H:%M:%S")
    STATE["last_cycle_ts"] = time.time()


def loop():
    STATE["running"] = True
    while not _stop.is_set():
        try:
            cycle()
            STATE["last_error"] = None
        except kaspi_client.AuthError as e:
            STATE["needs_login"] = True
            STATE["last_error"] = str(e)
            try:
                do_login()
            except Exception as le:  # noqa: BLE001
                STATE["last_error"] = f"{time.strftime('%d.%m %H:%M')} Авто-вход не удался: {le}"
        except Exception as e:  # noqa: BLE001
            STATE["last_error"] = f"{time.strftime('%d.%m %H:%M')} {e}"
        _stop.wait(kaspi_client.jitter(config.CHECK_INTERVAL_SEC))
    STATE["running"] = False


def start():
    if not STATE["running"]:
        _stop.clear()
        threading.Thread(target=loop, daemon=True).start()


def stop():
    _stop.set()
