"""Веб-панель: список товаров, настройки мин/макс цены, журнал, вход в Kaspi."""
import re
import secrets
import time
import threading

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config, db, discover, fees, kaspi_auth, kaspi_client, worker

app = FastAPI(title="Kaspi Demper")
templates = Jinja2Templates(directory=str(config.BASE_DIR / "app" / "templates"))
app.mount("/static", StaticFiles(directory=str(config.BASE_DIR / "app" / "static")), name="static")
security = HTTPBasic()
FLASH: dict = {"msg": None}


def auth(creds: HTTPBasicCredentials = Depends(security)):
    if not secrets.compare_digest(creds.password, config.PANEL_PASSWORD):
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})


@app.on_event("startup")
def _startup():
    db.init()
    worker.start()


def back(msg=None):
    FLASH["msg"] = msg
    return RedirectResponse("/", status_code=303)


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(auth)])
def app_page(request: Request):
    return templates.TemplateResponse(request, "app.html", {"version": worker.VERSION})


def index(request: Request):
    msg, FLASH["msg"] = FLASH["msg"], None
    return templates.TemplateResponse(request, "index.html", {
        "products": db.all_products(), "log": db.recent_log(50), "state": worker.STATE,
        "cfg": config, "msg": msg, "version": worker.VERSION, "login_log": kaspi_auth.LOGIN_LOG, "has_snap": kaspi_auth.screenshot_path().exists(), "has_cookies": bool(kaspi_auth.load_cookies()),
    })


@app.post("/login", dependencies=[Depends(auth)])
def do_login():
    def run():
        try:
            worker.do_login()
            FLASH["msg"] = "Вход в Kaspi выполнен"
        except Exception as e:  # noqa: BLE001
            FLASH["msg"] = f"Ошибка входа: {e}"
    threading.Thread(target=run, daemon=True).start()
    return back("Вход запущен… если Kaspi пришлёт код на почту — введите его ниже (или он подтянется по IMAP).")


@app.post("/code", dependencies=[Depends(auth)])
def manual_code(code: str = Form(...)):
    kaspi_auth.MANUAL_CODE["code"] = code.strip()
    return back("Код передан")


@app.post("/sync", dependencies=[Depends(auth)])
def sync():
    try:
        return back(f"Загружено товаров: {worker.sync_offers()}")
    except Exception as e:  # noqa: BLE001
        return back(f"Ошибка загрузки товаров: {e}")


@app.post("/product/{sku}", dependencies=[Depends(auth)])
def save_product(sku: str, min_price: int = Form(0), max_price: int = Form(0),
                 step: int = Form(1), enabled: str | None = Form(None), stock: str = Form("")):
    stock_val = int(stock) if stock.strip().isdigit() else None
    old = db.get_product(sku) or {}
    db.update_settings(sku, min_price or None, max_price or None, step, enabled == "on", stock_val)
    if stock_val is not None and stock_val != old.get("stock"):
        try:
            worker.apply_stock(db.get_product(sku), "вручную")
            return back(f"Сохранено, остаток {stock_val} шт отправлен в Kaspi")
        except Exception as e:  # noqa: BLE001
            return back(f"Сохранено, но остаток не отправлен: {e}")
    return back("Сохранено")


@app.post("/stock-all", dependencies=[Depends(auth)])
def stock_all(stock: str = Form("")):
    if not stock.strip().isdigit():
        return back("Введите число")
    db.set_stock_all(int(stock))

    def run():
        try:
            FLASH["msg"] = f"Остаток {stock} шт отправлен для {worker.apply_stock_all(stock=int(stock))} товаров"
        except Exception as e:  # noqa: BLE001
            FLASH["msg"] = f"Ошибка отправки остатков: {e}"
    threading.Thread(target=run, daemon=True).start()
    return back(f"Ставлю остаток {stock} шт всем товарам… обновите страницу через минуту")


@app.post("/run-now", dependencies=[Depends(auth)])
def run_now():
    threading.Thread(target=worker.cycle, daemon=True).start()
    return back("Проверка запущена")


@app.get("/login-screen", dependencies=[Depends(auth)])
def login_screen():
    path = kaspi_auth.screenshot_path()
    if not path.exists():
        raise HTTPException(404, "Снимка пока нет")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/discover", dependencies=[Depends(auth)])
