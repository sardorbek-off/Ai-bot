"""Sardor AI Telegram Mini App API va Web UI (/app).

main.py dagi mavjud bot yordamchilari va slides_engine.py bilan to'liq
integratsiya qilingan: Chat, Tarix, Rasm, Canva Slayd, Fayl/PDF/Reja,
Qidiruv, Tarjima va Sozlamalar (AI model tanlash, Rasm AI, Ovozli javob,
Xotirani tozalash).

Render Start Command: python miniapp_api.py (yoki python main.py)
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path

from aiogram import Bot
from aiogram.types import BufferedInputFile, MenuButtonWebApp, WebAppInfo
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web
from openai import AsyncOpenAI

if "main" in sys.modules:
    import main as bot
elif getattr(sys.modules.get("__main__"), "BOT_COMMANDS", None) is not None:
    bot = sys.modules["__main__"]
else:
    import main as bot
import slides_engine

DEFAULT_APP_ORIGIN = "https://geminichat-5efpmbu7.manus.space"
MAX_INIT_DATA_AGE_SECONDS = 24 * 60 * 60
MAX_FUTURE_AUTH_SECONDS = 5 * 60
MAX_PROMPT_CHARS = 4000


def allowed_origins() -> set[str]:
    raw = os.getenv("ALLOWED_ORIGINS", DEFAULT_APP_ORIGIN)
    origins = {item.strip().rstrip("/") for item in raw.split(",") if item.strip()}
    for env_key in ("WEBHOOK_URL", "RENDER_EXTERNAL_URL", "MINIAPP_URL"):
        val = os.getenv(env_key, "").strip().rstrip("/")
        if val:
            parsed = urllib.parse.urlparse(val)
            if parsed.scheme and parsed.netloc:
                origins.add(f"{parsed.scheme}://{parsed.netloc}")
    return origins


def resolve_miniapp_url(webhook_base: str = "") -> str:
    """Mini-ilova URL manzilini aniqlaydi (eski manus.space o'rniga o'z /app sahifasini beradi)."""
    env_url = os.getenv("MINIAPP_URL", "").strip()
    if env_url and "manus.space" not in env_url.lower():
        return env_url
    base = (webhook_base or os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
    return f"{base}/app" if base else ""


async def sync_bot_menu_button(telegram_bot: Bot, webhook_base: str = "") -> None:
    """Telegram botning chap pastdagi Mini App tugmasini avtomatik yangilaydi."""
    app_url = resolve_miniapp_url(webhook_base)
    if not app_url.startswith("https://"):
        return
    try:
        await telegram_bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(
                text="✨ Sardor AI",
                web_app=WebAppInfo(url=app_url),
            )
        )
        logging.info("Mini App menyu tugmasi yangilandi: %s", app_url)
    except Exception:
        logging.warning("Mini App menyu tugmasini yangilab bo'lmadi", exc_info=True)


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
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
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
            response = web.json_response(
                {"error": "So'rovni bajarib bo'lmadi. Birozdan keyin qayta urinib ko'ring."},
                status=500,
            )

    if is_api and origin and origin in permitted:
        response.headers.update(cors_headers(origin))
    return response


def authenticated_user(request: web.Request) -> dict | None:
    authorization = request.headers.get("Authorization", "")
    scheme, separator, init_data = authorization.partition(" ")
    if not separator or scheme.lower() != "tma":
        return None
    return verify_init_data(init_data.strip(), request.app["bot_token"])


def _require_auth(request: web.Request) -> tuple[dict | None, web.Response | None]:
    user = authenticated_user(request)
    if not user:
        return None, web.json_response(
            {"error": "Telegram tasdiqlash ma'lumoti yaroqsiz yoki eskirgan. Mini-ilovani Telegram ichidan qayta oching."},
            status=401,
        )
    return user, None


async def _ensure_user(user: dict) -> tuple[int, str]:
    user_id = user["id"]
    full_name = " ".join(part for part in (user.get("first_name"), user.get("last_name")) if isinstance(part, str)).strip()
    name = full_name or "Telegram foydalanuvchisi"
    await bot.save_user(user_id, name)
    return user_id, name


async def read_payload(request: web.Request) -> dict:
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        raise web.HTTPBadRequest(reason="JSON shaklidagi so'rov yuboring.")
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(reason="So'rov ma'lumoti noto'g'ri.")
    return data


async def _build_settings_snapshot(user_id: int, name: str = "") -> dict:
    premium = await bot.is_premium(user_id)
    current_ai = await bot.get_user_ai(user_id)
    current_img = await bot.get_user_img(user_id)
    voice_on = await bot.voice_enabled(user_id)

    ai_list = []
    for code in bot.ai_available():
        meta = bot.AI_PROVIDERS[code]
        ai_list.append(
            {
                "code": code,
                "title": meta["title"],
                "premium_only": bool(meta.get("premium")),
                "limit": meta.get("limit"),
            }
        )

    img_list = []
    for code in bot.img_engines_available():
        title, desc = bot.IMG_ENGINES[code]
        img_list.append({"code": code, "title": title, "description": desc})

    theme_list = [{"code": k, "name": v.name, "is_dark": v.is_dark} for k, v in slides_engine.THEMES.items()]

    return {
        "user": {"id": user_id, "name": name, "is_premium": premium},
        "settings": {
            "ai": current_ai,
            "image_engine": current_img,
            "voice_enabled": voice_on,
        },
        "options": {
            "ai_models": ai_list,
            "image_engines": img_list,
            "slide_themes": theme_list,
            "languages": [{"code": k, "name": v} for k, v in bot.LANGUAGES.items()],
            "file_types": ["pdf", "docx", "xlsx", "txt"],
        },
    }


async def me_or_settings(request: web.Request) -> web.Response:
    user, err = _require_auth(request)
    if err:
        return err
    user_id, name = await _ensure_user(user)
    return web.json_response(await _build_settings_snapshot(user_id, name))


async def update_settings(request: web.Request) -> web.Response:
    user, err = _require_auth(request)
    if err:
        return err
    user_id, name = await _ensure_user(user)
    payload = await read_payload(request)

    if "ai" in payload:
        code = str(payload["ai"]).strip()
        if code not in bot.ai_available():
            return web.json_response({"error": "Tanlangan AI modeli mavjud emas."}, status=400)
        if bot.AI_PROVIDERS[code].get("premium") and not await bot.is_premium(user_id):
            return web.json_response({"error": "Bu AI modeli faqat Premium foydalanuvchilar uchun."}, status=403)
        await bot.set_user_ai(user_id, code)

    if "image_engine" in payload:
        eng = str(payload["image_engine"]).strip()
        if eng not in bot.img_engines_available():
            return web.json_response({"error": "Tanlangan rasm generatori mavjud emas."}, status=400)
        await bot.set_user_img(user_id, eng)

    if "voice_enabled" in payload:
        enabled = bool(payload["voice_enabled"])
        await bot.sql("UPDATE users SET voice = $1 WHERE user_id = $2", int(enabled), user_id)

    if payload.get("reset_history"):
        bot.history[user_id] = []
        await bot.save_history_to_db(user_id)

    return web.json_response(await _build_settings_snapshot(user_id, name))


async def get_history(request: web.Request) -> web.Response:
    user, err = _require_auth(request)
    if err:
        return err
    user_id, _ = await _ensure_user(user)
    items = await bot.load_history(user_id)
    return web.json_response({"history": items[-30:]})


async def reset_history(request: web.Request) -> web.Response:
    user, err = _require_auth(request)
    if err:
        return err
    user_id, _ = await _ensure_user(user)
    bot.history[user_id] = []
    await bot.save_history_to_db(user_id)
    return web.json_response({"ok": True, "message": "Suhbat xotirasi tozalandi."})


async def chat(request: web.Request) -> web.Response:
    user, err = _require_auth(request)
    if err:
        return err

    payload = await read_payload(request)
    message = payload.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > MAX_PROMPT_CHARS:
        return web.json_response({"error": f"Xabar bo'sh bo'lmasin va {MAX_PROMPT_CHARS} belgidan oshmasin."}, status=400)

    user_id, _ = await _ensure_user(user)
    answer = await bot.ask_ai(user_id, message.strip())
    return web.json_response({"reply": answer, "ai": await bot.get_user_ai(user_id)})


async def image(request: web.Request) -> web.Response:
    user, err = _require_auth(request)
    if err:
        return err

    payload = await read_payload(request)
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        return web.json_response({"error": f"Rasm tavsifi bo'sh bo'lmasin va {MAX_PROMPT_CHARS} belgidan oshmasin."}, status=400)

    user_id, _ = await _ensure_user(user)
    engine_pref = str(payload.get("engine") or "").strip() or await bot.get_user_img(user_id)
    if engine_pref not in bot.img_engines_available():
        engine_pref = "auto"

    image_bytes, engine, reason = await bot.generate_ai_image(prompt.strip(), engine=engine_pref)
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


async def slides(request: web.Request) -> web.Response:
    user, err = _require_auth(request)
    if err:
        return err

    payload = await read_payload(request)
    topic = payload.get("topic") or payload.get("prompt")
    if not isinstance(topic, str) or not topic.strip() or len(topic) > MAX_PROMPT_CHARS:
        return web.json_response({"error": f"Mavzu bo'sh bo'lmasin va {MAX_PROMPT_CHARS} belgidan oshmasin."}, status=400)

    user_id, _ = await _ensure_user(user)
    theme_choice = str(payload.get("theme") or "").strip()
    prompt_text = topic.strip()
    if theme_choice and theme_choice in slides_engine.THEMES:
        prompt_text += f"\n\nDizayn mavzusi albatta '{theme_choice}' bo'lsin."

    raw = await bot.ask_ai(user_id, bot.SLIDE_JSON_PROMPT + prompt_text, save_history=False)
    plan = bot.parse_slide_plan(raw)
    if not plan:
        md_answer = await bot.ask_ai(
            user_id,
            bot.FILE_PROMPT + prompt_text + "\n\nFayl turi albatta pptx bo'lsin.",
            save_history=False,
        )
        parsed = bot.parse_file_answer(md_answer)
        if not parsed or not parsed[1].strip():
            return web.json_response({"error": "Slayd rejasini tuzib bo'lmadi. Qayta urinib ko'ring."}, status=502)
        filename = f"{Path(parsed[0]).stem or 'taqdimot'}.pptx"
        pptx_bytes = slides_engine.build_slides_from_markdown(parsed[1])
        title = topic.strip()[:80]
        slides_count = max(1, parsed[1].count("# "))
        theme_name = "Canva Studio"
    else:
        if theme_choice and theme_choice in slides_engine.THEMES:
            plan["theme"] = theme_choice
        img_tasks: list[tuple[int, asyncio.Task]] = []
        for idx, sdata in enumerate(plan["slides"]):
            if len(img_tasks) >= 2:
                break
            img_prompt = str(sdata.get("image_prompt") or "").strip()
            if img_prompt:
                img_tasks.append((idx, asyncio.create_task(bot._fetch_slide_image(img_prompt))))
        images: dict[int, bytes] = {}
        if img_tasks:
            results = await asyncio.gather(*(t for _, t in img_tasks), return_exceptions=True)
            for (idx, _), res in zip(img_tasks, results):
                if isinstance(res, bytes) and res:
                    images[idx] = res

        pptx_bytes = slides_engine.build_canva_presentation(plan, images=images)
        raw_name = str(plan.get("filename") or "taqdimot.pptx")
        clean_stem = re.sub(r"[^\w.\- ]", "", Path(raw_name).stem).strip(" .")[:50] or "taqdimot"
        filename = f"{clean_stem}.pptx"
        title = str(plan.get("title") or topic.strip())[:100]
        slides_count = len(plan["slides"])
        theme_name = slides_engine.pick_theme(plan.get("theme"), title).name

    sent_to_chat = False
    if payload.get("send_to_chat", True):
        tg_bot: Bot | None = request.app.get("telegram_bot")
        if tg_bot is not None:
            try:
                await tg_bot.send_document(
                    chat_id=user_id,
                    document=BufferedInputFile(pptx_bytes, filename=filename),
                    caption=f"🎨 {title}\n• Slaydlar: {slides_count} ta • Uslub: {theme_name}",
                )
                sent_to_chat = True
            except Exception:
                logging.warning("Mini-ilova slaydini chatga yuborib bo'lmadi", exc_info=True)

    return web.json_response(
        {
            "filename": filename,
            "title": title,
            "theme": theme_name,
            "slides_count": slides_count,
            "sent_to_chat": sent_to_chat,
            "mime_type": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "file_base64": base64.b64encode(pptx_bytes).decode("ascii"),
        }
    )


async def create_file(request: web.Request) -> web.Response:
    user, err = _require_auth(request)
    if err:
        return err

    payload = await read_payload(request)
    prompt = payload.get("prompt")
    kind = str(payload.get("kind") or "").strip().lower()
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        return web.json_response({"error": f"So'rov bo'sh bo'lmasin va {MAX_PROMPT_CHARS} belgidan oshmasin."}, status=400)

    if kind == "pptx":
        return await slides(request)

    user_id, _ = await _ensure_user(user)
    full_req = prompt.strip()
    if kind:
        full_req += f"\n\nFayl turi albatta {kind} bo'lsin."
    answer = await bot.ask_ai(user_id, bot.FILE_PROMPT + full_req, save_history=False)
    parsed = bot.parse_file_answer(answer)
    if not parsed or not parsed[1].strip():
        return web.json_response({"reply": answer, "is_text_only": True})

    name, content = parsed
    if kind:
        name = f"{Path(name).stem or 'fayl'}.{kind}"
    data = bot.build_file(name, content)

    sent_to_chat = False
    if payload.get("send_to_chat", True):
        tg_bot: Bot | None = request.app.get("telegram_bot")
        if tg_bot is not None:
            try:
                await tg_bot.send_document(chat_id=user_id, document=BufferedInputFile(data, filename=name))
                sent_to_chat = True
            except Exception:
                logging.warning("Mini-ilova faylini chatga yuborib bo'lmadi", exc_info=True)

    return web.json_response(
        {
            "filename": name,
            "sent_to_chat": sent_to_chat,
            "file_base64": base64.b64encode(data).decode("ascii"),
        }
    )


async def search(request: web.Request) -> web.Response:
    user, err = _require_auth(request)
    if err:
        return err

    payload = await read_payload(request)
    query = payload.get("query")
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_PROMPT_CHARS:
        return web.json_response({"error": "Qidiruv so'rovi bo'sh bo'lmasin."}, status=400)

    await _ensure_user(user)
    answer = await bot.ask_gemini_native([{"text": query.strip()}], use_search=True)
    return web.json_response({"reply": answer})


async def translate(request: web.Request) -> web.Response:
    user, err = _require_auth(request)
    if err:
        return err

    payload = await read_payload(request)
    text = payload.get("text")
    target = str(payload.get("target") or "uz").strip().lower()
    if target not in bot.LANGUAGES:
        target = "uz"
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_PROMPT_CHARS:
        return web.json_response({"error": "Tarjima matni bo'sh bo'lmasin."}, status=400)

    user_id, _ = await _ensure_user(user)
    prompt = f"Quyidagi matnni {bot.LANGUAGES[target]} tiliga tarjima qil. Faqat tarjimani yoz:\n\n{text.strip()}"
    answer = await bot.ask_ai(user_id, prompt, save_history=False)
    return web.json_response({"reply": answer, "target": target})


MINIAPP_HTML = """<!doctype html>
<html lang="uz">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no" />
  <title>Sardor AI</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: #070913;
      --bg2: #120d26;
      --card: rgba(20, 24, 43, 0.86);
      --card-solid: #15192e;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent2: #8b5cf6;
      --border: rgba(148, 163, 184, 0.18);
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at 80% 10%, rgba(139, 92, 246, 0.22), transparent 45%),
                  radial-gradient(circle at 15% 80%, rgba(56, 189, 248, 0.16), transparent 50%),
                  linear-gradient(180deg, var(--bg) 0%, var(--bg2) 100%);
      color: var(--text);
      min-height: 100vh;
      padding-bottom: 92px;
    }
    .topbar {
      position: sticky; top: 0; z-index: 20;
      display: flex; align-items: center; justify-content: space-between;
      padding: 12px 16px;
      background: rgba(7, 9, 19, 0.78);
      backdrop-filter: blur(14px);
      border-bottom: 1px solid var(--border);
    }
    .topbar-left { display: flex; align-items: center; gap: 10px; }
    .icon-btn {
      background: rgba(255,255,255,0.06); border: 1px solid var(--border);
      color: var(--text); width: 34px; height: 34px; border-radius: 10px;
      display: grid; place-items: center; cursor: pointer; font-size: 16px;
    }
    .model-btn {
      background: rgba(255,255,255,0.06); border: 1px solid var(--border);
      color: var(--text); padding: 7px 12px; border-radius: 999px;
      font-size: 14px; font-weight: 600; cursor: pointer;
      display: flex; align-items: center; gap: 6px;
    }
    .topbar-right { display: flex; align-items: center; gap: 8px; }
    .pill-plan {
      font-size: 12px; font-weight: 600; padding: 6px 12px; border-radius: 999px;
      background: linear-gradient(135deg, rgba(56,189,248,0.16), rgba(139,92,246,0.24));
      border: 1px solid rgba(139,92,246,0.45); color: #e2e8f0;
    }
    .orb {
      width: 32px; height: 32px; border-radius: 50%;
      background: radial-gradient(circle at 30% 30%, #38bdf8, #6366f1 55%, #1e1b4b);
      border: 1px solid rgba(255,255,255,0.22);
      display: grid; place-items: center; font-size: 13px; font-weight: 700;
    }
    main { padding: 16px; max-width: 640px; margin: 0 auto; }
    .panel { display: none; }
    .panel.active { display: block; }
    .hero { text-align: center; padding: 18px 8px 14px; }
    .eyebrow {
      display: inline-flex; align-items: center; gap: 6px;
      font-size: 11px; letter-spacing: 0.08em; font-weight: 700;
      padding: 5px 12px; border-radius: 999px;
      background: rgba(56,189,248,0.08); border: 1px solid var(--border);
      color: #cbd5e1; margin-bottom: 14px;
    }
    .eyebrow::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--accent); }
    .hero h1 { font-size: 27px; line-height: 1.24; margin: 0 0 10px; font-weight: 700; }
    .hero h1 em { font-style: italic; font-family: Georgia, serif; font-weight: 600; color: #e2e8f0; }
    .hero p { margin: 0 0 16px; font-size: 13px; color: var(--muted); }
    .chips { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; margin-bottom: 16px; }
    .chip {
      background: var(--card); border: 1px solid var(--border); color: var(--text);
      padding: 8px 13px; border-radius: 999px; font-size: 12px; font-weight: 500;
      cursor: pointer; display: inline-flex; align-items: center; gap: 6px;
    }
    .card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; padding: 14px; margin-bottom: 12px;
      backdrop-filter: blur(12px);
    }
    .mode-switch {
      display: inline-flex; background: rgba(255,255,255,0.05);
      border: 1px solid var(--border); border-radius: 999px; padding: 3px;
      margin-bottom: 10px;
    }
    .mode-switch button {
      border: 0; background: transparent; color: var(--muted);
      padding: 6px 14px; border-radius: 999px; font-size: 12px; font-weight: 600; cursor: pointer;
    }
    .mode-switch button.active { background: rgba(255,255,255,0.14); color: var(--text); }
    label { display: block; font-size: 12px; color: var(--muted); margin-bottom: 6px; font-weight: 600; }
    textarea, input, select {
      width: 100%; background: rgba(7, 9, 19, 0.72); color: var(--text);
      border: 1px solid var(--border); border-radius: 12px;
      padding: 11px 13px; font-size: 14px; outline: none; margin-bottom: 10px;
    }
    button.primary {
      width: 100%; border: 0; border-radius: 12px; padding: 12px 14px;
      font-size: 14px; font-weight: 700; cursor: pointer; color: #fff;
      background: linear-gradient(135deg, #0ea5e9, #7c3aed);
    }
    button.secondary {
      width: 100%; background: rgba(255,255,255,0.04); color: var(--text);
      border: 1px solid var(--border); border-radius: 12px; padding: 11px 14px;
      font-size: 14px; font-weight: 600; cursor: pointer;
    }
    .composer-row { display: flex; gap: 8px; align-items: flex-end; }
    .composer-row textarea { margin-bottom: 0; flex: 1; resize: none; }
    .send-btn {
      width: 44px; height: 44px; border-radius: 50%; border: 0; cursor: pointer; flex-shrink: 0;
      background: linear-gradient(135deg, #38bdf8, #8b5cf6); color: #fff; font-size: 18px;
      display: grid; place-items: center;
    }
    .msg { padding: 10px 12px; border-radius: 12px; margin-bottom: 8px; font-size: 14px; line-height: 1.5; white-space: pre-wrap; }
    .msg.user { background: rgba(56, 189, 248, 0.14); border: 1px solid rgba(56, 189, 248, 0.25); }
    .msg.bot { background: rgba(255, 255, 255, 0.04); border: 1px solid var(--border); }
    .out { white-space: pre-wrap; font-size: 14px; line-height: 1.5; }
    .out img { width: 100%; border-radius: 12px; margin-top: 8px; }
    .row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 0; border-bottom: 1px solid var(--border); }
    .row:last-child { border-bottom: 0; }
    .status-dot { text-align: center; font-size: 11px; color: var(--muted); margin-top: 6px; }
    .status-dot::before { content: "● "; color: #22c55e; }
    nav {
      position: fixed; bottom: 0; left: 0; right: 0; z-index: 25;
      background: rgba(11, 14, 28, 0.94); backdrop-filter: blur(14px);
      border-top: 1px solid var(--border);
      display: grid; grid-template-columns: repeat(5, 1fr); padding: 7px 4px 10px;
    }
    nav button {
      background: none; border: 0; color: var(--muted); font-size: 11px;
      padding: 4px 2px; display: flex; flex-direction: column; align-items: center; gap: 3px; cursor: pointer;
    }
    nav button.active { color: var(--accent); font-weight: 700; }
    .modal-backdrop {
      position: fixed; inset: 0; background: rgba(0,0,0,0.65); z-index: 40;
      display: none; align-items: flex-end; justify-content: center;
    }
    .modal-backdrop.open { display: flex; }
    .sheet {
      width: 100%; max-width: 640px; background: var(--card-solid);
      border-top-left-radius: 20px; border-top-right-radius: 20px;
      border-top: 1px solid var(--border); padding: 16px; max-height: 75vh; overflow-y: auto;
    }
    .sheet h3 { margin: 0 0 12px; font-size: 16px; display: flex; justify-content: space-between; align-items: center; }
    .model-item {
      width: 100%; text-align: left; background: rgba(255,255,255,0.04);
      border: 1px solid var(--border); color: var(--text); border-radius: 12px;
      padding: 11px 13px; margin-bottom: 8px; cursor: pointer;
      display: flex; justify-content: space-between; align-items: center; font-size: 14px;
    }
    .model-item.selected { border-color: var(--accent); background: rgba(56,189,248,0.12); }
    .toast {
      position: fixed; bottom: 84px; left: 50%; transform: translateX(-50%);
      background: #1e293b; color: #f8fafc; border: 1px solid var(--border);
      padding: 9px 14px; border-radius: 12px; font-size: 13px; z-index: 50; display: none;
      max-width: 90%; text-align: center;
    }
  </style>
</head>
<body>
  <div class="topbar">
    <div class="topbar-left">
      <button class="icon-btn" onclick="openTabByName('tools')" title="Vositalar">☰</button>
      <button class="model-btn" onclick="openModelModal()">
        <span id="activeModelLabel">Sardor AI</span> <span>⌄</span>
      </button>
    </div>
    <div class="topbar-right">
      <span class="pill-plan" id="planBadge">Shaxsiy</span>
      <div class="orb" id="userOrb">✦</div>
    </div>
  </div>

  <main>
    <!-- CHAT / ASOSIY -->
    <section id="tab-chat" class="panel active">
      <div class="hero">
        <div class="eyebrow">SHAXSIY YORDAMCHINGIZ</div>
        <h1>Nimada yordam beray,<br><em id="heroName">do'stim</em>?</h1>
        <p>Fikringizni yozing — birgalikda yechim topamiz.</p>
        <div class="chips">
          <button class="chip" onclick="quickMode('chat', 'Sun\\'iy intellekt haqida qisqa tushuntir')">✨ Savol berish</button>
          <button class="chip" onclick="openTabByName('image')">🖼 Rasm yaratish</button>
          <button class="chip" onclick="openTabByName('slides')">📊 Slayd yaratish</button>
          <button class="chip" onclick="openTabByName('tools')">🌐 Qidiruv &amp; Tarjima</button>
        </div>
      </div>

      <div id="chatLog"></div>

      <div class="card">
        <div class="mode-switch">
          <button class="active" id="modeChatBtn" onclick="setComposerMode('chat')">Chat</button>
          <button id="modeSlideBtn" onclick="setComposerMode('slide')">Slayd</button>
          <button id="modePlanBtn" onclick="setComposerMode('plan')">Reja</button>
        </div>
        <div class="composer-row">
          <textarea id="chatInput" rows="2" placeholder="Savolingizni yozing..."></textarea>
          <button class="send-btn" onclick="submitComposer()">➤</button>
        </div>
        <div class="status-dot" id="aiStatusDot">AI xizmati sozlangan</div>
      </div>
    </section>

    <!-- TARIX -->
    <section id="tab-history" class="panel">
      <div class="card">
        <div class="row">
          <strong>🕒 Suhbat tarixi</strong>
          <button class="chip" onclick="loadHistory()">Yangilash</button>
        </div>
      </div>
      <div id="historyList" class="card out">Tarix yuklanmoqda...</div>
    </section>

    <!-- RASM -->
    <section id="tab-image" class="panel">
      <div class="card">
        <label>🎨 AI Rasm yaratish</label>
        <textarea id="imgPrompt" rows="3" placeholder="Masalan: Kosmosda suzayotgan futuristik shahar"></textarea>
        <button class="primary" onclick="makeImage()">Rasm yaratish</button>
      </div>
      <div class="card out" id="imgOut">Tayyor rasm shu yerda ko'rinadi.</div>
    </section>

    <!-- SLAYD / REJA / FAYL -->
    <section id="tab-slides" class="panel">
      <div class="card">
        <label>📊 Canva uslubida taqdimot (PPTX)</label>
        <textarea id="slideTopic" rows="3" placeholder="Masalan: Sun'iy intellekt kelajagi haqida 7 slayd"></textarea>
        <label>Dizayn mavzusi</label>
        <select id="slideTheme"></select>
        <button class="primary" onclick="makeSlides()">Canva Slayd yaratish</button>
      </div>
      <div class="card">
        <label>📄 Hujjat / Reja yaratish (PDF, Word, Excel)</label>
        <textarea id="filePrompt" rows="2" placeholder="Mavzu yoki reja matnini yozing..."></textarea>
        <select id="fileKind">
          <option value="pdf">📕 PDF hujjat</option>
          <option value="docx">📘 Word (.docx)</option>
          <option value="xlsx">📗 Excel (.xlsx)</option>
          <option value="txt">📝 Matn (.txt)</option>
        </select>
        <button class="secondary" onclick="makeFile()">Hujjat tayyorlash</button>
      </div>
      <div class="card out" id="slideOut">Tayyor fayl ham shu yerdan yuklanadi, ham bot chatiga yuboriladi.</div>
    </section>

    <!-- VOSITALAR (QIDIRUV / TARJIMA) -->
    <section id="tab-tools" class="panel">
      <div class="card">
        <label>🌐 Jonli Google qidiruvi</label>
        <input id="searchQuery" placeholder="Yangilik yoki ma'lumot qidiring..." />
        <button class="primary" onclick="doSearch()">Qidirish</button>
      </div>
      <div class="card">
        <label>🔤 Tezkor tarjimon</label>
        <textarea id="trText" rows="2" placeholder="Matn kiriting..."></textarea>
        <select id="trLang"></select>
        <button class="primary" onclick="doTranslate()">Tarjima qilish</button>
      </div>
      <div class="card out" id="toolsOut">Natija shu yerda chiqadi.</div>
    </section>

    <!-- SOZLAMALAR -->
    <section id="tab-settings" class="panel">
      <div class="card">
        <div class="row"><span>Foydalanuvchi</span><strong id="userName">—</strong></div>
        <div class="row"><span>Tarif holati</span><strong id="userPlan">—</strong></div>
      </div>
      <div class="card">
        <label>🤖 Suhbat AI modeli</label>
        <select id="setAi"></select>
        <label>🖼 Rasm AI generatori</label>
        <select id="setImg"></select>
        <div class="row">
          <span>🔊 Ovozli javob</span>
          <input type="checkbox" id="setVoice" style="width:auto;margin:0;" />
        </div>
        <button class="primary" style="margin-top:12px" onclick="saveSettings()">✅ Sozlamalarni saqlash</button>
        <button class="secondary" style="margin-top:8px" onclick="clearHistory()">🗑 Suhbat xotirasini tozalash</button>
      </div>
      <div class="card out" id="setOut">Barcha sozlamalar bot bilan sinxron ishlaydi.</div>
    </section>
  </main>

  <nav>
    <button class="active" data-tab="chat" onclick="openTab('chat', this)">💬<span>Suhbat</span></button>
    <button data-tab="history" onclick="openTab('history', this); loadHistory();">🕒<span>Tarix</span></button>
    <button data-tab="image" onclick="openTab('image', this)">🖼<span>Rasm</span></button>
    <button data-tab="slides" onclick="openTab('slides', this)">📊<span>Slayd</span></button>
    <button data-tab="settings" onclick="openTab('settings', this)">⚙️<span>Sozlama</span></button>
  </nav>

  <!-- MODEL TANLASH MODALI -->
  <div class="modal-backdrop" id="modelModal" onclick="if(event.target===this) closeModelModal()">
    <div class="sheet">
      <h3>
        <span>🤖 AI modelini tanlang</span>
        <button class="icon-btn" onclick="closeModelModal()">✕</button>
      </h3>
      <div id="modelList">Yuklanmoqda...</div>
    </div>
  </div>

  <div class="toast" id="toast"></div>

<script>
const tg = window.Telegram && window.Telegram.WebApp;
if (tg) { tg.ready(); tg.expand(); }
const initData = tg ? tg.initData : "";
let snapshot = null;
let composerMode = "chat";

function showToast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.style.display = "block";
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => { t.style.display = "none"; }, 2800);
}

