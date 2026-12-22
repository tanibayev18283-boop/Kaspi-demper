"""
HTTP-клиент к Kaspi.

ВНИМАНИЕ: это НЕофициальные внутренние эндпоинты, которыми пользуется сам сайт
и Кабинет продавца. Официального API для смены цены у Kaspi нет (официальный
API — только для заказов). Kaspi может поменять эти адреса — тогда правим
только этот файл. Все URL собраны в одном месте ниже.
"""
import json
import random

import httpx

from . import config, kaspi_auth

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")

# --- Кабинет продавца (нужна авторизация) ---
MC_OFFERS_URL = "https://mc.shop.kaspi.kz/bff/offer-view/list"
MC_PRICE_UPDATE_URL = "https://mc.shop.kaspi.kz/pricefeed/upload/merchant/process"
# «Самая низкая цена» — то же, что Кабинет показывает в «Изменить цену и остатки»
MC_BEST_PRICE_URL = "https://mc.shop.kaspi.kz/price/trends/api/v1/mc/last-best-price"
# --- Публичная витрина (без авторизации): предложения всех продавцов по товару ---
PUBLIC_OFFERS_URL = "https://kaspi.kz/yml/offer-view/offers/{product_id}"


class AuthError(Exception):
    pass


def _cabinet_client() -> httpx.Client:
    jar = httpx.Cookies()
    for c in kaspi_auth.load_cookies():
        jar.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
    return httpx.Client(cookies=jar, timeout=20, headers={
        "User-Agent": UA, "Accept": "application/json",
        "Origin": "https://kaspi.kz", "Referer": "https://kaspi.kz/",
        "x-auth-version": "3",
    })


def _check(r: httpx.Response):
    if r.status_code in (401, 403) or "idmc.shop.kaspi.kz/login" in str(r.url):
        raise AuthError("Сессия Kaspi истекла — нужен повторный вход")
    r.raise_for_status()


def list_my_offers(active: bool = True) -> list[dict]:
    """Ваши товары из Кабинета (active=False — архив, снятые с продажи): sku, product_id, name, price."""
    out, page = [], 0
    with _cabinet_client() as c:
        while True:
            r = c.get(MC_OFFERS_URL, params={"m": config.KASPI_MERCHANT_ID, "p": page, "l": 50, "a": "true" if active else "false"})
            _check(r)
            items = r.json().get("data", [])
            for it in items:
                prices = it.get("cityPrices") or []
                price = next((p.get("value") for p in prices if str(p.get("cityId")) == config.CITY_ID),
                             it.get("minPrice") or it.get("price"))
                avail = it.get("availabilities") or it.get("stores") or []
                counts = [a.get("stockCount") for a in avail if isinstance(a, dict) and a.get("stockCount") is not None]
                stock = sum(int(x) for x in counts) if counts else None
                pre = [a.get("preOrder") for a in avail if isinstance(a, dict) and a.get("preOrder") is not None]
                preorder = max(int(x) for x in pre) if pre else None
                out.append({
                    "sku": it.get("sku"),
                    "product_id": str(it.get("masterSku") or it.get("productId") or ""),
                    "name": it.get("masterTitle") or it.get("title") or it.get("name"),
                    "price": int(price) if price else None,
                    "stock": stock,
                    "preorder": preorder,
                    "avail_json": json.dumps(avail, ensure_ascii=False) if avail else None,
                    "image": _image(it),
                    "raw": it,
                })
            if len(items) < 50:
                break
            page += 1
    return out


CDN = "https://resources.cdn-kaspi.kz/img/m/p/"


def image_url(v: str | None) -> str | None:
    """«p20/p2b/187927382.jpg» → полная ссылка на маленькое фото в CDN Kaspi."""
    if not v:
        return v
    if v.startswith("http"):
        return v
    return CDN + v.lstrip("/") + "?format=gallery-small"


def _image(it: dict) -> str | None:
    """Ссылка на фото товара, если Кабинет её прислал."""
    for key in ("image", "imageUrl", "primaryImage", "previewImgUrl"):
        v = it.get(key)
        if isinstance(v, dict):
            v = v.get("url") or v.get("small") or v.get("medium")
        if isinstance(v, str) and v:
            return image_url(v)
    imgs = it.get("images") or []
    if imgs and isinstance(imgs[0], str):
        return image_url(imgs[0])
    if imgs and isinstance(imgs[0], dict):
        return image_url(imgs[0].get("url") or imgs[0].get("small"))
    return None


MC_EDIT_PRICE_URL = "https://mc.shop.kaspi.kz/bff/offer-view/edit-price"


def offer_image(sku: str) -> str | None:
    """Фото товара — из того же окна «Цена и остатки» в Кабинете."""
    with _cabinet_client() as c:
        r = c.get(MC_EDIT_PRICE_URL, params={"m": config.KASPI_MERCHANT_ID, "s": sku})
        _check(r)
        return (r.json() or {}).get("image")


