import asyncio, base64, hashlib, hmac, html, json, os, time, math
from urllib.parse import parse_qsl
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.types import (Message, ReplyKeyboardRemove, CallbackQuery, ReplyKeyboardMarkup,
                           KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton)

TOKEN = os.environ.get("BOT_TOKEN", "9002124383:AAGLrycB8gl8GT54L2JnoAJ2-TH2hRn8u6I").strip()  # обязательно задать новый токен через переменные окружения
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://arturorehov2011-web.github.io/shop").rstrip("/")
RAW_JSON_URL = "https://raw.githubusercontent.com/arturorehov2011-web/shop/main/products.json"
ADMINS = [6981934499]

AREAS = {
    "ilinka": "Ильинка",
    "nekrasovka": "Некрасовка",
    "yuzhny": "Южный",
    "krechka": "Красная речка",
}

AREA_WORKERS = {
    "yuzhny": "@DioVod_973",
    "krechka": "@ugadair",
    "nekrasovka": "@kityshaa",
    "ilinka": "@dahqwll1dirt",
}

BOSSES = ["dahqwll1dirt", "holoun"]
CAT_NAMES = {"liquid": "Жижки", "vape": "Вейпы", "snus": "Снюсы", "disp": "Одноразки", "energy": "Энергетики", "consumable": "Расходники", "condom": "Презики"}
USERS_FILE = "users.json"

# Для автоматического учёта количества: токен GitHub с правом Contents: Read and write
# (задаётся в Render -> Environment, в код НЕ вставлять)
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip().strip("'\"")
GITHUB_REPO = os.environ.get("GITHUB_REPO", "arturorehov2011-web/shop")
GITHUB_BRANCH = os.environ.get("GITHUB_BRANCH", "main")
GITHUB_FILE = "products.json"
PAGE_SIZE = 8

dp = Dispatcher()
stock_lock = asyncio.Lock()
order_lock = asyncio.Lock()
ORDERS_FILE = "orders.json"


def load_orders():
    if os.path.exists(ORDERS_FILE):
        try:
            return json.load(open(ORDERS_FILE, encoding="utf-8"))
        except Exception:
            return {}
    return {}


ORDERS = load_orders()