function openTab(name, btn) {
  document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
  document.querySelectorAll("nav button").forEach(b => b.classList.remove("active"));
  const el = document.getElementById("tab-" + name);
  if (el) el.classList.add("active");
  if (btn) btn.classList.add("active");
}

function openTabByName(name) {
  const navBtn = document.querySelector(`nav button[data-tab="${name}"]`);
  openTab(name, navBtn);
}

function setComposerMode(mode) {
  composerMode = mode;
  document.getElementById("modeChatBtn").classList.toggle("active", mode === "chat");
  document.getElementById("modeSlideBtn").classList.toggle("active", mode === "slide");
  document.getElementById("modePlanBtn").classList.toggle("active", mode === "plan");
  const inp = document.getElementById("chatInput");
  if (mode === "slide") inp.placeholder = "Qaysi mavzuda Canva slayd tayyorlay?";
  else if (mode === "plan") inp.placeholder = "Qaysi mavzuda batafsil reja tuzay?";
  else inp.placeholder = "Savolingizni yozing...";
}

function quickMode(mode, text) {
  openTabByName("chat");
  setComposerMode(mode);
  document.getElementById("chatInput").value = text;
  document.getElementById("chatInput").focus();
}

async function api(path, method="GET", body=null) {
  const opts = { method, headers: { "Authorization": "tma " + initData, "Content-Type": "application/json" } };
  if (body) opts.body = JSON.stringify(body);
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Xatolik yuz berdi");
  return data;
}

