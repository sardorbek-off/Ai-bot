"""
Telegram AI bot (Gemini — to'liq multimodal yordamchi).
Bitta fayl: kompyuterda ham (polling), bepul serverda ham (Render/Koyeb webhook) ishlaydi.

Imkoniyatlar:
  - Matnli suhbat va xotira (7 ta Gemini modeli zaxira zanjiri bilan)
  - AI orqali rasm yaratish (/img <tasvir> yoki "rasm chiz ..." — Gemini Nano Banana + bepul Flux zaxira)
  - Rasmni tushunish va tahlil qilish (foydalanuvchi rasm yuborganda)
  - Ovozli xabar va audioni tushunish
  - PDF va matn/kod fayllarni o'qish
  - Jonli Google qidiruvi (/search <savol>)

Kalitlar kod ichiga YOZILMAYDI:
  - kompyuterda: birinchi ishga tushganda so'raydi va .env faylga saqlaydi
  - serverda:    BOT_TOKEN va API_KEY "Environment Variables" ga yoziladi
"""

import asyncio
import base64
import csv
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import sqlite3
import time
import urllib.parse
from pathlib import Path

import aiohttp
import asyncpg
import docx
import edge_tts
import openpyxl
import pptx
import pymupdf
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web
from openai import APIConnectionError, APITimeoutError, AsyncOpenAI
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

# ---------- 1. SOZLAMALAR ----------
# Birinchi model band (503), limit (429) yoki mavjud bo'lmasa (404), keyingisiga avtomatik o'tadi
MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.1-flash-lite",
    "gemini-3.1-pro",
]
IMAGE_MODELS = [
    "gemini-3.1-flash-image",
    "gemini-2.5-flash-image",
]
POLLINATIONS_IMAGE_MODELS = [
    "flux",
    "seedream",
    "gptimage",
]
GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMINI_NATIVE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
POLLINATIONS_API_URL = "https://gen.pollinations.ai/image"

SYSTEM_PROMPT = (
    "Sen Google Gemini asosidagi kuchli, tezkor va aqlli Telegram AI yordamchisan. "
    "Foydalanuvchi qaysi tilda yozsa (o'zbek, rus, ingliz va boshqa tillar), shu tilda aniq, "
    "foydali va tushunarli javob ber. Kod, tahlil, tarjima, rasm va hujjatlarda yordam ber."
)
MAX_HISTORY_MESSAGES = 10
MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB
TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".py",
    ".js",
    ".ts",
    ".jsx",
    ".tsx",
    ".json",
    ".csv",
    ".html",
    ".css",
    ".xml",
    ".sql",
    ".yaml",
    ".yml",
    ".log",
    ".ini",
    ".sh",
}
IMAGE_INTENT_RE = re.compile(
    r"^\s*(?:meng?a\s+)?(?:rasm|surat)\s+(?:chiz(?:ib\s+ber)?|yarat(?:ib\s+ber)?|yasa(?:b\s+ber)?|tayyorla)\b[:\s-]*(.+)"
    r"|^\s*(?:draw|generate\s+(?:an?\s+)?image(?:\s+of)?|create\s+(?:an?\s+)?image(?:\s+of)?)\b[:\s-]*(.+)"
    r"|^\s*(?:meng?a\s+)?(.+?)\s+(?:rasm(?:i|ini)?|surat(?:i|ini)?)\s+(?:chiz(?:ib\s+ber)?|yarat(?:ib\s+ber)?|yasa(?:b\s+ber)?|tayyorla)\s*[.!?]*$",
    re.IGNORECASE | re.DOTALL,
)
# O'yin: nomi BotFather'dagi qisqa nom bilan bir xil bo'lishi shart
GAME_SHORT_NAME = "ai_game"
GAME_URL = "https://sardorbek-off.github.io/oyin/"
ENV_PATH = Path(__file__).resolve().parent / ".env"

dp = Dispatcher()
history: dict[int, list[dict[str, str]]] = {}
pending_mode: dict[int, str] = {}
model_cooldowns: dict[str, float] = {}
last_used_model: str | None = None
client: AsyncOpenAI | None = None
gemini_api_key: str = ""

BOT_COMMANDS = [
    BotCommand(
        command="info",
        description="Birqancha limitlar bor, shuning uchun iltimos, savolni qisqa va aniq yozing",
    ),
    BotCommand(command="start", description="Botni boshlash va qo'llanma"),
    BotCommand(command="img", description="AI orqali rasm yaratish"),
    BotCommand(command="search", description="Internetdan jonli qidirish"),
    BotCommand(command="oyin", description="AI ga qarshi 10 xil o'yin 🤯"),
    BotCommand(command="tarjima", description="Tarjimon"),
    BotCommand(command="reyting", description="O'yin reytingi"),
    BotCommand(command="ovoz", description="Ovozli javobni yoqish/o'chirish"),
    BotCommand(command="slayd", description="Taqdimot (slayd) yaratish"),
    BotCommand(command="pdf", description="PDF hujjat yaratish"),
    BotCommand(command="video", description="Video nima haqidaligini bilish"),
    BotCommand(command="fayl", description="Fayl yaratish"),
    BotCommand(command="reset", description="Suhbat xotirasini tozalash"),
    BotCommand(command="status", description="Gemini modellari holati"),
    BotCommand(command="help", description="Yordam va imkoniyatlar"),
]


# Tugmalar
BTN_GAME = "🎮 O'yinlar"
BTN_RATING = "🏆 Reyting"
BTN_IMAGE = "🎨 Rasm chizish"
BTN_SEARCH = "🌐 Qidiruv"
BTN_TRANSLATE = "🔤 Tarjima"
BTN_VOICE = "🔊 Ovozli javob"
BTN_RESET = "🗑 Tozalash"
BTN_FILE = "📄 Fayl yaratish"
BTN_SLIDES = "📊 Slayd"
BTN_VIDEO = "🎬 Video"
BTN_PDF = "📕 PDF"
MAIN_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_SLIDES), KeyboardButton(text=BTN_PDF)],
        [KeyboardButton(text=BTN_GAME), KeyboardButton(text=BTN_RATING)],
        [KeyboardButton(text=BTN_IMAGE), KeyboardButton(text=BTN_SEARCH)],
        [KeyboardButton(text=BTN_TRANSLATE), KeyboardButton(text=BTN_VOICE)],
        [KeyboardButton(text=BTN_VIDEO)],
        [KeyboardButton(text=BTN_FILE), KeyboardButton(text=BTN_RESET)],
    ],
    resize_keyboard=True,
)
LANGUAGES = {"uz": "o'zbek", "ru": "rus", "en": "ingliz"}
VOICES = {"uz": "uz-UZ-SardorNeural", "ru": "ru-RU-DmitryNeural", "en": "en-US-GuyNeural"}
GAME_NAMES = {"xo", "tqq", "ilon", "xotira", "son", "tez", "yulduz", "hisobla", "rang"}
MAX_SCORE = 500