def save_orders():
    while len(ORDERS) > 200:
        ORDERS.pop(next(iter(ORDERS)), None)
    try:
        json.dump(ORDERS, open(ORDERS_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception as e:
        print("Не удалось сохранить заказы", e)


def apply_stock(text, deltas, warn=True, absolute=False):
    """Меняет stock у товаров {id: изменение} в тексте products.json, не трогая остальное форматирование.
    Возвращает (новый_текст, предупреждения, {id: товар_после_изменения})."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    notes, changed = [], {}
    for i, line in enumerate(lines):
        t = line.strip()
        if not t.startswith('{"id"'):
            continue
        comma = t.endswith(",")
        try:
            p = json.loads(t.rstrip(","))
        except Exception:
            continue
        d = deltas.get(p.get("id"))
        if d is None or (d == 0 and not absolute):
            continue
        old = p.get("stock", 1)
        if warn and not absolute and old + d < 0:
            notes.append(f"{p.get('name')}: в наличии было {old} шт, в заказе {-d}")
        p["stock"] = max(0, d if absolute else old + d)
        changed[p["id"]] = p
        lines[i] = json.dumps(p, ensure_ascii=False, separators=(",", ":")) + ("," if comma else "")
    return nl.join(lines), notes, changed


def _gh_headers():
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "shop-bot",
    }


def _gh_api():
    return f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_FILE}"


async def _gh_401(r):
    """Подробное описание ошибки 401: что ответил GitHub и какой токен видит бот (сам токен не показывается)."""
    try:
        gh_msg = (await r.json(content_type=None)).get("message", "")
    except Exception:
        gh_msg = ""
    src = "переменная GITHUB_TOKEN на Render" if os.environ.get("GITHUB_TOKEN") else "значение, вписанное в код"
    return (f"GitHub 401 ({gh_msg}). Токен взят из: {src}. "
            f"Начало {GITHUB_TOKEN[:23]!r}, конец {GITHUB_TOKEN[-4:]!r}, длина {len(GITHUB_TOKEN)}")


async def github_change_stock(deltas, reason, warn=True, absolute=False):
    """Меняет количество в products.json на GitHub.
    Возвращает (True, {"notes": [...], "products": {id: товар}}) или (False, текст ошибки)."""
    if not GITHUB_TOKEN:
        return False, "на Render не задан GITHUB_TOKEN"
    try:
        async with stock_lock:
            async with aiohttp.ClientSession(headers=_gh_headers(), timeout=aiohttp.ClientTimeout(total=15)) as s:
                for _ in range(3):
                    async with s.get(_gh_api(), params={"ref": GITHUB_BRANCH}) as r:
                        if r.status == 401:
                            return False, await _gh_401(r)
                        if r.status != 200:
                            return False, f"GitHub ответил {r.status} при чтении файла (проверь доступ токена к репозиторию shop)"
                        meta = await r.json()
                    text = base64.b64decode(meta["content"]).decode("utf-8")
                    new_text, notes, changed = apply_stock(text, deltas, warn, absolute)
                    if new_text == text:
                        return True, {"notes": notes, "products": changed}
                    body = {
                        "message": f"stock: {reason}"[:200],
                        "content": base64.b64encode(new_text.encode("utf-8")).decode("ascii"),
                        "sha": meta["sha"],
                        "branch": GITHUB_BRANCH,
                    }
                    async with s.put(_gh_api(), json=body) as r:
                        if r.status in (200, 201):
                            return True, {"notes": notes, "products": changed}
                        if r.status == 409:
                            continue  # файл изменили одновременно, пробуем ещё раз
                        if r.status == 401:
                            return False, await _gh_401(r)
                        if r.status in (403, 404):
                            return False, f"GitHub ответил {r.status}: у токена нет права записи (нужно Contents: Read and write и доступ к репозиторию shop)"
                        return False, f"GitHub ответил {r.status} при записи файла"
        return False, "файл на GitHub менялся одновременно, попробуй ещё раз"
    except Exception as e:
        return False, f"ошибка связи с GitHub: {e}"


async def get_catalog():
    """Список товаров: свежий из GitHub (если есть токен), иначе с сайта."""
    if GITHUB_TOKEN:
        try:
            async with aiohttp.ClientSession(headers=_gh_headers(), timeout=aiohttp.ClientTimeout(total=15)) as s:
                async with s.get(_gh_api(), params={"ref": GITHUB_BRANCH}) as r:
                    if r.status == 200:
                        meta = await r.json()
                        return json.loads(base64.b64decode(meta["content"]).decode("utf-8"))
        except Exception as e:
            print("get_catalog:", e)
    products = await load_products()
    return list(products.values())


async def github_add_product(product, reason):
    """Добавляет новый товар в products.json через GitHub Contents API."""
    if not GITHUB_TOKEN:
        return False, "На Render не задан GITHUB_TOKEN"
    try:
        async with stock_lock:
            async with aiohttp.ClientSession(headers=_gh_headers(), timeout=aiohttp.ClientTimeout(total=20)) as session:
                for _ in range(3):
                    async with session.get(_gh_api(), params={"ref": GITHUB_BRANCH}) as response:
                        if response.status == 401:
                            return False, await _gh_401(response)
                        if response.status != 200:
                            return False, f"GitHub ответил {response.status} при чтении каталога"
                        meta = await response.json()
                    raw = base64.b64decode(meta["content"]).decode("utf-8")
                    try:
                        catalog = json.loads(raw)
                    except Exception:
                        return False, "Не удалось разобрать products.json: проверь формат файла"
                    if not isinstance(catalog, list):
                        return False, "Ожидался список товаров в products.json"
                    if any(str(item.get("id")) == str(product["id"]) for item in catalog if isinstance(item, dict)):
                        return False, "Товар с таким ID уже существует, попробуйте ещё раз"
                    catalog.append(product)
                    updated = "[\n" + ",\n".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) for item in catalog) + "\n]\n"
                    body = {
                        "message": f"catalog: {reason}"[:200],
                        "content": base64.b64encode(updated.encode("utf-8")).decode("ascii"),
                        "sha": meta["sha"],
                        "branch": GITHUB_BRANCH,
                    }
                    async with session.put(_gh_api(), json=body) as response:
                        if response.status in (200, 201):
                            return True, product
                        if response.status == 409:
                            continue
                        if response.status == 401:
                            return False, await _gh_401(response)
                        if response.status in (403, 404):
                            return False, "У GITHUB_TOKEN нет прав Contents: Read and write для репозитория"
                        return False, f"GitHub ответил {response.status} при сохранении товара"
        return False, "Каталог одновременно изменялся, попробуйте ещё раз"
    except Exception as exc:
        return False, f"Ошибка связи с GitHub: {exc}"


def load_users():
    if os.path.exists(USERS_FILE):
        try:
            return json.load(open(USERS_FILE, encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_user(u):
    if not u or not u.username:
        return
    users = load_users()
    uname = u.username.lower().lstrip("@")
    if users.get(uname) != u.id:
        users[uname] = u.id
        try:
            json.dump(users, open(USERS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        except Exception:
            pass


def status_in_area(p, area):
    a = p.get("areas")
    if isinstance(a, dict):
        return a.get(area, "out")
    if isinstance(a, list):
        if p.get("status") == "out" or area not in a:
            return "out"
        return "preorder" if p.get("status") == "preorder" else "in_stock"
    return p.get("status", "in_stock")


async def load_products():
    for url in [f"{RAW_JSON_URL}?t={os.urandom(4).hex()}", f"{WEBAPP_URL}/products.json?t={os.urandom(4).hex()}"]:
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(url, timeout=8) as r:
                    if r.status == 200:
                        data = json.loads(await r.text())
                        return {p["id"]: p for p in data}
        except Exception:
            pass
    return {}


async def process_order(m: Message, bot: Bot, area: str, raw_items: list):
    save_user(m.from_user)
    if area not in AREAS:
        area = "ilinka"
    area_name = AREAS[area]
    worker_tag = AREA_WORKERS.get(area, "@dahqwll1dirt")
    worker_uname = worker_tag.lower().lstrip("@")

    products = await load_products()
    lines, total, has_preorder = [], 0, False
    order_items = []

    for it in raw_items:
        p = products.get(it.get("id"))
        try:
            qty = int(it.get("qty", 0))
        except (TypeError, ValueError):
            continue
        if not p or qty < 1:
            continue
        stock = p.get("stock")
        if stock is not None:
            if stock <= 0:
                continue
            qty = min(qty, int(stock))
        st = status_in_area(p, area)
        if st == "out":
            continue
        sub = p["price"] * qty
        order_items.append((p["id"], qty))
        total += sub
        mark = " (ПРЕДЗАКАЗ)" if st == "preorder" else ""
        has_preorder |= (st == "preorder")
        cat = CAT_NAMES.get(p.get("cat"), "")
        lines.append(f"• [{cat}] {html.escape(p['name'])}{mark} × {qty} шт = {sub} ₽")

    if not lines:
        await m.answer("Корзина пустая или выбранных товаров нет в наличии в этом районе.")
        return

    changes = {}
    for pid, q in order_items:
        changes[pid] = changes.get(pid, 0) - q
    stock_ok, stock_res = await github_change_stock(changes, f"заказ, {area_name}")
    stock_warn = ""
    if not stock_ok:
        stock_warn = ("\n\n<i>⚠️ Количество НЕ списалось автоматически: " + html.escape(str(stock_res))
                      + ". Поправь вручную кнопкой «Наличие товаров».</i>")
    elif stock_res["notes"]:
        stock_warn = "\n\n<i>⚠️ " + html.escape("; ".join(stock_res["notes"])) + "</i>"

    u = m.from_user
    buyer = f"@{u.username}" if u.username else f'<a href="tg://user?id={u.id}">{html.escape(u.full_name)}</a>'

    admin_text = (
        f"<b>📦 Новый заказ ({area_name})</b>\n"
        f"Покупатель: {buyer} (id {u.id})\n"
        f"Отвечает за район: {worker_tag}\n\n"
        + "\n".join(lines)
        + f"\n\n<b>Итого: {total} ₽</b>"
    )

    users = load_users()
    target_unames = {worker_uname} | set(BOSSES)
    recipients = set(ADMINS)
    missing = []

    for uname in target_unames:
        if uname in users:
            recipients.add(users[uname])
        else:
            missing.append(f"@{uname}")

    if missing:
        admin_text += f"\n\n<i>⚠️ Ещё не нажали /start в боте: {', '.join(missing)}</i>"

    boss_ids = set(ADMINS) | {users[x] for x in BOSSES if x in users}
    oid = os.urandom(3).hex()
    reject_data = f"no:{oid}"
    if stock_ok:
        pairs = "_".join(f"{pid}-{q}" for pid, q in order_items)
        if len(f"no:{oid}:{pairs}".encode()) <= 64:
            reject_data = f"no:{oid}:{pairs}"
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Принять", callback_data=f"ok:{oid}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=reject_data),
    ]])
    sent = []
    for chat_id in recipients:
        text = admin_text + (stock_warn if chat_id in boss_ids else "")
        try:
            msg = await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb)
            sent.append([chat_id, msg.message_id, text])
        except Exception as e:
            print("Не удалось отправить", chat_id, e)
    ORDERS[oid] = {"status": "pending", "label": "Ожидает ответа", "buyer": u.id, "items": order_items, "catalog_items": [products[pid] for pid, _ in order_items if pid in products], "deducted": bool(stock_ok), "messages": sent, "area": area, "area_name": area_name, "total": total}
    save_orders()

    reply = (
        f"✅ <b>Заказ принят!</b>\n"
        f"Район: <b>{area_name}</b>\n\n"
        + "\n".join(lines)
        + f"\n\n<b>Итого: {total} ₽</b>\n\n"
        + f"📩 Напишите этому человеку по договору о времени и оплате: {worker_tag}"
    )
    if has_preorder:
        reply += "\n\n⏳ В заказе есть товары по предзаказу, сроки уточняйте при переписке."

    await m.answer(reply, parse_mode="HTML", reply_markup=boss_kb() if is_boss(m.from_user) else ReplyKeyboardRemove())


@dp.message(CommandStart())
async def start(m: Message, command: CommandObject, bot: Bot):
    save_user(m.from_user)
    args = (command.args or "").strip()

    if args.startswith("ord_"):
        try:
            await m.delete()
        except Exception:
            pass
        parts = args.split("_")
        if len(parts) >= 3:
            area = parts[1]
            items = []
            for s in parts[2:]:
                if "-" in s:
                    pid, q = s.rsplit("-", 1)
                    items.append({"id": pid, "qty": int(q)})
            await process_order(m, bot, area, items)
            return

    uname = (m.from_user.username or "").lower()
    all_staff = {w.lstrip("@").lower() for w in AREA_WORKERS.values()} | set(BOSSES)
    staff_note = "\n\n✅ Твой аккаунт подключён к получению заказов!" if uname in all_staff else ""
    if uname in BOSSES or m.from_user.id in ADMINS:
        staff_note += "\n\n📦 Количество товаров меняется кнопкой «📦 Наличие товаров» внизу."

    await m.answer(
        "Привет! Этот бот сделан исключительно в развлекательной цели,ни к чему не призывает. Нажми синюю кнопку «Магазин» слева внизу, выбери товары и оформи заказ." + staff_note,
        reply_markup=boss_kb() if is_boss(m.from_user) else ReplyKeyboardRemove(),
    )


STOCK_BTN = "📦 Наличие товаров"


def boss_kb():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=STOCK_BTN)]], resize_keyboard=True, is_persistent=True)


def is_boss(u):
    return (u.username or "").lower() in BOSSES or u.id in ADMINS


def stock_of(p):
    s = p.get("stock")
    return 1 if s is None else int(s)


def stock_cats_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=name, callback_data=f"st:c:{key}:0")] for key, name in CAT_NAMES.items()
    ])


def stock_list_view(items, cat, page):
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 0), pages - 1)
    rows = [
        [InlineKeyboardButton(text=f"[{stock_of(p)}] {p['name'][:40]}", callback_data=f"st:p:{p['id']}:{cat}:{page}")]
        for p in items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    ]
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀", callback_data=f"st:c:{cat}:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="st:noop"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="▶", callback_data=f"st:c:{cat}:{page + 1}"))
    rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅ Разделы", callback_data="st:m")])
    text = f"<b>{CAT_NAMES.get(cat, cat)}</b>\nВ скобках сколько в наличии. Нажми на товар, чтобы изменить."
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def stock_item_view(p, cat, page):
    n = stock_of(p)
    status = "нет в наличии" if n <= 0 else "в наличии"
    text = f"<b>{html.escape(p['name'])}</b>\nКоличество: <b>{n} шт</b> ({status})\n\nИзменить на сколько-то (−1, +1, +5) или поставить точное число:"
    pid = p["id"]
    def btn(label, mode, val):
        return InlineKeyboardButton(text=label, callback_data=f"st:{mode}:{pid}:{val}:{cat}:{page}")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [btn("−1", "a", -1), btn("+1", "a", 1), btn("+5", "a", 5)],
        [btn("0 (нет)", "s", 0), btn("1", "s", 1), btn("2", "s", 2)],
        [btn("3", "s", 3), btn("5", "s", 5), btn("10", "s", 10)],
        [InlineKeyboardButton(text="⬅ К списку", callback_data=f"st:c:{cat}:{page}")],
    ])
    return text, kb


async def safe_edit(c: CallbackQuery, text, kb):
    try:
        await c.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception as e:
        print("edit:", e)  # например, «message is not modified»


@dp.message(Command("stock"))
@dp.message(F.text == STOCK_BTN)
async def stock_cmd(m: Message):
    save_user(m.from_user)
    if not is_boss(m.from_user):
        return
    await m.answer("📦 <b>Количество товаров</b>\nВыбери раздел:", parse_mode="HTML", reply_markup=stock_cats_kb())


@dp.callback_query(F.data.startswith("st:"))
async def on_stock_cb(c: CallbackQuery):
    if not is_boss(c.from_user):
        await c.answer("Нет доступа", show_alert=True)
        return
    parts = c.data.split(":")
    kind = parts[1]

    if kind == "noop":
        await c.answer()
        return
    if kind == "m":
        await safe_edit(c, "📦 <b>Количество товаров</b>\nВыбери раздел:", stock_cats_kb())
        await c.answer()
        return

    if kind in ("c", "p"):
        catalog = await get_catalog()
        if not catalog:
            await c.answer("Не удалось загрузить товары", show_alert=True)
            return
        if kind == "c":
            cat, page = parts[2], int(parts[3])
            text, kb = stock_list_view([p for p in catalog if p.get("cat") == cat], cat, page)
        else:
            pid, cat, page = parts[2], parts[3], int(parts[4])
            p = next((x for x in catalog if x.get("id") == pid), None)
            if not p:
                await c.answer("Товар не найден", show_alert=True)
                return
            text, kb = stock_item_view(p, cat, page)
        await safe_edit(c, text, kb)
        await c.answer()
        return

    if kind in ("a", "s"):
        pid, d, cat, page = parts[2], parts[3], parts[4], int(parts[5])
        delta = int(d)
        who = f"@{c.from_user.username}" if c.from_user.username else str(c.from_user.id)
        ok, res = await github_change_stock({pid: delta}, f"{pid} {'=' if kind == 's' else ''}{d} от {who}", warn=False, absolute=(kind == "s"))
        if not ok:
            await c.answer(str(res)[:190], show_alert=True)
            return
        p = res["products"].get(pid)
        if not p:
            await c.answer("Товар не найден", show_alert=True)
            return
        text, kb = stock_item_view(p, cat, page)
        await safe_edit(c, text, kb)
        await c.answer("Готово")
        return

    await c.answer()


def is_staff(u):
    staff = {w.lstrip("@").lower() for w in AREA_WORKERS.values()} | set(BOSSES)
    return (u.username or "").lower() in staff or u.id in ADMINS


@dp.callback_query(F.data.startswith(("ok:", "no:")))
async def on_order_decision(c: CallbackQuery, bot: Bot):
    if not is_staff(c.from_user):
        await c.answer("Нет доступа", show_alert=True)
        return
    parts = c.data.split(":", 2)
    action, oid = parts[0], parts[1]
    pairs = parts[2] if len(parts) > 2 else ""
    who = f"@{c.from_user.username}" if c.from_user.username else c.from_user.full_name

    async with order_lock:
        o = ORDERS.get(oid)
        if o and o["status"] != "pending":
            await c.answer("Этот заказ уже обработан: " + o.get("label", ""), show_alert=True)
            try:
                await c.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
            return

        if action == "ok":
            label = "✅ Принят"
        else:
            if o:
                items, deducted = [tuple(x) for x in o["items"]], o.get("deducted", False)
            else:  # запись о заказе потеряна (бот перезапускался), берём из кнопки
                items = []
                for s in filter(None, pairs.split("_")):
                    pid, q = s.rsplit("-", 1)
                    items.append((pid, int(q)))
                deducted = bool(items)
            if items and deducted:
                back = {}
                for pid, q in items:
                    back[pid] = back.get(pid, 0) + q
                ok, res = await github_change_stock(back, f"заказ {oid} отклонён, {who}", warn=False)
                if not ok:
                    await c.answer("Не удалось вернуть количество: " + str(res)[:150], show_alert=True)
                    return
                label = "❌ Отклонён, количество возвращено"
            else:
                label = "❌ Отклонён"

        if not o:
            o = ORDERS[oid] = {"messages": [], "buyer": None}
        o["status"], o["label"] = action, label
        save_orders()

    suffix = f"\n\n<b>{label}</b> ({html.escape(who)})"
    done = set()
    for chat_id, msg_id, text in o["messages"]:
        done.add((chat_id, msg_id))
        try:
            await bot.edit_message_text(text + suffix, chat_id=chat_id, message_id=msg_id, parse_mode="HTML", reply_markup=None)
        except Exception as e:
            print("Не удалось обновить сообщение", chat_id, e)
    if (c.message.chat.id, c.message.message_id) not in done:
        try:
            await c.message.edit_text(c.message.html_text + suffix, parse_mode="HTML", reply_markup=None)
        except Exception as e:
            print("edit:", e)
    if o.get("buyer"):
        try:
            await bot.send_message(o["buyer"], "✅ Продавец принял ваш заказ." if action == "ok" else "❌ Ваш заказ отклонён.")
        except Exception:
            pass
    await c.answer("Готово")


@dp.message(F.web_app_data)
async def on_order(m: Message, bot: Bot):
    data = json.loads(m.web_app_data.data)
    await process_order(m, bot, data.get("area", "ilinka"), data.get("items", []))


BOT = None


def telegram_user_from_request(request):
    raw = request.headers.get("X-Telegram-Init-Data", "")
    if not raw or not TOKEN:
        return None
    try:
        data = dict(parse_qsl(raw, keep_blank_values=True))
        received_hash = data.pop("hash", "")
        auth_date = int(data.get("auth_date", "0"))
        if not received_hash or abs(time.time() - auth_date) > 86400:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
        calculated = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            return None
        user = json.loads(data.get("user", "{}"))
        return user if user.get("id") else None
    except Exception:
        return None


def api_user(request):
    user = telegram_user_from_request(request)
    if not user:
        raise web.HTTPUnauthorized(text=json.dumps({"error": "Откройте приложение через Telegram"}, ensure_ascii=False), content_type="application/json")
    return user


def staff_for_area(user, area=None):
    username = (user.get("username") or "").strip().lower().lstrip("@")
    try:
        user_id = int(user.get("id", 0))
    except (TypeError, ValueError):
        user_id = 0
    bosses = {str(x).strip().lower().lstrip("@") for x in BOSSES}
    if user_id in ADMINS or username in bosses:
        return True
    workers = {str(w).strip().lower().lstrip("@"): a for a, w in AREA_WORKERS.items()}
    return username in workers and (area is None or workers[username] == area)


def can_manage_stock(user):
    """Только администраторы и руководители могут менять остатки, как в Telegram-боте."""
    username = (user.get("username") or "").strip().lower().lstrip("@")
    try:
        user_id = int(user.get("id", 0))
    except (TypeError, ValueError):
        user_id = 0
    bosses = {str(x).strip().lower().lstrip("@") for x in BOSSES}
    return user_id in ADMINS or username in bosses


async def api_staff_products(request):
    user = api_user(request)
    if not can_manage_stock(user):
        return web.json_response({"error": "Нет доступа к управлению остатками"}, status=403)
    catalog = await get_catalog()
    if not catalog:
        return web.json_response({"error": "Не удалось загрузить каталог товаров"}, status=503)
    products = [{"id": p.get("id"), "name": p.get("name", p.get("id")),
                 "cat": p.get("cat", ""), "stock": p.get("stock", 1)} for p in catalog]
    return web.json_response({"products": products})


async def api_staff_update_stock(request):
    user = api_user(request)
    if not can_manage_stock(user):
        return web.json_response({"error": "Нет доступа к управлению остатками"}, status=403)
    pid = request.match_info["pid"]
    try:
        data = await request.json()
        mode = data.get("mode")
        value = int(data.get("value"))
    except (ValueError, TypeError):
        return web.json_response({"error": "Укажите корректное количество"}, status=400)
    if mode not in ("delta", "set") or value < 0 and mode == "set":
        return web.json_response({"error": "Некорректное действие"}, status=400)
    catalog = await get_catalog()
    if not any(p.get("id") == pid for p in catalog):
        return web.json_response({"error": "Товар не найден"}, status=404)
    who = "@" + user["username"] if user.get("username") else str(user.get("id"))
    ok, result = await github_change_stock({pid: value}, f"управление остатком из Mini App от {who}",
                                           warn=False, absolute=(mode == "set"))
    if not ok:
        return web.json_response({"error": str(result)}, status=503)
    product = result.get("products", {}).get(pid)
    if product is None:
        fresh = await get_catalog()
        product = next((p for p in fresh if p.get("id") == pid), None)
    return web.json_response({"ok": True, "id": pid, "stock": (product or {}).get("stock", 1)})


def public_order(oid, o):
    catalog = {p["id"]: p for p in (o.get("catalog_items") or [])}
    items = []
    for pid, qty in o.get("items", []):
        p = catalog.get(pid, {})
        items.append({"id": pid, "name": p.get("name", pid), "qty": qty})
    return {"id": oid, "status": o.get("status", "pending"), "label": o.get("label", "Ожидает ответа"),
            "area_name": o.get("area_name", ""), "total": o.get("total", 0), "items": items,
            "buyer": o.get("buyer"), "area": o.get("area")}


async def api_staff_add_product(request):
    user = api_user(request)
    if not staff_for_area(user):
        return web.json_response({"error": "Добавлять товары могут только сотрудники"}, status=403)
    try:
        data = await request.json()
        name = str(data.get("name", "")).strip()
        cat = str(data.get("cat", "")).strip()
        price = float(data.get("price"))
        raw_stock = float(data.get("stock", 0))
        if not raw_stock.is_integer():
            raise ValueError("stock must be an integer")
        stock = int(raw_stock)
        image_url = str(data.get("image", "")).strip()
    except (ValueError, TypeError):
        return web.json_response({"error": "Проверьте цену и количество"}, status=400)
    allowed_cats = set(CAT_NAMES)
    if not name or len(name) > 100:
        return web.json_response({"error": "Введите название товара (до 100 символов)"}, status=400)
    if cat not in allowed_cats:
        return web.json_response({"error": "Выберите категорию"}, status=400)
    if not math.isfinite(price) or price <= 0 or price > 10000000 or stock < 0 or stock > 1000000:
        return web.json_response({"error": "Цена должна быть больше нуля, количество — от 0"}, status=400)
    if image_url and (not image_url.startswith("https://") or len(image_url) > 1000):
        return web.json_response({"error": "Ссылка на изображение должна начинаться с https://"}, status=400)
    catalog = await get_catalog()
    existing = {str(item.get("id")) for item in catalog if isinstance(item, dict)}
    base = "".join(ch.lower() if ch.isalnum() else "-" for ch in name).strip("-")[:40] or "product"
    pid, suffix = base, 2
    while pid in existing:
        pid = f"{base}-{suffix}"
        suffix += 1
    status = "in_stock" if stock > 0 else "out"
    product = {
        "id": pid, "cat": cat, "name": name, "price": price, "image": image_url,
        "stock": stock, "status": status,
        "areas": {area: status for area in AREAS},
    }
    who = "@" + user["username"] if user.get("username") else str(user.get("id"))
    ok, result = await github_add_product(product, f"добавлен товар {name} из Mini App от {who}")
    if not ok:
        return web.json_response({"error": str(result)}, status=503)
    return web.json_response({"ok": True, "product": product})


async def api_profile(request):
    user = api_user(request)
    uid = int(user["id"])
    mine = [public_order(oid, o) for oid, o in ORDERS.items() if int(o.get("buyer") or 0) == uid]
    mine.sort(key=lambda x: x["id"], reverse=True)
    staff = staff_for_area(user)
    staff_orders = []
    if staff:
        uname = (user.get("username") or "").lower().lstrip("@")
        assigned = next((a for a, w in AREA_WORKERS.items() if w.lower().lstrip("@") == uname), None)
        for oid, o in ORDERS.items():
            if o.get("status") == "pending" and (assigned is None or o.get("area") == assigned):
                staff_orders.append(public_order(oid, o))
    return web.json_response({"user": user, "orders": mine, "staff": staff, "staff_orders": staff_orders, "can_manage_stock": can_manage_stock(user)})


async def api_create_order(request):
    global BOT
    user = api_user(request)
    data = await request.json()
    area = data.get("area")
    if area not in AREAS:
        return web.json_response({"error": "Выберите корректный район"}, status=400)
    raw_items = data.get("items") or []
    if not isinstance(raw_items, list) or not raw_items:
        return web.json_response({"error": "Корзина пуста. Добавьте товары и повторите заказ."}, status=400)
    catalog = await load_products()
    if not catalog:
        return web.json_response({"error": "Не удалось загрузить каталог товаров с GitHub. Проверьте доступность products.json и URL каталога в настройках бота."}, status=503)
    lines, order_items, total, has_preorder = [], [], 0, False
    catalog_items = []
    for it in raw_items:
        pid = str(it.get("id", ""))
        try: qty = int(it.get("qty", 0))
        except (TypeError, ValueError): continue
        product = catalog.get(pid)
        if not product or qty < 1: continue
        stock = product.get("stock")
        if stock is not None:
            if int(stock) <= 0: continue
            qty = min(qty, int(stock))
        st = status_in_area(product, area)
        if st == "out": continue
        subtotal = int(product.get("price", 0)) * qty
        total += subtotal
        order_items.append((pid, qty)); catalog_items.append(product)
        mark = " (ПРЕДЗАКАЗ)" if st == "preorder" else ""
        has_preorder = has_preorder or st == "preorder"
        lines.append(f"• [{CAT_NAMES.get(product.get('cat'), '')}] {html.escape(product.get('name', pid))}{mark} × {qty} шт = {subtotal} ₽")
    if not lines:
        return web.json_response({"error": "Выбранные товары сейчас недоступны в этом районе или их ID не найдены в каталоге. Обновите страницу и попробуйте снова."}, status=400)
    changes = {}
    for pid, qty in order_items: changes[pid] = changes.get(pid, 0) - qty
    stock_ok, stock_res = await github_change_stock(changes, f"заказ из Mini App, {AREAS[area]}")
    oid = os.urandom(3).hex()
    username = user.get("username")
    buyer = f"@{username}" if username else html.escape(user.get("first_name", "Покупатель"))
    area_worker = AREA_WORKERS.get(area, "")
    admin_text = (f"<b>📦 Новый заказ ({AREAS[area]})</b>\nПокупатель: {buyer} (id {user['id']})\n"
                  f"Отвечает за район: {area_worker}\n\n" + "\n".join(lines) + f"\n\n<b>Итого: {total} ₽</b>\n\nЗаказ №{oid}")
    if not stock_ok:
        admin_text += "\n\n<i>⚠️ Количество не списалось автоматически: " + html.escape(str(stock_res)) + "</i>"
    users = load_users()
    worker_name = area_worker.lower().lstrip("@")
    recipients = set(ADMINS)
    for name in {worker_name} | set(BOSSES):
        if name in users: recipients.add(users[name])
    sent = []
    if BOT:
        for chat_id in recipients:
            try:
                msg = await BOT.send_message(chat_id, admin_text, parse_mode="HTML")
                sent.append([chat_id, msg.message_id, admin_text])
            except Exception as e:
                print("Не удалось уведомить сотрудника", chat_id, e)
    ORDERS[oid] = {"status":"pending", "buyer":int(user["id"]), "items":order_items, "catalog_items":catalog_items,
                   "deducted":bool(stock_ok), "messages":sent, "area":area, "area_name":AREAS[area], "total":total,
                   "label":"Ожидает ответа"}
    save_orders()
    try:
        if BOT: await BOT.send_message(int(user["id"]), f"Заказ №{oid} отправлен. Статус смотрите в профиле магазина.")
    except Exception: pass
    return web.json_response({"ok":True,"id":oid,"status":"pending","preorder":has_preorder})


async def api_order_decision(request):
    global BOT
    user = api_user(request)
    oid = request.match_info["oid"]
    data = await request.json()
    decision = data.get("decision")
    async with order_lock:
        o = ORDERS.get(oid)
        if not o: return web.json_response({"error":"Заказ не найден"}, status=404)
        if not staff_for_area(user, o.get("area")):
            return web.json_response({"error":"Нет доступа к этому заказу"}, status=403)
        if o.get("status") != "pending":
            return web.json_response({"error":"Заказ уже обработан"}, status=409)
        if decision == "accept":
            # Обычно остаток резервируется при создании заказа. Если тогда GitHub
            # был недоступен, списываем его сейчас — до подтверждения принятия.
            if not o.get("deducted"):
                changes = {}
                for pid, qty in o.get("items", []):
                    changes[pid] = changes.get(pid, 0) - int(qty)
                ok, res = await github_change_stock(
                    changes, f"заказ {oid} принят через Mini App", warn=False
                )
                if not ok:
                    return web.json_response(
                        {"error": "Не удалось списать остатки при принятии заказа: " + str(res)},
                        status=503,
                    )
                o["deducted"] = True
            o["status"], o["label"] = "accepted", "Принят"
        elif decision == "reject":
            if o.get("deducted"):
                back = {}
                for pid, qty in o.get("items", []): back[pid] = back.get(pid, 0) + qty
                ok, res = await github_change_stock(back, f"заказ {oid} отклонён через Mini App", warn=False)
                if not ok: return web.json_response({"error":"Не удалось вернуть остатки: " + str(res)}, status=503)
            o["status"], o["label"] = "rejected", "Отклонён"
        else:
            return web.json_response({"error":"Неизвестное действие"}, status=400)
        o["decision_by"] = int(user["id"])
        save_orders()
    if BOT and o.get("buyer"):
        try: await BOT.send_message(int(o["buyer"]), f"Заказ №{oid}: {o['label']}.")
        except Exception: pass
    return web.json_response({"ok":True,"order":public_order(oid,o)})


SELF_URL = os.environ.get("RENDER_EXTERNAL_URL") or "https://DIRTSHOP5_bot"


async def keep_alive():
    """Раз в 9 минут стучится на собственный адрес, чтобы бесплатный Render не усыплял бота (засыпает после 15 минут без обращений)."""
    await asyncio.sleep(60)
    while True:
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(SELF_URL, timeout=aiohttp.ClientTimeout(total=30)) as r:
                    await r.read()
        except Exception as e:
            print("keep_alive:", e)
        await asyncio.sleep(540)


async def handle_ping(request):
    return web.Response(text="Bot is running!")


async def main():
    global BOT
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN не задан в переменных окружения")
    @web.middleware
    async def cors(request, handler):
        if request.method == "OPTIONS":
            response = web.Response(status=204)
        else:
            response = await handler(request)
        response.headers["Access-Control-Allow-Origin"] = os.environ.get("WEBAPP_ORIGIN", "https://arturorehov2011-web.github.io")
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Telegram-Init-Data"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Vary"] = "Origin"
        return response
    app = web.Application(middlewares=[cors])
    app.router.add_get("/", handle_ping)
    app.router.add_get("/api/profile", api_profile)
    app.router.add_get("/api/staff/products", api_staff_products)
    app.router.add_post("/api/staff/products", api_staff_add_product)
    app.router.add_post("/api/staff/products/{pid}/stock", api_staff_update_stock)
    app.router.add_post("/api/orders", api_create_order)
    app.router.add_post("/api/orders/{oid}/decision", api_order_decision)
    app.router.add_options("/api/{tail:.*}", handle_ping)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    bot = Bot(TOKEN)
    BOT = bot
    me = await bot.get_me()
    print(f"=== БОТ @{me.username} УСПЕШНО ЗАПУЩЕН НА RENDER 24/7! ===")
    keep_task = asyncio.create_task(keep_alive())  # ссылка нужна, чтобы задачу не удалил сборщик мусора
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())