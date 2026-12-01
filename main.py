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
    return user if isinstance(user, dict)