# ---------- SQL BAZA ----------
# DATABASE_URL berilsa PostgreSQL, bo'lmasa bot.db (SQLite) ishlatiladi
SQLITE_PATH = Path(__file__).resolve().parent / "bot.db"
pg_pool: asyncpg.Pool | None = None

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
        user_id BIGINT PRIMARY KEY,
        name TEXT NOT NULL DEFAULT '',
        voice INTEGER NOT NULL DEFAULT 0,
        history TEXT NOT NULL DEFAULT '[]'
    )""",
    """CREATE TABLE IF NOT EXISTS scores (
        user_id BIGINT NOT NULL,
        game TEXT NOT NULL,
        score INTEGER NOT NULL,
        PRIMARY KEY (user_id, game)
    )""",
]


async def sql(query: str, *params) -> list:
    """So'rovni bajaradi. Parametrlar $1, $2 ... ko'rinishida yoziladi."""
    if pg_pool is not None:
        return await pg_pool.fetch(query, *params)
    connection = sqlite3.connect(SQLITE_PATH)
    try:
        with connection:
            return connection.execute(re.sub(r"\$(\d+)", r"?\1", query), params).fetchall()
    finally:
        connection.close()


async def init_db() -> None:
    global pg_pool
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        url = re.sub(r"[&?]channel_binding=[^&]*", "", url)
        pg_pool = await asyncpg.create_pool(url, min_size=0, max_size=3)
        logging.info("Baza: PostgreSQL")
    else:
        logging.info("Baza: SQLite (%s)", SQLITE_PATH.name)
    for statement in SCHEMA:
        await sql(statement)


async def save_user(user_id: int, name: str) -> None:
    await sql(
        "INSERT INTO users (user_id, name) VALUES ($1, $2) "
        "ON CONFLICT (user_id) DO UPDATE SET name = excluded.name",
        user_id,
        name,
    )


async def load_history(user_id: int) -> list[dict[str, str]]:
    if user_id not in history:
        rows = await sql("SELECT history FROM users WHERE user_id = $1", user_id)
        history[user_id] = json.loads(rows[0][0]) if rows else []
    return history[user_id]


async def save_history_to_db(user_id: int) -> None:
    await sql(
        "INSERT INTO users (user_id, history) VALUES ($1, $2) "
        "ON CONFLICT (user_id) DO UPDATE SET history = excluded.history",
        user_id,
        json.dumps(history.get(user_id, []), ensure_ascii=False),
    )


async def voice_enabled(user_id: int) -> bool:
    rows = await sql("SELECT voice FROM users WHERE user_id = $1", user_id)
    return bool(rows and rows[0][0])


async def save_score(user_id: int, game: str, score: int) -> None:
    """Har bir o'yin bo'yicha faqat eng yaxshi natija saqlanadi."""
    await sql(
        "INSERT INTO scores (user_id, game, score) VALUES ($1, $2, $3) "
        "ON CONFLICT (user_id, game) DO UPDATE SET score = excluded.score "
        "WHERE excluded.score > scores.score",
        user_id,
        game,
        score,
    )


async def top_players() -> list:
    return await sql(
        "SELECT u.user_id, u.name, SUM(s.score) AS total FROM scores s "
        "JOIN users u ON u.user_id = s.user_id "
        "GROUP BY u.user_id, u.name ORDER BY total DESC"
    )


# ---------- OVOZLI JAVOB ----------
def guess_language(text: str) -> str:
    if len(re.findall(r"[а-яё]", text, re.IGNORECASE)) > len(text) * 0.3:
        return "ru"
    uzbek = r"[og]['‘’ʻ]|\b(va|bu|men|siz|uchun|bilan|salom|ham|yoki)\b"
    return "uz" if re.search(uzbek, text, re.IGNORECASE) else "en"


async def text_to_speech(text: str) -> bytes:
    clean = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)  # kod o'qilmaydi
    clean = re.sub(r"https?://\S+|[*_`#>|]", "", clean).strip()[:800]
    if not clean:
        return b""
    audio = bytearray()
    speech = edge_tts.Communicate(clean, VOICES[guess_language(clean)])
    async for chunk in speech.stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
    return bytes(audio)


async def send_answer(message: Message, text: str) -> None:
    """Javobni yuboradi, ovoz yoqilgan bo'lsa o'qib ham beradi."""
    await send_long_message(message, text)
    try:
        if not message.from_user or not await voice_enabled(message.from_user.id):
            return
        audio = await asyncio.wait_for(text_to_speech(text), timeout=30)
        if audio:
            await message.answer_voice(BufferedInputFile(audio, filename="javob.mp3"))
    except Exception:
        logging.exception("Ovozli javob xatosi")


# ---------- FAYL YARATISH ----------
FILE_PROMPT = """Foydalanuvchi so'roviga mos BITTA fayl tayyorla.
Javobning birinchi qatori aynan shunday bo'lsin: FILENAME: nom.kengaytma
Keyingi qatorlarda faqat faylning to'liq mazmuni bo'lsin, izohsiz.
Kengaytmani so'rovga qarab tanla:
- kod yoki matn: py, js, html, css, txt, md, json, sql va h.k.
- Word hujjat: docx (sarlavha "# " bilan, ro'yxat "- " bilan boshlansin)
- Excel jadval: xlsx (mazmunni CSV ko'rinishida yoz, ajratkich vergul)
- taqdimot yoki slayd: pptx (har bir slayd "# Sarlavha" bilan boshlanib, ostida "- " qatorlar).
  Birinchi slayd mavzu nomi va bitta qisqa izoh. Son aytilmasa 7 ta slayd, har birida 3-5 ta qisqa band.
- PDF hujjat: pdf (sarlavha "# " yoki "## " bilan, ro'yxat "- " bilan boshlansin, jadval ishlatma)

So'rov: """


def parse_file_answer(answer: str) -> tuple[str, str] | None:
    """AI javobidan fayl nomi va mazmunini ajratib oladi."""
    match = re.search(r"FILENAME:[ \t]*([^\n]+)\n", answer)
    if not match:
        return None
    name = re.sub(r"[^\w.\- ]", "", match.group(1)).strip(" .")[-60:]
    content = answer[match.end() :].strip("\n")
    fenced = re.fullmatch(r"\s*```[\w+-]*\n(.*?)\n?```\s*", content, re.DOTALL)
    if fenced:
        content = fenced.group(1)
    if Path(name).suffix.lower() not in TEXT_EXTENSIONS | {".docx", ".xlsx", ".pptx", ".pdf"}:
        name = (Path(name).stem or "fayl") + ".txt"
    return name, content


NAVY = RGBColor(0x07, 0x1A, 0x3D)
CYAN = RGBColor(0x00, 0xD4, 0xFF)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)


def add_text(slide, box, lines: list[str], size: int, color, bold=False) -> None:
    """Slaydga matn qutisi qo'shadi. box = (chap, tepa, eni, bo'yi) dyuymda."""
    frame = slide.shapes.add_textbox(*(Inches(v) for v in box)).text_frame
    frame.word_wrap = True
    for index, line in enumerate(lines):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = line
        paragraph.space_after = Pt(14)
        paragraph.font.size = Pt(size)
        paragraph.font.bold = bold
        paragraph.font.color.rgb = color


def build_slides(content: str):
    sections: list[tuple[str, list[str]]] = []
    for line in content.splitlines():
        line = line.strip().replace("**", "")
        if line.startswith("#"):
            sections.append((line.lstrip("# "), []))
        elif line:
            if not sections:
                sections.append(("Taqdimot", []))
            sections[-1][1].append(line.removeprefix("- ").removeprefix("* "))
    sections = sections or [("Taqdimot", [])]

    show = pptx.Presentation()
    show.slide_width, show.slide_height = Inches(13.333), Inches(7.5)

    def new_slide(bar):
        slide = show.slides.add_slide(show.slide_layouts[6])  # bo'sh slayd
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = NAVY
        shape = slide.shapes.add_shape(1, *(Inches(v) for v in bar))  # neon chiziq
        shape.fill.solid()
        shape.fill.fore_color.rgb = CYAN
        shape.line.fill.background()
        return slide

    title, subtitle = sections[0]
    cover = new_slide((1, 4.35, 3, 0.09))
    add_text(cover, (0.9, 1.6, 11.5, 2.6), [title], 46 if len(title) < 60 else 34, WHITE, True)
    add_text(cover, (0.9, 4.7, 11.5, 2), subtitle[:3], 22, CYAN)

    for title, points in sections[1:]:
        # Sig'may qolsa, keyingi slaydga o'tadi
        pages: list[list[str]] = [[]]
        for point in points:
            if pages[-1] and (len(pages[-1]) == 5 or len("".join(pages[-1])) + len(point) > 420):
                pages.append([])
            pages[-1].append(point)
        for page in pages:
            slide = new_slide((0, 0, 0.18, 7.5))
            add_text(slide, (0.8, 0.45, 11.8, 1.4), [title], 34 if len(title) < 55 else 26, CYAN, True)
            if page:
                size = 24 if len("".join(page)) < 320 else 20
                add_text(slide, (0.9, 2.0, 11.5, 5), [f"•  {p}" for p in page], size, WHITE)
    return show


def build_pdf(content: str) -> bytes:
    parts: list[str] = []
    in_list = False
    for line in content.splitlines():
        line = line.strip()
        item = line.startswith(("- ", "* "))
        text = html.escape(line[2:] if item else line.lstrip("# "))
        text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
        if item != in_list:
            parts.append("<ul>" if item else "</ul>")
            in_list = item
        if not line:
            continue
        heading = re.match(r"(#{1,3}) ", line)
        tag = "li" if item else f"h{len(heading[1])}" if heading else "p"
        parts.append(f"<{tag}>{text}</{tag}>")
    if in_list:
        parts.append("</ul>")

    css = (
        "body { font-family: sans-serif; font-size: 12px; line-height: 1.45; } "
        "h1 { font-size: 22px; color: #0a4fb3; } h2 { font-size: 16px; color: #0a4fb3; } "
        "h3 { font-size: 13px; }"
    )
    story = pymupdf.Story(html="".join(parts) or "<p> </p>", user_css=css)
    page = pymupdf.paper_rect("a4")
    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    more = 1
    while more:
        device = writer.begin_page(page)
        more, _ = story.place(page + (55, 55, -55, -55))
        story.draw(device)
        writer.end_page()
    writer.close()
    return buf.getvalue()


def build_file(name: str, content: str) -> bytes:
    ext = Path(name).suffix.lower()
    buf = io.BytesIO()
    if ext == ".docx":
        document = docx.Document()
        for line in content.splitlines():
            line = line.strip().replace("**", "")
            heading = re.match(r"(#{1,3}) +(.*)", line)
            if heading:
                document.add_heading(heading[2], level=len(heading[1]))
            elif line.startswith(("- ", "* ")):
                document.add_paragraph(line[2:], style="List Bullet")
            elif line:
                document.add_paragraph(line)
        document.save(buf)
    elif ext == ".xlsx":
        book = openpyxl.Workbook()
        for row in csv.reader(io.StringIO(content), skipinitialspace=True):
            book.active.append(
                [int(v) if re.fullmatch(r"-?(0|[1-9]\d{0,14})", v) else v for v in row]
            )
        for column in book.active.columns:
            book.active.column_dimensions[column[0].column_letter].width = 22
        book.save(buf)
    elif ext == ".pptx":
        build_slides(content).save(buf)
    elif ext == ".pdf":
        return build_pdf(content)
    else:
        return content.encode("utf-8")
    return buf.getvalue()


async def handle_file_request(message: Message, request: str, kind: str = "") -> None:
    status = await message.answer("📄 Fayl tayyorlanyapti...")
    try:
        if kind:
            request += f"\n\nFayl turi albatta {kind} bo'lsin."
        answer = await ask_ai(
            message.from_user.id, FILE_PROMPT + request, save_history=False
        )
        parsed = parse_file_answer(answer)
        if not parsed or not parsed[1].strip():
            await send_long_message(message, answer)
            return
        name, content = parsed
        if kind:
            name = f"{Path(name).stem or 'fayl'}.{kind}"
        data = build_file(name, content)
        await message.answer_document(BufferedInputFile(data, filename=name))
    except Exception:
        logging.exception("Fayl yaratishda xato")
        await message.answer("Faylni yaratib bo'lmadi. So'rovni boshqacha yozib ko'ring.")
    finally:
        try:
            await status.delete()
        except Exception:
            pass


# ---------- VIDEO TUSHUNISH ----------
MAX_VIDEO_BYTES = 14 * 1024 * 1024  # Gemini'ga to'g'ridan-to'g'ri yuborish chegarasi
YOUTUBE_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?(?:\S*?&)?v=|shorts/|live/|embed/)|youtu\.be/)([\w-]{11})"
)
OTHER_VIDEO_RE = re.compile(r"(?:instagram\.com|tiktok\.com|fb\.watch|facebook\.com)/\S+", re.IGNORECASE)
VIDEO_QUESTION = (
    "Bu video nima haqida? Qisqa mazmunini va asosiy fikrlarini ayt. "
    "O'zbek tilida javob ber."
)


