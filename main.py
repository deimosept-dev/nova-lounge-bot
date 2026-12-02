import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import (
    KeyboardButton,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from aiohttp import web

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

_raw_admin_ids = os.getenv("ADMIN_CHAT_ID", "-1002674899432").strip()
ADMIN_CHAT_IDS = [x.strip() for x in _raw_admin_ids.split(",") if x.strip()]

_raw_thread_id = os.getenv("BOOKING_THREAD_ID", "314").strip()
BOOKING_THREAD_ID = int(_raw_thread_id) if _raw_thread_id.isdigit() else 314

WEBAPP_URL = os.getenv(
    "WEBAPP_URL", "https://nova-lounge-bot-production.up.railway.app"
).strip().rstrip("/")
PORT = int(os.getenv("PORT", "8080"))
REQUIRE_INIT_DATA = os.getenv("REQUIRE_INIT_DATA", "0").strip() == "1"
BOOKING_COOLDOWN = int(os.getenv("BOOKING_COOLDOWN", "20"))

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "index.html"
PHONES_FILE = BASE_DIR / "phones.json"

ALLOWED_ZONES = {"1 этаж", "2 этаж", "Стол с PS"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

if not BOT_TOKEN:
    raise RuntimeError("Не задана переменная окружения BOT_TOKEN")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

_last_booking: dict[str, float] = {}
_phones_lock = asyncio.Lock()


def normalize_ru_10_digits(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits[0] in ("7", "8"):
        digits = digits[1:]
    if len(digits) == 10:
        return digits
    return ""


def _load_phones_sync() -> dict[str, str]:
    if not PHONES_FILE.exists():
        return {}
    try:
        data = json.loads(PHONES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("Не удалось прочитать phones.json: %s", exc)
        return {}


def _save_phones_sync(data: dict[str, str]) -> None:
    PHONES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


async def save_user_phone(user_id: int | str | None, raw_phone: str) -> None:
    if not user_id:
        return
    clean = normalize_ru_10_digits(raw_phone)
    if not clean:
        return
    uid_str = str(user_id)
    async with _phones_lock:
        phones = _load_phones_sync()
        phones[uid_str] = clean
        _save_phones_sync(phones)


async def get_user_phone(user_id: int | str | None) -> str:
    if not user_id:
        return ""
    async with _phones_lock:
        phones = _load_phones_sync()
        return phones.get(str(user_id), "")


def verify_init_data(init_data: str, token: str, max_age: int = 24 * 3600):
    """Возвращает dict пользователя, если подпись Telegram WebApp верна; иначе None."""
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

    raw_user = data.get("user", "{}")
    try:
        user = json.loads(raw_user)
    except ValueError:
        return {}
    if isinstance(user, dict):
        return user
    return {}


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    if message.chat.type != "private":
        return
    try:
        await bot.set_chat_menu_button(
            chat_id=message.chat.id,
            menu_button=MenuButtonWebApp(
                text="Бронь и меню",
                web_app=WebAppInfo(url=WEBAPP_URL),
            ),
        )
    except Exception as exc:
        logger.warning("Не удалось обновить MenuButton: %s", exc)

    contact_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 Поделиться номером", request_contact=True)]
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )

    await message.answer(
        "<b>NOVA LOUNGE</b>\n"
        "Выберите столик, время и предзаказ через кнопку меню рядом со строкой ввода.\n"
        "Нажмите «Поделиться номером», чтобы номер сохранился и подставлялся автоматически.",
        parse_mode="HTML",
        reply_markup=contact_kb,
    )


@dp.message(F.contact)
async def handle_contact(message: Message) -> None:
    contact = message.contact
    if not contact or not contact.phone_number:
        return
    target_uid = contact.user_id or (message.from_user.id if message.from_user else None)
    await save_user_phone(target_uid, contact.phone_number)
    if message.chat.type == "private":
        await message.answer(
            "Номер сохранён. Теперь при открытии мини-приложения он подставится автоматически."
        )


async def handle_index(request: web.Request) -> web.Response:
    if not INDEX_FILE.exists():
        return web.Response(status=404, text="index.html not found")
    return web.FileResponse(INDEX_FILE)


async def handle_user_phone(request: web.Request) -> web.Response:
    init_data = request.query.get("initData", "")
    verified_user = verify_init_data(init_data, BOT_TOKEN) if init_data else None
    uid = verified_user.get("id") if verified_user else None
    phone = await get_user_phone(uid)
    return web.json_response({"ok": True, "phone": phone})


async def handle_booking(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)

    if not isinstance(payload, dict):
        return web.json_response({"ok": False, "error": "Invalid payload"}, status=400)

    init_data = payload.get("initData") or ""
    verified_user = verify_init_data(init_data, BOT_TOKEN) if init_data else None

    if REQUIRE_INIT_DATA and not verified_user:
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)

    state = payload.get("state") if isinstance(payload.get("state"), dict) else {}
    date_val = str(state.get("date") or "").strip()
    time_val = str(state.get("time") or "").strip()
    zone_val = str(state.get("zone") or "").strip()

    if date_val and not DATE_RE.match(date_val):
        return web.json_response({"ok": False, "error": "Invalid date"}, status=400)
    if time_val and not TIME_RE.match(time_val):
        return web.json_response({"ok": False, "error": "Invalid time"}, status=400)
    if zone_val and zone_val not in ALLOWED_ZONES:
        return web.json_response({"ok": False, "error": "Invalid zone"}, status=400)

    user_obj = verified_user if verified_user else (
        payload.get("user") if isinstance(payload.get("user"), dict) else {}
    )
    peer_ip = request.remote or "unknown"
    rate_key = f"uid:{user_obj['id']}" if user_obj.get("id") else f"ip:{peer_ip}"

    now_ts = time.time()
    prev_ts = _last_booking.get(rate_key, 0.0)
    if now_ts - prev_ts < BOOKING_COOLDOWN:
        return web.json_response(
            {"ok": False, "error": "Too many requests"}, status=429
        )
    _last_booking[rate_key] = now_ts

    summary = str(payload.get("summary") or "").strip()
    if not summary:
        return web.json_response({"ok": False, "error": "Empty summary"}, status=400)
    if len(summary) > 3500:
        summary = summary[:3500] + "\n…"

    phone_from_payload = str(payload.get("phone") or state.get("phone") or "").strip()
    if not phone_from_payload:
        m = re.search(r"Телефон:\s*\+7\s*([\d\s\-()]+)", summary)
        if m:
            phone_from_payload = m.group(1)
    if user_obj.get("id") and phone_from_payload:
        await save_user_phone(user_obj["id"], phone_from_payload)

    tg_lines = []
    if user_obj.get("id"):
        uname = f"@{user_obj['username']}" if user_obj.get("username") else "без username"
        full_name = " ".join(
            p for p in [user_obj.get("first_name"), user_obj.get("last_name")] if p
        )
        tg_lines.append(
            f"✈️ Telegram: {html.escape(full_name or 'Гость')} ({html.escape(uname)}, ID: <code>{user_obj['id']}</code>)"
        )

    message_text = html.escape(summary)
    if tg_lines:
        message_text += "\n" + "\n".join(tg_lines)

    if not ADMIN_CHAT_IDS:
        logger.warning("ADMIN_CHAT_ID не задан — заявка не отправлена в чат:\n%s", summary)
        return web.json_response({"ok": True, "warning": "ADMIN_CHAT_ID not set"})

    sent_count = 0
    for chat_id in ADMIN_CHAT_IDS:
        try:
            target = int(chat_id) if chat_id.lstrip("-").isdigit() else chat_id
            send_kwargs = {
                "chat_id": target,
                "text": message_text,
                "parse_mode": "HTML",
            }
            if BOOKING_THREAD_ID and str(target) == "-1002674899432":
                send_kwargs["message_thread_id"] = BOOKING_THREAD_ID
            await bot.send_message(**send_kwargs)
            sent_count += 1
        except Exception as exc:
            logger.error("Ошибка отправки в %s: %s", chat_id, exc)

    if sent_count == 0:
        return web.json_response(
            {"ok": False, "error": "Failed to deliver notification"}, status=502
        )

    return web.json_response({"ok": True})


async def run_web_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/user-phone", handle_user_phone)
    app.router.add_post("/api/booking", handle_booking)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=PORT)
    await site.start()
    logger.info("HTTP-сервер запущен на 0.0.0.0:%s", PORT)
    return runner


async def main() -> None:
    runner = await run_web_server()
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        logger.info("Запуск polling бота...")
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
