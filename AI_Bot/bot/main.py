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

import array
import asyncio
import base64
import csv
import hashlib
import hmac
import html
import io
import json
import logging
import math
import os
import random
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
import wave
from pathlib import Path

import aiohttp
import asyncpg
import docx
import edge_tts
import imageio_ffmpeg
import openpyxl
import pptx
import pymupdf
from PIL import Image, ImageColor, ImageDraw, ImageFilter
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web
from openai import APIConnectionError, APITimeoutError, AsyncOpenAI
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

try:
    import slides_engine
except ImportError:
    from . import slides_engine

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
    BotCommand(command="app", description="Mini-ilovani ochish"),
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
    BotCommand(command="premium", description="Premium tariflar va imkoniyatlar"),
    BotCommand(command="terms", description="Shartlar"),
    BotCommand(command="paysupport", description="To'lov bo'yicha yordam"),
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
BTN_PDF = "📕 PDF"
BTN_VIDEO = "🎬 Video"
BTN_PREMIUM = "⭐ Premium"
BTN_AI = "🤖 AI tanlash"
BTN_IMGAI = "🖼 Rasm AI"
MAIN_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_SLIDES), KeyboardButton(text=BTN_PDF)],
        [KeyboardButton(text=BTN_GAME), KeyboardButton(text=BTN_RATING)],
        [KeyboardButton(text=BTN_IMAGE), KeyboardButton(text=BTN_SEARCH)],
        [KeyboardButton(text=BTN_TRANSLATE), KeyboardButton(text=BTN_VOICE)],
        [KeyboardButton(text=BTN_VIDEO), KeyboardButton(text=BTN_PREMIUM)],
        [KeyboardButton(text=BTN_FILE), KeyboardButton(text=BTN_RESET)],
        [KeyboardButton(text=BTN_AI), KeyboardButton(text=BTN_IMGAI)],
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
    """CREATE TABLE IF NOT EXISTS premium (
        user_id BIGINT PRIMARY KEY,
        until_ts BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS ai_prefs (
        user_id BIGINT PRIMARY KEY,
        ai TEXT NOT NULL DEFAULT 'gemini'
    )""",
    """CREATE TABLE IF NOT EXISTS img_prefs (
        user_id BIGINT PRIMARY KEY,
        engine TEXT NOT NULL DEFAULT 'auto'
    )""",
    """CREATE TABLE IF NOT EXISTS eleven (
        user_id BIGINT PRIMARY KEY,
        chars INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS payments (
        charge_id TEXT PRIMARY KEY,
        user_id BIGINT NOT NULL,
        stars INTEGER NOT NULL,
        days INTEGER NOT NULL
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
- taqdimot yoki slayd: pptx. Har bir slayd "# Sarlavha" bilan boshlansin; keyingi qatorda "- " bilan
  3-5 ta qisqa, mazmunli band yozilsin (har biri 120 belgidan oshmasin). Birinchi bo'lim muqova: mavzu nomi va bitta aniq izoh.
  Son aytilmasa 7 ta slayd (muqova bilan birga). Mantiqiy ketma-ketlik tuz: kirish, asosiy g'oyalar,
  misol yoki amaliy qo'llash, yakuniy xulosa. Har slaydda bitta asosiy fikr bo'lsin; takror yozma.
  Tinglovchi yoki uslub aytilsa, til va mazmunni shunga mosla. Tekshirilmagan raqam va manbalarni o'ylab topma.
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
CARD = RGBColor(0x0D, 0x2A, 0x52)
MUTED = RGBColor(0xA9, 0xC2, 0xDD)
VIOLET = RGBColor(0x9B, 0x7B, 0xFF)


def add_text(slide, box, lines: list[str], size: int, color, bold=False) -> None:
    """Slaydga matn qutisi qo'shadi. box = (chap, tepa, eni, bo'yi) dyuymda."""
    frame = slide.shapes.add_textbox(*(Inches(v) for v in box)).text_frame
    frame.word_wrap = True
    frame.margin_left = Inches(0.04)
    frame.margin_right = Inches(0.04)
    frame.margin_top = Inches(0.03)
    frame.margin_bottom = Inches(0.03)
    for index, line in enumerate(lines):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = line
        paragraph.space_after = Pt(10)
        paragraph.font.size = Pt(size)
        paragraph.font.bold = bold
        paragraph.font.color.rgb = color
        paragraph.font.name = "Aptos"


def add_shape(slide, box, fill, shape_type=1) -> None:
    shape = slide.shapes.add_shape(shape_type, *(Inches(v) for v in box))
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    shape.line.fill.background()


def add_footer(slide, page: int, total: int) -> None:
    add_text(slide, (0.85, 7.08, 8.5, 0.22), ["SARDOR AI  •  TAQDIMOT"], 9, MUTED, True)
    add_text(slide, (11.35, 7.02, 1.0, 0.28), [f"{page:02d} / {total:02d}"], 10, CYAN, True)


def build_slides(content: str):
    sections: list[tuple[str, list[str]]] = []
    for line in content.splitlines():
        line = line.strip().replace("**", "")
        if line.startswith("```") or line.startswith(("FILENAME:", "Izoh:", "Mana taqdimot")):
            continue
        if line.startswith("#"):
            title = line.lstrip("# ").strip()
            if title:
                sections.append((title[:110], []))
        elif line:
            if not sections:
                sections.append(("Taqdimot", []))
            point = line.removeprefix("- ").removeprefix("* ").strip()
            if point:
                sections[-1][1].append(point)
    sections = sections or [("Taqdimot", [])]

    show = pptx.Presentation()
    show.slide_width, show.slide_height = Inches(13.333), Inches(7.5)

    def new_slide():
        slide = show.slides.add_slide(show.slide_layouts[6])  # bo'sh slayd
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = NAVY
        add_shape(slide, (0.0, 0.0, 0.16, 7.5), CYAN)
        return slide

    title, subtitle = sections[0]
    content_pages: list[tuple[str, list[str]]] = []
    for section_title, points in sections[1:]:
        pages: list[list[str]] = [[]]
        for point in points:
            if pages[-1] and (len(pages[-1]) == 5 or sum(map(len, pages[-1])) + len(point) > 460):
                pages.append([])
            pages[-1].append(point)
        content_pages.extend((section_title, page) for page in pages)
    total = 1 + len(content_pages)
    cover = new_slide()
    add_text(cover, (0.95, 0.65, 7.0, 0.35), ["SARDOR AI  •  TAQDIMOT"], 13, CYAN, True)
    add_shape(cover, (0.95, 1.38, 0.12, 2.15), VIOLET)
    add_text(cover, (1.35, 1.28, 10.6, 2.2), [title], 46 if len(title) < 48 else 34, WHITE, True)
    if subtitle:
        add_text(cover, (1.38, 3.65, 10.2, 1.4), [subtitle[0]], 22, MUTED)
    add_shape(cover, (1.35, 5.62, 3.15, 0.07), CYAN)
    add_text(cover, (1.35, 5.92, 9.5, 0.45), ["Aniq g'oyalar. Ravshan taqdimot."], 15, CYAN)
    add_footer(cover, 1, total)

    page_no = 1
    for title, page in content_pages:
        page_no += 1
        slide = new_slide()
        add_text(slide, (0.82, 0.48, 10.8, 0.4), [f"ASOSIY G'OYA  /  {page_no - 1:02d}"], 11, VIOLET, True)
        add_text(slide, (0.82, 0.95, 11.4, 0.9), [title], 32 if len(title) < 52 else 26, WHITE, True)
        add_shape(slide, (0.82, 1.88, 1.15, 0.055), CYAN)
        if page:
            count = len(page)
            top, gap = 2.15, 0.91 if count >= 5 else 0.98
            height = 0.78 if count >= 5 else 0.84
            for index, point in enumerate(page):
                y = top + index * gap
                size = 15 if len(point) > 145 else (17 if len(point) > 110 else 19)
                add_shape(slide, (0.82, y, 11.55, height), CARD)
                add_shape(slide, (0.82, y, 0.07, height), CYAN if index % 2 == 0 else VIOLET)
                add_text(slide, (1.08, y + 0.12, 0.52, 0.4), [f"{index + 1:02d}"], 13, CYAN, True)
                add_text(slide, (1.68, y + 0.10, 10.35, height - 0.14), [point], size, WHITE)
        add_footer(slide, page_no, total)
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
        return slides_engine.build_slides_from_markdown(content)
    elif ext == ".pdf":
        return build_pdf(content)
    else:
        return content.encode("utf-8")
    return buf.getvalue()


SLIDE_JSON_PROMPT = """Sen professional Canva taqdimot dizaynerisan. Foydalanuvchi so'roviga mos, vizual jihatdan boy va zamonaviy taqdimot rejasini FAQAT JSON ko'rinishida tuz (boshqa hech qanday matn yoki izoh yozma).

Qoidalar:
- Til: foydalanuvchi so'ragan tilda yoz (odatda o'zbekcha).
- Slaydlar soni: so'rovda aytilmagan bo'lsa 7-8 ta slayd.
- Mavzu ("theme"): quyidagilardan eng mosini tanla:
  "tech_dark", "executive_navy", "minimal_light", "creative_violet", "nature_sage", "warm_terracotta", "ocean_teal".
- Maketlarni ("layout") xilma-xil qil! Ketma-ket bir xil maket ishlatma:
  1) "cover" (1-slayd): {"layout":"cover","badge":"KATEGORIYA","title":"...","subtitle":"...","image_prompt":"clean modern editorial illustration or photo without text, English"}
  2) "cards_grid": {"layout":"cards_grid","tag":"BO'LIM","title":"...","items":[{"icon":"01","title":"...","desc":"qisqa aniq izoh (120 belgigacha)"}]} (3 yoki 4 ta karta)
  3) "stats": {"layout":"stats","tag":"KO'RSATKICHLAR","title":"...","stats":[{"value":"85%","label":"qisqa izoh"}],"chart":{"type":"bar","labels":["A","B","C"],"values":[40,65,85]}} (chart ixtiyoriy, faqat mantiqiy sonlar bo'lsa qo'sh; "type": "bar" yoki "donut")
  4) "two_column": {"layout":"two_column","tag":"TAQQOSLASH","title":"...","left":{"title":"1-ustun","points":["...","...","..."]},"right":{"title":"2-ustun","points":["...","...","..."]}}
  5) "timeline": {"layout":"timeline","tag":"BOSQICHLAR","title":"...","steps":[{"title":"...","desc":"..."}]} (3-5 ta bosqich)
  6) "split_image": {"layout":"split_image","tag":"TAHLIL","title":"...","points":["...","...","..."],"image_prompt":"clean modern visual without text, English"}
  7) "quote": {"layout":"quote","quote":"Kuchli asosiy fikr yoki xulosa","author":"Manba yoki bo'lim nomi"}
  8) "closing" (oxirgi slayd): {"layout":"closing","title":"E'tiboringiz uchun rahmat!","subtitle":"..."}
- Tekshirilmagan aniq statistikani o'ylab topma; agar taxminiy bo'lsa "~" bilan ko'rsat yoki stats o'rniga boshqa maket ishlat.
- Ko'pi bilan 2 ta slaydda "image_prompt" bo'lsin (cover va bitta split_image).

JSON formati:
{"filename":"mavzu_nomi.pptx","theme":"...","title":"...","slides":[...]}

So'rov: """


def parse_slide_plan(raw: str) -> dict | None:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        plan = json.loads(text[start : end + 1])
    except Exception:
        return None
    if not isinstance(plan, dict) or not isinstance(plan.get("slides"), list) or not plan["slides"]:
        return None
    return plan


async def _fetch_slide_image(prompt: str) -> bytes | None:
    try:
        img_bytes, _, _ = await asyncio.wait_for(
            generate_ai_image(prompt, enhance=False, engine="auto"),
            timeout=25,
        )
        return img_bytes
    except Exception:
        logging.warning("Slayd rasmini yaratib bo'lmadi: %s", prompt[:60])
        return None


async def handle_slide_request(message: Message, request: str) -> None:
    status = await message.answer("🎨 Canva uslubida taqdimot tayyorlanyapti (dizayn + rasmlar)...")
    try:
        raw = await ask_ai(message.from_user.id, SLIDE_JSON_PROMPT + request, save_history=False)
        plan = parse_slide_plan(raw)
        if not plan:
            await handle_file_request(message, request, "pptx", use_canva=False)
            return

        # Cover va split_image uchun ko'pi bilan 2 ta AI rasmni parallel yaratamiz
        img_tasks: list[tuple[int, asyncio.Task]] = []
        for idx, sdata in enumerate(plan["slides"]):
            if len(img_tasks) >= 2:
                break
            prompt = str(sdata.get("image_prompt") or "").strip()
            if prompt:
                img_tasks.append((idx, asyncio.create_task(_fetch_slide_image(prompt))))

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
        theme = slides_engine.pick_theme(plan.get("theme"), str(plan.get("title") or request))
        caption = (
            f"🎨 <b>{html.escape(str(plan.get('title') or 'Taqdimot'))}</b>\n"
            f"• Slaydlar: {len(plan['slides'])} ta\n"
            f"• Dizayn uslubi: {theme.name}"
        )
        await message.answer_document(
            BufferedInputFile(pptx_bytes, filename=filename),
            caption=caption,
            parse_mode="HTML",
        )
    except Exception:
        logging.exception("Canva slayd yaratishda xato")
        await message.answer("Taqdimotni yaratib bo'lmadi. Mavzuni boshqacha yozib ko'ring.")
    finally:
        try:
            await status.delete()
        except Exception:
            pass


