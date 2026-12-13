"""Sardor AI Telegram Mini App API.

Asl main.py faylini o'zgartirmaydi. U main.py dagi mavjud bot yordamchilarini
import qiladi va ayni Render xizmatida Telegram webhook hamda mini-ilova API
yo'llarini birga ishga tushiradi.

Render Start Command: python miniapp_api.py
Ushbu fayl main.py bilan bir papkada bo'lishi kerak.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import time
import urllib.parse

from aiohttp import web
from aiogram import Bot
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from openai import AsyncOpenAI

import main as bot

DEFAULT_APP_ORIGIN = "https://geminichat-5efpmbu7.manus.space"
MAX_INIT_DATA_AGE_SECONDS = 24 * 60 * 60
MAX_FUTURE_AUTH_SECONDS = 5 * 60
MAX_PROMPT_CHARS = 4000


def allowed_origins() -> set[str]:
    raw = os.getenv("ALLOWED_ORIGINS", DEFAULT_APP_ORIGIN)
    return {item.strip().rstrip("/") for item in raw.split(",") if item.strip()}


def verify_init_data(init_data: str, bot_token: str) -> dict | None:
    """Telegram Mini App initData imzosini tekshiradi va user ma'lumotini qaytaradi."""
    if not init_data or not bot_token:
        return None

    try:
        pairs = urllib.parse.parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        if len({key for key, _ in pairs}) != len(pairs):
            return None
        fields = dict(pairs)
        supplied_hash = fields.pop("hash", "")
        auth_date_text = fields.get("auth_date", "")
        if not supplied_hash or not auth_date_text:
            return None

        auth_date = int(auth_date_text)
        now = int(time.time())
        if auth_date > now + MAX_FUTURE_AUTH_SECONDS or now - auth_date > MAX_INIT_DATA_AGE_SECONDS:
            return None

        data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
        expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_hash, supplied_hash):
            return None

        user_text = fields.get("user")
        if not user_text:
            return None
        user = json.loads(user_text)
        if not isinstance(user, dict) or not isinstance(user.get("id"), int):
            return None
        return user
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def cors_headers(origin: str) -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Authorization, Content-Type",
        "Access-Control-Max-Age": "600",
        "Vary": "Origin",
    }


@web.middleware
async def api_middleware(request: web.Request, handler):
    is_api = request.path.startswith("/api/")
    origin = request.headers.get("Origin", "").rstrip("/")
    permitted = allowed_origins()

    if is_api and origin and origin not in permitted:
        response = web.json_response({"error": "Bu manzildan kirishga ruxsat yo'q."}, status=403)
    elif is_api and request.method == "OPTIONS":
        response = web.Response(status=204)
    else:
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            response = web.json_response({"error": exc.reason or "So'rovni bajarib bo'lmadi."}, status=exc.status)
        except Exception:
            logging.exception("Mini-ilova API so'rovida kutilmagan xato")
            response = web.json_response({"error": "So'rovni bajarib bo'lmadi. Birozdan keyin qayta urinib ko'ring."}, status=500)

    if is_api and origin and origin in permitted:
        response.headers.update(cors_headers(origin))
    return response


def authenticated_user(request: web.Request) -> dict | None:
    authorization = request.headers.get("Authorization", "")
    scheme, separator, init_data = authorization.partition(" ")
    if not separator or scheme.lower() != "tma":
        return None
    return verify_init_data(init_data.strip(), request.app["bot_token"])


async def read_payload(request: web.Request) -> dict:
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        raise web.HTTPBadRequest(reason="JSON shaklidagi so'rov yuboring.")
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(reason="So'rov ma'lumoti noto'g'ri.")
    return data


