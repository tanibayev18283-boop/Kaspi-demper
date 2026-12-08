"""Веб-панель: список товаров, настройки мин/макс цены, журнал, вход в Kaspi."""
import re
import secrets
import threading

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from . import config, db, discover, kaspi_auth, worker

app = FastAPI(title="Kaspi Demper")
templates = Jinja2Templates(directory=str(config.BASE_DIR / "app" / "templates"))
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
            FLASH["msg"] = f"Остаток {stock} шт отправлен для {worker.apply_stock_all()} товаров"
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