async def handle_file_request(
    message: Message, request: str, kind: str = "", use_canva: bool = True
) -> None:
    if kind == "pptx" and use_canva:
        await handle_slide_request(message, request)
        return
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
async def ask_gemini_chat(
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


async def generate_ai_image(user_prompt: str, enhance: bool = True, engine: str = "auto") -> tuple[bytes | None, str, str]:
    """Rasm yaratish. Tanlangan dvigatel birinchi sinaladi, bo'lmasa qolganlari (zaxira)."""
    english_prompt = await enhance_image_prompt(user_prompt) if enhance else user_prompt
    runners = {
        "gemini": try_gemini_image,
        "cloudflare": try_cloudflare_image,
        "pollinations": try_pollinations_new,
    }
    order = list(runners)
    if engine in runners:
        order.remove(engine)
        order.insert(0, engine)
    reason = ""
    for name in order:
        img_bytes, info = await runners[name](english_prompt)
        if img_bytes:
            return img_bytes, info, ""
        if not reason:
            reason = info
    return None, "", reason


async def handle_image_generation(message: Message, prompt: str) -> None:
    prompt = prompt.strip()
    if not prompt:
        await message.answer(
            "Rasm tavsifini yozing. Masalan:\n/img tungi Toshkent ko'chasida yomg'ir, haqiqiy foto"
        )
        return

    user_id = message.from_user.id
    limit = await img_daily_limit(user_id)
    if img_used_today(user_id) >= limit:
        await message.answer(
            f"📏 Bugungi rasm limiti tugadi ({limit} ta). Ertaga yangilanadi.\n"
            + ("" if await is_premium(user_id) else f"⭐ Premium bilan kuniga {PREMIUM_IMG_DAILY} ta rasm chizasiz: /premium")
        )
        return
    status_msg = await message.answer("🎨 Sifatli rasm yaratilmoqda, biroz kuting...")
    await message.bot.send_chat_action(message.chat.id, "upload_photo")
    try:
        img_bytes, engine, gemini_reason = await generate_ai_image(prompt, engine=await get_user_img(user_id))
        if not img_bytes:
            await message.answer(
                "Kechirasiz rasm yaratish uchun limitingiz tugadi\n"
                f"Sabab (Gemini): {gemini_reason}\n\n"
            )
            return
        img_usage[(user_id, today_key())] = img_used_today(user_id) + 1
        photo = BufferedInputFile(img_bytes, filename="ai_image.png")
        caption = f"✨ {prompt[:900]}\n🤖 {engine}\n📏 Bugun qoldi: {max(0, limit - img_used_today(user_id))} / {limit} rasm"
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
        "Salom! Men ko'plan AI imkoniyatlarini bir joyda jamlagan AI botman.\n\n"
        "Nimalar qila olaman:\n"
        "• Istalgan savolga javob berish (suhbat xotirasi bilan)🫙\n"
        "• /img — AI orqali rasm chizish🎨\n"
        "• /search — internetdan jonli qidirish🔍\n"
        "• /oyin — AI ga qarshi 10 xil o'yin 🤯\n"
        "• /reset — suhbat xotirasini tozalash🧹\n"
        "• /tarjima — tarjimon\n"
        "• /slayd — taqdimot yaratish🎴\n"
        "• /pdf — PDF hujjat yaratish📂\n"
        "• /fayl — kod, Word, Excel va boshqa fayllar📁\n"
        "• /reyting — eng zo'r o'yinchilar↗\n"
        "• /premium — video, hikoya, ovozlashtirish, referat, tadqiq, test, til ustozi, CV, biznes-reja⭐\n"
        "• /ai — AI tanlash (Claude, ChatGPT, Gemini, Groq...)🤖\n"
        "• /rasmai — rasm chizadigan AI ni tanlash👆\n"
        "• /video — video nima haqidaligini bilish\n"
        "• /ovoz — ovozli javobni yoqish/o'chirish🔊\n"
        "• /status — Gemini modellari holati🤖\n"
        "• /id — O'z profil id ingizni bilib oling🆔",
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


# ---------- BIR NECHTA AI: FOYDALANUVCHI O'ZI TANLAYDI ----------
# Kalitlar faqat Render Environment'da turadi. Kalit yo'q AI tugmada ko'rinmaydi.
# Gemini hammaga bepul; qolganlari pullik API bo'lgani uchun Premium uchun.
# kind: "free" — bepul API (limitli), "paid" — pullik API (faqat Premium)
AI_PROVIDERS = {
    "claude": {"title": "🟠 Claude", "key": "ANTHROPIC_API_KEY", "kind": "paid",
               "info": "Juda aqlli, uzun matn va kodda kuchli. Faqat Premium."},
    "gpt": {"title": "🟢 ChatGPT", "key": "OPENAI_API_KEY", "kind": "paid",
            "info": "Hammabop kuchli AI. Faqat Premium."},
    "gemini": {"title": "✨ Gemini", "key": None, "kind": "gemini",
               "info": "Hammaga bepul, kunlik xabar chegarasi yo'q. Rasm, fayl, video va qidiruv ham shunda."},
    "grok": {"title": "⚫ Grok", "key": "XAI_API_KEY", "kind": "paid",
             "info": "Erkin uslubli AI. Faqat Premium."},
    "deepseek": {"title": "🔵 DeepSeek", "key": "DEEPSEEK_API_KEY", "kind": "paid",
                 "info": "Mantiq va matematikada zo'r. Faqat Premium."},
    "mistral": {"title": "🟣 Mistral", "key": "MISTRAL_API_KEY", "kind": "free",
                "info": "Yevropa AI si. Bepul, kunlik xabar chegarasi bor (pastga qarang)."},
    "groq": {"title": "⚡ Groq (Llama)", "key": "GROQ_API_KEY", "kind": "free",
             "info": "Eng tez javob beradi. Bepul, kunlik xabar chegarasi bor."},
    "cerebras": {"title": "🧠 Cerebras", "key": "CEREBRAS_API_KEY", "kind": "free",
                 "info": "Katta ochiq model, tez. Bepul, kunlik xabar chegarasi bor."},
    "openrouter": {"title": "🌐 OpenRouter", "key": "OPENROUTER_API_KEY", "kind": "free",
                   "info": "Bepul modellar to'plami. Bepul, kunlik xabar chegarasi bor."},
    "github": {"title": "🐙 GitHub Models", "key": "GITHUB_MODELS_TOKEN", "kind": "free",
               "info": "GitHub'ning bepul AI si. Bepul, kunlik xabar chegarasi bor."},
    "cloudflare": {"title": "☁️ Cloudflare AI", "key": "CF_API_TOKEN", "kind": "free",
                   "info": "Cloudflare'ning bepul AI si. Bepul, kunlik xabar chegarasi bor."},
}
# Bepul AI lardagi bir kunlik xabar chegarasi (bitta foydalanuvchi uchun, hamma bepul AI lar birga)
FREE_AI_DAILY = int(os.getenv("FREE_AI_DAILY", "20"))
PREMIUM_AI_DAILY = int(os.getenv("PREMIUM_AI_DAILY", "200"))
ai_usage: dict[tuple[int, str], int] = {}
# OpenAI formatidagi (chat/completions) AI lar manzili
AI_URLS = {
    "gpt": "https://api.openai.com/v1/chat/completions",
    "grok": "https://api.x.ai/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "cerebras": "https://api.cerebras.ai/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "github": "https://models.github.ai/inference/chat/completions",
}
AI_MODELS = {
    "claude": os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5").strip(),
    "gpt": os.getenv("OPENAI_MODEL", "gpt-5-mini").strip(),
    "grok": os.getenv("XAI_MODEL", "grok-4").strip(),
    "deepseek": os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip(),
    "mistral": os.getenv("MISTRAL_MODEL", "mistral-large-latest").strip(),
    "groq": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip(),
    "cerebras": os.getenv("CEREBRAS_MODEL", "gpt-oss-120b").strip(),
    "openrouter": os.getenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free").strip(),
    "github": os.getenv("GITHUB_MODEL", "openai/gpt-4.1-mini").strip(),
    "cloudflare": os.getenv("CLOUDFLARE_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast").strip(),
}
AI_MAX_TOKENS = 2000
user_ai: dict[int, str] = {}


def ai_available() -> list[str]:
    return [
        code
        for code, info in AI_PROVIDERS.items()
        if info["key"] is None
        or (code == "cloudflare" and all(cf_creds()))
        or (code != "cloudflare" and os.getenv(info["key"], "").strip())
    ]


def cf_creds() -> tuple[str, str]:
    """Cloudflare kalitlari: rasm yaratishdagi CF_* nomlari yoki CLOUDFLARE_* nomlari."""
    account = os.getenv("CF_ACCOUNT_ID", "").strip() or os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = os.getenv("CF_API_TOKEN", "").strip() or os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    return account, token


async def get_user_ai(user_id: int) -> str:
    if user_id not in user_ai:
        rows = await sql("SELECT ai FROM ai_prefs WHERE user_id = $1", user_id)
        user_ai[user_id] = rows[0][0] if rows else "gemini"
    code = user_ai[user_id]
    return code if code in ai_available() else "gemini"


async def set_user_ai(user_id: int, code: str) -> None:
    user_ai[user_id] = code
    await sql(
        "INSERT INTO ai_prefs (user_id, ai) VALUES ($1, $2) "
        "ON CONFLICT (user_id) DO UPDATE SET ai = excluded.ai",
        user_id,
        code,
    )


async def ask_other_ai(code: str, messages: list[dict]) -> str:
    """Claude, ChatGPT, Grok, DeepSeek, Mistral ga so'rov. messages: [{role, content(str)}], system alohida."""
    key = cf_creds()[1] if code == "cloudflare" else os.getenv(AI_PROVIDERS[code]["key"], "").strip()
    model = AI_MODELS[code]
    system = SYSTEM_PROMPT
    chat = [m for m in messages if m["role"] != "system"]
    timeout = aiohttp.ClientTimeout(total=90)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        if code == "claude":
            async with session.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": AI_MAX_TOKENS,
                    "system": system,
                    "messages": chat,
                },
            ) as resp:
                data = await resp.json()
                if resp.status != 200:
                    raise RuntimeError(f"{code} {resp.status}: {str(data)[:200]}")
                return "".join(
                    b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"
                ).strip()
        if code == "cloudflare":
            url = f"https://api.cloudflare.com/client/v4/accounts/{cf_creds()[0]}/ai/v1/chat/completions"
        else:
            url = AI_URLS[code]
        async with session.post(
            url,
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "messages": [{"role": "system", "content": system}] + chat},
        ) as resp:
            data = await resp.json()
            if resp.status != 200:
                raise RuntimeError(f"{code} {resp.status}: {str(data)[:200]}")
            return (data["choices"][0]["message"]["content"] or "").strip()


def today_key() -> str:
    return time.strftime("%Y-%m-%d")


async def ai_daily_limit(user_id: int) -> int:
    return PREMIUM_AI_DAILY if await is_premium(user_id) else FREE_AI_DAILY


def ai_used_today(user_id: int) -> int:
    return ai_usage.get((user_id, today_key()), 0)