def discover_start():
    prods = db.enabled_products() or db.all_products()
    if not prods:
        return back("Сначала загрузите товары")
    p = prods[0]

    if discover.STATE["running"]:
        return RedirectResponse("/discover", status_code=303)

    def run():
        if not worker.LOGIN_LOCK.acquire(blocking=False):
            discover.log("браузер занят (идёт вход) — попробуйте через минуту")
            return
        try:
            discover.run(p.get("name") or "", p["sku"])
        finally:
            worker.LOGIN_LOCK.release()
    threading.Thread(target=run, daemon=True).start()
    return RedirectResponse("/discover", status_code=303)


@app.get("/discover", response_class=HTMLResponse, dependencies=[Depends(auth)])
def discover_page(request: Request):
    return templates.TemplateResponse(request, "discover.html", {"res": discover.load(), "live": discover.LOG, "running": discover.STATE["running"]})


@app.get("/discover/{name}", dependencies=[Depends(auth)])
def discover_shot(name: str):
    if not re.fullmatch(r"step\d\.png", name):
        raise HTTPException(404)
    path = discover.out_dir() / name
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


# ================= Мобильная панель (v9): JSON API =================
from fastapi import Body  # noqa: E402


def _status(p: dict) -> str:
    """Цветная метка товара: off / err / cheap / min / adj."""
    st = (p.get("last_status") or "").lower()
    if p.get("conflict"):
        return "err"
    if not p.get("enabled"):
        return "off"
    if p.get("pause_until") and p["pause_until"] > time.time():
        return "pause"
    if st.startswith("ошибка") or "нужен" in st or "не задана" in st:
        return "err"
    cur, best, mn = p.get("current_price"), p.get("competitor_price"), p.get("min_price")
    if best is not None and cur is not None and best >= cur:
        return "cheap"
    if mn and cur == mn and best is not None and best < cur:
        return "min"
    return "adj"


LOW_STOCK = 2


def _low(p):
    s = p.get("cabinet_stock")
    return s is not None and s <= LOW_STOCK


@app.get("/api/state", dependencies=[Depends(auth)])
def api_state():
    prods = db.all_products()
    counts = {"all": len(prods), "on": 0, "off": 0, "cheap": 0, "min": 0, "err": 0, "adj": 0, "low": 0, "pause": 0}
    for p in prods:
        s = _status(p)
        counts[s] += 1
        counts["on"] += s != "off"
        counts["low"] += _low(p)
    counts["min"] += counts["pause"]
    msg, FLASH["msg"] = FLASH["msg"], None
    return {
        "version": worker.VERSION, "running": worker.STATE["running"], "last_cycle": worker.STATE["last_cycle"], "last_cycle_ts": worker.STATE.get("last_cycle_ts"),
        "last_error": worker.STATE["last_error"], "needs_login": worker.STATE["needs_login"],
        "has_cookies": bool(kaspi_auth.load_cookies()), "dry_run": config.DRY_RUN,
        "interval": config.CHECK_INTERVAL_SEC, "counts": counts, "msg": msg,
        "img": db.image_stats(), "img_info": worker.STATE.get("img_info"),
        "last_upload": kaspi_client.LAST_UPLOAD.get("text"), "archive_info": worker.STATE.get("archive_info"),
        "login_log": kaspi_auth.LOGIN_LOG[-15:], "has_snap": kaspi_auth.screenshot_path().exists(),
    }


