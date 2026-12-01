import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl

from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardRemove,
    WebAppInfo,
)
from aiohttp import web

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
# Можно несколько админов через запятую: ADMIN_CHAT_ID=123,456
ADMIN_CHAT_IDS = [x.strip() for x in os.getenv("ADMIN_CHAT_ID", "").split(",") if x.strip()]
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://nova-lounge-bot-production.up.railway.app").strip().rstrip("/")
PORT = int(os.getenv("PORT", "8080"))
# 1 — отклонять заявки без подтверждённой подписи Telegram (рекомендуется после проверки).
REQUIRE_INIT_DATA = os.getenv("REQUIRE_INIT_DATA", "0").strip() == "1"
# Минимальный интервал между заявками от одного гостя/IP, секунд
BOOKING_COOLDOWN = int(os.getenv("BOOKING_COOLDOWN", "20"))

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "index.html"

ALLOWED_ZONES = {"1 этаж", "2 этаж", "Стол с PS"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

if not BOT_TOKEN:
    raise RuntimeError("Не задана переменная окружения BOT_TOKEN")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

_last_booking: dict[str, float] = {}


# ---------- Проверка подписи Telegram (initData) ----------
def verify_init_data(init_data: str, token: str, max_age: int = 24 * 3600):
    """Возвращает dict пользователя, если подпись верна; иначе None."""
    if not init_data:
        return None
    try:
        data = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None

    received_hash = data.pop("hash", None)
    if not received_hash:
        return None

    check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    calc_hash = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc_hash, received_hash):
        return None

    try:
        auth_date = int(data.get("auth_date", "0"))
    except ValueError:
        return None
    if time.time() - auth_date > max_age:
        return None

    try:
        user = json.loads(data.get("user", "{}"))
    except ValueError:
        user = {}
    return user if isinstance(user, dict) else {}


# ---------- Клавиатуры ----------
def build_webapp_keyboard() -> InlineKeyboardMarkup:
    # Inline-кнопка (в отличие от кнопки-клавиатуры) передаёт в Mini App данные
    # пользователя (initData), поэтому работают подтверждение гостю и проверка подписи.
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔥 Забронировать стол",
                    web_app=WebAppInfo(url=WEBAPP_URL),
                )
            ]
        ]
    )


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    # Убираем старую кнопку-клавиатуру, если она осталась у гостя
    try:
        tmp = await message.answer("✨", reply_markup=ReplyKeyboardRemove())
        await tmp.delete()
    except Exception:
        pass

    text = (
        "👋 Добро пожаловать в <b>NOVA LOUNGE</b>!\n\n"
        "Через мини-приложение вы можете:\n"
        "• Выбрать зону: 1 этаж, 2 этаж или Стол с PS\n"
        "• Выбрать дату, время и количество гостей\n"
        "• Сделать предзаказ кальяна и чая (крепость, вкусы, фрукты, добавки)\n\n"
        "💵 Оплата производится в заведении с администратором.\n"
        "Нажмите кнопку ниже, чтобы оформить бронь:"
    )
    await message.answer(text, parse_mode="HTML", reply_markup=build_webapp_keyboard())


# ---------- HTTP ----------
async def handle_index(request: web.Request) -> web.Response:
    if not INDEX_FILE.exists():
        return web.Response(text="index.html not found", status=404)
    # no-cache: Telegram не будет показывать устаревшую версию после обновления
    return web.FileResponse(INDEX_FILE, headers={"Cache-Control": "no-cache"})


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


def format_visit(date_str: str, time_str: str) -> str:
    if not DATE_RE.match(date_str or ""):
        return "выбранную дату"
    try:
        d = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return "выбранную дату"
    result = d.strftime("%d.%m.%Y")
    if TIME_RE.match(time_str or ""):
        result += f" в {time_str}"
        if int(time_str[:2]) < 12:
            nxt = d + timedelta(days=1)
            result += f" (ночь, уже {nxt.strftime('%d.%m')})"
    return result


def client_key(request: web.Request, user_id) -> str:
    if user_id:
        return f"u:{user_id}"
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return f"ip:{forwarded or request.remote}"