async def ai_menu_markup(user_id: int) -> InlineKeyboardMarkup:
    current = await get_user_ai(user_id)
    rows = []
    for code in ai_available():
        mark = "✅ " if code == current else ""
        lock = " ⭐" if AI_PROVIDERS[code]["kind"] == "paid" else ""
        rows.append([InlineKeyboardButton(text=f"{mark}{AI_PROVIDERS[code]['title']}{lock}", callback_data=f"ai:{code}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show_ai_menu(message: Message, user_id: int) -> None:
    lines = [f"{AI_PROVIDERS[c]['title']} — {AI_PROVIDERS[c]['info']}" for c in ai_available()]
    limit = await ai_daily_limit(user_id)
    left = max(0, limit - ai_used_today(user_id))
    await message.answer(
        "🤖 Qaysi AI bilan suhbatlashasiz? Tanlang:\n\n" + "\n".join(lines) + "\n\n"
        "📏 LIMITLAR ODDIY TILDA:\n"
        "• ✨ Gemini — istagancha yozing.\n"
        f"• Qolgan bepul AI lar (⚡🧠🌐🐙☁️🟣) — bir kunda hammasi birga {FREE_AI_DAILY} ta xabar. "
        f"Premium bo'lsangiz {PREMIUM_AI_DAILY} ta.\n"
        "• ⭐ belgili AI lar — faqat Premium.\n"
        "• Kun tugagach (yarim tundan keyin) limit yangilanadi.\n"
        "• Limit tugasa, bot o'zi Gemini'ga o'tadi, javobsiz qolmaysiz.\n\n"
        f"Bugun sizda qoldi: {left} / {limit} ta xabar.\n"
        "ℹ️ Tanlangan AI faqat oddiy matnli suhbatda javob beradi. Rasm, fayl, video va qidiruvni Gemini bajaradi.",
        reply_markup=await ai_menu_markup(user_id),
    )


async def ask_ai(
    user_id: int,
    user_content: str | list[dict],
    history_label: str | None = None,
    save_history: bool = True,
) -> str:
    """Foydalanuvchi tanlagan AI ga yo'naltiradi; xato yoki limit bo'lsa Gemini'ga o'tadi."""
    note = ""
    chosen = "gemini"
    if save_history and isinstance(user_content, str):
        chosen = await get_user_ai(user_id)
    if chosen != "gemini":
        kind = AI_PROVIDERS[chosen]["kind"]
        title = AI_PROVIDERS[chosen]["title"]
        if kind == "paid" and not await is_premium(user_id):
            note = f"⭐ {title} faqat Premium uchun, shu savolga Gemini javob berdi.\n\n"
        elif ai_used_today(user_id) >= await ai_daily_limit(user_id):
            note = "📏 Bugungi limit tugadi, shu savolga Gemini javob berdi. Limit ertaga yangilanadi.\n\n"
        else:
            user_history = await load_history(user_id)
            try:
                answer = await ask_other_ai(
                    chosen, user_history + [{"role": "user", "content": user_content}]
                )
                if answer:
                    key = (user_id, today_key())
                    ai_usage[key] = ai_usage.get(key, 0) + 1
                    history[user_id] = (
                        user_history
                        + [
                            {"role": "user", "content": user_content},
                            {"role": "assistant", "content": answer},
                        ]
                    )[-MAX_HISTORY_MESSAGES:]
                    try:
                        await save_history_to_db(user_id)
                    except Exception:
                        logging.exception("Tarixni saqlashda xato")
                    return answer
            except Exception as error:
                logging.exception("%s ishlamadi, Gemini'ga o'tildi", chosen)
                if "429" in str(error):
                    note = f"⏳ {title} ning umumiy bepul limiti vaqtincha tugagan, Gemini javob berdi.\n\n"
    answer = await ask_gemini_chat(user_id, user_content, history_label, save_history)
    return note + answer if note else answer


@dp.message(Command("ai"))
async def cmd_ai(message: Message) -> None:
    if message.from_user:
        await show_ai_menu(message, message.from_user.id)


@dp.message(F.text == BTN_AI)
async def btn_ai(message: Message) -> None:
    await cmd_ai(message)


@dp.callback_query(F.data.startswith("ai:"))
async def choose_ai(callback: CallbackQuery) -> None:
    code = callback.data.split(":", 1)[1]
    user_id = callback.from_user.id
    await callback.answer()
    if code not in ai_available():
        return
    if AI_PROVIDERS[code]["kind"] == "paid" and not await is_premium(user_id):
        await callback.message.answer("⭐ Bu AI faqat Premium uchun. ✨ Gemini va bepul AI lar hammaga ochiq.")
        await show_premium(callback.message, user_id)
        return
    await set_user_ai(user_id, code)
    await callback.message.answer(f"{AI_PROVIDERS[code]['title']} tanlandi. Endi savolingizni yozing.")


@dp.message(Command("id"))
async def cmd_id(message: Message) -> None:
    if message.from_user:
        await message.answer(f"Sizning Telegram ID raqamingiz: {message.from_user.id}")


# ---------- RASM AI TANLASH ----------
FREE_IMG_DAILY = int(os.getenv("FREE_IMG_DAILY", "5"))
PREMIUM_IMG_DAILY = int(os.getenv("PREMIUM_IMG_DAILY", "30"))
img_usage: dict[tuple[int, str], int] = {}
user_img: dict[int, str] = {}
IMG_ENGINES = {
    "auto": ("🎲 Avto (eng yaxshisi)", "Bot o'zi eng mosini tanlaydi. Tavsiya qilinadi."),
    "gemini": ("✨ Gemini rasm", "Eng chiroyli va aniq rasm. Google'ning umumiy bepul limiti bor, ko'p odam chizsa vaqtincha to'xtashi mumkin."),
    "cloudflare": ("☁️ Cloudflare FLUX", "FLUX modeli, sifati yaxshi. Cloudflare bepul kuniga ~10 000 'neuron' beradi, bu taxminan bir necha o'nlab rasm (hamma foydalanuvchilar uchun umumiy)."),
    "pollinations": ("🌸 Pollinations", "Turli rasm modellari. Bepul, tezligi o'zgaruvchan."),
}


def img_engines_available() -> list[str]:
    result = ["auto", "gemini"]
    if all(cf_creds()):
        result.append("cloudflare")
    if os.getenv("POLLINATIONS_KEY", "").strip():
        result.append("pollinations")
    return result


def img_used_today(user_id: int) -> int:
    return img_usage.get((user_id, today_key()), 0)


async def img_daily_limit(user_id: int) -> int:
    return PREMIUM_IMG_DAILY if await is_premium(user_id) else FREE_IMG_DAILY


async def get_user_img(user_id: int) -> str:
    if user_id not in user_img:
        rows = await sql("SELECT engine FROM img_prefs WHERE user_id = $1", user_id)
        user_img[user_id] = rows[0][0] if rows else "auto"
    return user_img[user_id] if user_img[user_id] in img_engines_available() else "auto"


async def set_user_img(user_id: int, code: str) -> None:
    user_img[user_id] = code
    await sql(
        "INSERT INTO img_prefs (user_id, engine) VALUES ($1, $2) "
        "ON CONFLICT (user_id) DO UPDATE SET engine = excluded.engine",
        user_id,
        code,
    )


async def show_img_menu(message: Message, user_id: int) -> None:
    current = await get_user_img(user_id)
    rows = [
        [InlineKeyboardButton(text=("✅ " if code == current else "") + IMG_ENGINES[code][0], callback_data=f"img:{code}")]
        for code in img_engines_available()
    ]
    limit = await img_daily_limit(user_id)
    left = max(0, limit - img_used_today(user_id))
    lines = [f"{IMG_ENGINES[c][0]} — {IMG_ENGINES[c][1]}" for c in img_engines_available()]
    await message.answer(
        "🖼 Rasmni qaysi AI chizsin? Tanlang:\n\n" + "\n".join(lines) + "\n\n"
        "📏 LIMITLAR ODDIY TILDA:\n"
        f"• Bitta odam uchun bir kunda {FREE_IMG_DAILY} ta rasm. ⭐ Premium bo'lsangiz {PREMIUM_IMG_DAILY} ta.\n"
        "• Kun yarim tundan keyin yangilanadi.\n"
        "• Tanlangan AI ishlamasa, bot boshqasiga o'zi o'tadi.\n"
        "• Limit faqat rasm tayyor bo'lganda hisoblanadi.\n\n"
        f"Bugun sizda qoldi: {left} / {limit} ta rasm.\n"
        "Rasm chizish uchun 🎨 Rasm chizish tugmasini bosing.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@dp.message(Command("rasmai"))
async def cmd_imgai(message: Message) -> None:
    if message.from_user:
        await show_img_menu(message, message.from_user.id)


@dp.message(F.text == BTN_IMGAI)
async def btn_imgai(message: Message) -> None:
    await cmd_imgai(message)


@dp.callback_query(F.data.startswith("img:"))
async def choose_img(callback: CallbackQuery) -> None:
    await callback.answer()
    code = callback.data.split(":", 1)[1]
    if code not in img_engines_available():
        return
    await set_user_img(callback.from_user.id, code)
    await callback.message.answer(f"{IMG_ENGINES[code][0]} tanlandi. 🎨 Rasm chizish tugmasini bosing va tavsif yozing.")


@dp.message(Command("reset"))
async def cmd_reset(message: Message) -> None:
    if message.from_user:
        history[message.from_user.id] = []
        pending_mode.pop(message.from_user.id, None)
        tutor_mode.pop(message.from_user.id, None)
        await save_history_to_db(message.from_user.id)
    await message.answer("Suhbat xotirasi tozalandi.")


@dp.message(Command("app"))
async def cmd_app(message: Message) -> None:
    app_url = os.getenv("MINIAPP_URL", "").strip()
    if not app_url or "manus.space" in app_url.lower():
        base = (os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
        app_url = f"{base}/app" if base else ""
    if not app_url:
        await message.answer("Mini-ilova manzili (MINIAPP_URL yoki WEBHOOK_URL) hali sozlanmagan.")
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="✨ Sardor AI Mini-ilovasini ochish", web_app=WebAppInfo(url=app_url))]]
    )
    await message.answer("Mini-ilovada suhbat, AI model tanlash, Canva slaydlar va sozlamalar mavjud:", reply_markup=kb)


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
    available = ai_available()
    lines += ["", "🤖 Suhbat AI lari (ulangan / ulanmagan):"]
    for code, info in AI_PROVIDERS.items():
        if code in available:
            lines.append(f"✅ {info['title']} — ulangan")
        else:
            need = "CF_ACCOUNT_ID va CF_API_TOKEN" if code == "cloudflare" else info["key"]
            lines.append(f"➖ {info['title']} — ulanmagan (Render'da {need} kerak)")
    lines += ["", "🖼 Rasm AI lari:"]
    for code in IMG_ENGINES:
        if code in img_engines_available():
            lines.append(f"✅ {IMG_ENGINES[code][0]}")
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


# ---------- PREMIUM: TARIF, TO'LOV ----------
# kod: (nomi, kun, narx yulduzda, izoh)
PLANS = {
    "week": ("Haftalik", 7, 20, ""),
    "month": ("Oylik", 30, 50, " (37.5% tejaysiz)"),
    "year": ("Yillik", 365, 375, " (37.5% tejaysiz)"),
}
PREMIUM_VOICES = {
    "uzf": ("🇺🇿 Madina", "uz-UZ-MadinaNeural"),
    "uzm": ("🇺🇿 Sardor", "uz-UZ-SardorNeural"),
    "ruf": ("🇷🇺 Svetlana", "ru-RU-SvetlanaNeural"),
    "rum": ("🇷🇺 Dmitry", "ru-RU-DmitryNeural"),
    "enf": ("🇬🇧 Jenny", "en-US-JennyNeural"),
    "enm": ("🇬🇧 Guy", "en-US-GuyNeural"),
}
PREMIUM_PROMPTS = {
    "video": "🎞 Qaysi mavzuda video tayyorlay? Yozib yuboring.",
    "referat": "📝 Referat mavzusini yozib yuboring.",
    "multfilm": "🧸 Hikoya g'oyasini yozing. Masalan: bola metroda buvisiga joy beradi",
    "tadqiq": "🔬 Qaysi mavzuda chuqur tadqiq qilay? Yozib yuboring. Internetdan yangi ma'lumot topib, PDF va Word hisobot tayyorlayman.",
    "test": "🧠 Qaysi mavzuda test tuzay? Masalan: Ingliz tili Past Simple, yoki Amir Temur tarixi.",
    "cv": "📄 O'zingiz haqingizda yozing: ism, yosh, ta'lim, tajriba, ko'nikmalar, tillar, aloqa. Rezyume (PDF va Word) tuzib beraman.",
    "biznes": "💼 Biznes g'oyangizni yozing. Masalan: Toshkentda uyga ovqat yetkazadigan sog'lom ovqat xizmati.",
}


def admin_id() -> int:
    value = os.getenv("ADMIN_ID", "").strip()
    return int(value) if value.isdigit() else 0


def can_sell() -> bool:
    """Serverda doimiy baza bo'lmasa, pul olinmaydi: to'lov ma'lumoti o'chib ketadi."""
    return pg_pool is not None or not os.getenv("RENDER")


async def premium_until(user_id: int) -> int:
    rows = await sql("SELECT until_ts FROM premium WHERE user_id = $1", user_id)
    return rows[0][0] if rows else 0


async def is_premium(user_id: int) -> bool:
    return user_id == admin_id() or await premium_until(user_id) > time.time()


async def add_premium(user_id: int, seconds: int) -> None:
    now = int(time.time())
    await sql(
        "INSERT INTO premium (user_id, until_ts) VALUES ($1, $2) "
        "ON CONFLICT (user_id) DO UPDATE SET until_ts = "
        "CASE WHEN premium.until_ts > $3 THEN premium.until_ts + $4 ELSE excluded.until_ts END",
        user_id,
        now + seconds,
        now,
        seconds,
    )


async def show_premium(message: Message, user_id: int) -> None:
    if await is_premium(user_id):
        until = await premium_until(user_id)
        date = time.strftime("%d.%m.%Y", time.localtime(until)) if until else "cheksiz (admin)"
        status = f"✅ Premium faol: {date}"
        if eleven_enabled():
            left = "cheksiz (admin)" if user_id == admin_id() else f"{await eleven_balance(user_id)} belgi"
            status += f"\n✨ ElevenLabs ovozi qoldig'i: {left}"
    else:
        status = "Premium hali yoqilmagan."
    buttons = [
        [InlineKeyboardButton(text=f"{name} — {stars} ⭐{note}", callback_data=f"buy:{code}")]
        for code, (name, _, stars, note) in PLANS.items()
    ]
    buttons.append(
        [
            InlineKeyboardButton(text="🎞 Video yaratish", callback_data="prem:video"),
            InlineKeyboardButton(text="🎙 Ovozlashtirish", callback_data="prem:ovoz"),
        ]
    )
    buttons.append(
        [
            InlineKeyboardButton(text="🧸 Animatsion hikoya", callback_data="prem:multfilm"),
            InlineKeyboardButton(text="📝 Referat", callback_data="prem:referat"),
        ]
    )
    buttons.append(
        [
            InlineKeyboardButton(text="🔬 Chuqur tadqiq", callback_data="prem:tadqiq"),
            InlineKeyboardButton(text="🧠 Test tuzish", callback_data="prem:test"),
        ]
    )
    buttons.append(
        [
            InlineKeyboardButton(text="🗣 Til ustozi", callback_data="prem:ustoz"),
            InlineKeyboardButton(text="📄 CV / Rezyume", callback_data="prem:cv"),
        ]
    )
    buttons.append([InlineKeyboardButton(text="💼 Biznes-reja", callback_data="prem:biznes")])
    await message.answer(
        "⭐ PREMIUM\n\n"
        "• 🎞 Mavzu bo'yicha ovozli video yaratish\n"
        "• 🧸 G'oyangizdan animatsion uslubdagi qisqa hikoya\n"
        "• 🎙 Matnni 6 xil ovozda ovozlashtirish" + (" (+ ✨ ElevenLabs)" if eleven_enabled() else "") + "\n"
        "• 📝 Tayyor referat (PDF va Word)\n"
        "• 🔬 Chuqur tadqiq: internetdan yangi ma'lumot bilan hisobot (PDF, Word)\n"
        "• 🧠 Istalgan mavzuda 10 ta savollik test (Telegram viktorina)\n"
        "• 🗣 Til ustozi: xatolaringizni tuzatib, suhbatlashadi (EN, RU, DE, TR)\n"
        "• 📄 CV / Rezyume (PDF va Word)\n"
        "• 💼 Biznes-reja (PDF va Word)\n"
        "• 🤖 Claude, ChatGPT, Grok va boshqa AI lar bilan suhbat\n\n"
        "Qolgan hamma imkoniyatlar bepul va cheksiz.\n\n"
        f"{status}\nShartlar: /terms   To'lov bo'yicha yordam: /paysupport",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


async def start_premium_feature(message: Message, user_id: int, feature: str) -> None:
    pending_mode.pop(user_id, None)
    if not await is_premium(user_id):
        await show_premium(message, user_id)
        return
    if feature == "ovoz":
        rows = [
            [InlineKeyboardButton(text=title, callback_data=f"voice:{code}")]
            for code, (title, _) in PREMIUM_VOICES.items()
        ]
        if eleven_enabled():
            rows += [
                [InlineKeyboardButton(text=f"✨ {name} (ElevenLabs)", callback_data=f"voice:el{i}")]
                for i, (name, _) in enumerate(eleven_voices())
            ]
        await message.answer("🎙 Ovozni tanlang:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        return
    if feature == "ustoz":
        rows = [[InlineKeyboardButton(text=title, callback_data=f"tutor:{code}")] for code, (title, _) in TUTOR_LANGS.items()]
        await message.answer("🗣 Qaysi til ustozi kerak?", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        return
    pending_mode[user_id] = f"prem:{feature}"
    await message.answer(PREMIUM_PROMPTS[feature])


# ---------- PREMIUM: ELEVENLABS OVOZLARI ----------
# Kalit Render'da ELEVENLABS_API_KEY nomi bilan saqlanadi. Kalit bo'lmasa, bu qism o'chiq turadi.
ELEVEN_MODEL = os.getenv("ELEVENLABS_MODEL", "eleven_v4_turbo").strip()  # 1000 belgi ~ $0.04
ELEVEN_MAX_CHARS = 4000
# Tarif sotib olinganda beriladigan belgilar soni (kun: belgi). Xarajat: 1000 belgi ~ $0.04
ELEVEN_GRANT = {7: 1500, 30: 5000, 365: 50000}
# Standart ovozlar ElevenLabs'ning tayyor (premade) ovozlari, bepul akkauntda ham ishlaydi.
# O'zgartirish uchun Render'da ELEVENLABS_VOICES="Nom:voice_id,Nom2:voice_id2" yozing.
ELEVEN_DEFAULT_VOICES = "Sarah:EXAVITQu4vr4xnSDxMaL,George:JBFqnCBsd6RMkjVDRZzb,Rachel:21m00Tcm4TlvDq8ikWAM,Adam:pNInz6obpgDQGcFmaJgB"


def eleven_enabled() -> bool:
    return bool(os.getenv("ELEVENLABS_API_KEY", "").strip())


def eleven_voices() -> list[tuple[str, str]]:
    voices = []
    for item in (os.getenv("ELEVENLABS_VOICES") or ELEVEN_DEFAULT_VOICES).split(","):
        name, _, voice_id = item.partition(":")
        if re.fullmatch(r"[A-Za-z0-9]{10,40}", voice_id.strip()):
            voices.append((name.strip()[:20] or "Ovoz", voice_id.strip()))
    return voices[:6]


async def eleven_balance(user_id: int) -> int:
    rows = await sql("SELECT chars FROM eleven WHERE user_id = $1", user_id)
    return rows[0][0] if rows else 0


async def add_eleven(user_id: int, chars: int) -> None:
    await sql(
        "INSERT INTO eleven (user_id, chars) VALUES ($1, $2) "
        "ON CONFLICT (user_id) DO UPDATE SET chars = eleven.chars + excluded.chars",
        user_id,
        chars,
    )


async def spend_eleven(user_id: int, chars: int) -> bool:
    """Belgilarni hisobdan yechadi. Yetmasa False qaytaradi (admin uchun cheklov yo'q)."""
    if user_id == admin_id():
        return True
    rows = await sql(
        "UPDATE eleven SET chars = chars - $1 WHERE user_id = $2 AND chars >= $1 RETURNING chars",
        chars,
        user_id,
    )
    return bool(rows)


async def eleven_speak(text: str, voice_id: str) -> bytes:
    timeout = aiohttp.ClientTimeout(total=90)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            params={"output_format": "mp3_44100_128"},
            headers={"xi-api-key": os.getenv("ELEVENLABS_API_KEY", "").strip()},
            json={"text": text, "model_id": ELEVEN_MODEL},
        ) as response:
            if response.status != 200:
                raise RuntimeError(f"ElevenLabs {response.status}: {(await response.text())[:200]}")
            return await response.read()


async def eleven_or_none(user_id: int, text: str, voice_id: str) -> bytes | None:
    """ElevenLabs ovozi. Kalit yo'q, belgi yetmaydi yoki xato bo'lsa None (hisob qaytariladi)."""
    if not eleven_enabled() or not await spend_eleven(user_id, len(text)):
        return None
    try:
        return await eleven_speak(text, voice_id)
    except Exception:
        logging.exception("ElevenLabs xatosi")
        if user_id != admin_id():
            await add_eleven(user_id, len(text))
        return None


# ---------- PREMIUM: OVOZLASHTIRISH ----------
async def speak(text: str, voice: str, **style: str) -> bytes:
    audio = bytearray()
    async for chunk in edge_tts.Communicate(text, voice, **style).stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
    if not audio:
        raise RuntimeError("ovoz yaratilmadi")
    return bytes(audio)


async def make_voiceover(message: Message, code: str) -> None:
    await message.answer("🎙 Ovozlashtirilyapti...")
    try:
        audio = await asyncio.wait_for(speak(message.text[:4000], PREMIUM_VOICES[code][1]), 90)
    except Exception:
        logging.exception("Ovozlashtirish xatosi")
        await message.answer("Ovozlashtirib bo'lmadi. Matn tili ovozga mosligini tekshiring.")
        return
    await message.answer_audio(BufferedInputFile(audio, filename="ovoz.mp3"))


async def make_eleven_voiceover(message: Message, index: int) -> None:
    voices = eleven_voices()
    user_id = message.from_user.id
    if not eleven_enabled() or index >= len(voices):
        await message.answer("Bu ovoz hozir mavjud emas. /ovozlashtir orqali boshqasini tanlang.")
        return
    text = message.text[:ELEVEN_MAX_CHARS]
    if user_id != admin_id() and await eleven_balance(user_id) < len(text):
        await message.answer(
            f"✨ Belgilar yetmaydi: matn {len(text)} belgi, qoldiq {await eleven_balance(user_id)}.\n"
            "Qisqaroq matn yuboring yoki oddiy premium ovozlardan birini tanlang (/ovozlashtir)."
        )
        return
    await message.answer("🎙 Ovozlashtirilyapti...")
    audio = await eleven_or_none(user_id, text, voices[index][1])
    if not audio:
        await message.answer("ElevenLabs ovozi hozir ishlamadi, belgilaringiz qaytarildi. Keyinroq urinib ko'ring.")
        return
    await message.answer_audio(BufferedInputFile(audio, filename="ovoz.mp3"))
    left = "cheksiz" if user_id == admin_id() else await eleven_balance(user_id)
    await message.answer(f"✨ Qoldiq: {left} belgi")


# ---------- PREMIUM: VIDEO YARATISH ----------
video_lock = asyncio.Semaphore(1)  # bepul serverda bir vaqtda bitta video
VIDEO_PROMPT = """Quyidagi mavzuda qisqa video ssenariysi yoz, 4 ta sahna.
Har bir sahna aynan shu ko'rinishda bo'lsin, boshqa hech narsa yozma:
# Sahna sarlavhasi
RASM: sahna uchun inglizcha qisqa rasm tavsifi (rasmda yozuv bo'lmasin)
MATN: diktor o'qiydigan 2 ta qisqa gap (foydalanuvchi tilida)

Mavzu: """


def parse_scenes(script: str) -> list[tuple[str, str, str]]:
    found = re.findall(
        r"^#+\s*(.+?)\s*\n\s*RASM:\s*(.+?)\s*\n\s*MATN:\s*(.+?)\s*(?=\n\s*#|\Z)",
        script.replace("**", ""),
        re.MULTILINE | re.DOTALL,
    )
    return found[:5]


def draw_frame(title: str, text: str, image: bytes | None) -> bytes:
    """Sahna kadri: rasm (yoki to'q ko'k fon) va pastda matn."""
    with pymupdf.open() as document:
        page = document.new_page(width=1280, height=720)
        page.draw_rect(page.rect, color=None, fill=(0.03, 0.1, 0.24))
        if image:
            try:
                page.insert_image(page.rect, stream=image, keep_proportion=False)
            except Exception:
                logging.warning("Rasmni kadrga qo'yib bo'lmadi")
        band = pymupdf.Rect(0, 440, 1280, 720)
        page.draw_rect(band, color=None, fill=(0.02, 0.06, 0.16), fill_opacity=0.85)
        page.insert_htmlbox(
            band + (50, 20, -50, -20),
            f"<h2>{html.escape(title)}</h2><p>{html.escape(text)}</p>",
            css="* {font-family: sans-serif; color: #ffffff; text-align: center;} "
            "h2 {font-size: 42px; color: #00d4ff; margin: 0;} p {font-size: 30px;}",
        )
        return page.get_pixmap().tobytes("png")


async def run_ffmpeg(*args: str) -> None:
    process = await asyncio.create_subprocess_exec(
        imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", *args,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, errors = await asyncio.wait_for(process.communicate(), 180)
    finally:
        if process.returncode is None:
            process.kill()
    if process.returncode != 0:
        raise RuntimeError(errors.decode(errors="replace")[-500:])


async def build_video(scenes: list[tuple[str, str, str]]) -> bytes:
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        parts = []
        for index, (title, picture, text) in enumerate(scenes):
            try:
                image = (await asyncio.wait_for(generate_ai_image(picture), 60))[0]
            except Exception:
                image = None  # rasm chiqmasa, oddiy fon
            frame, sound, part = (work / f"{index}.{ext}" for ext in ("png", "mp3", "mp4"))
            frame.write_bytes(draw_frame(title, text, image))
            voice = VOICES[guess_language(text)]
            sound.write_bytes(await asyncio.wait_for(speak(text, voice), 60))
            await run_ffmpeg(
                "-loop", "1", "-framerate", "10", "-i", str(frame), "-i", str(sound),
                "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage",
                "-threads", "1", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100",
                "-ac", "2", "-shortest", str(part),
            )
            parts.append(part)
        listing = work / "list.txt"
        listing.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
        result = work / "video.mp4"
        await run_ffmpeg("-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(result))
        return result.read_bytes()


async def make_video(message: Message, topic: str) -> None:
    if video_lock.locked():
        await message.answer("Hozir boshqa video tayyorlanyapti. Birozdan keyin qayta urinib ko'ring.")
        return
    async with video_lock:
        await message.answer("🎞 Video tayyorlanyapti, 2-4 daqiqa ketishi mumkin...")
        try:
            script = await ask_ai(message.from_user.id, VIDEO_PROMPT + topic, save_history=False)
            scenes = parse_scenes(script)
            if not scenes:
                await message.answer("Ssenariy tuzib bo'lmadi, qayta urinib ko'ring.")
                return
            video = await build_video(scenes)
            await message.answer_video(BufferedInputFile(video, filename="video.mp4"), caption=topic[:900])
        except Exception:
            logging.exception("Video yaratishda xato")
            await message.answer("Video yaratib bo'lmadi. Keyinroq qayta urinib ko'ring.")


# ---------- PREMIUM: ANIMATSIYA (kod bilan chiziladi) ----------
CARTOON_PROMPT = """Quyidagi g'oyadan iliq, mehribon qisqa multfilm ssenariysi tuz: 5 ta sahna.
Tuzilishi: 1) keng plan, qahramon yolg'iz yoki kutmoqda; 2) kutilmagan narsa paydo bo'ladi;
3) harakat (yugurish, yordam); 4) yaqin planda hissiy lahza (quchoqlash yoki sovg'a);
5) keng planda iliq yakun. FAQAT JSON qaytar:
{"scenes": [{"bg": "autumn", "shot": "wide", "crowd": true, "shout": "",
  "speaker": "girl", "text": "Bugun ham kech bo'ldi...",
  "actors": [{"kind": "girl", "from": 65, "to": 65, "action": "stand", "item": "none"}]}]}
bg: autumn, spring, winter, night, room
shot: wide, medium, close
crowd: orqada odamlar yursinmi (true/false)
shout: ekranda chiqadigan qisqa tovush, masalan "Vov!" (yo'q bo'lsa bo'sh)
speaker: gapirayotgan qahramonning kind'i yoki narrator
kind: boy, girl, man, woman, grandma, grandpa, cat, dog
from, to: joyi, -15 dan 115 gacha (0 chap chet, 100 o'ng chet); farq qilsa yurib keladi
action: stand, wave, jump, happy, sad, run, hug (uy hayvonini quchoqlaydi), give
item: none, ball, flower, book, bag, gift, umbrella, balloon
Har sahnada 1-3 qahramon, qahramonlar hamma sahnada bir xil kind bilan. hug uchun bitta odam va
bitta hayvon bo'lsin. text: foydalanuvchi tilida bitta qisqa gap.

G'oya: """

# kind: (bo'y, palto, soch, shim)
PEOPLE = {
    "boy": (0.8, "#3f7fbf", "#4a2c1d", "#2f3f66"),
    "girl": (0.86, "#b98a55", "#5b2f25", "#4a3450"),
    "man": (1.0, "#46607a", "#2a1a12", "#2f3644"),
    "woman": (0.96, "#a8485a", "#3b2016", "#33304a"),
    "grandma": (0.88, "#8a6fb3", "#d8d4d0", "#54466b"),
    "grandpa": (0.93, "#6f8450", "#cbc7c2", "#45433f"),
}
PETS = {"cat": ("#f0a04b", "#ffe3c2"), "dog": ("#d9a86c", "#fbecd2")}
# fon: (osmon tepasi, ufq, yer, daraxt ranglari, uchadigan zarralar)
BACKGROUNDS = {
    "autumn": ("#8fa6c8", "#ffe2a6", "#e8c49a", ("#e0762f", "#eaa23a", "#c4512f"), "leaf"),
    "spring": ("#8fc8f0", "#fff0d6", "#cbd9a0", ("#f2a7c0", "#f7c4d4", "#8cc474"), "petal"),
    "winter": ("#8294b8", "#e8eef8", "#e6ecf4", ("#c9d8e8", "#e4eef8", "#aebfd6"), "snow"),
    "night": ("#0f1740", "#4a4f86", "#4d5470", ("#2e4a55", "#38586a", "#243a48"), "star"),
    "room": ("#f3d9b4", "#f8e6c8", "#b9855c", (), "none"),
}
ACTIONS = {"stand", "wave", "jump", "happy", "sad", "run", "hug", "give"}
ITEMS = {"none", "ball", "flower", "book", "bag", "gift", "umbrella", "balloon"}
SHOTS = {"wide": (1.12, 1.2), "medium": (1.32, 1.42), "close": (1.68, 1.8)}
# ovoz balandligi va tezligi: kim gapirayotganiga qarab
VOICE_STYLE = {
    "girl": ("f", "+22Hz", "+0%"), "boy": ("m", "+30Hz", "+0%"), "woman": ("f", "+0Hz", "+0%"),
    "man": ("m", "+0Hz", "+0%"), "grandma": ("f", "-8Hz", "-12%"), "grandpa": ("m", "-18Hz", "-12%"),
}
SPEAKERS = {
    "uz": {"f": "uz-UZ-MadinaNeural", "m": "uz-UZ-SardorNeural"},
    "ru": {"f": "ru-RU-SvetlanaNeural", "m": "ru-RU-DmitryNeural"},
    "en": {"f": "en-US-JennyNeural", "m": "en-US-GuyNeural"},
}
WORLD_W, WORLD_H, GROUND = 1600, 900, 770
OUT_W, OUT_H, FPS = 1280, 720, 15
INK, SKIN = "#4a2a20", "#f6c9a4"


def parse_story(answer: str) -> list[dict]:
    """AI yozgan JSON'ni tekshiradi: noma'lum qiymatlar o'rniga oddiylari qo'yiladi."""
    try:
        scenes = json.loads(answer[answer.index("{") : answer.rindex("}") + 1])["scenes"]
    except (ValueError, KeyError, TypeError):
        return []

    def pick(value, allowed, default):
        return value if isinstance(value, str) and value in allowed else default

    def position(value, default):
        return max(-15, min(115, value)) if isinstance(value, (int, float)) else default

    result = []
    for scene in scenes[:6] if isinstance(scenes, list) else []:
        if not isinstance(scene, dict) or not str(scene.get("text", "")).strip():
            continue
        actors = []
        raw = scene.get("actors")
        for index, actor in enumerate(raw[:3] if isinstance(raw, list) else []):
            if isinstance(actor, dict):
                end = position(actor.get("to"), 35 + index * 25)
                actors.append({
                    "kind": pick(actor.get("kind"), PEOPLE.keys() | PETS.keys(), "girl"),
                    "from": position(actor.get("from"), end),
                    "to": end,
                    "action": pick(actor.get("action"), ACTIONS, "stand"),
                    "item": pick(actor.get("item"), ITEMS, "none"),
                })
        result.append({
            "bg": pick(scene.get("bg"), BACKGROUNDS, "autumn"),
            "shot": pick(scene.get("shot"), SHOTS, "wide"),
            "crowd": scene.get("crowd") is True,
            "shout": str(scene.get("shout") or "")[:14],
            "speaker": pick(scene.get("speaker"), VOICE_STYLE, "narrator"),
            "text": str(scene["text"]).strip()[:160],
            "actors": actors,
        })
    return result


def ellipse(d, x, y, rx, ry, fill, outline=None, width=4):
    d.ellipse([x - rx, y - ry, x + rx, y + ry], fill=fill, outline=outline, width=width)


def limb(d, points, color, width):
    """Konturli qo'l yoki oyoq."""
    for fill, w in ((INK, width + 8), (color, width)):
        d.line(points, fill=fill, width=int(w), joint="curve")
        for x, y in (points[0], points[-1]):
            ellipse(d, x, y, w / 2, w / 2, fill)


def draw_background(name: str) -> Image.Image:
    top, horizon, floor, trees, _ = BACKGROUNDS[name]
    rnd = random.Random(name)
    column = Image.new("RGB", (1, 2))
    column.putpixel((0, 0), ImageColor.getrgb(top))
    column.putpixel((0, 1), ImageColor.getrgb(horizon))
    image = column.resize((WORLD_W, WORLD_H), Image.Resampling.BILINEAR)
    d = ImageDraw.Draw(image)
    if name == "room":
        d.rectangle([180, 130, 640, 470], fill="#fff6e6", outline="#a87850", width=16)
        d.rectangle([210, 160, 610, 440], fill="#a9dcff")
        d.line([410, 160, 410, 440], fill="#fff6e6", width=14)
        d.rounded_rectangle([1060, 470, 1500, 700], 70, fill="#d5705f", outline=INK, width=5)
        d.rectangle([0, 660, WORLD_W, WORLD_H], fill=floor)
        for x in range(0, WORLD_W, 180):
            d.line([x, 660, x - 120, WORLD_H], fill="#a2714c", width=4)
        return image
    # uzoqdagi shahar va quyosh (oy), keyin xiralashtiriladi
    sun = "#fdf6d0" if name == "night" else "#fff3c4"
    ellipse(d, 560, 250, 90, 90, sun)
    x = -30
    while x < WORLD_W:
        w, h = rnd.randint(90, 170), rnd.randint(170, 430)
        shade = "#2c3566" if name == "night" else rnd.choice(("#93a3bd", "#a9b4c6", "#8797b4"))
        d.rectangle([x, 620 - h, x + w, 620], fill=shade)
        for wx in range(x + 16, x + w - 24, 34):
            for wy in range(640 - h, 590, 46):
                if rnd.random() < 0.55:
                    d.rectangle([wx, wy, wx + 14, wy + 22], fill="#ffe9b0")
        x += w + rnd.randint(6, 30)
    image = image.filter(ImageFilter.GaussianBlur(3))
    d = ImageDraw.Draw(image)
    for tx in (80, 330, 1270, 1520):  # daraxtlar
        limb(d, [(tx, 660), (tx + rnd.randint(-8, 8), 400)], "#8a5436", 24)
        for _ in range(26):
            r = rnd.randint(45, 85)
            ellipse(d, tx + rnd.randint(-150, 150), 320 + rnd.randint(-110, 90), r, r * 0.85, rnd.choice(trees))
    for lx in (230, 800, 1400):  # chiroqlar
        d.line([lx, 660, lx, 400], fill="#4b4a58", width=10)
        ellipse(d, lx, 390, 24, 30, "#ffe7a0", "#4b4a58", 6)
    d.rectangle([0, 620, WORLD_W, WORLD_H], fill=floor)
    d.rectangle([0, 620, WORLD_W, 645], fill="#c9a882" if name == "autumn" else "#b7bcc6")
    d.rectangle([0, 850, WORLD_W, WORLD_H], fill="#8d8f9c")
    for _ in range(260 if name != "night" else 40):  # yerdagi barglar
        px, py = rnd.randint(0, WORLD_W), rnd.randint(655, 880)
        ellipse(d, px, py, rnd.randint(5, 11), rnd.randint(3, 6), rnd.choice(trees))
    return image


def light_overlay(name: str) -> Image.Image:
    """Iliq nur, quyosh nurlari va chetlardagi soya (bir marta tayyorlanadi)."""
    warm = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    d = ImageDraw.Draw(warm)
    if name != "night":
        for end in range(-300, 1500, 230):
            d.polygon([(450, 180), (end, 720), (end + 90, 720)], fill=(255, 226, 150, 34))
        ellipse(d, 450, 190, 230, 200, (255, 220, 140, 55))
    warm = warm.filter(ImageFilter.GaussianBlur(28))
    edge = Image.new("L", (OUT_W, OUT_H), 85)
    ImageDraw.Draw(edge).ellipse([-120, -110, OUT_W + 120, OUT_H + 110], fill=0)
    shade = Image.new("RGBA", (OUT_W, OUT_H), (30, 18, 40, 0))
    shade.putalpha(edge.filter(ImageFilter.GaussianBlur(70)))
    return Image.alpha_composite(warm, shade)


def draw_crowd(d, clock: float) -> None:
    """Orqada o'tib ketayotgan odamlar soyasi."""
    for i in range(9):
        direction = 1 if i % 2 else -1
        x = (i * 211 + direction * clock * (70 + i * 9)) % 1900 - 150
        s = 0.8 + (i % 3) * 0.08
        step = math.sin(clock * 6 + i) * 24 * s
        color = ("#4a5272", "#5a5f78", "#3d4668")[i % 3]
        for side in (-1, 1):
            d.line([(x, 590), (x + step * side, 668)], fill=color, width=int(20 * s))
        d.rounded_rectangle([x - 32 * s, 650 - 200 * s, x + 32 * s, 600], 24, fill=color)
        ellipse(d, x, 650 - 228 * s, 28 * s, 30 * s, color)


def draw_item(d: ImageDraw.ImageDraw, item: str, x: float, y: float) -> None:
    k = 1.7
    x, y = x / k, y / k
    def circle(cx, cy, r, color):
        d.ellipse([(cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k], fill=color)

    def poly(color, *points):
        d.polygon([(px * k, py * k) for px, py in points], fill=color)

    def line(x1, y1, x2, y2, color, width):
        d.line([x1 * k, y1 * k, x2 * k, y2 * k], fill=color, width=int(width * k))

    if item == "ball":
        circle(x, y, 18, "#ff5a5f")
        circle(x - 6, y - 6, 5, "#ffffff")
    elif item == "flower":
        line(x, y, x, y + 30, "#3f8f3f", 4)
        for i in range(6):
            circle(x + 11 * math.cos(i), y + 11 * math.sin(i), 8, "#ff77b7")
        circle(x, y, 7, "#ffd84d")
    elif item == "book":
        poly("#3d6fd1", (x - 22, y - 14), (x + 22, y - 14), (x + 22, y + 16), (x - 22, y + 16))
        line(x, y - 14, x, y + 16, "#ffffff", 3)
    elif item == "bag":
        line(x - 10, y - 4, x, y - 20, "#5a3a22", 4)
        line(x + 10, y - 4, x, y - 20, "#5a3a22", 4)
        poly("#b5793f", (x - 18, y - 6), (x + 18, y - 6), (x + 23, y + 26), (x - 23, y + 26))
    elif item == "gift":
        poly("#e8543f", (x - 20, y - 16), (x + 20, y - 16), (x + 20, y + 20), (x - 20, y + 20))
        line(x, y - 16, x, y + 20, "#ffd84d", 6)
        line(x - 20, y, x + 20, y, "#ffd84d", 6)
    elif item == "umbrella":
        line(x, y, x, y - 165, "#4a4a4a", 4)
        d.pieslice([(x - 70) * k, (y - 205) * k, (x + 70) * k, (y - 115) * k], 180, 360, fill="#ffb703")
    elif item == "balloon":
        line(x, y, x + 10, y - 80, "#666666", 2)
        circle(x + 10, y - 108, 30, "#8e5bd6")


def draw_person(d, actor, x, pose, hand_target=None):
    """Odamni chizadi. Qaytaradi: (qo'l nuqtasi, quchoq uchun old qo'llarni chizuvchi funksiya)."""
    scale, coat, hair, pants = PEOPLE[actor["kind"]]
    action, facing, clock = pose["action"], pose["facing"], pose["clock"]
    walking, female = pose["walking"], actor["kind"] in ("girl", "woman", "grandma")
    speed = 13 if action == "run" else 8
    step = math.sin(clock * speed) * (60 if action == "run" else 38) if walking else 0
    lift = abs(math.sin(clock * 6)) * 55 if action == "jump" and not walking else 0
    bob = abs(math.sin(clock * speed)) * 10 if walking else math.sin(clock * 2.4) * 3
    lean = -10 if action == "hug" and pose["t"] > 0.35 else 0

    def at(dx, dy):
        return x + dx * scale * facing, GROUND - lift - (dy + (bob if dy > 100 else 0)) * scale

    def circle(dx, dy, r, fill, outline=None):
        ellipse(d, *at(dx, dy), r * scale, r * scale, fill, outline)

    ellipse(d, x, GROUND + 6, 90 * scale, 18 * scale, "#8a6a60")
    for side in (-1, 1):
        foot = (side * 30 + step * side, 14 + max(0, step * side) * 0.3)
        limb(d, [at(side * 22, 130), at(*foot)], pants, 34 * scale)
        ellipse(d, *at(foot[0] + 10, foot[1] - 4), 30 * scale, 17 * scale, "#4a2f28", INK)
    head_y = 385 + lean
    if female and actor["kind"] != "grandma":  # uzun soch orqada
        sway = math.sin(clock * 2 + x) * 6
        d.polygon([at(-80, head_y + 30), at(80, head_y + 30), at(98 + sway, 175), at(30, 210), at(-30, 210), at(-98 + sway, 175)], fill=hair, outline=INK)
    wrist = (-78 - step * 0.5, 165)
    limb(d, [at(-50, 285), at(-78, 225), at(*wrist)], coat, 32 * scale)
    circle(*wrist, 19, SKIN, INK)
    d.polygon([at(-55, 305), at(55, 305), at(84, 105), at(-84, 105)], fill=coat, outline=INK, width=5)
    for dy in (235, 195, 155):
        circle(20, dy, 8, "#5a3a28")
    d.line([at(0, 260), at(0, 108)], fill=INK, width=3)
    # sharf
    d.rounded_rectangle([x - 52 * scale, at(0, 325)[1], x + 52 * scale, at(0, 280)[1]], 18, fill="#c9452f", outline=INK, width=4)
    d.polygon([at(2, 290), at(40, 290), at(46, 175), at(8, 175)], fill="#c9452f", outline=INK)
    for dy in (262, 232, 202):
        d.line([at(6, dy), at(43, dy)], fill="#fff0da", width=int(11 * scale))
    # bosh
    circle(0, head_y, 95, hair, INK)
    circle(-70, head_y - 12, 17, SKIN, INK)
    ellipse(d, *at(8, head_y - 14), 80 * scale, 76 * scale, SKIN, INK)
    d.chord([*(v - 86 * scale for v in at(4, head_y + 8)), *(v + 86 * scale for v in at(4, head_y + 8))], 195, 345, fill=hair)
    if actor["kind"] == "grandma":
        circle(-50, head_y + 82, 36, hair, INK)
    closed = action in ("hug", "happy") and pose["t"] > 0.45 or (clock * 0.9 + x / 200) % 3 < 0.12
    for ex in (-18, 45):
        cx, cy = at(ex, head_y - 14)
        if closed:
            d.arc([cx - 17 * scale, cy - 8 * scale, cx + 17 * scale, cy + 18 * scale], 200, 340, fill=INK, width=6)
        else:
            ellipse(d, cx, cy, 15 * scale, 19 * scale, INK)
            ellipse(d, cx, cy + 6 * scale, 10 * scale, 9 * scale, "#8a4b2f")
            ellipse(d, cx + 5 * scale, cy - 7 * scale, 6 * scale, 6 * scale, "#ffffff")
            ellipse(d, cx - 5 * scale, cy + 7 * scale, 3 * scale, 3 * scale, "#ffffff")
        brow = 8 if action == "sad" else 0
        d.line([(cx - 16 * scale, cy - (30 - brow * (ex > 0)) * scale), (cx + 16 * scale, cy - (30 - brow * (ex < 0)) * scale)], fill=hair if actor["kind"][:5] != "grand" else "#9a948e", width=5)
        if actor["kind"] in ("girl", "grandma", "grandpa"):
            ellipse(d, cx, cy, 29 * scale, 29 * scale, None, "#5a3a30", 5)
    if actor["kind"] in ("girl", "grandma", "grandpa"):
        d.line([at(2, head_y - 12), at(25, head_y - 12)], fill="#5a3a30", width=5)
    for ex in (-38, 66):
        ellipse(d, *at(ex, head_y - 44), 16 * scale, 9 * scale, "#f59c8c")
    mx, my = at(17, head_y - 52)
    talk = pose["mouth"]
    if talk > 0.08:
        ellipse(d, mx, my + 4, 15 * scale, (5 + 17 * talk) * scale, "#8a2f2c", INK, 3)
    elif action == "sad":
        d.arc([mx - 18, my, mx + 18, my + 24], 200, 340, fill=INK, width=6)
    else:
        d.chord([mx - 20 * scale, my - 18 * scale, mx + 20 * scale, my + 14 * scale], 10, 170, fill="#a83c35", outline=INK, width=3)
    # old qo'l
    elbow, hand = (84, 228), (90 + step * -0.5, 165)
    if action == "wave":
        elbow, hand = (105, 280), (130 + math.sin(clock * 9) * 26, 375)
    elif action in ("jump", "happy"):
        elbow, hand = (105, 290), (120, 385)
    elif action == "give" or actor["item"] != "none":
        elbow, hand = (88, 215), (125, 220)
    if action == "hug":
        k = min(1.0, max(0.0, (pose["t"] - 0.2) * 3))
        elbow, hand = (90 + 25 * k, 225 - 45 * k), (95 + 40 * k, 170 + 35 * k)

        def arms():
            limb(d, [at(50, 285), at(*elbow), at(*hand)], coat, 36 * scale)
            circle(*hand, 21, SKIN, INK)
            limb(d, [at(-45, 280), at(-20, 170 + 20 * (1 - k)), at(40 * k - 20, 150)], coat, 34 * scale)
            circle(40 * k - 20, 150, 21, SKIN, INK)

        return at(*hand), arms
    limb(d, [at(50, 285), at(*elbow), at(*hand)], coat, 32 * scale)
    circle(*hand, 19, SKIN, INK)
    return at(*hand), None


def draw_pet(d, actor, x, pose, held=None):
    """It yoki mushuk. held berilsa, hayvon quchoqda turgan holatda chiziladi."""
    fur, light = PETS[actor["kind"]]
    clock, facing = pose["clock"], pose["facing"]
    walking = pose["walking"] and held is None
    lift = abs(math.sin(clock * 11)) * 26 if walking else 0
    if pose["action"] in ("jump", "happy") and held is None and not walking:
        lift = abs(math.sin(clock * 6)) * 45

    def at(dx, dy):
        return x + dx * facing, GROUND - lift - dy

    def shape(dx, dy, rx, ry, fill, outline=INK):
        ellipse(d, *at(dx, dy), rx, ry, fill, outline)

    def head(hx, hy):
        if actor["kind"] == "cat":
            for side in (-1, 1):
                d.polygon([at(hx + side * 18, hy + 44), at(hx + side * 58, hy + 90), at(hx + side * 58, hy + 14)], fill=fur, outline=INK)
        shape(hx, hy, 66, 60, fur)
        shape(hx + 14, hy - 20, 40, 30, light, None)
        if actor["kind"] == "dog":
            flap = math.sin(clock * (11 if walking else 3)) * (14 if walking else 4)
            for side in (-1, 1):
                shape(hx + side * 62, hy - 6 + flap, 24, 50, "#a8714a")
        happy = held is not None or pose["action"] in ("happy", "jump")
        for side in (-1, 1):
            cx, cy = at(hx + 6 + side * 24, hy + 10)
            if happy:
                d.arc([cx - 13, cy - 6, cx + 13, cy + 16], 200, 340, fill=INK, width=6)
            else:
                ellipse(d, cx, cy, 9, 11, INK)
                ellipse(d, cx + 3, cy - 4, 3, 3, "#ffffff")
        tx, ty = at(hx + 14, hy - 38)
        ellipse(d, tx, ty + 8 + math.sin(clock * 9) * 4, 12, 20, "#f4828c", INK, 3)
        shape(hx + 14, hy - 12, 15, 11, "#4a2a20")

    wag = math.sin(clock * 10) * 30
    if held is not None:  # o'tirgan holatda, quchoqda
        limb(d, [at(-45, 70), at(-110, 80 + wag)], fur, 26)
        shape(0, 90, 78, 100, fur)
        shape(12, 76, 48, 72, light, None)
        for side in (-1, 1):
            shape(side * 38, 4, 34, 22, light)
        head(-12, 180)
    else:
        swing = math.sin(clock * 11) * 40 if walking else 0
        limb(d, [at(-85, 110), at(-145, 150 + wag)], fur, 24)
        for leg, k in ((-70, 1), (-35, -1), (45, -1), (80, 1)):
            limb(d, [at(leg, 75), at(leg + swing * k, 14)], fur, 26)
            shape(leg + swing * k + 6, 10, 19, 12, light)
        shape(-5, 95, 110, 62, fur)
        shape(20, 75, 72, 34, light, None)
        head(92, 160)
    return at(92, 130), None


def draw_scene_frame(background, soft, scene, t: float, clock: float, mouth: float):
    """Bitta kadr. t: sahna ulushi (0..1), mouth: ovoz balandligi (0..1)."""
    close = scene["shot"] == "close"
    image = (soft if close else background).copy()
    d = ImageDraw.Draw(image)
    if scene["crowd"] and scene["bg"] != "room" and not close:
        draw_crowd(d, clock)

    move = min(1.0, t / 0.65)
    move = move * move * (3 - 2 * move)
    actors = scene["actors"]
    places = [(a["from"] + (a["to"] - a["from"]) * move) * 12 + 200 for a in actors]
    hugger = next((i for i, a in enumerate(actors) if a["action"] == "hug" and a["kind"] in PEOPLE), None)
    pet = next((i for i, a in enumerate(actors) if a["kind"] in PETS), None)
    hugging = hugger is not None and pet is not None
    hands, front = {}, None
    order = sorted(range(len(actors)), key=lambda i: (hugging and i == pet, i))
    for index in order:
        actor, x = actors[index], places[index]
        walking = abs(actor["to"] - actor["from"]) > 3 and t < 0.65
        others = [p for i, p in enumerate(places) if i != index]
        if walking:
            facing = 1 if actor["to"] > actor["from"] else -1
        else:
            facing = -1 if others and min(others, key=lambda p: abs(p - x)) < x else 1
        pose = {
            "action": actor["action"], "facing": facing, "clock": clock, "t": t, "walking": walking,
            "mouth": mouth if scene["speaker"] == actor["kind"] else 0,
        }
        if actor["kind"] in PEOPLE:
            hands[index], arms = draw_person(d, actor, x, pose)
            front = arms or front
        elif hugging and index == pet:
            # yugurib kelib quchoqqa sakraydi
            jump = min(1.0, max(0.0, (t - 0.15) / 0.3))
            target = places[hugger] - 85
            px = x + (target - x) * jump
            height = 5 * jump + math.sin(math.pi * jump) * 110
            pose["walking"] = jump == 0 and walking
            pose["facing"] = 1 if jump >= 1 or places[hugger] > x else -1
            if jump >= 0.98:
                layer_pose = dict(pose, clock=clock)
                draw_pet(ShiftDraw(d, -height), actor, px, layer_pose, held=True)
            else:
                draw_pet(ShiftDraw(d, -height), actor, px, pose)
            if front:
                front()
        else:
            hands[index], _ = draw_pet(d, actor, x, pose)
    if front and not hugging:
        front()

    for index, actor in enumerate(actors):
        if actor["item"] == "none" or index not in hands:
            continue
        x, y = hands[index]
        others = [h for i, h in hands.items() if i != index]
        if actor["action"] == "give" and others:
            tx, ty = min(others, key=lambda h: abs(h[0] - x))
            k = min(1.0, max(0.0, (t - 0.65) * 4))
            x, y = x + (tx - x) * k, y + (ty - y) * k - math.sin(math.pi * k) * 90
        draw_item(d, actor["item"], x, y)

    _, _, _, trees, particle = BACKGROUNDS[scene["bg"]]
    if hugging and t > 0.5:
        particle = "heart"
    for i in range(46 if particle != "none" else 0):
        px = (i * 197 + math.sin(clock * 1.7 + i) * 40 + clock * 25) % 1650
        py = (i * 139 + clock * (50 + i % 5 * 16)) % 900
        r = 7 + i % 4 * 3
        if particle in ("leaf", "petal"):
            a = clock * 2 + i
            c, s = math.cos(a) * r, math.sin(a) * r
            d.polygon([(px + c, py + s), (px - s / 2, py + c / 2), (px - c, py - s), (px + s / 2, py - c / 2)], fill=trees[i % len(trees)])
        elif particle == "snow":
            ellipse(d, px, py, r / 2, r / 2, "#ffffff")
        elif particle == "star" and i < 30:
            ellipse(d, (i * 197) % 1600, (i * 71) % 300, 2 + abs(math.sin(clock * 3 + i)) * 3, 3, "#fff3b0")
        elif particle == "heart" and i < 12:
            hx = places[hugger] - 250 + (i * 89) % 500
            hy = 560 - (i * 67 + clock * 90) % 420
            for side in (-1, 1):
                ellipse(d, hx + side * r * 0.55, hy, r * 0.65, r * 0.65, "#ef5d78")
            d.polygon([(hx - r * 1.18, hy + 3), (hx + r * 1.18, hy + 3), (hx, hy + r * 1.6)], fill="#ef5d78")

    # kamera
    start, end = SHOTS[scene["shot"]]
    zoom = start + (end - start) * t
    w, h = WORLD_W / zoom, WORLD_H / zoom
    focus = places[hugger] - 30 if hugging else (sum(places) / len(places) if places else 800)
    cx = min(WORLD_W - w / 2, max(w / 2, focus if scene["shot"] != "wide" else 800))
    cy = min(WORLD_H - h / 2, max(h / 2, 500))
    return image.resize((OUT_W, OUT_H), Image.Resampling.BILINEAR, box=(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))


class ShiftDraw:
    """ImageDraw ustidan vertikal siljitib chizadi (sakrash uchun)."""

    def __init__(self, draw, dy: float):
        self.draw, self.dy = draw, dy

    def __getattr__(self, name):
        method = getattr(self.draw, name)

        def shifted(xy, *args, **kwargs):
            if isinstance(xy[0], (int, float)):
                xy = [v + (self.dy if i % 2 else 0) for i, v in enumerate(xy)]
            else:
                xy = [(px, py + self.dy) for px, py in xy]
            return method(xy, *args, **kwargs)

        return shifted


def text_layer(text: str, size: int, color: str, box: tuple) -> Image.Image:
    """Qora konturli yozuv (subtitr va 'Vov!' uchun)."""
    with pymupdf.open() as document:
        page = document.new_page(width=OUT_W, height=OUT_H)
        page.insert_htmlbox(
            pymupdf.Rect(box), f"<p>{html.escape(text)}</p>",
            css=f"* {{font-family: sans-serif; color: {color}; text-align: center;}} "
            f"p {{font-size: {size}px; font-weight: bold; margin: 0;}}",
        )
        letters = Image.open(io.BytesIO(page.get_pixmap(alpha=True).tobytes("png"))).convert("RGBA")
    alpha = letters.getchannel("A")
    result = Image.new("RGBA", letters.size, (45, 20, 25, 0))
    result.putalpha(alpha.filter(ImageFilter.MaxFilter(7)))
    result.alpha_composite(letters)
    return result


def mouth_levels(sound: Path) -> list[float]:
    """Har bir kadr uchun ovoz balandligi: og'iz shunga qarab ochiladi."""
    with wave.open(str(sound)) as audio:
        rate, channels = audio.getframerate(), audio.getnchannels()
        samples = array.array("h", audio.readframes(audio.getnframes()))[::channels]
    step = rate // FPS
    levels = [
        sum(map(abs, samples[i : i + step : 8])) / max(1, len(samples[i : i + step : 8]))
        for i in range(0, len(samples), step)
    ]
    loudest = max(levels, default=0) or 1
    return [value / loudest for value in levels]


def write_music(path: Path, seconds: float) -> None:
    """Sokin fon musiqasi (kodning o'zi yaratadi, mualliflik muammosi yo'q)."""
    rate = 22050
    chords = [(261.6, 329.6, 392.0), (220.0, 261.6, 329.6), (174.6, 220.0, 261.6), (196.0, 246.9, 293.7)]
    data = array.array("h")
    for i in range(int(seconds * rate)):
        time_s = i / rate
        chord = chords[int(time_s / 2.4) % 4]
        beat = time_s % 0.4
        note = chord[int(time_s / 0.4) % 3] * 2
        value = sum(math.sin(2 * math.pi * f * time_s) for f in chord) * 0.22
        value += math.sin(2 * math.pi * note * time_s) * math.exp(-beat * 9) * 0.8
        fade = min(1.0, time_s, max(0.0, seconds - time_s))
        data.append(int(value * fade * 5000))
    with wave.open(str(path), "wb") as music:
        music.setnchannels(1)
        music.setsampwidth(2)
        music.setframerate(rate)
        music.writeframes(data.tobytes())


def render_scene(scene: dict, sound: Path, seconds: float, output: Path) -> None:
    """Kadrlarni chizib, to'g'ridan-to'g'ri ffmpeg'ga uzatadi (xotira kam ketadi)."""
    background = draw_background(scene["bg"])
    soft = background.filter(ImageFilter.GaussianBlur(7))
    light = light_overlay(scene["bg"])
    subtitle = text_layer(scene["text"], 34, "#ffffff", (90, 620, OUT_W - 90, 710))
    shout = text_layer(scene["shout"], 64, "#ffd34d", (90, 90, 560, 200)) if scene["shout"] else None
    mouths = mouth_levels(sound)
    total = int(seconds * FPS)
    process = subprocess.Popen(
        [
            imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{OUT_W}x{OUT_H}", "-r", str(FPS), "-i", "-",
            "-i", str(sound), "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-threads", "1",
            "-x264-params", "rc-lookahead=10:ref=1", "-pix_fmt", "yuv420p", "-af", "apad",
            "-c:a", "aac", "-ar", "44100", "-ac", "2", "-t", f"{total / FPS:.3f}", str(output),
        ],
        stdin=subprocess.PIPE,
    )
    try:
        for number in range(total):
            clock = number / FPS
            mouth = mouths[number] if number < len(mouths) else 0
            frame = draw_scene_frame(background, soft, scene, number / total, clock, mouth)
            frame.paste(light, (0, 0), light)
            if shout and 0.5 < clock < 2.2:
                frame.paste(shout, (0, int(math.sin(clock * 14) * 5)), shout)
            frame.paste(subtitle, (0, 0), subtitle)
            process.stdin.write(frame.tobytes())
        process.stdin.close()
        if process.wait(timeout=300) != 0:
            raise RuntimeError("ffmpeg xatosi")
    finally:
        if process.poll() is None:
            process.kill()


async def scene_voice(scene: dict, user_id: int = 0) -> bytes:
    language = guess_language(scene["text"])
    gender, pitch, rate = VOICE_STYLE.get(scene["speaker"], ("f", "+0Hz", "-5%"))
    voices = eleven_voices()
    if user_id and voices:
        # ElevenLabs: birinchi ovoz ayol, ikkinchisi erkak ovozi sifatida ishlatiladi
        voice_id = voices[0][1] if gender == "f" or len(voices) < 2 else voices[1][1]
        audio = await eleven_or_none(user_id, scene["text"], voice_id)
        if audio:
            return audio
    voice = SPEAKERS[language][gender]
    return await asyncio.wait_for(speak(scene["text"], voice, pitch=pitch, rate=rate), 60)


async def build_cartoon(scenes: list[dict], user_id: int = 0) -> bytes:
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        parts, length = [], 0.0
        for index, scene in enumerate(scenes):
            sound, wav, part = (work / f"{index}.{ext}" for ext in ("mp3", "wav", "mp4"))
            sound.write_bytes(await scene_voice(scene, user_id))
            await run_ffmpeg("-i", str(sound), "-af", "adelay=400:all=1", "-ar", "44100", "-ac", "2", str(wav))
            with wave.open(str(wav)) as audio:
                seconds = audio.getnframes() / audio.getframerate()
            seconds = max(3.6, min(10.0, seconds + 0.7))
            await asyncio.to_thread(render_scene, scene, wav, seconds, part)
            parts.append(part)
            length += seconds
        listing, joined, music, result = (work / n for n in ("list.txt", "joined.mp4", "music.wav", "cartoon.mp4"))
        listing.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
        await run_ffmpeg("-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined))
        await asyncio.to_thread(write_music, music, length)
        await run_ffmpeg(
            "-i", str(joined), "-i", str(music), "-filter_complex",
            "[1:a]volume=0.35[m];[0:a][m]amix=inputs=2:duration=first:normalize=0[a]",
            "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-movflags", "+faststart", str(result),
        )
        return result.read_bytes()


async def make_cartoon(message: Message, idea: str) -> None:
    if video_lock.locked():
        await message.answer("Hozir boshqa video tayyorlanyapti. Birozdan keyin qayta urinib ko'ring.")
        return
    async with video_lock:
        await message.answer("🧸 Multfilm chizilyapti. Bu bir necha daqiqa oladi, tayyor bo'lgach yuboraman.")
        try:
            answer = await ask_ai(message.from_user.id, CARTOON_PROMPT + idea, save_history=False)
            scenes = parse_story(answer)
            if not scenes:
                await message.answer("Ssenariy tuzib bo'lmadi, qayta urinib ko'ring.")
                return
            video = await build_cartoon(scenes, message.from_user.id)
            await message.answer_video(
                BufferedInputFile(video, filename="multfilm.mp4"), caption=idea[:900],
                width=OUT_W, height=OUT_H,
            )
        except Exception:
            logging.exception("Multfilm xatosi")
            await message.answer("Multfilmni yaratib bo'lmadi. Keyinroq qayta urinib ko'ring.")


# ---------- PREMIUM: REFERAT ----------
REFERAT_PROMPT = """Quyidagi mavzuda to'liq referat yoz (taxminan 1200 so'z), foydalanuvchi tilida.
Tuzilishi: "# Mavzu nomi", "## Reja", "## Kirish", uchta asosiy bo'lim ("## ..."), "## Xulosa".
Ro'yxatlar "- " bilan boshlansin, jadval ishlatma. Mavjud bo'lmagan manba yoki raqamni o'ylab topma.

Mavzu: """


async def make_referat(message: Message, topic: str) -> None:
    await message.answer("📝 Referat yozilyapti, biroz kuting...")
    try:
        text = await ask_ai(message.from_user.id, REFERAT_PROMPT + topic, save_history=False)
        if "## " not in text:
            await send_long_message(message, text)
            return
        for ext in ("pdf", "docx"):
            data = build_file(f"referat.{ext}", text)
            await message.answer_document(BufferedInputFile(data, filename=f"referat.{ext}"))
    except Exception:
        logging.exception("Referat xatosi")
        await message.answer("Referat tayyorlab bo'lmadi. Qayta urinib ko'ring.")


async def handle_premium_text(message: Message, mode: str) -> None:
    """Premium rejimda yuborilgan matn. Obuna shu yerda ham tekshiriladi."""
    if not await is_premium(message.from_user.id):
        await show_premium(message, message.from_user.id)
        return
    _, feature, *extra = mode.split(":")
    if feature == "video":
        await make_video(message, message.text)
    elif feature == "multfilm":
        await make_cartoon(message, message.text)
    elif feature == "referat":
        await make_referat(message, message.text)
    elif feature == "tadqiq":
        await make_document(message, RESEARCH_PROMPT + message.text, "tadqiq", "🔬 Tadqiq qilinmoqda, 1-2 daqiqa kuting...", research=True)
    elif feature == "test":
        await make_quiz(message, message.text)
    elif feature == "cv":
        await make_document(message, CV_PROMPT + message.text, "cv", "📄 Rezyume tayyorlanmoqda...")
    elif feature == "biznes":
        await make_document(message, BIZNES_PROMPT + message.text, "biznes_reja", "💼 Biznes-reja yozilyapti...")
    elif feature == "ovoz" and extra and extra[0].startswith("el") and extra[0][2:].isdigit():
        await make_eleven_voiceover(message, int(extra[0][2:]))
    elif feature == "ovoz" and extra and extra[0] in PREMIUM_VOICES:
        await make_voiceover(message, extra[0])


# ---------- PREMIUM: HANDLERLAR ----------
# ---------- PREMIUM: YANGI BO'LIMLAR (tadqiq, test, til ustozi, CV, biznes-reja) ----------
RESEARCH_PROMPT = """Quyidagi mavzu bo'yicha chuqur tadqiq hisoboti yoz (taxminan 1000-1500 so'z), foydalanuvchi tilida.
Avval Google qidiruv orqali eng yangi ma'lumotlarni top va ularga tayan. Raqam va faktlarni o'ylab topma.
Tuzilishi: "# Sarlavha", "## Qisqacha xulosa", 3-5 ta asosiy bo'lim ("## ..."), "## Xulosa va tavsiyalar", "## Manbalar".
Ro'yxatlar "- " bilan boshlansin, jadval ishlatma. Manbalar bo'limiga topilgan manba nomi va saytini yoz.

Mavzu: """
CV_PROMPT = """Quyidagi ma'lumotlardan professional rezyume (CV) tuz, foydalanuvchi tilida.
Faqat berilgan ma'lumotlardan foydalan. Yetishmagan narsani o'ylab topma, uning o'rniga "[to'ldiring]" deb yoz.
Tuzilishi: "# Ism Familiya", aloqa ma'lumotlari, "## Maqsad", "## Tajriba", "## Ta'lim", "## Ko'nikmalar", "## Tillar".
Ro'yxatlar "- " bilan boshlansin, jadval ishlatma.

Ma'lumotlar: """
BIZNES_PROMPT = """Quyidagi g'oya uchun biznes-reja yoz (taxminan 1200 so'z), foydalanuvchi tilida.
Tuzilishi: "# Loyiha nomi", "## G'oya", "## Bozor va mijozlar", "## Raqobatchilar", "## Mahsulot/xizmat", "## Marketing",
"## Xarajatlar va daromad (taxminiy)", "## Xavflar", "## Birinchi 30 kunlik reja".
Raqamlarni "taxminan" deb belgila va o'ylab topilgan statistika keltirma. Ro'yxatlar "- " bilan boshlansin, jadval ishlatma.

G'oya: """
QUIZ_PROMPT = """Quyidagi mavzu bo'yicha 10 ta test savoli tuz, foydalanuvchi tilida. Har savolda 4 ta variant, bittasi to'g'ri.
FAQAT JSON qaytar, boshqa matn yozma:
[{"q":"savol (200 belgigacha)","o":["variant1","variant2","variant3","variant4"],"a":0,"e":"to'g'ri javob izohi (150 belgigacha)"}]
"a" — to'g'ri variantning 0 dan boshlanadigan raqami. Variantlar 90 belgidan oshmasin. Faqat aniq, tekshirilgan faktlar.

Mavzu: """
TUTOR_LANGS = {
    "en": ("🇬🇧 Inglizcha", "English"),
    "ru": ("🇷🇺 Ruscha", "Russian"),
    "de": ("🇩🇪 Nemischa", "German"),
    "tr": ("🇹🇷 Turkcha", "Turkish"),
}
tutor_mode: dict[int, str] = {}
tutor_history: dict[int, list[str]] = {}


async def make_document(message: Message, prompt: str, base: str, wait: str, research: bool = False) -> None:
    await message.answer(wait)
    try:
        if research:
            text = await ask_gemini_native([{"text": prompt}], use_search=True, timeout_seconds=120)
        else:
            text = await ask_ai(message.from_user.id, prompt, save_history=False)
        if "## " not in text:
            await send_long_message(message, text)
            return
        for ext in ("pdf", "docx"):
            data = build_file(f"{base}.{ext}", text)
            await message.answer_document(BufferedInputFile(data, filename=f"{base}.{ext}"))
    except Exception:
        logging.exception("%s xatosi", base)
        await message.answer("Tayyorlab bo'lmadi. Qayta urinib ko'ring.")


def parse_quiz(raw: str) -> list[dict]:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw[raw.find("["):] if "[" in raw else raw
    start, end = raw.find("["), raw.rfind("]")
    items = json.loads(raw[start : end + 1])
    result = []
    for item in items:
        options = [str(o)[:100] for o in item["o"]][:10]
        answer = int(item["a"])
        if len(options) >= 2 and 0 <= answer < len(options):
            result.append(
                {
                    "q": str(item["q"])[:300],
                    "o": options,
                    "a": answer,
                    "e": str(item.get("e", ""))[:200],
                }
            )
    return result


async def make_quiz(message: Message, topic: str) -> None:
    await message.answer("🧠 Test tayyorlanmoqda...")
    try:
        raw = await ask_ai(message.from_user.id, QUIZ_PROMPT + topic, save_history=False)
        questions = parse_quiz(raw)
    except Exception:
        logging.exception("Test xatosi")
        questions = []
    if not questions:
        await message.answer("Test tuzib bo'lmadi. Mavzuni boshqacharoq yozib ko'ring.")
        return
    for item in questions:
        await message.answer_poll(
            question=item["q"],
            options=item["o"],
            type="quiz",
            correct_option_id=item["a"],
            explanation=item["e"] or None,
            is_anonymous=False,
        )
    await message.answer(f"✅ {len(questions)} ta savol tayyor. Omad!")


async def tutor_reply(message: Message, text: str) -> None:
    user_id = message.from_user.id
    language = TUTOR_LANGS[tutor_mode[user_id]][1]
    past = tutor_history.setdefault(user_id, [])
    prompt = (
        f"Sen {language} tili ustozisan. O'quvchi o'zbek tilida so'zlashadi.\n"
        f"Qoidalar: 1) O'quvchining oxirgi xabarida xato bo'lsa, avval '✏️' belgisi bilan to'g'ri variantni va qisqa izohni o'zbekcha yoz. "
        f"2) Keyin {language} tilida oddiy, qisqa javob ber va suhbatni davom ettiradigan savol so'ra. "
        "3) Murakkab so'zlarni o'zbekcha tarjimasi bilan qavsda yoz.\n\n"
        "Oldingi suhbat:\n" + "\n".join(past[-8:]) + f"\n\nO'quvchi: {text}"
    )
    await message.bot.send_chat_action(message.chat.id, "typing")
    answer = await ask_ai(user_id, prompt, save_history=False)
    past += [f"O'quvchi: {text}", f"Ustoz: {answer[:600]}"]
    del past[:-10]
    await send_long_message(message, answer)


@dp.message(Command("tadqiq"))
async def cmd_research(message: Message) -> None:
    await start_premium_feature(message, message.from_user.id, "tadqiq")


@dp.message(Command("test"))
async def cmd_quiz(message: Message) -> None:
    await start_premium_feature(message, message.from_user.id, "test")


@dp.message(Command("ustoz"))
async def cmd_tutor(message: Message) -> None:
    await start_premium_feature(message, message.from_user.id, "ustoz")


@dp.message(Command("cv"))
async def cmd_cv(message: Message) -> None:
    await start_premium_feature(message, message.from_user.id, "cv")


@dp.message(Command("biznes"))
async def cmd_business(message: Message) -> None:
    await start_premium_feature(message, message.from_user.id, "biznes")


@dp.callback_query(F.data.startswith("tutor:"))
async def choose_tutor(callback: CallbackQuery) -> None:
    await callback.answer()
    code = callback.data.split(":", 1)[1]
    user_id = callback.from_user.id
    if code not in TUTOR_LANGS:
        return
    if not await is_premium(user_id):
        await show_premium(callback.message, user_id)
        return
    tutor_mode[user_id] = code
    tutor_history[user_id] = []
    await callback.message.answer(
        f"🗣 {TUTOR_LANGS[code][0]} ustozi yoqildi. Menga shu tilda yozing, xatolaringizni tuzataman.\n"
        "Tugatish uchun /reset yoki 🗑 Tozalash tugmasini bosing."
    )
    await tutor_reply(callback.message.model_copy(update={"from_user": callback.from_user}), "Salom! Suhbatni boshlaylik.")


@dp.message(Command("premium"))
@dp.message(F.text == BTN_PREMIUM)
async def cmd_premium(message: Message) -> None:
    pending_mode.pop(message.from_user.id, None)
    await show_premium(message, message.from_user.id)


@dp.message(Command("yaratvideo"))
async def cmd_make_video(message: Message) -> None:
    await start_premium_feature(message, message.from_user.id, "video")


@dp.message(Command("ovozlashtir"))
async def cmd_voiceover(message: Message) -> None:
    await start_premium_feature(message, message.from_user.id, "ovoz")


@dp.message(Command("multfilm"))
async def cmd_cartoon(message: Message) -> None:
    await start_premium_feature(message, message.from_user.id, "multfilm")


@dp.message(Command("referat"))
async def cmd_referat(message: Message) -> None:
    await start_premium_feature(message, message.from_user.id, "referat")


@dp.callback_query(F.data.startswith("prem:"))
async def choose_premium_feature(callback: CallbackQuery) -> None:
    await callback.answer()
    feature = callback.data.split(":")[1]
    if feature in ("video", "ovoz", "referat", "multfilm", "tadqiq", "test", "ustoz", "cv", "biznes"):
        await start_premium_feature(callback.message, callback.from_user.id, feature)


@dp.callback_query(F.data.startswith("voice:"))
async def choose_voice(callback: CallbackQuery) -> None:
    await callback.answer()
    code = callback.data.split(":")[1]
    is_eleven = code.startswith("el") and code[2:].isdigit() and eleven_enabled()
    if is_eleven and int(code[2:]) >= len(eleven_voices()):
        return
    if not is_eleven and code not in PREMIUM_VOICES:
        return
    if not await is_premium(callback.from_user.id):
        await show_premium(callback.message, callback.from_user.id)
        return
    pending_mode[callback.from_user.id] = f"prem:ovoz:{code}"
    if is_eleven:
        left = "cheksiz" if callback.from_user.id == admin_id() else await eleven_balance(callback.from_user.id)
        await callback.message.answer(
            f"✨ {eleven_voices()[int(code[2:])][0]} tanlandi. Qoldiq: {left} belgi.\n"
            f"Matnni yuboring ({ELEVEN_MAX_CHARS} belgigacha)."
        )
        return
    await callback.message.answer(f"{PREMIUM_VOICES[code][0]} tanlandi. Matnni yuboring (4000 belgigacha).")


@dp.callback_query(F.data.startswith("buy:"))
async def buy_plan(callback: CallbackQuery) -> None:
    code = callback.data.split(":")[1]
    if code not in PLANS:
        await callback.answer()
        return
    if not can_sell():
        await callback.answer("To'lov hozircha yopiq: baza ulanmagan.", show_alert=True)
        return
    await callback.answer()
    name, days, stars, _ = PLANS[code]
    await callback.message.answer_invoice(
        title=f"Premium: {name}",
        description=f"{days} kunlik premium: video, hikoya, ovozlashtirish, referat, tadqiq, test, til ustozi, CV, biznes-reja.",
        payload=f"premium:{code}",
        currency="XTR",
        prices=[LabeledPrice(label=name, amount=stars)],
        provider_token="",
    )


@dp.pre_checkout_query()
async def check_payment(query: PreCheckoutQuery) -> None:
    code = query.invoice_payload.removeprefix("premium:")
    ok = (
        can_sell()
        and code in PLANS
        and query.currency == "XTR"
        and query.total_amount == PLANS[code][2]
    )
    await query.answer(ok=ok, error_message=None if ok else "Tarif o'zgargan, /premium dan qayta tanlang.")


@dp.message(F.successful_payment)
async def payment_done(message: Message) -> None:
    payment = message.successful_payment
    code = payment.invoice_payload.removeprefix("premium:")
    if code not in PLANS:
        return
    _, days, _, _ = PLANS[code]
    user_id = message.from_user.id
    # Bir to'lov ikki marta hisoblanmasin
    new = await sql(
        "INSERT INTO payments (charge_id, user_id, stars, days) VALUES ($1, $2, $3, $4) "
        "ON CONFLICT (charge_id) DO NOTHING RETURNING charge_id",
        payment.telegram_payment_charge_id,
        user_id,
        payment.total_amount,
        days,
    )
    if new:
        await add_premium(user_id, days * 86400)
        await add_eleven(user_id, ELEVEN_GRANT.get(days, 0))
    await message.answer("🎉 Rahmat! Premium yoqildi.")
    await show_premium(message, user_id)
    if admin_id():
        try:
            await message.bot.send_message(
                admin_id(),
                f"💰 {payment.total_amount} ⭐\nuser: {user_id}\nid: {payment.telegram_payment_charge_id}",
            )
        except Exception:
            logging.exception("Adminga xabar yuborilmadi")


@dp.message(Command("terms"))
async def cmd_terms(message: Message) -> None:
    await message.answer(
        "Shartlar:\n"
        "• Premium tanlangan muddatga (7, 30 yoki 365 kun) beriladi, avtomatik uzaytirilmaydi.\n"
        "• AI xizmatlari vaqtincha ishlamasligi yoki xato javob berishi mumkin.\n"
        "• To'lov bo'yicha muammo yoki qaytarish so'rovi: /paysupport"
    )


@dp.message(Command("paysupport"))
async def cmd_paysupport(message: Message) -> None:
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not admin_id():
        await message.answer(
            "To'lov bo'yicha muammoni shunday yozing:\n/paysupport muammo matni"
            if admin_id() else "Yordam xizmati hali sozlanmagan."
        )
        return
    await message.bot.send_message(
        admin_id(), f"🆘 user: {message.from_user.id} ({message.from_user.full_name})\n{parts[1][:3000]}"
    )
    await message.answer("Xabaringiz yuborildi, javob berishadi.")


@dp.message(Command("refund"))
async def cmd_refund(message: Message) -> None:
    """Faqat admin: /refund <to'lov id>"""
    if message.from_user.id != admin_id():
        return
    parts = message.text.split()
    rows = await sql("SELECT user_id, days FROM payments WHERE charge_id = $1", parts[1]) if len(parts) == 2 else []
    if not rows:
        await message.answer("Bunday to'lov topilmadi. Yozing: /refund to'lov_id")
        return
    user_id, days = rows[0][0], rows[0][1]
    try:
        await message.bot.refund_star_payment(user_id=user_id, telegram_payment_charge_id=parts[1])
    except Exception as error:
        await message.answer(f"Qaytarib bo'lmadi: {error}")
        return
    await sql("UPDATE premium SET until_ts = until_ts - $1 WHERE user_id = $2", days * 86400, user_id)
    await sql(
        "UPDATE eleven SET chars = CASE WHEN chars > $1 THEN chars - $1 ELSE 0 END WHERE user_id = $2",
        ELEVEN_GRANT.get(days, 0),
        user_id,
    )
    await message.answer("✅ Yulduzlar qaytarildi, premium muddati kamaytirildi.")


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
    if mode is None and message.from_user.id in tutor_mode and not message.text.startswith("/"):
        if await is_premium(message.from_user.id):
            await tutor_reply(message, message.text)
            return
        tutor_mode.pop(message.from_user.id, None)
    if mode == "img":
        await handle_image_generation(message, message.text)
        return
    if mode == "search":
        await message.bot.send_chat_action(message.chat.id, "typing")
        answer = await ask_gemini_native([{"text": message.text}], use_search=True)
        await send_long_message(message, answer)
        return

    if mode and mode.startswith("prem:"):
        await handle_premium_text(message, mode)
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

    sys.modules.setdefault("main", sys.modules[__name__])
    try:
        import miniapp_api
    except ImportError:
        from . import miniapp_api

    async def on_startup() -> None:
        await bot.set_my_commands(BOT_COMMANDS)
        await miniapp_api.sync_bot_menu_button(bot, webhook_base)
        await bot.set_webhook(
            webhook_url,
            secret_token=secret,
            allowed_updates=dp.resolve_used_update_types(),
        )
        logging.info("Webhook o'rnatildi: %s", webhook_url)

    dp.startup.register(on_startup)

    app = web.Application(client_max_size=1024 * 1024)
    app.router.add_get("/", health_check)
    add_score_route(app, bot.token)
    miniapp_api.register_miniapp_routes(app, bot.token, bot)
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