@app.get("/api/products", dependencies=[Depends(auth)])
def api_products(q: str = "", f: str = "all", sort: str = "name", offset: int = 0, limit: int = 30):
    prods = db.all_products()
    for p in prods:
        p["st"] = _status(p)
        p["low"] = _low(p)
        p["image"] = kaspi_client.image_url(p.get("image"))
        if p.get("cost") and p.get("current_price"):
            p["profit"] = round(fees.profit(p["current_price"], p["cost"], _commission(p),
                                            p.get("delivery_mode") or "express", p.get("weight") or "5"))
        p.pop("avail_json", None)
    if q.strip():
        words = q.lower().split()
        prods = [p for p in prods if all(w in f"{p.get('name') or ''} {p['sku']}".lower() for w in words)]
    filters = {
        "on": lambda p: p["st"] != "off", "off": lambda p: p["st"] == "off",
        "cheap": lambda p: p["st"] == "cheap", "notcheap": lambda p: p["st"] in ("adj", "min"),
        "min": lambda p: p["st"] in ("min", "pause"), "err": lambda p: p["st"] == "err", "low": lambda p: p["low"],
        "pre": lambda p: bool(p.get("preorder") or (p.get("preorder") is None and p.get("cabinet_preorder"))),
        "offsale": lambda p: bool(p.get("off_sale") or p.get("supplier_out") or p.get("archived")),
    }
    if f in filters:
        prods = [p for p in prods if filters[f](p)]
    keys = {
        "name": (lambda p: (not p.get("enabled"), (p.get("name") or "").lower()), False),
        "price_asc": (lambda p: p.get("current_price") or 0, False),
        "price_desc": (lambda p: p.get("current_price") or 0, True),
        "changed": (lambda p: p.get("last_change") or "", True),
        "stock": (lambda p: p.get("cabinet_stock") if p.get("cabinet_stock") is not None else 10**9, False),
    }
    key, rev = keys.get(sort, keys["name"])
    prods.sort(key=key, reverse=rev)
    return {"total": len(prods), "items": prods[offset:offset + limit]}


@app.get("/api/log", dependencies=[Depends(auth)])
def api_log(sku: str | None = None, limit: int = 50):
    return db.recent_log(limit, sku)


def _num(v):
    if v is None or v == "":
        return None
    return int(float(v))


@app.post("/api/product/{sku}", dependencies=[Depends(auth)])
def api_product(sku: str, data: dict = Body(...)):
    old = db.get_product(sku)
    if not old:
        raise HTTPException(404, "Товар не найден")
    fields = {}
    for k in ("min_price", "max_price", "step", "stock"):
        if k in data:
            fields[k] = _num(data[k])
    if "enabled" in data:
        fields["enabled"] = int(bool(data["enabled"]))
    if "bounce" in data:
        fields["bounce"] = int(bool(data["bounce"]))
    if "preorder" in data:
        d = _num(data["preorder"])
        fields["preorder"] = max(0, min(d, 60)) if d else 0
    if data.get("resume"):
        fields["pause_until"] = None
    if data.get("resume") or any(k in data for k in ("min_price", "max_price")):
        fields["conflict"] = None  # человек посмотрел и сохранил — пробуем снова
        fields["sent_ts"] = None
        fields["ext_ts"] = None
    if "off_sale" in data:
        fields["off_sale"] = int(bool(data["off_sale"]))
        if not fields["off_sale"] and fields.get("stock") is None:
            fields["stock"] = old.get("stock") or 1  # сколько вернуть в продажу
    if fields.get("step") is not None and fields["step"] < 1:
        fields["step"] = 1
    db.update_fields(sku, **fields)
    msg = "Сохранено"
    if fields.get("enabled") and not (fields.get("min_price") or old.get("min_price")):
        msg = "Демпинг включён, но не задан «Мин» — бот пропустит товар"
    stock_changed = "stock" in fields and fields["stock"] is not None \
        and (fields["stock"] != old.get("stock") or fields["stock"] != old.get("cabinet_stock"))
    pre_changed = "preorder" in fields and fields["preorder"] != old.get("preorder")
    sale_changed = "off_sale" in fields and fields["off_sale"] != (old.get("off_sale") or 0)
    if sale_changed:
        try:
            if fields["off_sale"]:
                worker.apply_stock(db.get_product(sku), "снят с продажи вручную")
            else:
                worker.apply_stock(db.get_product(sku), "вернули в продажу", stock=fields["stock"])
            msg = "Снят с продажи — бот его не вернёт" if fields["off_sale"] else "Возвращён в продажу"
        except Exception as e:  # noqa: BLE001
            msg = f"Сохранено, Kaspi пока не ответил ({e}) — бот повторит сам"
        return {"ok": True, "msg": msg, "product": db.get_product(sku)}
    if stock_changed or pre_changed:
        try:
            worker.apply_stock(db.get_product(sku), "вручную", stock=fields.get("stock") if stock_changed else None)
            what = []
            if stock_changed:
                what.append(f"остаток {fields['stock']} шт")
            if pre_changed:
                what.append(f"предзаказ {fields['preorder']} дн" if fields["preorder"] else "предзаказ выключен")
            msg = "Сохранено, в Kaspi отправлено: " + ", ".join(what)
        except Exception as e:  # noqa: BLE001
            msg = f"Сохранено, но в Kaspi не отправлено: {e}"
    return {"ok": True, "msg": msg, "product": db.get_product(sku)}


