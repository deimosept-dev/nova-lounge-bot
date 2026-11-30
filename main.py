import asyncio
import json
import logging
import os
from aiohttp import web
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
PORT = int(os.getenv("PORT", "8080"))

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


def build_inline_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="💨 Открыть бронь и меню NOVA LOUNGE",
                    web_app=WebAppInfo(url=WEBAPP_URL),
                )
            ]
        ]
    )


@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    text = (
        "👋 Добро пожаловать в <b>NOVA LOUNGE</b>!\n\n"
        "Через мини-приложение вы можете:\n"
        "• Выбрать зону: <b>1 этаж</b>, <b>2 этаж</b> или <b>Стол с PS</b>\n"
        "• Собрать предзаказ кальяна (крепость, бренд табака, вкусы)\n"
        "• Добавить чай, напитки, закуски или десерты\n\n"
        "💵 Оплата производится в заведении с администратором.\n"
        "Нажмите кнопку ниже, чтобы оформить бронь:"
    )
    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=build_main_keyboard(),
    )
    await message.answer(
        "Быстрый запуск приложения:",
        reply_markup=build_inline_keyboard(),
    )


@dp.message(F.web_app_data)
async def handle_webapp_data(message: types.Message):
    raw = message.web_app_data.data
    try:
        payload = json.loads(raw)
        summary = payload.get("summary", raw)
    except Exception:
        summary = raw

    user = message.from_user
    username = f"@{user.username}" if user and user.username else "без username"
    user_line = f"\n🆔 Telegram: {user.full_name} ({username}, ID: {user.id})" if user else ""

    admin_text = f"{summary}{user_line}"

    await message.answer(
        "✅ <b>Заявка принята!</b>\n\n"
        f"{summary}\n\n"
        "Администратор NOVA LOUNGE скоро свяжется с вами для подтверждения.",
        parse_mode="HTML",
    )

    if ADMIN_CHAT_ID:
        try:
            await bot.send_message(chat_id=ADMIN_CHAT_ID, text=admin_text)
        except Exception as e:
            logging.error(f"Не удалось отправить заявку администратору: {e}")


async def index_handler(request: web.Request) -> web.FileResponse:
    return web.FileResponse("index.html")


async def health_handler(request: web.Request) -> web.Response:
    return web.Response(text="NOVA LOUNGE OK")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", index_handler)
    app.router.add_get("/health", health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logging.info(f"Web server started on port {PORT}")


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных окружения Railway")
    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
