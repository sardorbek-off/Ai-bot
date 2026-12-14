"""
Telegram AI bot (Gemini). Bitta fayl: kompyuterda ham, Render serverida ham ishlaydi.

Kalitlar kod ichiga YOZILMAYDI:
  - kompyuterda: dastur o'zi so'raydi, nusxalab qo'yib Enter bosasiz
  - serverda:    BOT_TOKEN va API_KEY "Environment Variables" ga yoziladi
"""
import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
from aiohttp import web
from openai import AsyncOpenAI

# ---------- 1. SOZLAMALAR ----------
MODEL = "gemini-3.1-flash-lite"
SYSTEM_PROMPT = "Sen foydali yordamchisan. O'zbek tilida qisqa va tushunarli javob ber."

dp = Dispatcher()
history: dict[int, list] = {}  # suhbat xotirasi
client: AsyncOpenAI | None = None


# ---------- 2. AI ----------
async def ask_ai(user_id: int, text: str) -> str:
    messages = history.get(user_id, []) + [{"role": "user", "content": text}]
    try:
        response = await client.chat.completions.create(
            model=MODEL,
            messages=[{"role": "system", "content": SYSTEM_PROMPT}] + messages,
        )
        answer = response.choices[0].message.content or "Javob bo'sh qaytdi."
    except Exception as error:
        logging.exception("AI xatosi")
        code = getattr(error, "status_code", None)
        if code in (400, 401, 403):
            return f"AI kaliti noto'g'ri yoki ruxsat yo'q (kod {code})."
        if code == 404:
            return "AI modeli topilmadi (kod 404)."
        if code == 429:
            return "Limit tugadi yoki juda tez yozyapsiz. Birozdan keyin urinib ko'ring."
        return f"Xato: {type(error).__name__} (kod {code})"

    history[user_id] = (messages + [{"role": "assistant", "content": answer}])[-10:]
    return answer


# ---------- 3. TELEGRAM ----------
@dp.message(CommandStart())
async def start(message: Message):
    await message.answer("Salom! Savolingizni yozing.\n/reset - suhbatni tozalash")


@dp.message(Command("reset"))
async def reset(message: Message):
    history.pop(message.from_user.id, None)
    await message.answer("Suhbat tozalandi.")


@dp.message(F.text)
async def chat(message: Message):
    await message.bot.send_chat_action(message.chat.id, "typing")
    answer = await ask_ai(message.from_user.id, message.text)
    for i in range(0, len(answer), 4000):
        await message.answer(answer[i:i + 4000])


# ---------- 4. SERVER UCHUN KICHIK SAHIFA ----------
async def start_web(port: int):
    """Render bepul tarifi veb-sahifa talab qiladi."""
    app = web.Application()
    app.router.add_get("/", lambda request: ok())
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()


async def ok():
    return web.Response(text="Bot ishlayapti")


# ---------- 5. ISHGA TUSHIRISH ----------
async def main():
    global client
    logging.basicConfig(level=logging.INFO)

    bot_token = (os.getenv("BOT_TOKEN") or input("Bot tokeni: ")).strip()
    api_key = (os.getenv("API_KEY") or input("Gemini API kaliti: ")).strip()

    client = AsyncOpenAI(
        api_key=api_key,
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        timeout=30,
    )

    if os.getenv("PORT"):  # faqat serverda
        await start_web(int(os.getenv("PORT")))

    bot = Bot(token=bot_token)
    await bot.delete_webhook()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