@app.post("/api/bulk", dependencies=[Depends(auth)])
def api_bulk(data: dict = Body(...)):
    skus, action, val = data.get("skus") or [], data.get("action"), data.get("value")
    n = 0
    stock_skus = []
    stock_vals = {}
    for sku in skus:
        p = db.get_product(sku)
        if not p:
            continue
        cur = p.get("current_price") or 0
        if action == "enable":
            db.update_fields(sku, enabled=1)
        elif action == "disable":
            db.update_fields(sku, enabled=0)
        elif action == "min_pct" and cur:
            db.update_fields(sku, min_price=round(cur * (1 - float(val) / 100)))
        elif action == "max_pct" and cur:
            db.update_fields(sku, max_price=round(cur * (1 + float(val) / 100)))
        elif action == "stock" and _num(val) is not None:
            db.update_fields(sku, stock=_num(val))
            stock_skus.append(sku)
            stock_vals[sku] = _num(val)
        elif action in ("offsale", "onsale"):
            off = action == "offsale"
            db.update_fields(sku, off_sale=int(off), **({"stock": p.get("stock") or 1} if not off else {}))
            stock_skus.append(sku)
            if not off:
                stock_vals[sku] = p.get("stock") or 1
        elif action == "preorder" and _num(val) is not None:
            db.update_fields(sku, preorder=max(0, min(_num(val), 60)))
            stock_skus.append(sku)
        else:
            continue
        n += 1
    if stock_skus:
        def run():
            ok = 0
            for s in stock_skus:
                try:
                    ok += worker.apply_stock(db.get_product(s), "вручную, массово", stock_vals.get(s))
                except Exception as e:  # noqa: BLE001
                    db.save_check(s, last_status=f"ошибка остатка: {e}")
            FLASH["msg"] = f"Остаток/предзаказ отправлен в Kaspi для {ok} товаров"
        threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "msg": f"Готово: {n} товаров"}


@app.post("/api/mode", dependencies=[Depends(auth)])
def api_mode(data: dict = Body(...)):
    """Переключить ТЕСТ/БОЕВОЙ и запомнить в .env."""
    config.DRY_RUN = bool(data.get("dry_run"))
    env = config.BASE_DIR / ".env"
    line = f"DRY_RUN={1 if config.DRY_RUN else 0}"
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    lines = [ln for ln in lines if not ln.strip().startswith("DRY_RUN=")] + [line]
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"ok": True, "msg": "Режим: ТЕСТ (цены не меняются)" if config.DRY_RUN else "Режим: БОЕВОЙ"}


# ---------- Проверка поставщиков (ссылка без пароля, для облачного телефона) ----------
def check_token() -> str:
    """Секретная часть ссылки. Хранится на сервере в data/check_token.txt."""
    f = config.DB_PATH.parent / "check_token.txt"
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(secrets.token_urlsafe(12))
    return f.read_text().strip()


def _token_ok(token: str):
    if not secrets.compare_digest(token, check_token()):
        raise HTTPException(404)


def _check_items():
    items = []
    for p in db.all_products():
        pre = p.get("preorder") if p.get("preorder") is not None else p.get("cabinet_preorder")
        if pre or p.get("supplier_out"):
            items.append({"sku": p["sku"], "name": p.get("name"), "price": p.get("current_price"),
                          "cost": p.get("cost"), "image": kaspi_client.image_url(p.get("image")),
                          "out": bool(p.get("supplier_out")), "url": p.get("supplier_url") or "",
                          "ts": p.get("supplier_ts") or "", "stock": p.get("cabinet_stock")})
    items.sort(key=lambda i: (not i["out"], i["ts"], (i["name"] or "").lower()))
    return items