async def chat(request: web.Request) -> web.Response:
    user = authenticated_user(request)
    if not user:
        return web.json_response({"error": "Telegram tasdiqlash ma'lumoti yaroqsiz yoki eskirgan. Mini-ilovani Telegram ichidan qayta oching."}, status=401)

    payload = await read_payload(request)
    message = payload.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > MAX_PROMPT_CHARS:
        return web.json_response({"error": f"Xabar bo'sh bo'lmasin va {MAX_PROMPT_CHARS} belgidan oshmasin."}, status=400)

    user_id = user["id"]
    full_name = " ".join(part for part in (user.get("first_name"), user.get("last_name")) if isinstance(part, str)).strip()
    await bot.save_user(user_id, full_name or "Telegram foydalanuvchisi")
    answer = await bot.ask_ai(user_id, message.strip())
    return web.json_response({"reply": answer})


async def image(request: web.Request) -> web.Response:
    user = authenticated_user(request)
    if not user:
        return web.json_response({"error": "Telegram tasdiqlash ma'lumoti yaroqsiz yoki eskirgan. Mini-ilovani Telegram ichidan qayta oching."}, status=401)

    payload = await read_payload(request)
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        return web.json_response({"error": f"Rasm tavsifi bo'sh bo'lmasin va {MAX_PROMPT_CHARS} belgidan oshmasin."}, status=400)

    image_bytes, engine, reason = await bot.generate_ai_image(prompt.strip())
    if not image_bytes:
        logging.info("Mini-ilova rasm yaratish natija bermadi: %s", reason)
        return web.json_response({"error": "Rasm hozir yaralmadi. Birozdan keyin qayta urinib ko'ring."}, status=503)

    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        mime_type = "image/png"
    elif image_bytes.startswith(b"\xff\xd8\xff"):
        mime_type = "image/jpeg"
    elif image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        mime_type = "image/webp"
    else:
        mime_type = "image/png"

    data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    return web.json_response({"image": data_url, "engine": engine})


async def health(_request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "service": "Sardor AI"})


async def preflight(_request: web.Request) -> web.Response:
    return web.Response(status=204)


async def cleanup(_app: web.Application) -> None:
    if bot.client is not None:
        await bot.client.close()
        bot.client = None
    if bot.pg_pool is not None:
        await bot.pg_pool.close()
        bot.pg_pool = None


def create_app() -> web.Application:
    bot_token, api_key = bot.get_credentials()
    telegram_bot = Bot(token=bot_token)
    app = web.Application(middlewares=[api_middleware], client_max_size=1024 * 1024)
    app["bot_token"] = bot_token
    app["telegram_bot"] = telegram_bot

    app.router.add_get("/", bot.health_check)
    app.router.add_get("/health", health)
    bot.add_score_route(app, bot_token)
    app.router.add_post("/api/chat", chat)
    app.router.add_post("/api/image", image)
    app.router.add_route("OPTIONS", "/api/{tail:.*}", preflight)

    webhook_base = (os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip()
    if not webhook_base:
        raise RuntimeError("WEBHOOK_URL yoki RENDER_EXTERNAL_URL sozlanmagan.")
    secret = os.getenv("WEBHOOK_SECRET", "").strip() or hashlib.sha256(bot_token.encode("utf-8")).hexdigest()[:32]
    SimpleRequestHandler(dispatcher=bot.dp, bot=telegram_bot, secret_token=secret).register(app, path="/webhook")

    async def on_startup() -> None:
        bot.gemini_api_key = api_key
        bot.client = AsyncOpenAI(api_key=api_key, base_url=bot.GEMINI_OPENAI_URL, timeout=60)
        await bot.init_db()
        await telegram_bot.set_my_commands(bot.BOT_COMMANDS)
        webhook_url = f"{webhook_base.rstrip('/')}/webhook"
        await telegram_bot.set_webhook(
            webhook_url,
            secret_token=secret,
            allowed_updates=bot.dp.resolve_used_update_types(),
        )
        logging.info("Webhook va mini-ilova API ishga tushdi")

    bot.dp.startup.register(on_startup)
    setup_application(app, bot.dp, bot=telegram_bot)
    app.on_cleanup.append(cleanup)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    web.run_app(create_app(), host="0.0.0.0", port=int(os.getenv("PORT", "10000")))