async def analyze_video(message: Message, video_part: dict, question: str) -> None:
    await message.answer("🎬 Videoni ko'ryapman, biroz kuting...")
    answer = await ask_gemini_native(
        [video_part, {"text": question}], timeout_seconds=120
    )
    if answer.startswith("Gemini xatosi (kod 400)"):
        answer = "Videoni ocholmadim. U ochiq (public) va juda uzun emasligini tekshiring."
    else:
        # Keyingi savollar uchun javobni suhbat xotirasiga qo'shamiz
        try:
            user_id = message.from_user.id
            history[user_id] = (
                await load_history(user_id)
                + [
                    {"role": "user", "content": f"[Video yuborildi] {question}"},
                    {"role": "assistant", "content": answer},
                ]
            )[-MAX_HISTORY_MESSAGES:]
            await save_history_to_db(user_id)
        except Exception:
            logging.exception("Tarixni saqlashda xato")
    await send_answer(message, answer)


async def handle_video_link(message: Message) -> bool:
    """Matnda video havolasi bo'lsa, javob beradi va True qaytaradi."""
    text = message.text or ""
    match = YOUTUBE_RE.search(text)
    if match:
        rest = re.sub(r"(?:https?://)?\S*youtu\S+|^/video\S*", "", text).strip()
        url = f"https://www.youtube.com/watch?v={match.group(1)}"
        await analyze_video(message, {"file_data": {"file_uri": url}}, rest or VIDEO_QUESTION)
        return True
    if "instagram.com" in text.lower():
        await message.answer(NO_INSTAGRAM_TEXT)
        return True
    if OTHER_VIDEO_RE.search(text):
        await message.answer(
            "TikTok va Facebook havolasini ocha olmayman. "
            "Videoning o'zini shu yerga yuboring (14 MB gacha), ko'rib aytib beraman."
        )
        return True
    return False


NO_INSTAGRAM_TEXT = (
    "Kechirasiz, men Instagram Reels'ni ko'ra olmayman, bu Instagram qoidalariga zid."
)


# ---------- O'YIN NATIJALARI ----------
def sign_user(user_id: int, token: str) -> str:
    """Natijani boshqa odam nomidan yuborib bo'lmasligi uchun imzo."""
    return hmac.new(token.encode(), str(user_id).encode(), hashlib.sha256).hexdigest()