MC_DETAILS_URL = "https://mc.shop.kaspi.kz/bff/offer-view/details"


def offer_categories(sku: str) -> list[str]:
    """Цепочка категорий товара по-русски (для комиссии Kaspi)."""
    with _cabinet_client() as c:
        r = c.get(MC_DETAILS_URL, params={"m": config.KASPI_MERCHANT_ID, "s": sku})
        _check(r)
        j = r.json() or {}
    mp = j.get("masterProduct") or {}
    card = mp.get("card") if isinstance(mp, dict) else None
    for src in (j, mp, card or {}):
        for key in ("category", "categoryRu"):
            v = src.get(key) if isinstance(src, dict) else None
            if isinstance(v, list) and v:
                return [str(x) for x in v]
    return []


def best_price(master_sku: str) -> int | None:
    """Самая низкая цена по товару из Кабинета (ваш авторизованный доступ)."""
    with _cabinet_client() as c:
        r = c.get(MC_BEST_PRICE_URL, params={"masterSku": master_sku})
        _check(r)
        v = (r.json() or {}).get("bestPrice")
    return int(round(float(v))) if v else None


def competitor_offers(product_id: str) -> list[dict]:
    """Список продавцов по товару, отсортированный по цене."""
    body = {
        "cityId": config.CITY_ID, "id": product_id, "merchantUID": [],
        "limit": 64, "page": 0, "sortOption": "PRICE", "highRating": None,
        "searchText": None, "zoneId": ["Magnum_ZONE1"], "installationId": "-1",
    }
    headers = {
        "User-Agent": UA, "Accept": "application/json, text/*",
        "Content-Type": "application/json; charset=UTF-8",
        "Referer": f"https://kaspi.kz/shop/p/-{product_id}/?c={config.CITY_ID}",
        "Origin": "https://kaspi.kz", "X-KS-City": config.CITY_ID,
    }
    r = httpx.post(PUBLIC_OFFERS_URL.format(product_id=product_id), json=body, headers=headers, timeout=20)
    r.raise_for_status()
    offers = r.json().get("offers", [])
    return sorted(
        [{"merchant_id": str(o.get("merchantId")), "name": o.get("merchantName"), "price": int(o.get("price", 0))}
         for o in offers if o.get("price")],
        key=lambda o: o["price"],
    )


def _availabilities(product: dict, stock: int | None, preorder: int | None = None) -> list[dict]:
    """Склады товара: берём сохранённые из Кабинета, при необходимости ставим остаток."""
    avail = []
    if product.get("avail_json"):
        try:
            avail = [dict(a) for a in json.loads(product["avail_json"]) if isinstance(a, dict)]
        except ValueError:
            avail = []
    if not avail:
        avail = [{"available": "yes", "storeId": f"{config.KASPI_MERCHANT_ID}_PP1",
                  "stockCount": stock if stock is not None else (product.get("cabinet_stock") or 1)}]
    if stock is not None:
        # stock — ОБЩИЙ остаток. Если складов несколько (PP1, PP2…), кладём его на первый склад,
        # остальным 0 — иначе каждый склад получил бы полный остаток и в сумме вышло бы больше.
        avail.sort(key=lambda a: str(a.get("storeId") or ""))
        for i, a in enumerate(avail):
            cnt = stock if i == 0 else 0
            a["available"] = "yes" if cnt > 0 else "no"  # 0 = не продаём с этого склада
            a["stockCount"] = cnt
    if preorder is not None:
        # дни предзаказа: 0 = в наличии, N = доставка через N дней
        for a in avail:
            a["preOrder"] = int(preorder)
    return avail


LAST_UPLOAD = {"text": None}


def update_price(sku: str, product: dict, new_price: int, stock: int | None = None,
                 preorder: int | None = None) -> None:
    """Меняет цену (и, если задан, остаток) через Кабинет продавца."""
    payload = {
        "merchantUid": config.KASPI_MERCHANT_ID,
        "sku": sku,
        "model": product.get("name"),
        "availabilities": _availabilities(product, stock, preorder if preorder is not None else product.get("preorder")),
        "cityPrices": [{"cityId": config.CITY_ID, "value": new_price}],
    }
    with _cabinet_client() as c:
        r = c.post(MC_PRICE_UPDATE_URL, json=payload)
        _check(r)
    LAST_UPLOAD["text"] = f"{sku} → {r.status_code}: {r.text[:300]}"
    try:
        body = r.json()
    except ValueError:
        return
    if isinstance(body, dict):
        bad = body.get("errors") or body.get("error") or body.get("success") is False \
            or str(body.get("status", "")).upper() in ("ERROR", "FAILED", "FAIL", "REJECTED")
        if bad:
            raise RuntimeError(f"Kaspi отклонил изменение: {r.text[:200]}")


def jitter(seconds: float) -> float:
    """Небольшой разброс интервала, чтобы запросы не шли «по метроному»."""
    return seconds * random.uniform(0.85, 1.15)