function applySnapshot(snap) {
  snapshot = snap;
  const fullName = snap.user.name || "do'stim";
  document.getElementById("heroName").textContent = fullName;
  document.getElementById("userName").textContent = fullName;
  document.getElementById("userOrb").textContent = fullName.trim().charAt(0).toUpperCase() || "✦";
  document.getElementById("planBadge").textContent = snap.user.is_premium ? "⭐ Premium" : "Shaxsiy";
  document.getElementById("userPlan").textContent = snap.user.is_premium ? "⭐ Premium" : "Bepul tarif";

  const aiSel = document.getElementById("setAi");
  aiSel.innerHTML = snap.options.ai_models.map(m =>
    `<option value="${m.code}">${m.title}${m.premium_only ? " ⭐" : ""}</option>`
  ).join("");
  aiSel.value = snap.settings.ai;

  const activeObj = snap.options.ai_models.find(m => m.code === snap.settings.ai);
  document.getElementById("activeModelLabel").textContent = activeObj ? activeObj.title : "Sardor AI";

  const imgSel = document.getElementById("setImg");
  imgSel.innerHTML = snap.options.image_engines.map(e => `<option value="${e.code}">${e.title}</option>`).join("");
  imgSel.value = snap.settings.image_engine;
  document.getElementById("setVoice").checked = !!snap.settings.voice_enabled;

  const thSel = document.getElementById("slideTheme");
  if (!thSel.options.length) {
    thSel.innerHTML = `<option value="">Avtomatik (mavzuga mos)</option>` +
      snap.options.slide_themes.map(t => `<option value="${t.code}">${t.name}</option>`).join("");
  }
  const trSel = document.getElementById("trLang");
  if (!trSel.options.length) {
    trSel.innerHTML = snap.options.languages.map(l => `<option value="${l.code}">${l.name}</option>`).join("");
  }
  renderModelList();
}