async def handle_booking(request: web.Request) -> web.Response:
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"ok": False, "error": "Invalid payload"}, status=400)

    summary = str(data.get("summary") or "").strip()[:3500]
    booking_state = data.get("state") if isinstance(data.get("state"), dict) else {}

    if not summary:
        return web.json_response({"ok": False, "error": "Empty summary"}, status=400)

    # Пользователь берём только из подписанных данных Telegram, а не из тела запроса
    verified_user = verify_init_data(str(data.get("initData") or ""), BOT_TOKEN)
    if verified_user is None:
        if REQUIRE_INIT_DATA:
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=403)
        logger.warning("Заявка без подтверждённой подписи Telegram")
        user: dict = {}
        verified = False
    else:
        user = verified_user
        verified = True

    guest_id = user.get("id")

    # Защита от спама / двойной отправки
    key = client_key(request, guest_id)
    now = time.time()
    if now - _last_booking.get(key, 0) < BOOKING_COOLDOWN:
        return web.json_response({"ok": False, "error": "Too many requests"}, status=429)
    _last_booking[key] = now
    if len(_last_booking) > 5000:
        for k in [k for k, t in _last_booking.items() if now - t > 3600]:
            _last_booking.pop(k, None)

    if not ADMIN_CHAT_IDS:
        logger.warning("ADMIN_CHAT_ID не задан, заявка не отправлена в чат")
        return web.json_response({"ok": False, "error": "ADMIN_CHAT_ID not configured"}, status=500)

    tg_lines = []
    if user:
        full_name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")]))
        username = f"@{user['username']}" if user.get("username") else ""
        meta = " | ".join(filter(None, [full_name, username, f"ID: {guest_id}" if guest_id else ""]))
        if meta:
            tg_lines.append(f"📲 Аккаунт Telegram: {meta}")
    if not verified:
        tg_lines.append("⚠️ Аккаунт Telegram не подтверждён (данные гостя недоступны)")

    final_message = f"{summary}\n\n" + "\n".join(tg_lines) if tg_lines else summary

    sent = 0
    for admin_id in ADMIN_CHAT_IDS:
        try:
            await bot.send_message(chat_id=admin_id, text=final_message, parse_mode=None)
            sent += 1
        except Exception:
            logger.exception("Не удалось отправить заявку админу %s", admin_id)
    if not sent:
        return web.json_response({"ok": False, "error": "Telegram send failed"}, status=502)

    if guest_id and str(guest_id) not in ADMIN_CHAT_IDS:
        visit = format_visit(str(booking_state.get("date") or ""), str(booking_state.get("time") or ""))
        zone = booking_state.get("zone")
        zone = zone if zone in ALLOWED_ZONES else "выбранную зону"
        try:
            guests = max(1, min(30, int(booking_state.get("guests") or 0)))
        except (TypeError, ValueError):
            guests = 0
        guests_line = f"👥 Гостей: {guests}\n" if guests else ""

        guest_confirmation = (
            "✅ <b>Заявка в NOVA LOUNGE отправлена!</b>\n\n"
            f"📅 Визит: {html.escape(visit)}\n"
            f"🪑 Зона: {html.escape(zone)}\n"
            f"{guests_line}"
            "💵 Оплата производится в заведении с администратором.\n"
            "Администратор скоро свяжется с вами для подтверждения."
        )
        try:
            await bot.send_message(chat_id=guest_id, text=guest_confirmation, parse_mode="HTML")
        except Exception as exc:
            logger.warning("Не удалось отправить подтверждение гостю %s: %s", guest_id, exc)

    return web.json_response({"ok": True})


async def start_http_server() -> web.AppRunner:
    app = web.Application(client_max_size=64 * 1024)  # заявка маленькая — режем большие тела
    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_post("/api/booking", handle_booking)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=PORT)
    await site.start()
    logger.info("HTTP сервер запущен на 0.0.0.0:%s", PORT)
    return runner


async def setup_menu_button() -> None:
    # Кнопка слева от поля ввода — тоже даёт Mini App данные пользователя
    try:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="🔥 Бронь", web_app=WebAppInfo(url=WEBAPP_URL))
        )
    except Exception:
        logger.exception("Не удалось установить кнопку меню")


async def main() -> None:
    runner = await start_http_server()
    try:
        await setup_menu_button()
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
