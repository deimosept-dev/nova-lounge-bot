import asyncio
import logging
import os
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import (
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from aiohttp import web

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://nova-lounge-bot-production.up.railway.app").strip().rstrip("/")
PORT = int(os.getenv("PORT", "8080"))

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "index.html"

if not BOT_TOKEN:
    raise RuntimeError("Не задана переменная окружения BOT_TOKEN")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def build_main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text="🔥 Забронировать стол и сделать предзаказ",
                    web_app=WebAppInfo(url=WEBAPP_URL),
                )
            ]
        ],
        resize_keyboard=True,
    )


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    text = (
        "👋 Добро пожаловать в <b>NOVA LOUNGE</b>!\n\n"
        "Через мини-приложение вы можете:\n"
        "• Выбрать зону: 1 этаж, 2 этаж или Стол с PS\n"
        "• Собрать предзаказ кальяна (крепость, бренд табака, вкусы)\n"
        "• Добавить чай, напитки, закуски или десерты\n\n"
        "💵 Оплата производится в заведении с администратором.\n"
        "Нажмите кнопку ниже, чтобы оформить бронь:"
    )
    await message.answer(text, parse_mode="HTML", reply_markup=build_main_keyboard())


@dp.message(F.web_app_data)
async def handle_webapp_data(message: Message) -> None:
    raw = message.web_app_data.data if message.web_app_data else ""
    if ADMIN_CHAT_ID:
        try:
            await bot.send_message(
                chat_id=ADMIN_CHAT_ID,
                text=f"📩 Данные из Mini App:\n\n{raw}",
            )
        except Exception as exc:
            logger.exception("Ошибка отправки web_app_data админу: %s", exc)
    await message.answer("✅ Заявка получена! Администратор свяжется с вами.")


async def handle_index(request: web.Request) -> web.Response:
    if not INDEX_FILE.exists():
        return web.Response(text="index.html not found", status=404)
    return web.FileResponse(INDEX_FILE)


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


async def handle_booking(request: web.Request) -> web.Response:
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)

    summary = (data.get("summary") or "").strip()
    booking_state = data.get("state") or {}
    user = data.get("user") or {}

    if not summary:
        return web.json_response({"ok": False, "error": "Empty summary"}, status=400)

    tg_lines = []
    guest_id = None
    if isinstance(user, dict) and user:
        guest_id = user.get("id")
        full_name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")]))
        username = f"@{user['username']}" if user.get("username") else ""
        meta = " | ".join(filter(None, [full_name, username, f"ID: {guest_id}" if guest_id else ""]))
        if meta:
            tg_lines.append(f"📲 Аккаунт Telegram: {meta}")

    final_message = summary if not tg_lines else f"{summary}\n\n" + "\n".join(tg_lines)

    if not ADMIN_CHAT_ID:
        logger.warning("ADMIN_CHAT_ID не задан, заявка не отправлена в чат")
        return web.json_response({"ok": False, "error": "ADMIN_CHAT_ID not configured"}, status=500)

    try:
        await bot.send_message(chat_id=ADMIN_CHAT_ID, text=final_message)
    except Exception as exc:
        logger.exception("Не удалось отправить заявку админу: %s", exc)
        return web.json_response({"ok": False, "error": "Telegram send failed"}, status=502)

    if guest_id and str(guest_id) != str(ADMIN_CHAT_ID):
        visit_date = booking_state.get("date") or "выбранную дату"
        visit_time = booking_state.get("time") or ""
        zone = booking_state.get("zone") or "выбранную зону"
        time_part = f" в {visit_time}" if visit_time else ""

        guest_confirmation = (
            "✅ <b>Заявка в NOVA LOUNGE отправлена!</b>\n\n"
            f"📅 Визит: {visit_date}{time_part}\n"
            f"🪑 Зона: {zone}\n"
            "💵 Оплата производится в заведении с администратором.\n"
            "Администратор скоро свяжется с вами для подтверждения."
        )
        try:
            await bot.send_message(chat_id=guest_id, text=guest_confirmation, parse_mode="HTML")
        except Exception as exc:
            logger.warning("Не удалось отправить подтверждение гостю %s: %s", guest_id, exc)

    return web.json_response({"ok": True})


async def start_http_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_post("/api/booking", handle_booking)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=PORT)
    await site.start()
    logger.info("HTTP сервер запущен на 0.0.0.0:%s", PORT)
    return runner


async def main() -> None:
    runner = await start_http_server()
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