def add_score_route(app: web.Application, token: str) -> None:
    cors = {"Access-Control-Allow-Origin": "*"}

    async def receive_score(request: web.Request) -> web.Response:
        try:
            data = json.loads(await request.text())
            user_id, game, score = int(data["u"]), str(data["o"]), int(data["s"])
            signature = str(data["sig"]).encode()
        except (ValueError, KeyError, TypeError):
            return web.Response(status=400, headers=cors)
        if not hmac.compare_digest(signature, sign_user(user_id, token).encode()):
            return web.Response(status=403, headers=cors)
        if game not in GAME_NAMES or not 0 < score <= MAX_SCORE:
            return web.Response(status=400, headers=cors)
        await save_score(user_id, game, score)
        return web.Response(text="ok", headers=cors)

    app.router.add_post("/score", receive_score)


# ---------- 2. KALITLAR VA .env ----------
def load_local_env(path: Path = ENV_PATH) -> None:
    """Agar .env fayli mavjud bo'lsa, o'zgaruvchilarni os.environ ga yuklaydi."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def save_local_env(bot_token: str, api_key: str, path: Path = ENV_PATH) -> None:
    """Kompyuterda qayta-qayta kiritmaslik uchun kalitlarni .env ga saqlaydi."""
    path.write_text(
        f"BOT_TOKEN={bot_token}\nAPI_KEY={api_key}\n",
        encoding="utf-8",
    )


def get_credentials() -> tuple[str, str]:
    """BOT_TOKEN va API_KEY ni env/.env dan oladi yoki kompyuterda so'raydi."""
    load_local_env()
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    api_key = os.getenv("API_KEY", "").strip()

    if bot_token and api_key:
        return bot_token, api_key

    # Serverda input() ishlamaydi — aniq xato beramiz
    if os.getenv("PORT") or os.getenv("RENDER"):
        missing = [
            name
            for name, val in (("BOT_TOKEN", bot_token), ("API_KEY", api_key))
            if not val
        ]
        raise RuntimeError(
            f"Serverda Environment Variables yetishmayapti: {', '.join(missing)}"
        )

    if not bot_token:
        bot_token = input("Telegram Bot tokeni (@BotFather): ").strip()
    if not api_key:
        api_key = input("Gemini API kaliti (aistudio.google.com): ").strip()

    if not bot_token or not api_key:
        raise RuntimeError("BOT_TOKEN va API_KEY bo'sh bo'lmasligi kerak.")

    save_local_env(bot_token, api_key)
    logging.info("Kalitlar %s fayliga saqlandi.", ENV_PATH.name)
    return bot_token, api_key


# ---------- 3. MODEL ZANJIRI VA YORDAMCHILAR ----------
def get_ordered_models(candidates: list[str] | None = None) -> list[str]:
    """Hozir ishlaydigan modellarni oldinga, vaqtincha to'xtaganlarini oxiriga qo'yadi."""
    pool = candidates or MODELS
    now = time.monotonic()
    ready = [m for m in pool if model_cooldowns.get(m, 0.0) <= now]
    paused = [m for m in pool if model_cooldowns.get(m, 0.0) > now]
    return ready + paused


def pause_model(model_name: str, code: int | None) -> None:
    """Xato bergan modelni vaqtincha tanaffusga qo'yadi."""
    pause_sec = 3600 if code == 404 else (300 if code == 429 else 60)
    model_cooldowns[model_name] = time.monotonic() + pause_sec


def format_fallback_error(last_code: int | None, last_error_name: str) -> str:
    if last_code == 429:
        return "Barcha zaxira modellarning limiti vaqtincha tugadi. 1 daqiqadan keyin qayta yozing."
    if last_code in (500, 502, 503, 504):
        return "Google AI serverlari hozir band (503). Bir necha soniyadan keyin qayta yozing."
    return f"Xato yuz berdi: {last_error_name} (kod {last_code})"


async def send_long_message(message: Message, text: str) -> None:
    for i in range(0, len(text), 4000):
        await message.answer(text[i : i + 4000])


async def download_telegram_bytes(message: Message, file_obj) -> bytes:
    buf = io.BytesIO()
    await message.bot.download(file_obj, destination=buf)
    return buf.getvalue()


# ---------- 4. AI: MATN VA RASM TAHLILI (OPENAI-COMPATIBLE) ----------
async def ask_ai(
    user_id: int,
    user_content: str | list[dict],
    history_label: str | None = None,
    save_history: bool = True,
) -> str:
    """Matn yoki rasm+matnni Gemini modellariga yuboradi (band bo'lsa zaxira modelga o'tadi)."""
    global last_used_model
    if client is None:
        return "AI mijozi ishga tushmagan."

    user_history = await load_history(user_id) if save_history else []
    full_messages = (
        [{"role": "system", "content": SYSTEM_PROMPT}]
        + user_history
        + [{"role": "user", "content": user_content}]
    )

    last_code: int | None = None
    last_error_name = "Xato"
    ordered_models = get_ordered_models()

    for index, model_name in enumerate(ordered_models):
        try:
            response = await client.chat.completions.create(
                model=model_name,
                messages=full_messages,
            )
            answer = (response.choices[0].message.content or "").strip()
            if answer:
                model_cooldowns.pop(model_name, None)
                last_used_model = model_name
                if save_history:
                    stored_user_text = (
                        history_label
                        if history_label is not None
                        else str(user_content)
                    )
                    history[user_id] = (
                        user_history
                        + [
                            {"role": "user", "content": stored_user_text},
                            {"role": "assistant", "content": answer},
                        ]
                    )[-MAX_HISTORY_MESSAGES:]
                    try:
                        await save_history_to_db(user_id)
                    except Exception:
                        logging.exception("Tarixni saqlashda xato")
                return answer
            return "Javob bo'sh qaytdi, qayta urinib ko'ring."
        except APITimeoutError:
            last_error_name = "Timeout"
            pause_model(model_name, 503)
            logging.warning("%s vaqti tugadi, zaxira modelga o'tilmoqda", model_name)
        except APIConnectionError:
            logging.exception("AI ulanish xatosi")
            return "Gemini serveriga ulanib bo'lmadi. Internet yoki VPN ni tekshiring."
        except Exception as error:
            code = getattr(error, "status_code", None)
            last_code = code
            last_error_name = type(error).__name__
            if code in (400, 401, 403):
                logging.exception("AI kalit/ruxsat xatosi")
                return f"AI kaliti noto'g'ri yoki ruxsat yo'q (kod {code})."
            if code in (404, 429, 500, 502, 503, 504):
                pause_model(model_name, code)
                logging.warning(
                    "%s vaqtincha javob bermadi (kod %s), keyingi model sinab ko'riladi",
                    model_name,
                    code,
                )
            else:
                logging.exception("AI kutilmagan xatosi")
                return f"Xato yuz berdi: {last_error_name} (kod {code})"

        if index < len(ordered_models) - 1:
            await asyncio.sleep(0.3)

    return format_fallback_error(last_code, last_error_name)