function renderModelList() {
  const box = document.getElementById("modelList");
  if (!snapshot) return;
  box.innerHTML = snapshot.options.ai_models.map(m => {
    const selected = m.code === snapshot.settings.ai ? "selected" : "";
    const badge = m.premium_only ? "⭐ Premium" : "Bepul";
    return `<button class="model-item ${selected}" onclick="chooseModel('${m.code}')">
      <span>${m.title}</span><small style="color:var(--muted)">${badge}</small>
    </button>`;
  }).join("");
}

function openModelModal() {
  renderModelList();
  document.getElementById("modelModal").classList.add("open");
}

function closeModelModal() {
  document.getElementById("modelModal").classList.remove("open");
}

async function chooseModel(code) {
  try {
    const snap = await api("/api/settings", "POST", { ai: code });
    applySnapshot(snap);
    closeModelModal();
    showToast("✅ Model almashtirildi: " + document.getElementById("activeModelLabel").textContent);
  } catch (e) {
    showToast("❌ " + e.message);
  }
}

async function loadMe() {
  try {
    applySnapshot(await api("/api/me"));
  } catch (e) {
    document.getElementById("aiStatusDot").textContent = "Telegram ichidan oching";
  }
}

function appendMsg(role, text) {
  const log = document.getElementById("chatLog");
  const div = document.createElement("div");
  div.className = "msg " + role;
  div.textContent = text;
  log.appendChild(div);
  return div;
}

