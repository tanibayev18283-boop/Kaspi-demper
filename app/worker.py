"""Фоновый цикл демпинга: каждые CHECK_INTERVAL_SEC проверяет включённые товары."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, db, kaspi_auth, kaspi_client
from .strategy import decide, hit_floor

VERSION = "v16"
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


def _is_pre(p: dict) -> bool:
    pre = p.get("preorder") if p.get("preorder") is not None else p.get("cabinet_preorder")
    return bool(pre)


PENDING_SEC = 480  # сколько ждём, пока Kaspi применит наше изменение (8 мин)


def _mark_sent(sku, price=None, stock=None):
    """Запомнить, что отправили в Kaspi — следующие синхронизации проверят, принял ли он."""
    db.save_check(sku, sent_price=price, sent_stock=stock, sent_ts=time.time(), conflict=None)


def _conflict_text(p, price, stock):
    got, want = [], []
    if p.get("sent_price") is not None and price != p["sent_price"]:
        want.append(f"цену {p['sent_price']} ₸"); got.append(f"{price} ₸")
    if p.get("sent_stock") is not None and stock != p["sent_stock"]:
        want.append(f"остаток {p['sent_stock']} шт"); got.append(f"{stock or 0} шт")
    return (f"⚠️ Kaspi не принял: бот отправил {', '.join(want)}, а в Kaspi {', '.join(got)}. "
            f"Возможно, цены/остатки меняет прайс-лист (XML) или другая программа. Бот не трогает товар, пока вы не нажмёте «Попробовать снова».")


def sync_offers():
    """Подтянуть товары из Кабинета.
    - Проверяем, принял ли Kaspi то, что бот отправил (иначе — предупреждение, без бесконечных повторов).
    - Замечаем заказы: остаток в Kaspi уменьшился сам."""
    offers = kaspi_client.list_my_offers()
    if not offers:
        return 0
    now = time.time()
    old = {p["sku"]: p for p in db.all_products()}
    for o in offers:
        sku, prev = o["sku"], old.get(o["sku"])
        if prev and prev.get("sent_ts"):
            ok = (prev.get("sent_price") is None or o["price"] == prev["sent_price"]) and \
                 (prev.get("sent_stock") is None or o["stock"] == prev["sent_stock"])
            if ok:
                db.save_check(sku, sent_ts=None)  # Kaspi подтвердил
            elif now - prev["sent_ts"] < PENDING_SEC:
                db.save_check(sku, archived=0)  # ещё обрабатывается — не затираем наши цифры
                continue
            else:
                msg = _conflict_text(prev, o["price"], o["stock"])
                db.save_check(sku, sent_ts=None, conflict=msg, last_status=msg)
                db.log_change(sku, prev.get("sent_price") or o["price"], o["price"], msg, False)
        elif prev:
            ext = []
            if prev.get("current_price") and o["price"] and o["price"] != prev["current_price"]:
                ext.append(f"цену {prev['current_price']} → {o['price']} ₸")
            if prev.get("cabinet_stock") is not None and o["stock"] is not None:
                if o["stock"] < prev["cabinet_stock"]:
                    db.log_change(sku, o["price"], o["price"],
                                  f"🛒 заказ: остаток {prev['cabinet_stock']} → {o['stock']} шт", True)
                elif o["stock"] > prev["cabinet_stock"] and not prev.get("archived"):
                    ext.append(f"остаток {prev['cabinet_stock']} → {o['stock']} шт")
            if ext:
                what = ", ".join(ext)
                if prev.get("ext_ts") and now - prev["ext_ts"] < 3 * 3600:
                    msg = (f"⚠️ Цену/остаток постоянно меняют не через бота ({what}). Скорее всего, в кабинете Kaspi "
                           f"включена загрузка прайс-листа (XML) или работает другая программа. Бот остановил этот товар, "
                           f"чтобы не спорить. Уберите товар из прайс-листа и нажмите «Попробовать снова».")
                    db.save_check(sku, conflict=msg, last_status=msg, ext_ts=None)
                    db.log_change(sku, prev.get("current_price"), o["price"], msg, False)
                else:
                    db.save_check(sku, ext_ts=now)
                    db.log_change(sku, prev.get("current_price"), o["price"],
                                  f"✋ изменили не через бота: {what} (вы в кабинете или прайс-лист)", False)
        db.upsert_offer(sku, o["product_id"], o["name"], o["price"], o["stock"], o["avail_json"], o.get("image"),
                        o.get("preorder"))
        db.save_check(sku, archived=0)
    active = {o["sku"] for o in offers}
    for sku, p in old.items():
        if sku in active:
            continue
        if p.get("sent_ts") and (p.get("sent_stock") or 0) > 0:
            if now - p["sent_ts"] < PENDING_SEC:
                continue  # возвращаем в продажу — Kaspi ещё обрабатывает
            msg = (f"⚠️ Kaspi не вернул товар в продажу (отправили {p['sent_stock']} шт). "
                   f"Проверьте товар в кабинете Kaspi и нажмите «Попробовать снова».")
            db.save_check(sku, sent_ts=None, conflict=msg, last_status=msg, cabinet_stock=0, archived=1)
            db.log_change(sku, p.get("current_price"), p.get("current_price"), msg, False)
            continue
        if p.get("sent_ts"):
            db.save_check(sku, sent_ts=None)  # сняли сами — подтверждено
        elif (p.get("cabinet_stock") or 0) > 0 and not (p.get("off_sale") or p.get("supplier_out")):
            db.log_change(sku, p.get("current_price"), p.get("current_price"),
                          f"🛒 закончился: остаток {p['cabinet_stock']} → 0, Kaspi снял с продажи", True)
        db.save_check(sku, cabinet_stock=0, archived=1)
    return len(offers)


def sync_archive():
    """Товары из архива Кабинета (сняты с продажи) — чтобы их можно было вернуть из панели."""
    try:
        items = kaspi_client.list_my_offers(active=False)
    except kaspi_client.AuthError:
        raise
    except Exception as e:  # noqa: BLE001
        STATE["archive_info"] = f"{time.strftime('%d.%m %H:%M')} архив не загрузился: {e}"
        return 0
    active = {p["sku"] for p in db.all_products() if not p.get("archived")}
    n = 0
    for o in items:
        if o["sku"] in active:
            continue
        db.upsert_offer(o["sku"], o["product_id"], o["name"], o["price"], 0, o["avail_json"], o.get("image"),
                        o.get("preorder"))
        db.save_check(o["sku"], archived=1)
        n += 1
    STATE["archive_info"] = f"{time.strftime('%d.%m %H:%M')} в архиве Kaspi: {n} товаров"
    STATE["archive_ts"] = time.time()
    return n


def _pre_text(days):
    return f"предзаказ {days} дн" if days else "в наличии"


def want_stock(p: dict):
    """Какой остаток бот держит сам.
    Снят с продажи / нет у поставщика -> 0.
    Предзаказ -> заданный (товара физически нет, пополняем после каждого заказа).
    В наличии -> None: остаток реальный, Kaspi сам уменьшает его при заказе, бот не трогает."""
    if p.get("supplier_out") or p.get("off_sale"):
        return 0
    if _is_pre(p):
        return p.get("stock")
    return None


def _price_stock(p: dict):
    """Остаток вместе с новой ценой. None = склады как в Кабинете (реальный остаток не трогаем)."""
    return want_stock(p)


def apply_stock(p: dict, reason: str, stock: int | None = None) -> bool:
    """Отправить в Kaspi остаток и предзаказ (цена остаётся текущей).
    stock — явно заданный остаток (вручную), иначе тот, что держит бот."""
    if stock is None:
        stock = want_stock(p)
    pre = p.get("preorder")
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
        _mark_sent(p["sku"], None, stock)
        fields = {}
        if stock is not None:
            fields["cabinet_stock"] = stock
            if stock > 0:
                fields["archived"] = 0
        if pre is not None:
            fields["cabinet_preorder"] = pre
        db.save_check(p["sku"], **fields)
        applied = True
    db.log_change(p["sku"], p["current_price"], p["current_price"],
                  f"{', '.join(parts) or 'остаток/предзаказ'} ({reason})", applied)
    return True


def apply_stock_all(reason="вручную", stock: int | None = None) -> int:
    n = 0
    for p in db.all_products():
        if p.get("off_sale") or p.get("supplier_out"):
            continue
        try:
            n += apply_stock(p, reason, stock)
        except kaspi_client.AuthError:
            raise
        except Exception as e:  # noqa: BLE001
            db.save_check(p["sku"], last_status=f"ошибка остатка: {e}")
    return n


def keep_stock():
    """Каждый цикл: подтягиваем товары из Кабинета.
    Пополняем остаток только у предзаказа; снятые с продажи держим на 0."""
    try:
        sync_offers()
        if time.time() - STATE.get("archive_ts", 0) > 3600:  # архив — раз в час
            sync_archive()
    except kaspi_client.AuthError:
        raise
    except Exception as e:  # noqa: BLE001
        STATE["last_error"] = f"{time.strftime('%d.%m %H:%M')} не удалось обновить товары: {e}"
        return
    for p in db.all_products():
        if p.get("conflict") or p.get("sent_ts"):
            continue  # ждём подтверждения Kaspi или решения человека
        want = want_stock(p)
        off = p.get("supplier_out") or p.get("off_sale")
        out = off and (p.get("cabinet_stock") or 0) > 0
        low = not off and want is not None and p.get("cabinet_stock") is not None \
            and p["cabinet_stock"] < want and not p.get("archived")
        low = low or (not off and want and p.get("archived"))  # предзаказ закончился — вернуть
        pre_off = not off and not p.get("archived") and p.get("preorder") is not None \
            and p.get("cabinet_preorder") is not None and p["cabinet_preorder"] != p["preorder"]
        if out or low or pre_off:
            try:
                apply_stock(p, ("снят с продажи вручную" if p.get("off_sale") else "нет у поставщика — сняли с продажи")
                            if out else "предзаказ: пополнение после заказа" if low else "вернули дни предзаказа")
            except kaspi_client.AuthError:
                raise
            except Exception as e:  # noqa: BLE001
                db.save_check(p["sku"], last_status=f"ошибка остатка: {e}")


def process(p: dict):
    sku = p["sku"]
    try:
        now = time.time()
        if p.get("conflict"):
            db.save_check(sku, last_status=p["conflict"])
            return
        if p.get("sent_ts"):
            db.save_check(sku, last_status="⏳ ждём, пока Kaspi применит изменение")
            return
        if p.get("off_sale"):
            db.save_check(sku, last_status="снят с продажи вручную")
            return
        if p.get("supplier_out"):
            db.save_check(sku, last_status="снят с продажи: нет у поставщика")
            return
        if p.get("archived") and not _is_pre(p):
            db.save_check(sku, last_status="нет в продаже (остаток 0) — демпинг ждёт")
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
                    kaspi_client.update_price(sku, p, new, stock=_price_stock(p))
                    _mark_sent(sku, new, _price_stock(p))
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
                    kaspi_client.update_price(sku, p, d.new_price, stock=_price_stock(p))
                    _mark_sent(sku, d.new_price, _price_stock(p))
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