# ---------- 5. AI: NATIVE GEMINI REST (AUDIO, PDF, GOOGLE QIDIRUV) ----------
async def ask_gemini_native(
    parts: list[dict],
    use_search: bool = False,
    timeout_seconds: int = 45,
) -> str:
    """Audio, PDF yoki Google Search grounding uchun Gemini native REST API."""
    global last_used_model
    if not gemini_api_key:
        return "Gemini API kaliti sozlanmagan."

    payload: dict = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": parts}],
    }
    if use_search:
        payload["tools"] = [{"google_search": {}}]

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": gemini_api_key,
    }
    ordered_models = get_ordered_models()
    last_code: int | None = None

    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for index, model_name in enumerate(ordered_models):
            url = f"{GEMINI_NATIVE_URL}/{model_name}:generateContent"
            try:
                async with session.post(url, json=payload, headers=headers) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        candidates = data.get("candidates") or []
                        if not candidates:
                            return "Javob qaytmadi, qayta urinib ko'ring."
                        cand = candidates[0]
                        resp_parts = cand.get("content", {}).get("parts") or []
                        text_chunks = [
                            p.get("text", "") for p in resp_parts if p.get("text")
                        ]
                        answer = "\n".join(text_chunks).strip()
                        if not answer:
                            return "Javob bo'sh qaytdi."

                        if use_search:
                            sources = extract_grounding_sources(cand)
                            if sources:
                                answer += "\n\nManbalar:\n" + "\n".join(sources)

                        model_cooldowns.pop(model_name, None)
                        last_used_model = model_name
                        return answer

                    last_code = resp.status
                    if resp.status in (401, 403):
                        return (
                            f"AI kaliti noto'g'ri yoki ruxsat yo'q (kod {resp.status})."
                        )
                    if resp.status == 400 and use_search:
                        # Ba'zi modellarda google_search qo'llab-quvvatlanmasa keyingisiga o'tamiz
                        logging.warning(
                            "%s qidiruvni qo'llamadi (400), keyingi model", model_name
                        )
                    elif resp.status in (404, 429, 500, 502, 503, 504):
                        pause_model(model_name, resp.status)
                        logging.warning(
                            "%s native API xato (%s), keyingi model",
                            model_name,
                            resp.status,
                        )
                    else:
                        return f"Gemini xatosi (kod {resp.status})."
            except (asyncio.TimeoutError, aiohttp.ClientError):
                last_code = 503
                pause_model(model_name, 503)
                logging.warning("%s ulanish/vaqt xatosi, keyingi model", model_name)

            if index < len(ordered_models) - 1:
                await asyncio.sleep(0.3)

    if use_search:
        # Qidiruv ishlamasa, oddiy AI javobiga tushamiz
        prompt_text = next((p["text"] for p in parts if "text" in p), "")
        if prompt_text:
            return await ask_ai(0, prompt_text, save_history=False)
    return format_fallback_error(last_code, "ClientError")


def extract_grounding_sources(candidate: dict) -> list[str]:
    """Google Search javobidan manba havolalarini ajratib oladi."""
    chunks = candidate.get("groundingMetadata", {}).get("groundingChunks") or []
    seen: set[str] = set()
    sources: list[str] = []
    for chunk in chunks:
        web_info = chunk.get("web") or {}
        uri = web_info.get("uri")
        title = web_info.get("title") or uri
        if uri and uri not in seen:
            seen.add(uri)
            sources.append(f"• {title}: {uri}")
        if len(sources) >= 3:
            break
    return sources


# ---------- 6. AI RASM YARATISH (FAQAT ZAMONAVIY PHOTOREALISTIC MODELLAR) ----------
async def enhance_image_prompt(user_prompt: str) -> str:
    """Istalgan tildagi tavsifni haqiqiy fotosuratdek (photorealistic) inglizcha promptga aylantiradi."""
    if client is None:
        return user_prompt
    instruction = (
        "Rewrite the user's image request into a highly detailed, natural, photorealistic English "
        "image-generation prompt. Describe the main subject, environment, natural lighting, shadows, "
        "realistic textures, camera lens perspective (e.g. 50mm or 85mm DSLR photography, sharp focus, "
        "natural colors), and composition so the output looks like a real photograph — NOT plastic CGI "
        "or distorted cartoon (unless the user specifically asks for anime, cartoon, 3D, or logo).\n"
        "Return ONLY the final English prompt, max 80 words, no quotes or explanations.\n\n"
        f"User request: {user_prompt}"
    )
    ordered = get_ordered_models()
    for model_name in ordered[:3]:
        try:
            resp = await client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": instruction}],
            )
            enhanced = (resp.choices[0].message.content or "").strip().strip('"')
            if enhanced:
                return enhanced
        except Exception:
            continue
    return user_prompt


async def try_gemini_image(prompt: str) -> tuple[bytes | None, str]:
    """Google Gemini (3.1 / 2.5 Flash Image) orqali rasm yaratadi."""
    if not gemini_api_key:
        return None, "Gemini kaliti yo'q"

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": gemini_api_key,
    }
    last_reason = "javob bermadi"
    timeout = aiohttp.ClientTimeout(total=60)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        for model_name in get_ordered_models(IMAGE_MODELS):
            url = f"{GEMINI_NATIVE_URL}/{model_name}:generateContent"
            payloads = [
                {
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "responseModalities": ["TEXT", "IMAGE"],
                        "imageConfig": {"aspectRatio": "1:1"},
                    },
                },
                {
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
                },
            ]
            for payload in payloads:
                try:
                    async with session.post(url, json=payload, headers=headers) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            for cand in data.get("candidates") or []:
                                for part in cand.get("content", {}).get("parts") or []:
                                    inline = part.get("inlineData") or part.get(
                                        "inline_data"
                                    )
                                    if inline and inline.get("data"):
                                        return (
                                            base64.b64decode(inline["data"]),
                                            model_name,
                                        )
                            last_reason = f"{model_name}: rasm qismi bo'sh"
                            break
                        last_reason = f"{model_name}: HTTP {resp.status}"
                        logging.info(
                            "Gemini rasm modeli %s kod %s qaytardi",
                            model_name,
                            resp.status,
                        )
                        if resp.status != 400:
                            break
                except Exception as err:
                    last_reason = f"{model_name}: {type(err).__name__}"
                    logging.info("Gemini rasm xatosi (%s): %s", model_name, err)
                    break

    return None, last_reason


async def parse_cf_image_response(resp: aiohttp.ClientResponse) -> bytes | None:
    if resp.status != 200:
        logging.warning("Cloudflare AI HTTP %s", resp.status)
        return None
    ctype = resp.headers.get("Content-Type", "")
    if ctype.startswith("image/"):
        raw = await resp.read()
        return raw if len(raw) > 1024 else None
    data = await resp.json()
    b64 = (data.get("result") or {}).get("image")
    if b64:
        return base64.b64decode(b64)
    return None