def set_supplier(sku: str, out: bool | None = None, url: str | None = None):
    p = db.get_product(sku)
    if not p:
        raise HTTPException(404, "Товар не найден")
    fields = {}
    if url is not None:
        fields["supplier_url"] = url.strip()[:500]
    if out is not None:
        fields["supplier_out"] = 1 if out else 0
        fields["supplier_ts"] = time.strftime("%d.%m %H:%M")
        if not out and p.get("stock") is None:
            fields["stock"] = 1  # чтобы бот знал, сколько вернуть в продажу
    db.update_fields(sku, **fields)
    if out is not None and out != bool(p.get("supplier_out")):
        p = db.get_product(sku)
        try:
            worker.apply_stock(p, "нет у поставщика — сняли с продажи" if out else "поставщик снова есть — вернули")
        except Exception as e:  # noqa: BLE001  — бот повторит в следующем цикле
            db.save_check(sku, last_status=f"ошибка остатка: {e}")
    return {"ok": True}


@app.get("/check/{token}", response_class=HTMLResponse)
def check_page(token: str, request: Request):
    _token_ok(token)
    return templates.TemplateResponse(request, "check.html", {"items": _check_items(), "token": token})


@app.post("/check/{token}/{sku}")
def check_set(token: str, sku: str, data: dict = Body(...)):
    _token_ok(token)
    return set_supplier(sku, data.get("out"), data.get("url"))


# ---------- Файл для помощника (выгрузить список / загрузить результат) ----------
CSV_HEAD = ["артикул", "название", "цена_kaspi", "закуп", "фото", "ссылка_поставщика", "статус", "проверено"]


def _csv_bytes() -> bytes:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(CSV_HEAD)
    for i in _check_items():
        w.writerow([i["sku"], i["name"], i["price"] or "", i["cost"] or "", i["image"] or "", i["url"],
                    "нет" if i["out"] else "есть", i["ts"]])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")  # BOM — чтобы Excel понял русские буквы