async function submitComposer() {
  const inp = document.getElementById("chatInput");
  const text = inp.value.trim();
  if (!text) return;
  if (composerMode === "slide") {
    openTabByName("slides");
    document.getElementById("slideTopic").value = text;
    await makeSlides();
    return;
  }
  const prompt = composerMode === "plan"
    ? `Quyidagi mavzu bo'yicha aniq, bosqichma-bosqich reja tuzib ber:\n\n${text}`
    : text;
  appendMsg("user", text);
  inp.value = "";
  const pending = appendMsg("bot", "⏳ Javob tayyorlanmoqda...");
  try {
    const d = await api("/api/chat", "POST", { message: prompt });
    pending.textContent = d.reply;
  } catch (e) {
    pending.textContent = "❌ " + e.message;
  }
}

async function loadHistory() {
  const box = document.getElementById("historyList");
  box.textContent = "⏳ Tarix yuklanmoqda...";
  try {
    const d = await api("/api/history");
    if (!d.history || !d.history.length) {
      box.textContent = "Hozircha suhbat tarixi bo'sh.";
      return;
    }
    box.innerHTML = "";
    d.history.forEach(item => {
      const div = document.createElement("div");
      div.className = "msg " + (item.role === "user" ? "user" : "bot");
      div.textContent = (item.role === "user" ? "Siz: " : "AI: ") + item.content;
      box.appendChild(div);
    });
  } catch (e) {
    box.textContent = "❌ " + e.message;
  }
}