async def try_cloudflare_image(prompt: str) -> tuple[bytes | None, str]:
    """Cloudflare Workers AI (FLUX.2 [dev] / Lucid Origin / FLUX.1) orqali bepul rasm yaratadi."""
    account_id = os.getenv("CF_ACCOUNT_ID", "").strip()
    api_token = os.getenv("CF_API_TOKEN", "").strip()
    if not account_id or not api_token:
        return None, "CF kalitlari yo'q"

    base = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run"
    headers = {"Authorization": f"Bearer {api_token}"}
    timeout = aiohttp.ClientTimeout(total=90)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        # 1. FLUX.2 [dev] — eng zamonaviy va fotorealistik (multipart/form-data talab qiladi)
        try:
            form = aiohttp.FormData()
            form.add_field("prompt", prompt)
            form.add_field("width", "1024")
            form.add_field("height", "1024")
            form.add_field("steps", "25")
            async with session.post(
                f"{base}/@cf/black-forest-labs/flux-2-dev",
                headers=headers,
                data=form,
            ) as resp:
                img = await parse_cf_image_response(resp)
                if img:
                    return img, "Cloudflare FLUX.2 [dev]"
        except Exception as err:
            logging.warning("CF FLUX.2 xatosi: %s", err)

        # 2. Leonardo Lucid Origin (JSON)
        try:
            async with session.post(
                f"{base}/@cf/leonardo/lucid-origin",
                headers=headers,
                json={
                    "prompt": prompt,
                    "width": 1024,
                    "height": 1024,
                    "num_steps": 28,
                    "guidance": 7.5,
                },
            ) as resp:
                img = await parse_cf_image_response(resp)
                if img:
                    return img, "Cloudflare Lucid Origin"
        except Exception as err:
            logging.warning("CF Lucid Origin xatosi: %s", err)

        # 3. FLUX.1 Schnell (JSON)
        try:
            async with session.post(
                f"{base}/@cf/black-forest-labs/flux-1-schnell",
                headers=headers,
                json={"prompt": prompt, "steps": 6},
            ) as resp:
                img = await parse_cf_image_response(resp)
                if img:
                    return img, "Cloudflare FLUX.1"
        except Exception as err:
            logging.warning("CF FLUX.1 xatosi: %s", err)

    return None, "Cloudflare xato qaytardi"


async def try_pollinations_new(prompt: str) -> tuple[bytes | None, str]:
    """Yangi Pollinations API (gen.pollinations.ai) — eski image.pollinations.ai ishlatilmaydi."""
    pol_key = os.getenv("POLLINATIONS_KEY", "").strip()
    if not pol_key:
        return None, "POLLINATIONS_KEY yo'q"

    encoded = urllib.parse.quote(prompt, safe="")
    headers = {"Authorization": f"Bearer {pol_key}"}
    timeout = aiohttp.ClientTimeout(total=90)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        for model_name in POLLINATIONS_IMAGE_MODELS:
            url = (
                f"{POLLINATIONS_API_URL}/{encoded}"
                f"?model={model_name}&width=1024&height=1024&enhance=true"
            )
            try:
                async with session.get(url, headers=headers) as resp:
                    ctype = resp.headers.get("Content-Type", "")
                    if resp.status == 200 and ctype.startswith("image/"):
                        data = await resp.read()
                        if len(data) > 1024:
                            return data, f"Pollinations ({model_name})"
                    logging.warning("Pollinations %s HTTP %s", model_name, resp.status)
            except Exception as err:
                logging.warning("Pollinations %s xatosi: %s", model_name, err)

    return None, "Pollinations xato qaytardi"


async def generate_ai_image(user_prompt: str) -> tuple[bytes | None, str, str]:
    """Zamonaviy fotorealistik modellar zanjiri (eski versiyalar mutlaqo ishlatilmaydi)."""
    english_prompt = await enhance_image_prompt(user_prompt)

    img_bytes, info = await try_gemini_image(english_prompt)
    if img_bytes:
        return img_bytes, info, ""

    cf_bytes, cf_info = await try_cloudflare_image(english_prompt)
    if cf_bytes:
        return cf_bytes, cf_info, ""

    pol_bytes, pol_info = await try_pollinations_new(english_prompt)
    if pol_bytes:
        return pol_bytes, pol_info, ""

    return None, "", info


async def handle_image_generation(message: Message, prompt: str) -> None:
    prompt = prompt.strip()
    if not prompt:
        await message.answer(
            "Rasm tavsifini yozing. Masalan:\n/img tungi Toshkent ko'chasida yomg'ir, haqiqiy foto"
        )
        return

    status_msg = await message.answer("🎨 Sifatli rasm yaratilmoqda, biroz kuting...")
    await message.bot.send_chat_action(message.chat.id, "upload_photo")
    try:
        img_bytes, engine, gemini_reason = await generate_ai_image(prompt)
        if not img_bytes:
            await message.answer(
                "Kechirasiz rasm yaratish uchun limitingiz tugadi\n"
                f"Sabab (Gemini): {gemini_reason}\n\n"
            )
            return
        photo = BufferedInputFile(img_bytes, filename="ai_image.png")
        caption = f"✨ {prompt[:900]}\n🤖 {engine}"
        await message.answer_photo(photo=photo, caption=caption)
    finally:
        try:
            await status_msg.delete()
        except Exception:
            pass


# ---------- 7. TELEGRAM HANDLERLAR ----------
@dp.message(CommandStart())
@dp.message(Command("help"))
async def cmd_start(message: Message) -> None:
    if message.from_user:
        pending_mode.pop(message.from_user.id, None)
        await save_user(message.from_user.id, message.from_user.full_name)
    await message.answer(
        "Salom! Men haqiqiy Gemini imkoniyatlariga ega AI botman.\n\n"
        "Nimalar qila olaman:\n"
        "• Istalgan savolga javob berish (suhbat xotirasi bilan)\n"
        '• /img — AI orqali rasm chizish (yoki "rasm chiz ..." deb yozing)\n'
        "• /search — internetdan jonli qidirish\n"
        "• Rasm yuboring — rasmdagi matn/narsani tushunib tahlil qilaman\n"
        "• Ovozli xabar yuboring — tinglab javob beraman\n"
        "• PDF / kod / matn fayl yuboring — o'qib tushuntiraman\n"
        "• YouTube havolasi yoki video yuboring — nima haqidaligini aytaman\n\n"
        "/oyin — AI ga qarshi 10 xil o'yin 🤯\n"
        "/reset — suhbat xotirasini tozalash\n"
        "/tarjima — tarjimon\n"
        "/slayd — taqdimot yaratish\n"
        "/pdf — PDF hujjat yaratish\n"
        "/fayl — kod, Word, Excel va boshqa fayllar\n"
        "/reyting — eng zo'r o'yinchilar\n"
        "/video — video nima haqidaligini bilish\n"
        "/ovoz — ovozli javobni yoqish/o'chirish\n"
        "/status — Gemini modellari holati",
        reply_markup=MAIN_KEYBOARD,
    )


@dp.message(Command("oyin"))
async def cmd_game(message: Message) -> None:
    if message.from_user:
        pending_mode.pop(message.from_user.id, None)
    await message.answer_game(GAME_SHORT_NAME)