def _csv_response():
    from fastapi.responses import Response
    return Response(_csv_bytes(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=predzakaz.csv"})


NO_WORDS = ("нет", "no", "❌", "out", "false", "отсутств", "закончил", "sold", "unavail")
YES_WORDS = ("есть", "да", "yes", "✅", "в наличии", "in stock", "true", "available", "1")


def parse_status(v: str):
    """Текст статуса -> True (нет у поставщика) / False (есть) / None (не понятно)."""
    v = (v or "").strip().lower()
    if not v:
        return None
    if v == "0" or any(w in v for w in NO_WORDS):
        return True
    if any(w in v for w in YES_WORDS):
        return False
    return None


def import_csv(raw: bytes) -> dict:
    import csv
    import io
    text = raw.decode("utf-8-sig", errors="replace")
    first = text.splitlines()[0] if text else ""
    delim = ";" if first.count(";") >= first.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    if not rows:
        return {"ok": 0, "msg": "Файл пустой"}
    head = [h.strip().lower() for h in rows[0]]

    def col(*names):
        for n in names:
            for k, h in enumerate(head):
                if n in h:
                    return k
        return None
    c_sku, c_st, c_url = col("артикул", "sku"), col("статус", "status", "налич"), col("ссылк", "url", "link")
    if c_sku is None:
        return {"ok": 0, "msg": "В файле нет колонки «артикул»"}
    known = {p["sku"] for p in db.all_products()}
    done = out = back = skipped = 0
    for r in rows[1:]:
        if c_sku >= len(r) or r[c_sku].strip() not in known:
            skipped += 1
            continue
        sku = r[c_sku].strip()
        st = parse_status(r[c_st]) if c_st is not None and c_st < len(r) else None
        url = r[c_url].strip() if c_url is not None and c_url < len(r) and r[c_url].strip() else None
        if st is None and url is None:
            skipped += 1
            continue
        set_supplier(sku, st, url)
        done += 1
        out += st is True
        back += st is False
    return {"ok": done, "msg": f"Обновлено {done}: нет у поставщика — {out}, есть — {back}"
                               + (f", пропущено строк {skipped}" if skipped else "")}


@app.get("/check/{token}/predzakaz.csv")
def check_export(token: str):
    _token_ok(token)
    return _csv_response()


@app.get("/api/check-export.csv", dependencies=[Depends(auth)])
def api_check_export():
    return _csv_response()


@app.post("/api/check-import", dependencies=[Depends(auth)])
async def api_check_import(request: Request):
    form = await request.form()
    f = form.get("file")
    if not f:
        raise HTTPException(400, "Файл не выбран")
    return import_csv(await f.read())


@app.post("/api/archive-sync", dependencies=[Depends(auth)])
def api_archive_sync():
    try:
        worker.sync_offers()
        n = worker.sync_archive()
        return {"ok": True, "msg": worker.STATE.get("archive_info") or f"Загружено {n}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "msg": f"Не получилось: {e}"}


@app.get("/api/check-link", dependencies=[Depends(auth)])
def api_check_link(request: Request):
    return {"url": f"{str(request.base_url).rstrip('/')}/check/{check_token()}"}


@app.post("/api/supplier/{sku}", dependencies=[Depends(auth)])
def api_supplier(sku: str, data: dict = Body(...)):
    return set_supplier(sku, data.get("out"), data.get("url"))


@app.get("/old", response_class=HTMLResponse, dependencies=[Depends(auth)])
def old_panel(request: Request):
    return index(request)


# ================= Себестоимость и расчёт цены (v11) =================
import json as _json  # noqa: E402


def _categories(p):
    try:
        return _json.loads(p["category"]) if p.get("category") else []
    except ValueError:
        return []


def _commission(p):
    return p["commission"] if p.get("commission") is not None else fees.commission_for(_categories(p))[0]


def _calc_args(p, data=None):
    data = data or {}
    def pick(k, default):
        v = data.get(k, p.get(k))
        return default if v in (None, "") else v
    return dict(
        cost=float(pick("cost", 0) or 0),
        commission=float(pick("commission", _commission(p))),
        mode=str(pick("delivery_mode", "express")),
        weight=str(pick("weight", "5")),
        margin_min=float(pick("margin_min", 25)),
        margin_max=float(pick("margin_max", 100)),
    )


@app.get("/api/cost/{sku}", dependencies=[Depends(auth)])
def api_cost(sku: str):
    p = db.get_product(sku)
    if not p:
        raise HTTPException(404, "Товар не найден")
    if not p.get("category"):
        try:
            cats = kaspi_client.offer_categories(sku)
            if cats:
                db.update_fields(sku, category=_json.dumps(cats, ensure_ascii=False))
                p = db.get_product(sku)
        except Exception:  # noqa: BLE001
            pass
    auto, matched = fees.commission_for(_categories(p))
    a = _calc_args(p)
    res = fees.calc(a["cost"], a["commission"], a["mode"], a["weight"], a["margin_min"], a["margin_max"],
                    p.get("current_price")) if a["cost"] else None
    return {
        "cost": p.get("cost"), "commission": p.get("commission"), "auto_commission": auto,
        "category": matched or (_categories(p)[-1] if _categories(p) else None),
        "delivery_mode": a["mode"], "weight": a["weight"],
        "margin_min": a["margin_min"], "margin_max": a["margin_max"],
        "current_price": p.get("current_price"), "calc": res,
        "modes": fees.MODES, "weights": fees.WEIGHTS,
    }


@app.post("/api/cost/{sku}/calc", dependencies=[Depends(auth)])
def api_cost_calc(sku: str, data: dict = Body(...)):
    p = db.get_product(sku)
    if not p:
        raise HTTPException(404, "Товар не найден")
    a = _calc_args(p, data)
    if not a["cost"]:
        return {"calc": None}
    return {"calc": fees.calc(a["cost"], a["commission"], a["mode"], a["weight"],
                              a["margin_min"], a["margin_max"], p.get("current_price"))}


@app.post("/api/cost/{sku}", dependencies=[Depends(auth)])
def api_cost_save(sku: str, data: dict = Body(...)):
    p = db.get_product(sku)
    if not p:
        raise HTTPException(404, "Товар не найден")
    a = _calc_args(p, data)
    commission = data.get("commission")
    fields = dict(
        cost=int(a["cost"]) if a["cost"] else None,
        commission=float(commission) if commission not in (None, "") else None,
        delivery_mode=a["mode"], weight=a["weight"],
        margin_min=a["margin_min"], margin_max=a["margin_max"],
    )
    msg = "Себестоимость сохранена"
    res = None
    if a["cost"]:
        res = fees.calc(a["cost"], a["commission"], a["mode"], a["weight"], a["margin_min"], a["margin_max"])
        if data.get("apply") and res["min"] and res["max"]:
            fields["min_price"], fields["max_price"] = res["min"]["price"], res["max"]["price"]
            msg = f"Сохранено: Мин {res['min']['price']} ₸, Макс {res['max']['price']} ₸"
    db.update_fields(sku, **fields)
    return {"ok": True, "msg": msg, "product": db.get_product(sku)}
