import asyncio
import logging
import random
import sys
from dataclasses import dataclass
from pathlib import Path

from aiogram import Bot, Dispatcher, F, html
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import FSInputFile, KeyboardButton, Message, ReplyKeyboardMarkup

TOKEN = "8869801767:AAHRpbqBQ3tNY2gi1iidCgeU0Wk11ZH0dZk"

# True  - bot har doim yutadi (hazil rejimi)
# False - halol o'yin, bot tasodifiy tanlaydi
ALWAYS_WIN = False

STICKERS_DIR = Path(__file__).resolve().parent / "stickers"

dp = Dispatcher()


@dataclass(frozen=True)
class Choice:
    label: str
    beats: str
    beaten_by: str
    sticker_file: str


CHOICES = {
    "rock": Choice("✊ Tosh", "scissors", "paper", "rock.webp"),
    "scissors": Choice("✌️ Qaychi", "paper", "rock", "scissors.webp"),
    "paper": Choice("✋ Qog'oz", "rock", "scissors", "paper.webp"),
}

WORDS = {
    "rock": ["tosh", "rock", "✊", "🪨", "👊", "✊ tosh", "🪨 tosh"],
    "scissors": ["qaychi", "scissors", "✌", "✂", "✌ qaychi", "✂ qaychi"],
    "paper": [
        "qog'oz",
        "qogoz",
        "paper",
        "✋",
        "🖐",
        "🤚",
        "📄",
        "✋ qog'oz",
        "📄 qog'oz",
    ],
}
ALIASES = {word: key for key, words in WORDS.items() for word in words}


@dataclass
class Score:
    wins: int = 0
    losses: int = 0
    draws: int = 0


SCORES: dict[int, Score] = {}

KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=choice.label) for choice in CHOICES.values()],
        [KeyboardButton(text="📊 Hisob"), KeyboardButton(text="🔄 Nolga tushirish")],
    ],
    resize_keyboard=True,
)


def parse_choice(raw: str | None) -> str | None:
    if not raw:
        return None
    # emoji variantlari va teri rangi belgilarini olib tashlaymiz
    text = "".join(
        ch
        for ch in raw
        if ch not in "\ufe0f\ufe0e" and not 0x1F3FB <= ord(ch) <= 0x1F3FF
    )
    # telefondagi har xil tutuq belgilarini bittaga keltiramiz
    for apostrophe in "’‘ʻʼ`":
        text = text.replace(apostrophe, "'")
    return ALIASES.get(" ".join(text.lower().split()))


def get_score(message: Message) -> Score:
    return SCORES.setdefault(message.from_user.id, Score())


def format_score(score: Score) -> str:
    return (
        f"🏆 Siz: <b>{score.wins}</b>  |  "
        f"🤖 Bot: <b>{score.losses}</b>  |  "
        f"🤝 Durang: <b>{score.draws}</b>"
    )


async def play_round(message: Message, user_key: str) -> None:
    user = CHOICES[user_key]
    bot_key = user.beaten_by if ALWAYS_WIN else random.choice(list(CHOICES))
    bot_choice = CHOICES[bot_key]
    score = get_score(message)

    # stiker fayli bo'lsa yuboradi, bo'lmasa matnning o'zi yetadi
    sticker = STICKERS_DIR / bot_choice.sticker_file
    if sticker.exists():
        await message.answer_sticker(FSInputFile(sticker))

    if user_key == bot_key:
        score.draws += 1
        outcome = "🤝 <b>Durang!</b>"
    elif user.beats == bot_key:
        score.wins += 1
        outcome = "🎉 <b>Siz yutdingiz!</b>"
    else:
        score.losses += 1
        outcome = "😎 <b>Men yutdim!</b>"

    await message.answer(
        f"Siz: {user.label}\nMen: {bot_choice.label}\n\n{outcome}\n{format_score(score)}",
        reply_markup=KEYBOARD,
    )


@dp.message(CommandStart())
@dp.message(Command("play"))
async def cmd_start(message: Message) -> None:
    name = html.quote(message.from_user.first_name)
    await message.answer(
        f"Salom, <b>{name}</b>! 👋\n\n"
        "<b>Tosh — Qaychi — Qog'oz</b> o'ynaymiz!\n"
        "Stiker yuboring yoki tugmani bosing 👇",
        reply_markup=KEYBOARD,
    )


@dp.message(Command("score"))
@dp.message(F.text == "📊 Hisob")
async def cmd_score(message: Message) -> None:
    await message.answer(
        f"📊 Joriy hisob:\n{format_score(get_score(message))}", reply_markup=KEYBOARD
    )


@dp.message(Command("reset"))
@dp.message(F.text == "🔄 Nolga tushirish")
async def cmd_reset(message: Message) -> None:
    SCORES[message.from_user.id] = Score()
    await message.answer("🔄 Hisob nolga tushirildi!", reply_markup=KEYBOARD)


@dp.message(F.sticker)
@dp.message(F.text)
async def handle_move(message: Message) -> None:
    raw = message.sticker.emoji if message.sticker else message.text
    key = parse_choice(raw)
    if key is None:
        await message.answer(
            "Tosh, Qaychi yoki Qog'ozni tanlang 👇", reply_markup=KEYBOARD
        )
        return
    await play_round(message, key)


async def main() -> None:
    bot = Bot(token=TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    asyncio.run(main())