@dp.callback_query(F.game_short_name == GAME_SHORT_NAME)
async def open_game(callback: CallbackQuery) -> None:
    """Play tugmasi bosilganda o'yin sahifasini ochadi."""
    url = GAME_URL
    server = (os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip()
    if server:
        user = callback.from_user
        try:
            await save_user(user.id, user.full_name)
            query = {
                "api": f"{server.rstrip('/')}/score",
                "u": user.id,
                "sig": sign_user(user.id, callback.bot.token),
            }
            url = f"{GAME_URL}?{urllib.parse.urlencode(query)}"
        except Exception:
            logging.exception("Reyting uchun havola tayyorlanmadi")
    await callback.answer(url=url)


@dp.message(Command("reset"))
async def cmd_reset(message: Message) -> None:
    if message.from_user:
        history[message.from_user.id] = []
        pending_mode.pop(message.from_user.id, None)
        await save_history_to_db(message.from_user.id)
    await message.answer("Suhbat xotirasi tozalandi.")


@dp.message(Command("status"))
async def cmd_status(message: Message) -> None:
    now = time.monotonic()
    active = last_used_model or "hali yo'q"
    lines = [
        f"Oxirgi javob bergan model: {active}",
        "",
        "Zaxira modellarning holati:",
    ]
    for model_name in MODELS:
        wait = int(model_cooldowns.get(model_name, 0.0) - now)
        state = "tayyor" if wait <= 0 else f"tanaffusda ({wait} s)"
        lines.append(f"• {model_name} — {state}")
    await message.answer("\n".join(lines))


@dp.message(Command("img", "image"))
async def cmd_image(message: Message) -> None:
    text = message.text or ""
    parts = text.split(maxsplit=1)
    prompt = parts[1].strip() if len(parts) > 1 else ""
    if not prompt:
        if message.from_user:
            pending_mode[message.from_user.id] = "img"
        await message.answer(
            "🎨 Qanday rasm yaratib beray? Tavsifini yozib yuboring.\n"
            "Masalan: tungi Toshkent ko'chasi, yomg'irdan keyin, haqiqiy foto"
        )
        return
    if message.from_user:
        pending_mode.pop(message.from_user.id, None)
    await handle_image_generation(message, prompt)


@dp.message(Command("search", "web"))
async def cmd_search(message: Message) -> None:
    text = message.text or ""
    parts = text.split(maxsplit=1)
    query = parts[1].strip() if len(parts) > 1 else ""
    if not query:
        if message.from_user:
            pending_mode[message.from_user.id] = "search"
        await message.answer(
            "🌐 Internetdan nimani qidiray? Savolingizni yozib yuboring.\n"
            "Masalan: bugungi dollar kursi"
        )
        return
    if message.from_user:
        pending_mode.pop(message.from_user.id, None)
    await message.bot.send_chat_action(message.chat.id, "typing")
    answer = await ask_gemini_native([{"text": query}], use_search=True)
    await send_long_message(message, answer)


@dp.message(Command("reyting"))
@dp.message(F.text == BTN_RATING)
async def cmd_rating(message: Message) -> None:
    if not message.from_user:
        return
    pending_mode.pop(message.from_user.id, None)
    players = await top_players()
    if not players:
        await message.answer("Reyting hozircha bo'sh. /oyin ni o'ynab, birinchi bo'ling!")
        return
    medals = ["🥇", "🥈", "🥉"]
    lines = ["🏆 Eng zo'r o'yinchilar", ""]
    for place, row in enumerate(players[:10]):
        mark = medals[place] if place < 3 else f"{place + 1}."
        lines.append(f"{mark} {row[1]} — {row[2]} ochko")
    for place, row in enumerate(players):
        if row[0] == message.from_user.id:
            lines += ["", f"Siz: {place + 1}-o'rin, {row[2]} ochko"]
    await message.answer("\n".join(lines))


@dp.message(Command("ovoz"))
@dp.message(F.text == BTN_VOICE)
async def cmd_voice(message: Message) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    pending_mode.pop(user_id, None)
    enabled = not await voice_enabled(user_id)
    await save_user(user_id, message.from_user.full_name)
    await sql("UPDATE users SET voice = $1 WHERE user_id = $2", int(enabled), user_id)
    await message.answer("🔊 Ovozli javob yoqildi" if enabled else "🔇 Ovozli javob o'chirildi")


@dp.message(Command("tarjima"))
@dp.message(F.text == BTN_TRANSLATE)
async def cmd_translate(message: Message) -> None:
    if message.from_user:
        pending_mode.pop(message.from_user.id, None)
    buttons = [
        InlineKeyboardButton(text=name.capitalize() + " tiliga", callback_data=f"tr:{code}")
        for code, name in LANGUAGES.items()
    ]
    await message.answer(
        "Qaysi tilga tarjima qilay?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[b] for b in buttons]),
    )


@dp.callback_query(F.data.startswith("tr:"))
async def choose_language(callback: CallbackQuery) -> None:
    code = callback.data.split(":")[1]
    if code in LANGUAGES:
        pending_mode[callback.from_user.id] = f"tr:{code}"
        await callback.message.answer(
            f"Matnni yuboring, {LANGUAGES[code]} tiliga tarjima qilaman."
        )
    await callback.answer()


@dp.message(Command("slayd", "pdf"))
@dp.message(F.text.in_({BTN_SLIDES, BTN_PDF}))
async def cmd_slides_pdf(message: Message) -> None:
    if not message.from_user or not message.text:
        return
    pending_mode.pop(message.from_user.id, None)
    kind = "pptx" if message.text.startswith(("/slayd", BTN_SLIDES)) else "pdf"
    parts = message.text.split(maxsplit=1)
    if message.text.startswith("/") and len(parts) > 1:
        await handle_file_request(message, parts[1], kind)
        return
    pending_mode[message.from_user.id] = f"file:{kind}"
    what = "slayd" if kind == "pptx" else "PDF"
    await message.answer(
        f"Qaysi mavzuda {what} tayyorlay? Yozib yuboring.\n"
        "Masalan: Sun'iy intellekt haqida"
    )


@dp.message(Command("video"))
@dp.message(F.text == BTN_VIDEO)
async def cmd_video(message: Message) -> None:
    if message.from_user:
        pending_mode.pop(message.from_user.id, None)
        if await handle_video_link(message):
            return
    await message.answer(
        "🎬 Video nima haqidaligini aytib beraman:\n"
        "• YouTube havolasini yuboring\n"
        "• yoki videoning o'zini yuboring (14 MB gacha)\n\n"
        + NO_INSTAGRAM_TEXT
    )


@dp.message(Command("fayl"))
@dp.message(F.text == BTN_FILE)
async def cmd_file(message: Message) -> None:
    if not message.from_user or not message.text:
        return
    pending_mode.pop(message.from_user.id, None)
    parts = message.text.split(maxsplit=1)
    if message.text.startswith("/") and len(parts) > 1:
        await handle_file_request(message, parts[1])
        return
    pending_mode[message.from_user.id] = "file"
    await message.answer(
        "📄 Qanday fayl kerak? Yozib yuboring.\n"
        "Masalan: Python'da kalkulyator, yoki Quyosh sistemasi haqida 5 slaydli taqdimot"
    )


@dp.message(F.text == BTN_GAME)
async def btn_game(message: Message) -> None:
    await cmd_game(message)


@dp.message(F.text == BTN_IMAGE)
async def btn_image(message: Message) -> None:
    if message.from_user:
        pending_mode[message.from_user.id] = "img"
    await message.answer("🎨 Qanday rasm chizay? Tavsifini yozing.")


@dp.message(F.text == BTN_SEARCH)
async def btn_search(message: Message) -> None:
    if message.from_user:
        pending_mode[message.from_user.id] = "search"
    await message.answer("🌐 Internetdan nimani qidiray?")


@dp.message(F.text == BTN_RESET)
async def btn_reset(message: Message) -> None:
    await cmd_reset(message)


@dp.message(F.photo)
async def handle_photo(message: Message) -> None:
    if not message.from_user or not message.photo:
        return
    await message.bot.send_chat_action(message.chat.id, "typing")
    largest = message.photo[-1]
    if largest.file_size and largest.file_size > MAX_FILE_BYTES:
        await message.answer("Rasm hajmi 10 MB dan kichik bo'lishi kerak.")
        return

    img_bytes = await download_telegram_bytes(message, largest)
    b64 = base64.b64encode(img_bytes).decode("ascii")
    caption = (
        message.caption or ""
    ).strip() or "Bu rasmda nima tasvirlangan? Batafsil tushuntirib ber."
    user_content = [
        {"type": "text", "text": caption},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
    ]
    answer = await ask_ai(
        message.from_user.id,
        user_content,
        history_label=f"[Rasm yuborildi] {caption}",
    )
    await send_long_message(message, answer)


@dp.message(F.voice | F.audio)
async def handle_voice(message: Message) -> None:
    media = message.voice or message.audio
    if not media:
        return
    if media.file_size and media.file_size > MAX_FILE_BYTES:
        await message.answer("Audio hajmi 10 MB dan kichik bo'lishi kerak.")
        return

    await message.bot.send_chat_action(message.chat.id, "typing")
    audio_bytes = await download_telegram_bytes(message, media)
    mime = getattr(media, "mime_type", None) or "audio/ogg"
    b64 = base64.b64encode(audio_bytes).decode("ascii")
    caption = (message.caption or "").strip() or (
        "Ushbu ovozli xabarni tingla va unga foydalanuvchi gapirgan tilda aniq javob ber."
    )
    parts = [
        {"text": caption},
        {"inline_data": {"mime_type": mime, "data": b64}},
    ]
    answer = await ask_gemini_native(parts)
    await send_answer(message, answer)


@dp.message(F.video | F.video_note | F.animation | F.document.mime_type.startswith("video/"))
async def handle_video(message: Message) -> None:
    media = message.video or message.video_note or message.animation or message.document
    if not media or not message.from_user:
        return
    pending_mode.pop(message.from_user.id, None)
    if media.file_size and media.file_size > MAX_VIDEO_BYTES:
        await message.answer("Video 14 MB dan kichik bo'lishi kerak. Qisqaroq qismini yuboring.")
        return
    data = await download_telegram_bytes(message, media)
    mime = getattr(media, "mime_type", None) or "video/mp4"
    video_part = {"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode("ascii")}}
    await analyze_video(message, video_part, (message.caption or "").strip() or VIDEO_QUESTION)


@dp.message(F.document)
async def handle_document(message: Message) -> None:
    doc = message.document
    if not message.from_user or not doc:
        return
    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        await message.answer("Fayl hajmi 10 MB dan kichik bo'lishi kerak.")
        return

    file_name = doc.file_name or "fayl"
    ext = Path(file_name).suffix.lower()
    mime = (doc.mime_type or "").lower()
    caption = (
        message.caption or ""
    ).strip() or f"Ushbu '{file_name}' faylini o'qib, mazmunini tushuntirib ber."

    await message.bot.send_chat_action(message.chat.id, "typing")
    raw_bytes = await download_telegram_bytes(message, doc)

    if mime == "application/pdf" or ext == ".pdf":
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        answer = await ask_gemini_native(
            [
                {"text": caption},
                {"inline_data": {"mime_type": "application/pdf", "data": b64}},
            ]
        )
        await send_long_message(message, answer)
        return

    if mime.startswith("text/") or ext in TEXT_EXTENSIONS:
        text_data = raw_bytes.decode("utf-8", errors="replace")[:25000]
        prompt = f"{caption}\n\nFayl ({file_name}):\n```\n{text_data}\n```"
        answer = await ask_ai(
            message.from_user.id,
            prompt,
            history_label=f"[Fayl: {file_name}] {caption}",
        )
        await send_long_message(message, answer)
        return

    await message.answer(
        "Hozircha PDF va matn/kod fayllarini (.txt, .py, .json, .csv, .md va h.k.) o'qiy olaman."
    )


@dp.message(F.text)
async def handle_text(message: Message) -> None:
    if not message.from_user or not message.text:
        return

    mode = pending_mode.pop(message.from_user.id, None)
    if mode == "img":
        await handle_image_generation(message, message.text)
        return
    if mode == "search":
        await message.bot.send_chat_action(message.chat.id, "typing")
        answer = await ask_gemini_native([{"text": message.text}], use_search=True)
        await send_long_message(message, answer)
        return

    if mode and mode.startswith("file"):
        await handle_file_request(message, message.text, mode.partition(":")[2])
        return
    if mode and mode.startswith("tr:"):
        await message.bot.send_chat_action(message.chat.id, "typing")
        prompt = (
            f"Quyidagi matnni {LANGUAGES[mode[3:]]} tiliga tarjima qil. "
            f"Faqat tarjimani yoz:\n\n{message.text}"
        )
        answer = await ask_ai(message.from_user.id, prompt, save_history=False)
        await send_answer(message, answer)
        return

    if not mode and await handle_video_link(message):
        return

    match = IMAGE_INTENT_RE.match(message.text)
    if match:
        prompt = (match.group(1) or match.group(2) or match.group(3) or "").strip()
        await handle_image_generation(message, prompt)
        return

    await message.bot.send_chat_action(message.chat.id, "typing")
    answer = await ask_ai(message.from_user.id, message.text)
    await send_answer(message, answer)


@dp.message()
async def handle_other(message: Message) -> None:
    await message.answer(
        "Matn, rasm, ovozli xabar yoki PDF/matn fayl yuboring.\n"
        "Rasm chizish uchun: /img <tasvir>"
    )


# ---------- 8. WEB SERVER VA ISHGA TUSHIRISH ----------
async def health_check(_request: web.Request) -> web.Response:
    return web.Response(text="Bot ishlayapti")


async def run_webhook_server(bot: Bot, webhook_base: str, port: int) -> None:
    """Render/Koyeb kabi bepul serverlar uchun webhook rejimi."""
    secret = (
        os.getenv("WEBHOOK_SECRET", "").strip()
        or hashlib.sha256(bot.token.encode("utf-8")).hexdigest()[:32]
    )
    webhook_url = f"{webhook_base.rstrip('/')}/webhook"

    async def on_startup() -> None:
        await bot.set_my_commands(BOT_COMMANDS)
        await bot.set_webhook(
            webhook_url,
            secret_token=secret,
            allowed_updates=dp.resolve_used_update_types(),
        )
        logging.info("Webhook o'rnatildi: %s", webhook_url)

    dp.startup.register(on_startup)

    app = web.Application()
    app.router.add_get("/", health_check)
    add_score_route(app, bot.token)
    SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=secret,
    ).register(app, path="/webhook")
    setup_application(app, dp, bot=bot)

    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "0.0.0.0", port)
        await site.start()
        logging.info("Webhook server 0.0.0.0:%s da ishga tushdi", port)
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


async def run_polling_mode(bot: Bot, port_str: str | None) -> None:
    """Kompyuterda yoki doimiy VPS da polling rejimi."""
    runner: web.AppRunner | None = None
    if port_str:
        app = web.Application()
        app.router.add_get("/", health_check)
        add_score_route(app, bot.token)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", int(port_str)).start()

    try:
        await bot.delete_webhook()
        await bot.set_my_commands(BOT_COMMANDS)
        logging.info("Polling rejimi ishga tushdi...")
        await dp.start_polling(bot)
    finally:
        if runner is not None:
            await runner.cleanup()
        await bot.session.close()


async def main() -> None:
    global client, gemini_api_key
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )

    bot_token, gemini_api_key = get_credentials()
    client = AsyncOpenAI(
        api_key=gemini_api_key,
        base_url=GEMINI_OPENAI_URL,
        timeout=60,
    )

    bot = Bot(token=bot_token)
    await init_db()
    webhook_base = (
        os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL") or ""
    ).strip()
    port_str = os.getenv("PORT")

    if webhook_base:
        port = int(port_str or "8080")
        await run_webhook_server(bot, webhook_base, port)
    else:
        await run_polling_mode(bot, port_str)


if __name__ == "__main__":
    asyncio.run(main())