async function makeSlides() {
  const out = document.getElementById("slideOut");
  const topic = document.getElementById("slideTopic").value.trim();
  const theme = document.getElementById("slideTheme").value;
  if (!topic) return;
  out.textContent = "🎨 Canva uslubida slaydlar va rasmlar yaratilmoqda (15-30 soniya)...";
  try {
    const d = await api("/api/slides", "POST", { topic, theme, send_to_chat: true });
    const bin = atob(d.file_base64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    const url = URL.createObjectURL(new Blob([arr], { type: d.mime_type }));
    out.innerHTML = `✅ <b>${d.title}</b><br>Slaydlar: ${d.slides_count} ta • Uslub: ${d.theme}<br>` +
      (d.sent_to_chat ? "📩 Telegram chatga ham yuborildi.<br><br>" : "<br>") +
      `<a href="${url}" download="${d.filename}" style="color:var(--accent);font-weight:700;">⬇️ ${d.filename} yuklab olish</a>`;
  } catch (e) { out.textContent = "❌ " + e.message; }
}

async function makeFile() {
  const out = document.getElementById("slideOut");
  const prompt = document.getElementById("filePrompt").value.trim();
  const kind = document.getElementById("fileKind").value;
  if (!prompt) return;
  out.textContent = "📄 Hujjat tayyorlanmoqda...";
  try {
    const d = await api("/api/file", "POST", { prompt, kind, send_to_chat: true });
    if (d.is_text_only) { out.textContent = d.reply; return; }
    const bin = atob(d.file_base64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    const url = URL.createObjectURL(new Blob([arr]));
    out.innerHTML = `✅ <b>${d.filename}</b> tayyor!<br>` +
      (d.sent_to_chat ? "📩 Telegram chatga ham yuborildi.<br><br>" : "<br>") +
      `<a href="${url}" download="${d.filename}" style="color:var(--accent);font-weight:700;">⬇️ ${d.filename} yuklab olish</a>`;
  } catch (e) { out.textContent = "❌ " + e.message; }
}

async function makeImage() {
  const out = document.getElementById("imgOut");
  const prompt = document.getElementById("imgPrompt").value.trim();
  if (!prompt) return;
  out.textContent = "🎨 Rasm yaratilmoqda...";
  try {
    const d = await api("/api/image", "POST", { prompt });
    out.innerHTML = `<div>Dvigatel: ${d.engine}</div><img src="${d.image}" alt="AI rasm" />`;
  } catch (e) { out.textContent = "❌ " + e.message; }
}

async function doSearch() {
  const out = document.getElementById("toolsOut");
  const query = document.getElementById("searchQuery").value.trim();
  if (!query) return;
  out.textContent = "🔎 Qidirilmoqda...";
  try { const d = await api("/api/search", "POST", { query }); out.textContent = d.reply; }
  catch (e) { out.textContent = "❌ " + e.message; }
}

async function doTranslate() {
  const out = document.getElementById("toolsOut");
  const text = document.getElementById("trText").value.trim();
  const target = document.getElementById("trLang").value;
  if (!text) return;
  out.textContent = "🔤 Tarjima qilinmoqda...";
  try { const d = await api("/api/translate", "POST", { text, target }); out.textContent = d.reply; }
  catch (e) { out.textContent = "❌ " + e.message; }
}

async function saveSettings() {
  const out = document.getElementById("setOut");
  out.textContent = "⏳ Saqlanmoqda...";
  try {
    const snap = await api("/api/settings", "POST", {
      ai: document.getElementById("setAi").value,
      image_engine: document.getElementById("setImg").value,
      voice_enabled: document.getElementById("setVoice").checked,
    });
    applySnapshot(snap);
    out.textContent = "✅ Sozlamalar saqlandi!";
    showToast("✅ Sozlamalar saqlandi");
  } catch (e) { out.textContent = "❌ " + e.message; }
}

async function clearHistory() {
  const out = document.getElementById("setOut");
  try {
    const d = await api("/api/reset", "POST", {});
    document.getElementById("chatLog").innerHTML = "";
    out.textContent = "✅ " + d.message;
    showToast("🗑 Xotira tozalandi");
  } catch (e) { out.textContent = "❌ " + e.message; }
}

loadMe();
</script>
</body>
</html>"""


async def miniapp_page(_request: web.Request) -> web.Response:
    return web.Response(text=MINIAPP_HTML, content_type="text/html", charset="utf-8")


async def health(_request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "service": "Sardor AI"})


async def preflight(_request: web.Request) -> web.Response:
    return web.Response(status=204)


def register_miniapp_routes(app: web.Application, bot_token: str, telegram_bot: Bot) -> None:
    """Mini-ilova sahifasi va barcha API endpointlarini aiohttp app ga ulaydi."""
    if api_middleware not in app.middlewares:
        app.middlewares.append(api_middleware)
    app["bot_token"] = bot_token
    app["telegram_bot"] = telegram_bot

    app.router.add_get("/health", health)
    app.router.add_get("/app", miniapp_page)
    app.router.add_get("/miniapp", miniapp_page)

    app.router.add_get("/api/me", me_or_settings)
    app.router.add_get("/api/capabilities", me_or_settings)
    app.router.add_get("/api/settings", me_or_settings)
    app.router.add_post("/api/settings", update_settings)
    app.router.add_get("/api/history", get_history)
    app.router.add_post("/api/reset", reset_history)
    app.router.add_post("/api/chat", chat)
    app.router.add_post("/api/image", image)
    app.router.add_post("/api/slides", slides)
    app.router.add_post("/api/file", create_file)
    app.router.add_post("/api/search", search)
    app.router.add_post("/api/translate", translate)
    app.router.add_route("OPTIONS", "/api/{tail:.*}", preflight)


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

    app.router.add_get("/", bot.health_check)
    bot.add_score_route(app, bot_token)
    register_miniapp_routes(app, bot_token, telegram_bot)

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
        await sync_bot_menu_button(telegram_bot, webhook_base)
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
